"""Public JSON/JSONL command boundary."""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from time import sleep
from typing import Any

from core.domain_dataset import validate_dataset
from core.evidence_lookup import EvidenceLookupError, lookup_evidence
from core.llm.gateway import ModelError
from core.validation import ContractLoadError, ContractValidator
from orchestration.evidence import preview_scope
from orchestration.knowledge import KnowledgeStore, checked_knowledge_blobs
from orchestration.knowledge_model import scope as knowledge_scope
from orchestration.run_store import RunStore, RunStoreError
from orchestration.scan import ScanError, literal_evidence, scan_repository
from orchestration.workflow import resume_workflow, start_workflow


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sysanalyze", description="Source and document analysis")
    commands = parser.add_subparsers(dest="command", required=True)
    schema = commands.add_parser("schema").add_subparsers(dest="action", required=True)
    validate = schema.add_parser("validate")
    validate.add_argument("file", type=Path)
    validate.add_argument("--schema", help="bundled artifact schema name (e.g. knowledge)")
    validate.add_argument("--repo", type=Path, help="check knowledge evidence at its pinned commit")
    dataset = commands.add_parser("dataset").add_subparsers(dest="action", required=True)
    dataset.add_parser("validate", help="check reviewed sample files together").add_argument(
        "files", type=Path, nargs="+"
    )
    kb = commands.add_parser("kb").add_subparsers(dest="action", required=True)
    preview = kb.add_parser("scope")
    preview.add_argument("--knowledge", type=Path, required=True)
    preview.add_argument("--repo", type=Path, required=True)
    for name in ("search", "get", "check", "rebuild"):
        command = kb.add_parser(name)
        command.add_argument("--kb-dir", type=Path, default=Path("kb"))
        if name != "rebuild":
            command.add_argument("--repository")
            command.add_argument("--version")
        if name in {"get", "check"}:
            command.add_argument("id")
        if name == "get":
            command.add_argument("--with-snippet", action="store_true")
        if name == "check":
            command.add_argument("--repo", type=Path, required=True)
        if name == "search":
            command.add_argument(
                "--kind", choices=("specification", "architecture", "algorithm", "business")
            )
            for flag in ("code-kind", "role", "pattern", "lang", "topic", "reuse", "license-ok"):
                command.add_argument("--" + flag)
            command.add_argument("--text")
            command.add_argument("--limit", type=int, default=50)
    run = commands.add_parser("run", help="scan the committed tree of a local repository")
    run.add_argument("--knowledge", type=Path, help="full proposed team knowledge snapshot")
    run.add_argument("--repo", type=Path, required=True)
    run.add_argument("--goal", choices=("learn", "audit", "refactor"), required=True)
    run.add_argument(
        "--stage",
        choices=("scan_boundary", "build_graph", "model_systems", "verify_loops", "store_to_kb"),
        help="run inventory, syntax indexing, or static candidate rules",
    )
    run.add_argument(
        "--detach", action="store_true", help="return the run ID before workflow execution"
    )
    run.add_argument("--from-run", help="modeled input run for independent verification")
    run.add_argument("--commit", help="pin a full Git commit SHA-1 (default HEAD)")
    show = commands.add_parser("show", help="read a validated run artifact")
    show.add_argument("run_id")
    show.add_argument(
        "kind",
        choices=(
            "structure",
            "loops",
            "evidence",
            "scope",
            "cld",
            "findings",
            "knowledge_review",
            "keycode",
            "reuse_decision",
            "verification",
            "decision",
            "candidates",
            "modeled",
            "verified",
        ),
    )
    show.add_argument("--id", help="loop ID for findings or candidate knowledge ID for a slice")
    show.add_argument("--repo", type=Path, help="original repository for literal evidence")
    show.add_argument(
        "--model-config", type=Path, help="include configured citations in scope preview"
    )
    show.add_argument("--text", help="literal text to locate in a committed blob")
    show.add_argument("--path", help="repository-relative source or directory")
    show.add_argument("--symbol", help="substring of a source symbol")
    show.add_argument("--title", help="substring of a document heading")
    show.add_argument("--limit", type=int, help="maximum number of matching locations")
    show.add_argument("--runs-dir", type=Path, default=Path("runs"))
    show.add_argument("--format", choices=("json", "md"), default="json")
    resume = commands.add_parser("resume", help="continue a workflow from its SQLite checkpoint")
    resume.add_argument("run_id")
    resume.add_argument("--decision", type=Path)
    resume.add_argument("--repo", type=Path)
    for subparser in (run, resume):
        subparser.add_argument("--model-config", type=Path)
        subparser.add_argument("--max-verify-rounds", type=int, default=2)
    status = commands.add_parser("status")
    events = commands.add_parser("events")
    for subparser in (run, resume, status, events):
        subparser.add_argument("--runs-dir", type=Path, default=Path("runs"))
    for subparser in (status, events):
        subparser.add_argument("run_id")
    events.add_argument("--since-seq", type=int, default=-1, help="exclusive event cursor")
    events.add_argument("--follow", action="store_true")
    return parser


