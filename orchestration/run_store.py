"""Publish validated run snapshots and read their manifest and JSONL event stream."""

import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Never

from core.findings import markdown
from core.validation import ContractValidator

type Document = dict[str, Any]

_RUN_ID = re.compile(r"run-[0-9]{8}T[0-9]{6}Z-[a-z0-9]{6}")
_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class RunStoreError(Exception):
    def __init__(self, code: str, message: str, exit_code: int, *, retryable: bool) -> None:
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code
        self.retryable = retryable


def _invalid(message: str) -> RunStoreError:
    return RunStoreError("E_SCHEMA_INVALID", message, 30, retryable=False)


def _invalid_constant(_value: str) -> Never:
    raise _invalid("Non-finite number in run artifact.")


def new_run_id(now: datetime) -> str:
    if now.utcoffset() is None:
        raise _invalid("Run timestamp must include a timezone.")
    stamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"run-{stamp}-{secrets.token_hex(3)}"


@contextmanager
def _directory(path: Path, *, parent: int | None = None) -> Iterator[int]:
    fd = os.open(path, _DIRECTORY_FLAGS, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def _read_text(directory: int, name: str) -> str:
    # Opening relative to an already opened directory pins the run throughout this read.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=directory), encoding="utf-8", newline="") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise _invalid(f"Expected a regular {name} file.")
        return file.read()


def _run_id(value: object) -> str:
    if not isinstance(value, str) or not _RUN_ID.fullmatch(value):
        raise _invalid("Invalid run identifier.")
    return value


def content_hash(content: str) -> str:
    return "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()


STRUCTURE_PATH = "graph/structure.json"
_ARTIFACTS = {
    "keycode": ("keycode", "keycode.json", "keycode-1.0"),
    "knowledge_review": ("knowledge_review", "knowledge_review.json", "knowledge_review-1.0"),
    "findings": ("findings", "findings.json", "findings-1.0"),
    "structure": ("structure_graph", STRUCTURE_PATH, "graph-1.0"),
    "loops": ("loops", "loops.json", "loops-1.0"),
    "candidates": ("candidates", "loops.candidates.json", "loops-1.0"),
    "modeled": ("modeled", "loops.modeled.json", "loops-1.0"),
    "verified": ("verified", "loops.verified.json", "loops-1.0"),
    "verification": ("verification", "verification.json", "verification-1.0"),
}


_TEXT_PATHS = {"mermaid": "cld.mmd", "svg": "cld.svg"}
_DECISION_PATH = "decisions/int-001.json"
# The recovery journal contains only prevalidated files. Tokens have no path semantics.
_PUBLIC_PATHS = {
    "findings_md": "findings.md",
    "manifest": "manifest.json",
    "events": "events.jsonl",
    "decision": _DECISION_PATH,
    "reuse_decision": "decisions/int-002.json",
    **{kind: record[1] for kind, record in _ARTIFACTS.items()},
    **_TEXT_PATHS,
}


def _recover(run: int) -> None:
    try:
        fd = os.open(".pending", _DIRECTORY_FLAGS, dir_fd=run)
    except FileNotFoundError:
        return
    try:
        for token in os.listdir(fd):
            if token not in _PUBLIC_PATHS or not stat.S_ISREG(
                os.stat(token, dir_fd=fd, follow_symlinks=False).st_mode
            ):
                raise _invalid("Invalid pending run transaction.")
            path = Path(_PUBLIC_PATHS[token])
            if path.parent == Path("."):
                os.replace(token, path.name, src_dir_fd=fd, dst_dir_fd=run)
            else:
                try:
                    os.mkdir(path.parent, dir_fd=run)
                except FileExistsError:
                    pass
                with _directory(path.parent, parent=run) as parent:
                    os.replace(token, path.name, src_dir_fd=fd, dst_dir_fd=parent)
                    os.fsync(parent)
        os.fsync(run)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.rmdir(".pending", dir_fd=run)
    os.fsync(run)


def _publish(run: int, files: dict[str, str]) -> None:
    staging = ".transaction-" + secrets.token_hex(12)
    os.mkdir(staging, mode=0o700, dir_fd=run)
    with _directory(Path(staging), parent=run) as folder:
        for token, content in files.items():
            fd = os.open(token, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=folder)
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                file.write(content)
                file.flush()
                os.fsync(file.fileno())
        os.fsync(folder)
    os.rename(staging, ".pending", src_dir_fd=run, dst_dir_fd=run)
    os.fsync(run)
    _recover(run)


def _artifact_text(document: Document) -> str:
    try:
        return json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    except (ValueError, TypeError) as exc:
        raise _invalid("Artifact must be valid finite JSON.") from exc


def artifact_record(kind: str, content: str, schema_version: str) -> dict[str, str]:
    _, path, version = _ARTIFACTS[kind]
    return {
        "path": path,
        "schema": f"loops-{schema_version}" if version.startswith("loops-") else version,
        "sha256": content_hash(content),
    }


def artifact_manifest(outputs: dict[str, Document]) -> Document:
    return {
        _ARTIFACTS[kind][0]: artifact_record(
            kind, _artifact_text(document), document["schema_version"]
        )
        for kind, document in outputs.items()
    }


class RunStore:
    def __init__(self, root: Path, validator: ContractValidator | None = None) -> None:
        self.root = root.resolve()
        self._validator = validator if validator is not None else ContractValidator.bundled()

    def _check_manifest(self, run_id: str, manifest: object) -> Document:
        if not isinstance(manifest, dict) or self._validator.validate("manifest", manifest):
            raise _invalid("Manifest does not conform to its contract.")
        if manifest["run_id"] != run_id:
            raise _invalid("Manifest belongs to a different run.")
        return manifest

    def _check_events(self, run_id: str, events: Sequence[Document]) -> None:
        if self._validator.validate_events(events):
            raise _invalid("Invalid event stream or non-contiguous sequence.")
        if any(event["run_id"] != run_id for event in events):
            raise _invalid("Event belongs to a different run.")

    def _check_snapshot(self, manifest: Document, events: Sequence[Document]) -> None:
        """Cross-check a single run after validating each artifact on its own."""
        if not events or events[0]["type"] != "run_started":
            raise _invalid("The event stream must begin with run_started.")
        if any(event["type"] == "run_started" for event in events[1:]):
            raise _invalid("The event stream has multiple run_started events.")
        start_payload = events[0].get("payload", {})
        if "goal" in start_payload and start_payload["goal"] != manifest["goal"]:
            raise _invalid("Run goal disagrees with the start event.")

        status = manifest["status"]
        terminal = status in {"done", "failed", "cancelled"}
        last = events[-1]
        if terminal != (last["type"] == "run_done") or any(
            event["type"] == "run_done" for event in events[:-1]
        ):
            raise _invalid("Run status disagrees with the end of the event stream.")
        if terminal and last["payload"]["status"] != status:
            raise _invalid("Manifest and run_done have different final statuses.")

        if status == "paused":
            checkpoint = next(
                (entry for entry in reversed(events) if entry["type"] in ("interrupt", "resumed")),
                None,
            )
            if (
                not checkpoint
                or checkpoint["type"] != "interrupt"
                or checkpoint["payload"]["interrupt_id"] != manifest.get("pending_interrupt")
            ):
                raise _invalid("Paused run has no matching pending interrupt.")
        elif "pending_interrupt" in manifest:
            raise _invalid("Only a paused run can have a pending interrupt.")

        stages = {stage["name"]: stage["status"] for stage in manifest["stages"]}
        if len(stages) != len(manifest["stages"]):
            raise _invalid("Duplicate stage in run manifest.")
        if status == "done" and any(state in {"running", "failed"} for state in stages.values()):
            raise _invalid("A successful run still has a running or failed stage.")
        # A later attempt may reopen a previously completed stage.
        latest_action: dict[str, str] = {}
        for event in events:
            if event["type"] in ("stage_started", "stage_progress", "stage_done", "error"):
                name = event["stage"]
                if name not in stages:
                    raise _invalid("Event refers to a stage missing from the manifest.")
                latest_action[name] = event["type"]
        for name, state in stages.items():
            if (state == "done") != (latest_action.get(name) == "stage_done"):
                raise _invalid("Stage completion disagrees with the manifest.")

    @contextmanager
    def _reader(self, run_id: str) -> Iterator[int]:
        name = _run_id(run_id)
        try:
            with _directory(self.root) as root, _directory(Path(name), parent=root) as run:
                try:
                    fcntl.flock(run, fcntl.LOCK_EX)
                    _recover(run)
                    yield run
                except (ValueError, RecursionError, FileNotFoundError) as exc:
                    raise _invalid("Run contains a missing or malformed artifact.") from exc
        except FileNotFoundError as exc:
            raise RunStoreError("E_INTERNAL", "Run not found.", 50, retryable=False) from exc
        except OSError as exc:
            if exc.errno in (errno.ENOTDIR, errno.ELOOP, errno.EISDIR):
                raise _invalid("Unsafe run or artifact path.") from exc
            raise RunStoreError("E_INTERNAL", "Could not read run.", 20, retryable=True) from exc

    def _snapshot(self, run_id: str) -> tuple[Document, list[Document]]:
        with self._reader(run_id) as run:
            return self._read_snapshot(run_id, run)

    def _read_snapshot(self, run_id: str, run: int) -> tuple[Document, list[Document]]:
        document = json.loads(_read_text(run, "manifest.json"), parse_constant=_invalid_constant)
        manifest = self._check_manifest(run_id, document)
        # JSONL uses ASCII LF; other Unicode line separators are legal inside JSON strings.
        raw = _read_text(run, "events.jsonl").removesuffix("\n")
        lines = raw.split("\n") if raw else []
        events = [json.loads(line, parse_constant=_invalid_constant) for line in lines]
        self._check_events(run_id, events)
        self._check_snapshot(manifest, events)
        return manifest, events

    def manifest(self, run_id: str) -> Document:
        return self._snapshot(run_id)[0]

    def events(self, run_id: str, *, since_seq: int = -1) -> list[Document]:
        """Return events strictly after the caller's last consumed sequence."""
        _, documents = self._snapshot(run_id)
        return [event for event in documents if event["seq"] > since_seq]

    def _check_output(self, kind: str, manifest: Document, document: object, text: str) -> Document:
        contract = "loops" if _ARTIFACTS[kind][2].startswith("loops-") else kind
        if not isinstance(document, dict) or self._validator.validate(contract, document):
            raise _invalid(f"{kind} does not conform to its contract.")
        if (
            contract in {"loops", "verification", "findings", "knowledge_review", "keycode"}
            and document["run_id"] != manifest["run_id"]
        ):
            raise _invalid("Loop report belongs to another run.")
        commit = document["repo"]["commit"] if contract == "loops" else document["commit"]
        if commit != manifest["repo"]["commit"]:
            raise _invalid("Artifact belongs to another commit.")
        key, _, _ = _ARTIFACTS[kind]
        if manifest["artifacts"].get(key) != artifact_record(
            kind, text, document["schema_version"]
        ):
            raise _invalid("Artifact hash or reference disagrees with the manifest.")
        return document

    def artifact(self, run_id: str, kind: str) -> Document:
        with self._reader(run_id) as run:
            manifest, _ = self._read_snapshot(run_id, run)
            if kind not in _ARTIFACTS or _ARTIFACTS[kind][0] not in manifest["artifacts"]:
                raise RunStoreError("E_INTERNAL", "Run has no such artifact.", 50, retryable=False)
            _, name, _ = _ARTIFACTS[kind]
            path = Path(name)
            if path.parent == Path("."):
                content = _read_text(run, name)
            else:
                with _directory(path.parent, parent=run) as parent:
                    content = _read_text(parent, path.name)
            return self._check_output(kind, manifest, json.loads(content), content)

    def diagram(self, run_id: str) -> dict[str, str]:
        with self._reader(run_id) as run:
            manifest, _ = self._read_snapshot(run_id, run)
            result = {}
            for key, path in _TEXT_PATHS.items():
                record = manifest["artifacts"].get(key)
                if record is None:
                    raise RunStoreError(
                        "E_INTERNAL", "Run has no feedback diagram.", 50, retryable=False
                    )
                content = _read_text(run, path)
                if record != {"path": path, "sha256": content_hash(content)}:
                    raise _invalid("Feedback diagram disagrees with the manifest.")
                result[key] = content
            return result

    def transition(
        self,
        manifest: Document,
        events: Sequence[Document],
        previous_count: int,
        *,
        outputs: dict[str, Document] | None = None,
        decision: Document | None = None,
        diagram: dict[str, str] | None = None,
    ) -> None:
        """Publish an event suffix, the corresponding manifest and changed artifacts together."""
        run_id = _run_id(manifest.get("run_id"))
        files = {}
        for kind, doc in (outputs or {}).items():
            record = artifact_manifest({kind: doc})
            manifest["artifacts"].update(record)
            content = _artifact_text(doc)
            self._check_output(kind, manifest, doc, content)
            files[kind] = content
            if kind == "findings":
                files["findings_md"] = markdown(doc)
                manifest["artifacts"]["findings_md"] = {
                    "path": "findings.md",
                    "sha256": content_hash(files["findings_md"]),
                }
        if decision is not None:
            if (
                self._validator.validate("decision", decision)
                or decision["run_id"] != run_id
                or decision["interrupt_id"] not in {"int-001", "int-002"}
            ):
                raise _invalid("Invalid decision for this run.")
            key = "reuse_decision" if decision["interrupt_id"] == "int-002" else "decision"
            files[key] = _artifact_text(decision)
            manifest["artifacts"][key] = {
                "path": _PUBLIC_PATHS[key],
                "sha256": content_hash(files[key]),
                "schema": "decision-1.0",
            }
        for key, content in (diagram or {}).items():
            files[key] = content
            manifest["artifacts"][key] = {"path": _TEXT_PATHS[key], "sha256": content_hash(content)}
        self._check_manifest(run_id, manifest)
        self._check_events(run_id, events)
        self._check_snapshot(manifest, events)
        files["manifest"] = json.dumps(manifest, indent=2, allow_nan=False) + "\n"
        files["events"] = "".join(_artifact_text(event) for event in events)
        with self._reader(run_id) as run:
            prior, history = self._read_snapshot(run_id, run)
            if len(history) != previous_count or history != list(events[:previous_count]):
                raise RunStoreError("E_INTERNAL", "Run advanced concurrently.", 50, retryable=True)
            if prior["repo"] != manifest["repo"] or prior["goal"] != manifest["goal"]:
                raise _invalid("Cannot change the identity of a run.")
            _publish(run, files)

    def decision(self, run_id: str, key: str = "decision") -> Document:
        if key not in {"decision", "reuse_decision"}:
            raise _invalid("Invalid decision kind.")
        with self._reader(run_id) as run:
            manifest, _ = self._read_snapshot(run_id, run)
            with _directory(Path("decisions"), parent=run) as parent:
                content = _read_text(parent, Path(_PUBLIC_PATHS[key]).name)
            if manifest["artifacts"].get(key, {}).get("sha256") != content_hash(content):
                raise _invalid("Decision hash disagrees with manifest.")
            document = json.loads(content)
            if not isinstance(document, dict) or self._validator.validate("decision", document):
                raise _invalid("Invalid saved decision.")
            return document

    def create(
        self,
        manifest: Document,
        events: Sequence[Document],
        *,
        outputs: dict[str, Document] | None = None,
    ) -> None:
        """Publish both artifacts atomically; retrying the identical snapshot is safe."""
        run_id = _run_id(manifest.get("run_id"))
        self._check_manifest(run_id, manifest)
        self._check_events(run_id, events)
        self._check_snapshot(manifest, events)
        outputs = outputs or {}
        texts = {}
        for kind, document in outputs.items():
            if kind not in _ARTIFACTS:
                raise _invalid("Unknown run output.")
            content = _artifact_text(document)
            self._check_output(kind, manifest, document, content)
            texts[_ARTIFACTS[kind][1]] = content
        if any(
            key in manifest["artifacts"] and kind not in outputs
            for kind, (key, _, _) in _ARTIFACTS.items()
        ):
            raise _invalid("Run advertises a missing artifact.")
        try:
            manifest_text = json.dumps(manifest, indent=2, allow_nan=False) + "\n"
            event_text = "".join(json.dumps(event, allow_nan=False) + "\n" for event in events)
        except (ValueError, TypeError) as exc:
            raise _invalid("Run artifacts must be valid JSON.") from exc

        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(prefix=".staging-", dir=self.root) as temporary:
                staging = Path(temporary)
                files = [("manifest.json", manifest_text), ("events.jsonl", event_text)]
                if STRUCTURE_PATH in texts:
                    (staging / "graph").mkdir()
                files.extend(texts.items())
                for name, content in files:
                    with (staging / name).open("x", encoding="utf-8") as file:
                        file.write(content)
                        file.flush()
                        os.fsync(file.fileno())
                if STRUCTURE_PATH in texts:
                    with _directory(staging / "graph") as graph:
                        os.fsync(graph)
                with _directory(staging) as staged:
                    os.fsync(staged)
                with _directory(self.root) as root:
                    # Serialize only publication; concurrent readers see an entire snapshot.
                    fcntl.flock(root, fcntl.LOCK_EX)
                    try:
                        os.stat(run_id, dir_fd=root, follow_symlinks=False)
                    except FileNotFoundError:
                        os.rename(staging.name, run_id, src_dir_fd=root, dst_dir_fd=root)
                        os.fsync(root)
                        return
                    if self._snapshot(run_id) != (manifest, list(events)) or any(
                        self.artifact(run_id, kind) != doc for kind, doc in outputs.items()
                    ):
                        raise RunStoreError(
                            "E_INTERNAL", "Run identifier already in use.", 50, retryable=False
                        )
                    os.fsync(root)
        except OSError as exc:
            raise RunStoreError("E_INTERNAL", "Could not publish run.", 20, retryable=True) from exc
