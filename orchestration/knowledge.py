"""Versioned team knowledge snapshots, serialized under the workspace publication lock."""

import fcntl
import hashlib
import json
import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from core.keycode import detect_license
from core.references import line_count
from core.sensitive import sensitive_text
from core.validation import ContractValidator
from core.validation.knowledge import citations
from orchestration.knowledge_release import release
from orchestration.run_store import Document, RunStoreError, content_hash
from orchestration.scan import _git, cited_blobs
from orchestration.slicing import extract, license_paths


def invalid(message: str) -> RunStoreError:
    return RunStoreError("E_SCHEMA_INVALID", message, 30, retryable=False)


def checked_knowledge_blobs(repo: Path, proposal: Document) -> dict[str, bytes]:
    """Check repository-root evidence coordinates against the proposal's Git commit."""
    paths = {c["span"]["path"] for row in proposal["items"] for _, c in citations(row)}
    commit = proposal["commit"]
    blobs = cited_blobs(repo, commit, paths, reject_oversized=True)
    # ls-tree also accepts a tree or tag object ID, neither of which pins a commit.
    if _git(repo, "cat-file", "-t", commit).strip() != b"commit":
        raise invalid("Knowledge must reference a Git commit object.")
    lengths = {path: line_count(blob) for path, blob in blobs.items()}
    for row in proposal["items"]:
        for location, citation in citations(row):
            span = citation["span"]
            if span["end_line"] > lengths.get(span["path"], 0):
                raise invalid(f"{location}: no such text range in the selected Git commit.")
    return blobs


def prepare_review(
    repo: Path, run_id: str, commit: str, proposal: Document
) -> tuple[Document, list[str]]:
    validator = ContractValidator.bundled()
    if sensitive_text(json.dumps(proposal, ensure_ascii=False)):
        raise invalid("Knowledge proposal contains sensitive text.")
    if validator.validate("knowledge", proposal) or proposal["commit"] != commit:
        raise invalid("Knowledge proposal must match the selected Git commit and contract.")
    blobs = checked_knowledge_blobs(repo, proposal)
    parents = _git(repo, "rev-list", "--parents", "-n", "1", commit).decode("ascii").split()[1:]
    slices, unavailable = extract(repo, commit, proposal)
    items = []
    for original in proposal["items"]:
        row = original.copy()
        if "code" in row and row["id"] not in slices:
            del row["code"]
            if row["confidence"] != "speculative":
                row["confidence"] = "low"
        elif row["id"] in slices and slices[row["id"]]["license"] == "NOASSERTION":
            row["code"] = {**row["code"], "reuse_level": "reference"}
        # The pinned line range was checked above, but not the declaration name.
        for key in ("evidence", "counterevidence"):
            row[key] = [
                {**c, "span": {k: v for k, v in c["span"].items() if k != "symbol"}}
                if c["span"]["path"] in unavailable
                else c
                for c in row[key]
            ]
        items.append(row)
    proposal = {**proposal, "items": items}
    warnings = [f"{path}: file-level evidence only. {hint}" for path, hint in unavailable.items()]
    return {
        "slices": slices,
        "schema_version": "1.0",
        "run_id": run_id,
        "commit": commit,
        "parents": parents,
        "proposal": proposal,
        "blobs": {p: "sha256:" + hashlib.sha256(b).hexdigest() for p, b in blobs.items()},
    }, warnings


class KnowledgeStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.validator = ContractValidator.bundled()

    @contextmanager
    def locked(self, *, initialize: bool = False) -> Iterator[None]:
        try:
            if initialize:
                self.root.mkdir(exist_ok=True, parents=True)
            fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                marker = self.root / ".sysanalyze-kb-v1"
                if not marker.exists() and initialize and not any(self.root.iterdir()):
                    marker.touch(exist_ok=False)
                if marker.is_symlink() or not marker.is_file():
                    raise invalid("Select a sysanalyze team knowledge directory.")
                yield
            finally:
                os.close(fd)
        except FileNotFoundError as exc:
            raise RunStoreError(
                "E_INTERNAL", "Knowledge store not found.", 50, retryable=False
            ) from exc
        except (OSError, sqlite3.Error) as exc:
            raise RunStoreError(
                "E_TOOL_FAILED", "Shared knowledge storage is unavailable.", 20, retryable=True
            ) from exc

    def _versions(self) -> list[Document]:
        versions = []
        for folder in sorted(self.root.glob("run-*")):
            if folder.is_symlink() or not folder.is_dir():
                raise invalid("Invalid knowledge version directory.")
            path = folder / "knowledge_release.json"
            if path.is_symlink() or not path.is_file():
                raise invalid("Unsafe published version.")
            try:
                batch = json.loads(path.read_text(encoding="utf-8"))
            except (UnicodeError, ValueError, RecursionError) as exc:
                raise invalid("Unreadable published version.") from exc
            if (
                self.validator.validate("knowledge_release", batch)
                or folder.name != batch["run_id"]
            ):
                raise invalid("Invalid published knowledge version.")
            versions.append(batch)
        return versions

    def _heads(self, versions: list[Document]) -> dict[str, Document]:
        groups: dict[str, dict[str, Document]] = {}
        for batch in versions:
            groups.setdefault(batch["repository"], {})[batch["run_id"]] = batch
        heads = {}
        for name, group in groups.items():
            previous = {v["previous"] for v in group.values()}
            candidates = group.keys() - previous
            if len(candidates) != 1:
                raise invalid("Knowledge history has conflicting heads.")
            head = group[next(iter(candidates))]
            cursor = head
            seen = {head["run_id"]}
            while parent := cursor["previous"]:
                if parent in seen or parent not in group:
                    raise invalid("Broken knowledge history.")
                cursor = group[parent]
                seen.add(parent)
            if seen != group.keys():
                raise invalid("Unreachable knowledge history.")
            heads[name] = head
        return heads

    def publish(self, batch: Document) -> None:
        if (
            "assessment" not in batch
            or self.validator.validate("knowledge_review", batch)
            or (batch["proposal"]["items"] and "decision" not in batch)
        ):
            raise invalid("Expected a complete reviewed knowledge version.")
        if set(batch.get("edit_verification", {})) != {
            a["item_id"] for a in batch["decision"]["decisions"] if a["action"] == "edit"
        }:
            raise invalid("Edited knowledge requires fresh independent verification.")
        record, files = release(batch)
        if self.validator.validate("knowledge_release", record):
            raise invalid("Published version failed its contract.")
        with self.locked(initialize=True):
            versions = self._versions()
            saved = next((v for v in versions if v["run_id"] == batch["run_id"]), None)
            if saved is not None:
                if saved != record:
                    raise invalid("Version already has a different decision.")
            else:
                proposal = batch["proposal"]
                head = self._heads(versions).get(proposal["repository"])
                if (
                    head
                    and (
                        proposal["previous"] != head["run_id"]
                        or head["commit"] not in [batch["commit"], *batch["parents"]]
                    )
                    or not head
                    and proposal["previous"] is not None
                ):
                    raise RunStoreError(
                        "E_INTERNAL",
                        "Shared knowledge head has changed. Review against the current version.",
                        50,
                        retryable=False,
                    )
                with TemporaryDirectory(dir=self.root) as tmp:
                    staged = Path(tmp) / "version"
                    staged.mkdir()
                    files["knowledge_release.json"] = json.dumps(
                        record, ensure_ascii=False, sort_keys=True
                    )
                    snippets: dict[str, Path] = {}
                    for rel, body in files.items():
                        dest = staged / rel
                        dest.parent.mkdir(exist_ok=True)
                        if dest.name.startswith("snippet."):
                            key = content_hash(body)
                            if key in snippets:
                                os.link(snippets[key], dest)
                                continue
                            snippets[key] = dest
                        with dest.open("x", encoding="utf-8", newline="") as out:
                            out.write(body)
                            out.flush()
                            os.fsync(out.fileno())
                    for directory in [*staged.glob("kb-*"), staged]:
                        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                        try:
                            os.fsync(fd)
                        finally:
                            os.close(fd)
                    os.rename(staged, self.root / batch["run_id"])
                    fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                versions.append(record)
            self._index(versions)

    def _index(self, versions: list[Document]) -> None:
        heads = self._heads(versions)
        # Replacing a freshly built index also recovers a truncated or missing SQLite file.
        with TemporaryDirectory(dir=self.root) as tmp:
            staged = Path(tmp) / "index.sqlite"
            with closing(sqlite3.connect(staged)) as db:
                db.execute(
                    "CREATE TABLE records (repository TEXT, version TEXT, id TEXT, kind TEXT, active INTEGER, entry TEXT, PRIMARY KEY(version,id))"
                )
                for batch in versions:
                    repo = batch["repository"]
                    for record in batch["entries"]:
                        row = record["claim"]
                        entry = {
                            **row,
                            "repository": repo,
                            "version": batch["run_id"],
                            "commit": batch["commit"],
                            "previous": batch["previous"],
                            "producer": batch["producer"],
                            "validation_mode": batch["mode"],
                            "assessment": record["assessment"],
                            **(
                                {"edit_verification": record["edit_verification"]}
                                if "edit_verification" in record
                                else {}
                            ),
                            "review": {
                                **record["review"],
                                "interrupt_id": "int-002",
                                "decision_hash": batch["decision_hash"],
                            },
                        }
                        if "entry" in record:
                            entry.update(
                                code_entry=record["entry"],
                                references=record["references"],
                                license_files=record["license_files"],
                            )
                            if "snippet_hash" in record:
                                entry["snippet_hash"] = record["snippet_hash"]
                        db.execute(
                            "INSERT INTO records VALUES(?,?,?,?,?,?)",
                            (
                                repo,
                                batch["run_id"],
                                row["id"],
                                row["kind"],
                                batch["run_id"] == heads[repo]["run_id"],
                                json.dumps(entry, ensure_ascii=False),
                            ),
                        )
                db.execute("CREATE INDEX current_kind ON records(active,kind,repository)")
                db.execute("CREATE TABLE versions (id TEXT PRIMARY KEY, digest TEXT NOT NULL)")
                db.executemany(
                    "INSERT INTO versions VALUES (?,?)",
                    [(v["run_id"], content_hash(json.dumps(v, sort_keys=True))) for v in versions],
                )
                db.commit()
            os.replace(staged, self.root / "index.sqlite")

    def query(
        self,
        *,
        repository: str | None,
        version: str | None,
        identifier: str | None,
        kind: str | None,
        text: str | None,
        limit: int,
        filters: dict[str, str] | None = None,
        with_snippet: bool = False,
    ) -> Document:
        if limit < 1 or limit > 1000:
            raise invalid("limit must be between 1 and 1000.")
        with self.locked():
            versions = self._versions()
            index = self.root / "index.sqlite"
            uri = index.resolve().as_uri() + "?mode=ro&immutable=1"
            if index.is_symlink() or not index.is_file():
                raise invalid("Knowledge index unavailable. Run kb rebuild.")
            with closing(sqlite3.connect(uri, uri=True)) as db:
                if dict(db.execute("SELECT id,digest FROM versions")) != {
                    v["run_id"]: content_hash(json.dumps(v, sort_keys=True)) for v in versions
                }:
                    raise invalid("Knowledge index is out of date. Run kb rebuild.")
            terms = ["version = ?"] if version is not None else ["active = 1"]
            values: list[str | int] = [version] if version is not None else []
            for field, value in (("repository", repository), ("id", identifier), ("kind", kind)):
                if value is not None:
                    terms.append(field + " = ?")
                    values.append(value)
            for key, value in (filters or {}).items():
                field = {
                    "code_kind": "code_kind",
                    "role": "role",
                    "lang": "language",
                    "reuse": "reuse_level",
                    "license_ok": "license",
                    "pattern": "patterns",
                    "topic": "topics",
                }[key]
                if key in {"pattern", "topic"}:
                    terms.append("EXISTS (SELECT 1 FROM json_each(records.entry, ?) WHERE value=?)")
                    values.extend(
                        ["$.topics" if key == "topic" else "$.code_entry.patterns", value]
                    )
                elif key == "license_ok":
                    allowed = value.split(",")
                    terms.append(
                        "json_extract(entry, '$.code_entry.license') IN ("
                        + ",".join("?" for _ in allowed)
                        + ")"
                    )
                    values.extend(allowed)
                else:
                    terms.append("json_extract(entry, ?) = ?")
                    values.extend(["$.code_entry." + field, value])
            if text is not None:
                terms.append("instr(lower(entry), lower(?)) > 0")
                values.append(text)
            with closing(sqlite3.connect(uri, uri=True)) as db:
                sql = (
                    "SELECT entry FROM records WHERE "
                    + " AND ".join(terms)
                    + " ORDER BY repository,id"
                )
                if (
                    filters
                    and filters.keys()
                    & {"code_kind", "role", "pattern", "lang", "reuse", "license_ok"}
                    and identifier is None
                ):
                    # Equal syntax can have different rights or responsibilities. Preserve those distinctions.
                    groups: dict[tuple[str, ...], Document] = {}
                    for (raw,) in db.execute(sql, values):
                        row = json.loads(raw)
                        code = row.get("code_entry")
                        if code is None:
                            continue
                        group = tuple(
                            str(code[k])
                            for k in ("ast_hash", "license", "reuse_level", "code_kind", "role")
                        )
                        if group not in groups:
                            groups[group] = {**row, "sources": []}
                        groups[group]["sources"].append(
                            {
                                "repository": row["repository"],
                                "version": row["version"],
                                "id": row["id"],
                                "source": code["source"],
                            }
                        )
                    rows = list(groups.values())[:limit]
                else:
                    rows = [
                        json.loads(raw) for (raw,) in db.execute(sql + " LIMIT ?", [*values, limit])
                    ]
            if identifier:
                if len(rows) != 1:
                    raise RunStoreError(
                        "E_INTERNAL",
                        "Select an existing, unambiguous knowledge version and repository.",
                        50,
                        retryable=False,
                    )
                entry = dict(rows[0])
                if with_snippet:
                    if "snippet_hash" not in entry:
                        raise invalid("This version contains no approved reusable snippet.")
                    folder = self.root / entry["version"] / entry["id"]
                    rel = Path(entry["code_entry"]["snippet_path"])
                    source = folder / rel.name
                    if (
                        not re.fullmatch(r"kb-[0-9]{4,}", entry["id"])
                        or entry["version"] not in {v["run_id"] for v in versions}
                        or not source.resolve().is_relative_to(self.root.resolve())
                        or folder.is_symlink()
                        or source.is_symlink()
                        or not source.is_file()
                    ):
                        raise invalid("Invalid stored snippet path.")
                    try:
                        content = source.read_bytes().decode("utf-8")
                    except UnicodeError as exc:
                        raise invalid("Stored snippet is not valid UTF-8.") from exc
                    if content_hash(content) != entry["snippet_hash"]:
                        raise invalid("Stored snippet differs from the reviewed source.")
                    entry["snippet"] = content
                return entry
            return {
                "results": rows,
                "heads": {
                    r: b["run_id"]
                    for r, b in self._heads(versions).items()
                    if repository is None or r == repository
                },
            }

    def rebuild(self) -> Document:
        with self.locked():
            versions = self._versions()
            self._index(versions)
            return {"versions": len(versions)}

    def check(self, entry: Document, repo: Path) -> Document:
        head = _git(repo.resolve(), "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
        if not re.fullmatch("[0-9a-f]{40}", head):
            raise invalid("Expected a Git SHA-1 repository.")
        paths = {c["span"]["path"] for c in [*entry["evidence"], *entry["counterevidence"]]}
        if code := entry.get("code_entry"):
            paths.update(license_paths(code["source"]["path"]))
        old = cited_blobs(repo, entry["commit"], paths)
        new = cited_blobs(repo, head, paths)
        changed = sorted(p for p in paths if old.get(p) != new.get(p))
        license_ok = None
        if code:
            path = code["source"]["path"]
            current = detect_license(
                new.get(path, b""), [new[p] for p in license_paths(path) if p in new]
            )
            license_ok = path in new and current != "NOASSERTION" and current == code["license"]
        return {
            "id": entry["id"],
            "version": entry["version"],
            "source_changed": bool(changed),
            "commit": head,
            "status": "stale" if changed else "sources_unchanged",
            "issues": changed,
            "reuse_level": code["reuse_level"] if code else "reference",
            "license_ok": license_ok,
            "commit_changed": head != entry["commit"],
            "unresolved_references": entry.get("references", []),
        }