def _emit(document: object) -> None:
    print(json.dumps(document, ensure_ascii=True, separators=(",", ":")))


def _check_schema(path: Path, schema: str | None, repo: Path | None) -> int:
    def check(kind: str, document: dict[str, Any]) -> list[str]:
        if kind != "knowledge" or repo is None:
            return ["--repo is supported only for the knowledge schema"]
        checked_knowledge_blobs(repo, document)
        return []

    try:
        errors = ContractValidator.bundled().check_file(
            path, schema=schema, artifact_check=check if repo is not None else None
        )
        code = 30 if errors else 0
    except (RunStoreError, ScanError) as exc:
        errors = [f"{exc.code}: {exc}"]
        code = exc.exit_code
    _emit({"ok": not errors, "errors": errors, "evidence_checked": repo is not None and not errors})
    return code


def _dataset_errors(files: list[Path]) -> list[str]:
    records = []
    errors = []
    for path in files:
        try:
            root = path.parent.resolve(strict=True)
            target = path.resolve(strict=True)
            if not target.is_relative_to(root) or not target.is_file():
                errors.append(f"{path}: expected a file under the selected directory")
                continue
            records.append((str(path), json.loads(target.read_text(encoding="utf-8"))))
        except (OSError, UnicodeError, ValueError, RecursionError):
            errors.append(f"{path}: cannot read a UTF-8 JSON sample")
    return errors + validate_dataset(records, ContractValidator.bundled())


