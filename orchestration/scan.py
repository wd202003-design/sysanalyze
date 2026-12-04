"""Run one deterministic analysis stage against Git objects from a fixed commit."""

import os
import re
import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path, PurePosixPath
from platform import python_version
from time import monotonic

from core.evidence_lookup import EvidenceLookupError
from core.inventory import inventory
from core.literal_evidence import lookup_literal
from core.loop_candidates import detect_loops
from core.source_index import build_structure
from core.typescript_loops import detect_typescript_loops
from orchestration.run_store import Document, RunStore, artifact_manifest, new_run_id


class ScanError(Exception):
    def __init__(self, code: str, message: str, exit_code: int, *, retryable: bool) -> None:
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code
        self.retryable = retryable


def _git(repo: Path, *args: str, request: bytes | None = None) -> bytes:
    # Ignore inherited Git repository overrides and forbid implicit fetches of missing objects.
    environment = {
        "PATH": os.environ.get("PATH", os.defpath),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "LC_ALL": "C",
    }
    try:
        return subprocess.run(
            ["git", "--no-replace-objects", "-C", str(repo), *args],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            input=request,
            stdin=subprocess.DEVNULL if request is None else None,
            env=environment,
            timeout=60,
        ).stdout
    except FileNotFoundError as exc:
        raise ScanError(
            "E_TOOL_MISSING", "Install Git and make it available on PATH.", 40, retryable=True
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise ScanError("E_TOOL_FAILED", "Git scan timed out.", 20, retryable=True) from exc
    except subprocess.CalledProcessError as exc:
        raise ScanError(
            "E_TOOL_FAILED", "Could not read the specified local Git snapshot.", 20, retryable=False
        ) from exc


def _entries(tree: bytes) -> Iterator[tuple[str, str, int]]:
    for entry in tree.split(b"\0"):
        if entry.startswith((b"100644 blob ", b"100755 blob ")):
            metadata, _, raw_path = entry.partition(b"\t")
            _, _, oid, size = metadata.split()
            yield os.fsdecode(raw_path), oid.decode("ascii"), int(size)


def _sources(repo: Path, entries: list[tuple[str, str, int]]) -> Iterator[tuple[str, bytes]]:
    # Request immutable blob IDs in bounded batches, never repository-controlled revision strings.
    for start in range(0, len(entries), 32):
        batch = entries[start : start + 32]
        request = "".join(oid + "\n" for _, oid, _ in batch).encode("ascii")
        contents = _git(repo, "cat-file", "--batch", request=request)
        offset = 0
        for path, oid, size in batch:
            header = f"{oid} blob {size}\n".encode("ascii")
            if not contents.startswith(header, offset):
                raise ScanError(
                    "E_TOOL_FAILED", "Git returned an unexpected blob.", 20, retryable=False
                )
            offset += len(header)
            yield path, contents[offset : offset + size]
            offset += size + 1


def _select(
    entries: list[tuple[str, str, int]],
) -> tuple[list[tuple[str, str, int]], list[dict[str, str]]]:
    selected = []
    skipped = []
    size_total = 0
    for path, oid, size in entries:
        parsed = PurePosixPath(path)
        if (
            parsed.suffix.lower()
            not in {".go", ".java", ".py", ".md", ".rst", ".txt", ".ts", ".tsx", ".mts", ".cts"}
            and parsed.name.lower() != "readme"
        ):
            continue
        if size > 2 * 1024**2:
            skipped.append({"path": path, "reason": "blob_size_limit"})
            continue
        size_total += size
        if size_total > 128 * 1024**2:
            raise ScanError(
                "E_BUDGET_EXCEEDED",
                "Selected blobs exceed the 128 MiB graph budget.",
                20,
                retryable=False,
            )
        selected.append((path, oid, size))
    return selected, skipped


def literal_evidence(repo: Path, graph: Document, path: str, text: str, limit: int) -> Document:
    """Read the indexed path from the exact commit recorded by a validated run."""
    prefix = PurePosixPath(path)
    if (
        not prefix.parts
        or prefix.is_absolute()
        or ".." in prefix.parts
        or str(prefix) != path
        or "\0" in path
    ):
        raise EvidenceLookupError("expected a canonical repository-relative file or directory")
    repo = repo.resolve()
    if not (repo / ".git").exists():
        raise EvidenceLookupError("expected a local Git worktree root")
    eligible = {node["span"]["path"] for node in graph["nodes"]}
    commit = graph["commit"]
    matching = [
        item
        for item in _entries(_git(repo, "ls-tree", "-rlz", commit))
        if item[0] in eligible and (item[0] == path or item[0].startswith(path + "/"))
    ]
    selected, skipped = _select(matching)
    result = lookup_literal(commit, _sources(repo, selected), text, limit)
    result["coverage_warnings"].extend(skipped)
    # Files omitted from the graph cannot contribute text matches.
    result["coverage_warnings"].extend(
        w
        for w in graph["warnings"]
        if w["path"] not in eligible and (w["path"] == path or w["path"].startswith(path + "/"))
    )
    return result


def stage_snapshot(
    repo: Path,
    runs_dir: Path,
    goal: str,
    *,
    stage: str = "scan_boundary",
    revision: str | None = None,
    run_id: str | None = None,
) -> tuple[Document, list[Document], dict[str, Document]]:
    """Read one committed tree without checking out or executing repository files."""
    repo = repo.resolve()
    runs_dir = runs_dir.resolve()
    if not (repo / ".git").exists():
        raise ScanError(
            "E_REPO_UNSUPPORTED", "Expected a local Git worktree root.", 30, retryable=False
        )
    if runs_dir.is_relative_to(repo):
        raise ScanError(
            "E_SCHEMA_INVALID",
            "Choose a runs directory outside the source repository.",
            30,
            retryable=False,
        )

    if stage not in {"scan_boundary", "build_graph", "model_systems"}:
        raise ScanError("E_SCHEMA_INVALID", "Unknown analysis stage.", 30, retryable=False)

    started = datetime.now(UTC)
    timer = monotonic()
    if revision is not None and not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ScanError(
            "E_SCHEMA_INVALID", "--commit expects a full lowercase SHA-1.", 30, retryable=False
        )
    commit = (
        _git(repo, "rev-parse", "--verify", (revision or "HEAD") + "^{commit}")
        .decode("ascii")
        .strip()
    )
    if len(commit) != 40:
        raise ScanError(
            "E_REPO_UNSUPPORTED",
            "The current manifest requires a SHA-1 Git commit.",
            30,
            retryable=False,
        )
    entries = list(_entries(_git(repo, "ls-tree", "-rlz", commit)))
    result = inventory(PurePosixPath(path) for path, _, _ in entries)
    languages = list(result.languages)
    report_version = "2.0" if "typescript" in languages else "1.0"
    coverage = dict(result.coverage_gaps)
    coverage_note = ""
    if coverage:
        counts = ", ".join(f"{ext}={count}" for ext, count in coverage.items())
        coverage_note = f"{sum(coverage.values())} source-like files not covered: {counts}"
    if not languages:
        raise ScanError(
            "E_REPO_UNSUPPORTED",
            "No supported source files in the selected commit."
            + (f" {coverage_note}" if coverage else ""),
            30,
            retryable=False,
        )
    git_version = _git(repo, "--version").decode("ascii").strip().removeprefix("git version ")
    run_id = run_id or new_run_id(started)
    repo_info = {"name": repo.name, "commit": commit, "languages": languages}
    outputs: dict[str, Document] = {}
    gaps = 0
    summary = f"{result.files} tracked regular files, {result.sources} source files, {result.documents} documents"
    if stage == "scan_boundary" and coverage_note:
        summary += f"; {coverage_note}"
    if stage == "build_graph":
        selected, skipped = _select(entries)
        graph = build_structure(commit, _sources(repo, selected))
        graph["warnings"].extend(skipped)
        gaps = len(graph["warnings"])
        outputs["structure"] = graph
        summary = (
            f"{len(graph['nodes'])} nodes, {len(graph['edges'])} edges, {gaps} coverage warnings"
        )
    if stage == "model_systems":
        selected, skipped = _select(
            [
                item
                for item in entries
                if item[0].lower().endswith((".py", ".ts", ".tsx", ".mts", ".cts"))
            ]
        )
        if not selected:
            raise ScanError(
                "E_REPO_UNSUPPORTED",
                "Candidate rules require Python or TypeScript sources.",
                30,
                retryable=False,
            )
        py = [item for item in selected if item[0].lower().endswith(".py")]
        ts = [item for item in selected if not item[0].lower().endswith(".py")]
        candidates = detect_loops(_sources(repo, py), warnings=skipped)
        candidates.extend(detect_typescript_loops(_sources(repo, ts), warnings=skipped))
        for i, candidate in enumerate(candidates, 1):
            candidate["id"] = f"L{i:03d}"
        gaps = len(skipped)
        outputs["loops"] = {
            "schema_version": report_version,
            "run_id": run_id,
            "repo": repo_info,
            "generated_at": started.isoformat().replace("+00:00", "Z"),
            "producer": {"name": "sysanalyze-static-rules", "version": "1.0"},
            "loops": candidates,
        }
        summary = f"{len(candidates)} static rule candidates; {len(selected)} eligible files; {gaps} coverage warnings"
    artifacts = artifact_manifest(outputs)
    paths = [record["path"] for record in artifacts.values()]
    ended = datetime.now(UTC)
    start, end = (time.isoformat().replace("+00:00", "Z") for time in (started, ended))
    common = {"schema_version": "1.0", "run_id": run_id}
    tool_versions = {"git": git_version}
    if stage != "scan_boundary":
        tool_versions.update({"python": python_version(), "sysanalyze": version("sysanalyze")})
        if "typescript" in languages:
            tool_versions.update(
                {name: version(name) for name in ("tree-sitter", "tree-sitter-typescript")}
            )
    manifest: Document = {
        **common,
        "schema_version": report_version,
        "goal": goal,
        "repo": repo_info,
        "status": "done",
        "created_at": start,
        "updated_at": end,
        "stages": [{"name": stage, "status": "done", "started_at": start, "ended_at": end}],
        "artifacts": artifacts,
        "environment": {"tool_versions": tool_versions},
    }
    if coverage:
        manifest["schema_version"] = "2.1" if "typescript" in languages else "1.1"
        manifest["repo"] = {**repo_info, "coverage_gaps": coverage}
    events: list[Document] = [
        {**common, "seq": 0, "ts": start, "type": "run_started", "payload": {"goal": goal}},
        {**common, "seq": 1, "ts": start, "type": "stage_started", "stage": stage},
        {
            **common,
            "seq": 2,
            "ts": end,
            "type": "stage_done",
            "stage": stage,
            "payload": {
                "artifacts": paths,
                "duration_ms": int((monotonic() - timer) * 1000),
                "summary": summary,
            },
        },
        {
            **common,
            "seq": 3,
            "ts": end,
            "type": "run_done",
            "payload": {"status": "done", "artifacts": paths},
        },
    ]
    warnings = []
    if stage == "scan_boundary" and coverage_note:
        warnings.append(("W_UNCOVERED_SOURCE", coverage_note))
    if gaps:
        messages = (
            [f"{item['path']}: {item['reason']}" for item in skipped]
            if stage == "model_systems"
            else ["See the structure graph for per-file coverage warnings."]
        )
        warnings.extend(("W_LOW_CONFIDENCE_GRAPH", message) for message in messages)
    if warnings:
        events[2:2] = [
            {
                **common,
                "ts": end,
                "type": "warning",
                "stage": stage,
                "payload": {"code": code, "message": message},
            }
            for code, message in warnings
        ]
        for seq, event in enumerate(events):
            event["seq"] = seq
    return manifest, events, outputs


def scan_repository(
    repo: Path,
    runs_dir: Path,
    goal: str,
    *,
    stage: str = "scan_boundary",
    revision: str | None = None,
) -> dict[str, str]:
    manifest, events, outputs = stage_snapshot(repo, runs_dir, goal, stage=stage, revision=revision)
    run_id = manifest["run_id"]
    RunStore(runs_dir).create(manifest, events, outputs=outputs)
    return {"run_id": run_id, "status": "done"}


def cited_blobs(
    repo: Path, commit: str, paths: set[str], *, reject_oversized: bool = False
) -> dict[str, bytes]:
    """Only ordinary Git blobs at explicitly cited repository-root paths are eligible."""
    if not re.fullmatch("[a-f0-9]{40}", commit) or not (repo.resolve() / ".git").exists():
        raise ScanError(
            "E_REPO_UNSUPPORTED", "Expected the pinned Git repository.", 30, retryable=False
        )
    selected = [
        item for item in _entries(_git(repo, "ls-tree", "-rlz", commit)) if item[0] in paths
    ]
    bounded = []
    for item in selected:
        if item[2] <= 2 * 1024**2:
            bounded.append(item)
        elif reject_oversized:
            raise ScanError(
                "E_BUDGET_EXCEEDED", "A cited blob exceeds 2 MiB.", 20, retryable=False
            )
    if sum(item[2] for item in bounded) > 128 * 1024**2:
        raise ScanError("E_BUDGET_EXCEEDED", "Cited blobs exceed budget.", 20, retryable=False)
    return dict(_sources(repo, bounded))