def _input(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    try:
        target = path.resolve(strict=True)
        if not target.is_relative_to(path.parent.resolve(strict=True)) or not target.is_file():
            raise ValueError
        value = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError
        return value
    except (ValueError, OSError, RecursionError) as exc:
        raise RunStoreError(
            "E_SCHEMA_INVALID",
            "Expected a JSON object in the selected directory.",
            30,
            retryable=False,
        ) from exc


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "schema":
            return _check_schema(args.file, args.schema, args.repo)
        if args.command == "dataset":
            errors = _dataset_errors(args.files)
            _emit({"ok": not errors, "errors": errors})
            return 30 if errors else 0
        if args.command == "kb":
            if args.action == "scope":
                _emit(knowledge_scope(args.repo, _input(args.knowledge) or {}))
                return 0
            kb_store = KnowledgeStore(args.kb_dir)
            if args.action == "rebuild":
                _emit(kb_store.rebuild())
            else:
                answer = kb_store.query(
                    repository=args.repository,
                    version=args.version,
                    identifier=getattr(args, "id", None),
                    kind=getattr(args, "kind", None),
                    text=getattr(args, "text", None),
                    limit=getattr(args, "limit", 2),
                    with_snippet=getattr(args, "with_snippet", False),
                    filters={
                        k: getattr(args, k)
                        for k in (
                            "code_kind",
                            "role",
                            "pattern",
                            "lang",
                            "topic",
                            "reuse",
                            "license_ok",
                        )
                        if getattr(args, k, None) is not None
                    },
                )
                _emit(kb_store.check(answer, args.repo) if args.action == "check" else answer)
            return 0
        if args.command in {"run", "resume"}:
            if not 1 <= args.max_verify_rounds <= 10:
                parser.error("--max-verify-rounds must be between 1 and 10")
            if args.command == "resume":
                result = resume_workflow(
                    args.runs_dir,
                    args.run_id,
                    args.repo,
                    _input(args.model_config),
                    args.max_verify_rounds,
                    _input(args.decision),
                )
                _emit(result)
                return 10 if result["status"] == "paused" else 0
            if args.knowledge and args.stage not in {None, "store_to_kb"}:
                parser.error("--knowledge requires a full run or --stage store_to_kb")
            if args.detach and args.stage in {"scan_boundary", "build_graph"}:
                parser.error("--detach is available for the resumable workflow")
            if args.detach and args.stage == "model_systems" and not args.model_config:
                parser.error("detached modeling requires --model-config")
            if args.from_run is not None and args.stage != "verify_loops":
                parser.error("--from-run requires --stage verify_loops")
            if args.model_config and args.stage in {"scan_boundary", "build_graph"}:
                parser.error("--model-config requires a modeling or verification stage")
            if (
                args.stage is None
                or args.stage in {"verify_loops", "store_to_kb"}
                or args.model_config is not None
            ):
                result = start_workflow(
                    args.repo,
                    args.runs_dir,
                    args.goal,
                    args.commit,
                    _input(args.model_config),
                    args.max_verify_rounds,
                    stage=args.stage,
                    from_run=args.from_run,
                    detach=args.detach,
                    config_file=args.model_config,
                    knowledge=_input(args.knowledge),
                )
                _emit(result)
                return 10 if result["status"] == "paused" else 0
        if args.command == "run":
            _emit(
                scan_repository(
                    args.repo, args.runs_dir, args.goal, stage=args.stage, revision=args.commit
                )
            )
            return 0
        store = RunStore(args.runs_dir)
        if args.command == "show":
            if args.id is not None and args.kind not in {"keycode", "findings"}:
                parser.error("--id requires keycode or findings")
            if args.format == "md" and args.kind != "cld":
                parser.error("--format md requires the cld view")
            if args.kind == "scope":
                if not args.repo or any(
                    v is not None
                    for v in (args.text, args.path, args.symbol, args.title, args.limit)
                ):
                    parser.error("scope requires --repo and takes no search filters")
                _emit(preview_scope(store, args.run_id, args.repo, _input(args.model_config)))
                return 0
            if args.model_config is not None:
                parser.error("--model-config requires scope")
            if args.kind in {"cld", "decision", "reuse_decision", "verification"}:
                if any(
                    value is not None
                    for value in (
                        args.repo,
                        args.path,
                        args.text,
                        args.title,
                        args.symbol,
                        args.limit,
                    )
                ):
                    parser.error("lookup filters require the evidence view")
                if args.kind == "cld":
                    diagram = store.diagram(args.run_id)
                    if args.format == "md":
                        sys.stdout.write(diagram["mermaid"])
                    else:
                        _emit(diagram)
                elif args.kind in {"decision", "reuse_decision"}:
                    if args.kind not in store.manifest(args.run_id)["artifacts"]:
                        raise RunStoreError(
                            "E_INTERNAL", "Run has no decision.", 50, retryable=False
                        )
                    _emit(store.decision(args.run_id, args.kind))
                else:
                    _emit(store.artifact(args.run_id, "verification"))
            elif args.kind == "evidence" and args.text is not None:
                if (
                    not args.repo
                    or not args.path
                    or args.symbol is not None
                    or args.title is not None
                ):
                    parser.error(
                        "literal lookup requires --repo and --path and takes no symbol/title filters"
                    )
                _emit(
                    literal_evidence(
                        args.repo,
                        store.artifact(args.run_id, "structure"),
                        args.path,
                        args.text,
                        50 if args.limit is None else args.limit,
                    )
                )
            elif args.repo is not None or args.text is not None:
                parser.error("--repo and --text are used together for literal evidence lookup")
            elif args.kind == "evidence":
                _emit(
                    lookup_evidence(
                        store.artifact(args.run_id, "structure"),
                        ContractValidator.bundled(),
                        path=args.path,
                        symbol=args.symbol,
                        title=args.title,
                        limit=50 if args.limit is None else args.limit,
                    )
                )
            else:
                if any(
                    value is not None for value in (args.path, args.symbol, args.title, args.limit)
                ):
                    parser.error("lookup filters require the evidence view")
                if args.kind == "keycode":
                    manifest = store.manifest(args.run_id)
                    result = (
                        store.artifact(args.run_id, "keycode")
                        if "keycode" in manifest["artifacts"]
                        else {}
                    )
                    if "knowledge_review" in manifest["artifacts"]:
                        batch = store.artifact(args.run_id, "knowledge_review")
                        result = {
                            **result,
                            "run_id": args.run_id,
                            "commit": batch["commit"],
                            "slices": [
                                {
                                    **batch["slices"][row["id"]],
                                    "id": row["id"],
                                    "classification": row["code"],
                                    "evidence": row["evidence"],
                                }
                                for row in batch["proposal"]["items"]
                                if "code" in row
                            ],
                        }
                    if not result:
                        raise RunStoreError(
                            "E_INTERNAL", "Run has no key code.", 50, retryable=False
                        )
                    if args.id is not None:
                        matches = [r for r in result.get("slices", []) if r["id"] == args.id]
                        if not matches:
                            raise RunStoreError(
                                "E_INTERNAL", "Unknown slice identifier.", 50, retryable=False
                            )
                        result = matches[0]
                    _emit(result)
                elif args.kind == "findings" and args.id is not None:
                    report = store.artifact(args.run_id, "findings")
                    matches = [r for r in report["findings"] if r["loop_id"] == args.id]
                    if not matches:
                        raise RunStoreError(
                            "E_INTERNAL", "Unknown finding identifier.", 50, retryable=False
                        )
                    _emit(matches[0])
                else:
                    _emit(store.artifact(args.run_id, args.kind))
        elif args.command == "status":
            _emit(store.manifest(args.run_id))
        else:
            if args.since_seq < -1:
                parser.error("--since-seq must be -1 or greater")
            cursor = args.since_seq
            while True:
                events = store.events(args.run_id, since_seq=cursor)
                for event in events:
                    _emit(event)
                    cursor = event["seq"]
                sys.stdout.flush()
                if not args.follow:
                    break
                if events and events[-1]["type"] in {"interrupt", "run_done", "error"}:
                    break
                state = store.manifest(args.run_id) if not events else {}
                if state and (
                    state["status"] != "running"
                    or any(s["status"] == "failed" for s in state["stages"])
                ):
                    if not store.events(args.run_id, since_seq=cursor):
                        break
                sleep(0.1)
    except ModelError as exc:
        _emit({"error": {"code": exc.code, "message": str(exc), "retryable": exc.retryable}})
        return {"E_SCHEMA_INVALID": 30, "E_TOOL_MISSING": 40}.get(exc.code, 20)
    except (ContractLoadError, EvidenceLookupError) as exc:
        _emit({"error": {"code": exc.code, "message": str(exc), "retryable": exc.retryable}})
        return 30
    except (RunStoreError, ScanError) as exc:
        _emit({"error": {"code": exc.code, "message": str(exc), "retryable": exc.retryable}})
        return exc.exit_code
    return 0
