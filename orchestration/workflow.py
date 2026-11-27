"""Durable single-run stage orchestration with a process-independent review interrupt."""

import fcntl
import json
import os
import sqlite3
import stat
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from time import monotonic
from typing import Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from langsmith import tracing_context

from core.findings import findings
from core.keycode import score_symbols
from core.llm.assessment import apply_model, evidence_package
from core.llm.gateway import ModelError, digest
from core.references import citation_errors
from core.validation import ContractValidator
from orchestration.diagram import render_diagram
from orchestration.evidence import extra_context, source_context
from orchestration.knowledge import KnowledgeStore, prepare_review
from orchestration.knowledge_model import assess, verify_edits
from orchestration.models import VERSIONS, Gateway, check_config
from orchestration.review import reviewed_report
from orchestration.run_store import (
    Document,
    RunStore,
    RunStoreError,
    artifact_manifest,
    content_hash,
)
from orchestration.scan import ScanError, stage_snapshot

STAGES = (
    "scan_boundary",
    "build_graph",
    "model_systems",
    "verify_loops",
    "render_cld",
    "draw_conclusions",
    "extract_keycode",
)


class Pointers(TypedDict, total=False):
    manifest_path: str
    manifest_hash: str
    config_hash: str


def _stamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _unavailable(message: str) -> RunStoreError:
    return RunStoreError("E_INTERNAL", message, 50, retryable=False)


def _signature(config: Document | None, rounds: int) -> str:
    return digest([config, rounds])


def _event(event_type: str, stage: str | None = None, **payload: Any) -> Document:
    item: Document = {"type": event_type}
    if stage:
        item["stage"] = stage
    if payload:
        item["payload"] = payload
    return item


class Workflow:
    def __init__(
        self,
        store: RunStore,
        run_id: str,
        repo: Path | None,
        config: Document | None,
        rounds: int,
        db: sqlite3.Connection,
    ) -> None:
        self.store = store
        self.run_id = run_id
        self.repo = repo
        self.config = config
        self.rounds = rounds
        self.db = db

    def manifest(self) -> Document:
        return self.store.manifest(self.run_id)

    def pointer(self) -> Pointers:
        text = json.dumps(self.manifest(), indent=2, allow_nan=False) + "\n"
        return {"manifest_path": "manifest.json", "manifest_hash": content_hash(text)}

    def publish(self, manifest: Document, events: list[Document], **artifacts: Any) -> None:
        history = self.store.events(self.run_id)
        previous = len(history)
        now = _stamp()
        for event in events:
            history.append(
                {
                    **event,
                    "seq": len(history),
                    "schema_version": "1.0",
                    "ts": now,
                    "run_id": self.run_id,
                }
            )
        manifest["updated_at"] = now
        self.store.transition(manifest, history, previous, **artifacts)

    def start_stage(self, stage: str) -> bool:
        manifest = self.manifest()
        record = next(s for s in manifest["stages"] if s["name"] == stage)
        if record["status"] in {"done", "skipped"}:
            return False
        if record["status"] != "running":
            record.update(
                status="running", started_at=_stamp(), attempt=record.get("attempt", 0) + 1
            )
            self.publish(manifest, [_event("stage_started", stage)])
        return True

    def finish(
        self,
        stage: str,
        events: list[Document],
        paths: list[str],
        start: float,
        *,
        tool_versions: dict[str, str] | None = None,
        **artifacts: Any,
    ) -> None:
        manifest = self.manifest()
        record = next(s for s in manifest["stages"] if s["name"] == stage)
        manifest["environment"]["tool_versions"].update(tool_versions or {})
        record.update(status="done", ended_at=_stamp())
        events.append(
            _event(
                "stage_done", stage, artifacts=paths, duration_ms=int((monotonic() - start) * 1000)
            )
        )
        self.publish(manifest, events, **artifacts)

    def _repo(self) -> Path:
        if self.repo is None:
            raise _unavailable("Supply --repo to resume source analysis.")
        return self.repo

    def build(self, state: Pointers) -> Pointers:
        stage = "build_graph"
        if self.start_stage(stage):
            start = monotonic()
            current = self.manifest()
            _, stream, outputs = stage_snapshot(
                self._repo(),
                self.store.root,
                current["goal"],
                stage=stage,
                revision=current["repo"]["commit"],
                run_id=self.run_id,
            )
            warnings = [e for e in stream if e["type"] == "warning"]
            self.finish(stage, warnings, ["graph/structure.json"], start, outputs=outputs)
        return self.pointer()

    def gateway(self, state: Pointers) -> Gateway:
        if state["config_hash"] != _signature(self.config, self.rounds):
            raise _unavailable("Resume with the original model configuration and round limit.")
        if self.config is None:
            raise ModelError(
                "E_TOOL_MISSING",
                "Supply --model-config for independent model calls.",
                retryable=False,
            )
        return Gateway(self.config, self.db)

    def model(self, state: Pointers) -> Pointers:
        stage = "model_systems"
        if not self.start_stage(stage):
            return self.pointer()
        start = monotonic()
        manifest = self.manifest()
        commit = manifest["repo"]["commit"]
        _, stream, outputs = stage_snapshot(
            self._repo(),
            self.store.root,
            manifest["goal"],
            stage=stage,
            revision=commit,
            run_id=self.run_id,
        )
        warnings = [e for e in stream if e["type"] == "warning"]
        candidates = outputs["loops"]
        modeled = {**candidates, "loops": []}
        if "structure_graph" in manifest["artifacts"]:
            modeled["graph_ref"] = manifest["artifacts"]["structure_graph"]["path"]
        blobs, lines = source_context(self._repo(), self.config, candidates)
        for loop in candidates["loops"]:
            result = None
            if not citation_errors(loop, commit, lines):
                try:
                    data, refs = evidence_package(
                        loop, blobs, commit, extra_context(self.config, loop, commit, lines)
                    )
                except UnicodeDecodeError:
                    pass
                else:
                    gateway = self.gateway(state)
                    primary = gateway.config["participants"][0]
                    annotation = gateway.call("modeler", primary, data, loop, refs)
                    result = apply_model(loop, annotation, refs)
            if result is None:
                warnings.append(
                    _event(
                        "warning",
                        stage,
                        code="W_NO_EVIDENCE_DROPPED",
                        message=f"{loop['id']}: unresolved or unsupported influence.",
                    )
                )
            else:
                modeled["loops"].append(result)
        if self.config and candidates["loops"]:
            modeled["producer"] = {
                "name": "sysanalyze",
                "version": version("sysanalyze"),
                "model": self.config["participants"][0]["model"],
                "prompt_versions": {"modeler": VERSIONS["modeler"]},
            }
        self.finish(
            stage,
            warnings,
            ["loops.candidates.json", "loops.modeled.json"],
            start,
            outputs={"candidates": candidates, "modeled": modeled},
        )
        return self.pointer()

    def verify(self, state: Pointers) -> Pointers:
        stage = "verify_loops"
        if not self.start_stage(stage):
            return self.pointer()
        start = monotonic()
        candidates = self.store.artifact(self.run_id, "candidates")
        report = self.store.artifact(self.run_id, "modeled")
        originals = {loop["id"]: loop for loop in candidates["loops"]}
        errors: list[Document] = []
        assessments: list[Document] = []
        commit = report["repo"]["commit"]
        blobs, lines = source_context(self._repo(), self.config, candidates)
        kept = []
        for loop in report["loops"]:
            if citation_errors(loop, commit, lines):
                errors.append(
                    _event(
                        "warning",
                        stage,
                        code="W_NO_EVIDENCE_DROPPED",
                        message=f"{loop['id']}: unresolved source citation.",
                    )
                )
                continue
            gateway = self.gateway(state)
            primary = gateway.config["participants"][0]
            original = originals[loop["id"]]
            package, refs = evidence_package(
                original, blobs, commit, extra_context(self.config, original, commit, lines)
            )
            modeled = deepcopy(loop)
            for number in range(1, self.rounds + 1):
                if number == 1:
                    annotation = {
                        "roles": {e["id"]: e["role"] for e in modeled["elements"]},
                        "links": {
                            link["id"]: {
                                "polarity": link["polarity"],
                                "evidence": [
                                    next(key for key, value in refs.items() if value == record)
                                    for record in link["evidence"]
                                ],
                            }
                            for link in modeled["links"]
                        },
                    }
                else:
                    annotation = gateway.call("modeler", primary, package, original, refs)
                    modeled = apply_model(original, annotation, refs)
                if modeled is None:
                    errors.append(
                        _event(
                            "warning",
                            stage,
                            code="W_NO_EVIDENCE_DROPPED",
                            message=f"{loop['id']}: unsupported influence.",
                        )
                    )
                    break
                independent = {k: v for k, v in package.items() if k != "previous_review"}
                independent["proposal"] = annotation
                result = gateway.compare(independent, modeled, refs, number)
                assessments.append(result)
                opinion = result["opinions"][0]
                passed = opinion.get("verdict") == "pass"
                if passed or number == self.rounds:
                    if opinion["status"] == "ok":
                        modeled["verification"] = {
                            "verifier": primary["model"],
                            "round": number,
                            "verdict": opinion["verdict"],
                            "checks": {k: bool(v) for k, v in opinion["checks"].items()},
                        }
                    modeled["status"] = "verified" if passed else "speculative"
                    modeled["confidence"] = "low"
                    if not passed:
                        errors.append(
                            _event(
                                "warning",
                                stage,
                                code="W_NO_EVIDENCE_DROPPED",
                                message=f"{loop['id']}: insufficient independent support.",
                            )
                        )
                    kept.append(modeled)
                    break
                package["previous_review"] = {
                    "verdict": opinion.get("verdict", "uncertain"),
                    "checks": opinion.get("checks", {}),
                    "counterevidence": opinion.get("counterevidence", []),
                }
        report["loops"] = kept
        if self.config and assessments:
            report["producer"] = {
                "name": "sysanalyze",
                "version": version("sysanalyze"),
                "model": self.config["participants"][0]["model"],
                "prompt_versions": VERSIONS,
            }
        review = {
            "schema_version": "1.0",
            "run_id": self.run_id,
            "commit": commit,
            "mode": self.config["mode"] if self.config else "unused",
            "calls": self.gateway(state).calls() if self.config else [],
            "prompt_versions": VERSIONS,
            "rounds": assessments,
        }
        self.finish(
            stage,
            errors,
            ["loops.verified.json", "verification.json"],
            start,
            outputs={"loops": report, "verified": report, "verification": review},
        )
        return self.pointer()

    def confirm(self, state: Pointers) -> Pointers:
        manifest = self.manifest()
        if "decision" in manifest["artifacts"]:
            return self.pointer()
        report = self.store.artifact(self.run_id, "loops")
        items = [loop["id"] for loop in report["loops"]]
        if not items:
            return self.pointer()
        if manifest["status"] != "paused":
            manifest.update(status="paused", pending_interrupt="int-001")
            self.publish(
                manifest,
                [
                    _event(
                        "interrupt",
                        interrupt_id="int-001",
                        kind="confirm_loops",
                        prompt="Review each loop, its citations and independent checks.",
                        items=items,
                        options=[
                            {"id": x, "label": x} for x in ("accept", "reject", "edit", "defer")
                        ],
                        artifact_refs=["loops.verified.json", "verification.json"],
                    )
                ],
            )
        # Only the artifact pointer crosses the graph boundary, even for a large decision.
        interrupt(self.pointer())
        return self.pointer()

    def render(self, state: Pointers) -> Pointers:
        manifest = self.manifest()
        if manifest["status"] == "done":
            return self.pointer()
        report = self.store.artifact(self.run_id, "loops")
        if report["loops"] and "decision" not in manifest["artifacts"]:
            raise _unavailable("The loop review is pending.")
        if any(
            loop.get("human_review", {}).get("decision") in {"accept", "edit"}
            and loop["status"] not in {"rejected", "speculative"}
            for loop in report["loops"]
        ):
            if self.start_stage("render_cld"):
                start = monotonic()
                diagram, renderer_version = render_diagram(report)
                self.finish(
                    "render_cld",
                    [],
                    ["cld.mmd", "cld.svg"],
                    start,
                    diagram=diagram,
                    tool_versions={"graphviz": renderer_version},
                )
        return self.pointer()

    def conclude(self, state: Pointers) -> Pointers:
        stage = "draw_conclusions"
        if self.start_stage(stage):
            start = monotonic()
            result = findings(self.store.artifact(self.run_id, "loops"), self.manifest()["goal"])
            self.finish(
                stage, [], ["findings.json", "findings.md"], start, outputs={"findings": result}
            )
        return self.pointer()

    def rank(self, state: Pointers) -> Pointers:
        if self.start_stage("extract_keycode"):
            start = monotonic()
            graph = self.store.artifact(self.run_id, "structure")
            loops = self.store.artifact(self.run_id, "loops")
            confirmed = [
                r
                for r in loops["loops"]
                if r.get("human_review", {}).get("decision") in {"accept", "edit"}
                and r["status"] not in {"speculative", "rejected"}
            ]
            result = {
                "schema_version": "1.0",
                "commit": graph["commit"],
                "run_id": self.run_id,
                "producer": {"name": "sysanalyze-symbol-score", "version": "1.0"},
                "symbols": score_symbols(graph, confirmed),
            }
            self.finish("extract_keycode", [], ["keycode.json"], start, outputs={"keycode": result})
        return self.pointer()

    def assess_knowledge(self, state: Pointers) -> Pointers:
        if self.start_stage("slice_closure"):
            start = monotonic()
            batch = self.store.artifact(self.run_id, "knowledge_review")
            result = assess(self._repo(), batch, self.gateway(state))
            events = []
            for key, slice_ in result.get("slices", {}).items():
                if slice_["license"] == "NOASSERTION":
                    events.append(
                        _event(
                            "warning",
                            "slice_closure",
                            code="W_LICENSE_UNKNOWN",
                            message=f"{key}: unknown license, reference only.",
                        )
                    )
            self.finish(
                "slice_closure",
                events,
                ["knowledge_review.json"],
                start,
                outputs={"knowledge_review": result},
            )
        return self.pointer()

    def confirm_knowledge(self, state: Pointers) -> Pointers:
        manifest = self.manifest()
        if "reuse_decision" in manifest["artifacts"]:
            return self.pointer()
        review = self.store.artifact(self.run_id, "knowledge_review")
        if manifest["status"] != "paused":
            manifest.update(status="paused", pending_interrupt="int-002")
            self.publish(
                manifest,
                [
                    _event(
                        "interrupt",
                        interrupt_id="int-002",
                        kind="confirm_kb_reuse",
                        prompt="Review the full proposed knowledge snapshot, citations, exceptions and prior version. Omitted items leave default search.",
                        items=[r["id"] for r in review["proposal"]["items"]],
                        options=[
                            {"id": a, "label": a} for a in ("accept", "edit", "reject", "defer")
                        ],
                        artifact_refs=["knowledge_review.json"],
                    )
                ],
            )
        interrupt(self.pointer())
        return self.pointer()

    def store_knowledge(self, state: Pointers) -> Pointers:
        if self.start_stage("store_to_kb"):
            start = monotonic()
            review = self.store.artifact(self.run_id, "knowledge_review")
            KnowledgeStore(self.store.root.parent / "kb").publish(review)
            self.finish(
                "store_to_kb", [], ["knowledge_review.json", "decisions/int-002.json"], start
            )
        return self.pointer()

    def complete(self, state: Pointers) -> Pointers:
        manifest = self.manifest()
        if manifest["status"] == "done":
            return self.pointer()
        for stage in manifest["stages"]:
            if stage["name"] == "render_cld" and stage["status"] == "pending":
                stage["status"] = "skipped"
        manifest["status"] = "done"
        self.publish(
            manifest,
            [
                _event(
                    "run_done",
                    status="done",
                    artifacts=[r["path"] for r in manifest["artifacts"].values()],
                )
            ],
        )
        return self.pointer()


@contextmanager
def _execution(
    store: RunStore, run_id: str
) -> Iterator[tuple[sqlite3.Connection, sqlite3.Connection]]:
    if "langgraph" not in store.manifest(run_id)["environment"]["tool_versions"]:
        raise _unavailable("This run has no resumable workflow.")
    folder = store.root / run_id
    if folder.is_symlink() or folder.resolve().parent != store.root:
        raise _unavailable("Unsafe run directory.")
    try:
        lock = os.open(
            folder / ".executor", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600
        )
    except OSError as exc:
        raise _unavailable("Cannot open the workflow lock.") from exc
    try:
        if not stat.S_ISREG(os.fstat(lock).st_mode):
            raise _unavailable("Invalid run lock.")
        # Readers have a separate short-lived publication lock.
        fcntl.flock(lock, fcntl.LOCK_EX)
        for name in ("checkpoints.sqlite", "model-cache.sqlite"):
            for suffix in ("", "-shm", "-wal", "-journal"):
                candidate = folder / (name + suffix)
                if candidate.is_symlink() or (candidate.exists() and not candidate.is_file()):
                    raise _unavailable("Unsafe database path.")
        with (
            closing(
                sqlite3.connect(folder / "checkpoints.sqlite", check_same_thread=False)
            ) as conn,
            closing(
                sqlite3.connect(folder / "model-cache.sqlite", check_same_thread=False)
            ) as cache,
        ):
            yield conn, cache
    except sqlite3.Error as exc:
        raise RunStoreError(
            "E_TOOL_FAILED", "Checkpoint or model database is unavailable.", 20, retryable=False
        ) from exc
    finally:
        os.close(lock)


def _drive(
    store: RunStore,
    run_id: str,
    repo: Path | None,
    config: Document | None,
    rounds: int,
    decision: Document | None = None,
) -> Document:
    with _execution(store, run_id) as (db, cache), tracing_context(enabled=False):
        workflow = Workflow(store, run_id, repo, config, rounds, cache)
        manifest = workflow.manifest()
        key = (
            "reuse_decision"
            if decision and decision.get("interrupt_id") == "int-002"
            else "decision"
        )
        saved_decision = store.decision(run_id, key) if key in manifest["artifacts"] else None
        if decision is not None and saved_decision is not None and saved_decision != decision:
            raise _unavailable("A different decision was already published.")
        if manifest["status"] in {"done", "failed", "cancelled"}:
            if manifest["status"] == "done" and (decision is None or saved_decision == decision):
                return {"run_id": run_id, "status": "done"}
            raise _unavailable("Run has already terminated.")
        saver = SqliteSaver(db, serde=JsonPlusSerializer(allowed_msgpack_modules=[]))
        builder = StateGraph(Pointers)
        actions = {
            "build_graph": workflow.build,
            "model_systems": workflow.model,
            "verify_loops": workflow.verify,
            "confirm_loops": workflow.confirm,
            "render_cld": workflow.render,
            "draw_conclusions": workflow.conclude,
            "extract_keycode": workflow.rank,
            "slice_closure": workflow.assess_knowledge,
            "confirm_knowledge": workflow.confirm_knowledge,
            "store_to_kb": workflow.store_knowledge,
            "complete": workflow.complete,
        }
        selected = [s["name"] for s in manifest["stages"] if s["name"] != "scan_boundary"]
        if "render_cld" in selected:
            selected.insert(selected.index("render_cld"), "confirm_loops")
        if "store_to_kb" in selected:
            selected.insert(selected.index("store_to_kb"), "confirm_knowledge")
        selected.append("complete")
        for node in selected:
            builder.add_node(node, actions[node])
        steps = [START, *selected, END]
        for source, target in zip(steps, steps[1:]):
            builder.add_edge(source, target)
        graph = builder.compile(checkpointer=saver)
        settings: RunnableConfig = {"configurable": {"thread_id": run_id}}
        snapshot = graph.get_state(settings)
        graph_input: Pointers | Command[Any] | None = None
        if not snapshot.values:
            if manifest["status"] == "paused" or any(
                s["status"] != "pending" for s in manifest["stages"] if s["name"] != "scan_boundary"
            ):
                raise RunStoreError(
                    "E_SCHEMA_INVALID",
                    "Run is missing its workflow checkpoint.",
                    30,
                    retryable=False,
                )
            graph_input = {**workflow.pointer(), "config_hash": _signature(config, rounds)}
        if manifest["status"] == "paused" and snapshot.interrupts:
            if snapshot.interrupts[0].value != workflow.pointer():
                raise RunStoreError(
                    "E_SCHEMA_INVALID",
                    "Paused manifest differs from the checkpoint.",
                    30,
                    retryable=False,
                )
        if manifest["status"] == "paused" and (decision is None or saved_decision == decision):
            return {
                "run_id": run_id,
                "status": "paused",
                "pending_interrupt": manifest["pending_interrupt"],
            }
        if decision is not None and saved_decision is None:
            if manifest["status"] != "paused":
                raise _unavailable("Run has no pending review.")
            pending = next(e for e in reversed(store.events(run_id)) if e["type"] == "interrupt")[
                "payload"
            ]
            if pending["interrupt_id"] == "int-002":
                batch = store.artifact(run_id, "knowledge_review")
                proposed = {**batch, "decision": decision}
                if ContractValidator.bundled().validate("knowledge_review", proposed):
                    raise RunStoreError(
                        "E_SCHEMA_INVALID",
                        "Decision does not match the reviewed knowledge.",
                        30,
                        retryable=False,
                    )
                if any(a["action"] == "edit" for a in decision["decisions"]):
                    proposed = verify_edits(
                        workflow._repo(),
                        proposed,
                        workflow.gateway({"config_hash": snapshot.values["config_hash"]}),
                    )
                outputs = {"knowledge_review": proposed}
                if decision.get("interrupt_id") != "int-002":
                    raise RunStoreError(
                        "E_SCHEMA_INVALID", "Incorrect knowledge interrupt.", 30, retryable=False
                    )
            else:
                report = reviewed_report(
                    store.artifact(run_id, "loops"), decision, pending["items"]
                )
                outputs = {"loops": report}
            manifest["status"] = "running"
            del manifest["pending_interrupt"]
            workflow.publish(
                manifest,
                [
                    _event(
                        "resumed",
                        interrupt_id=pending["interrupt_id"],
                        decided_by=decision.get("decided_by", ""),
                    )
                ],
                outputs=outputs,
                decision=decision,
            )
        if snapshot.interrupts:
            key = "reuse_decision" if "confirm_knowledge" in snapshot.next else "decision"
            record = workflow.manifest()["artifacts"].get(key)
            if record:
                graph_input = Command(resume={"path": record["path"], "sha256": record["sha256"]})
        try:
            graph.invoke(graph_input, settings, durability="sync")
        except (ScanError, RunStoreError, ModelError) as exc:
            manifest = workflow.manifest()
            stage = next((s for s in manifest["stages"] if s["status"] == "running"), None)
            if stage and (getattr(exc, "exit_code", None) != 50 or stage["name"] == "store_to_kb"):
                stage.update(status="failed", ended_at=_stamp())
                events = [
                    _event(
                        "error",
                        stage["name"],
                        code=exc.code,
                        message=str(exc),
                        retryable=exc.retryable,
                    )
                ]
                if not exc.retryable:
                    manifest["status"] = "failed"
                    events.append(_event("run_done", status="failed"))
                workflow.publish(manifest, events)
            raise
        manifest = workflow.manifest()
        result = {"run_id": run_id, "status": manifest["status"]}
        if "pending_interrupt" in manifest:
            result["pending_interrupt"] = manifest["pending_interrupt"]
        return result


def start_workflow(
    repo: Path,
    runs: Path,
    goal: str,
    revision: str | None,
    config: Document | None,
    rounds: int,
    *,
    stage: str | None = None,
    from_run: str | None = None,
    detach: bool = False,
    config_file: Path | None = None,
    knowledge: Document | None = None,
) -> Document:
    if config is not None:
        check_config(config)
    store = RunStore(runs)
    inputs = {}
    if stage == "verify_loops":
        if not from_run:
            raise _unavailable("Independent verification needs --from-run with modeled candidates.")
        inputs = {kind: store.artifact(from_run, kind) for kind in ("candidates", "modeled")}
        if "graph_ref" in inputs["modeled"]:
            inputs["structure"] = store.artifact(from_run, "structure")
        pinned = inputs["candidates"]["repo"]["commit"]
        if revision and revision != pinned:
            raise _unavailable("Source run and requested commit disagree.")
        revision = pinned
    manifest, events, _ = stage_snapshot(repo, runs, goal, revision=revision)
    run_id = manifest["run_id"]
    events = events[:-1]  # The workflow continues after the initial scan snapshot.
    manifest["status"] = "running"
    selected = [stage] if stage else list(STAGES[1:])
    if knowledge is not None:
        target = store.root.parent / "kb"
        if target.is_symlink() or target.resolve().is_relative_to(repo.resolve()):
            raise _unavailable("Select a shared workspace outside the source repository.")
        inputs["knowledge_review"], warnings = prepare_review(
            repo, run_id, manifest["repo"]["commit"], knowledge
        )
        for message in warnings:
            events.append(
                {
                    "schema_version": events[0]["schema_version"],
                    "run_id": run_id,
                    "seq": len(events),
                    "ts": manifest["updated_at"],
                    **_event("warning", "slice_closure", code="W_PARTIAL_BUILD", message=message),
                }
            )
        if not stage:
            selected.append("store_to_kb")
        selected.insert(selected.index("store_to_kb"), "slice_closure")
    elif stage == "store_to_kb":
        raise RunStoreError(
            "E_SCHEMA_INVALID",
            "Supply --knowledge with a complete proposed version.",
            30,
            retryable=False,
        )
    manifest["stages"].extend({"name": s, "status": "pending"} for s in selected)
    for kind, doc in inputs.items():
        if kind != "structure":
            doc["run_id"] = run_id
    manifest["artifacts"] = artifact_manifest(inputs)
    manifest["environment"]["tool_versions"].update(
        {
            p: version(p)
            for p in (
                "langgraph",
                "langgraph-checkpoint-sqlite",
                "sysanalyze",
                "tree-sitter",
                "tree-sitter-typescript",
            )
        }
    )
    if config:
        manifest["environment"].update(
            model=config["participants"][0]["model"], prompt_versions=VERSIONS
        )
    store.create(manifest, events, outputs=inputs)
    if detach:
        command = [
            sys.executable,
            "-m",
            "cli",
            "resume",
            run_id,
            "--runs-dir",
            str(store.root),
            "--repo",
            str(repo.resolve()),
            "--max-verify-rounds",
            str(rounds),
        ]
        if config_file:
            command.extend(["--model-config", str(config_file.resolve(strict=True))])
        try:
            subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            raise RunStoreError(
                "E_TOOL_FAILED", f"Could not launch worker. Resume {run_id}.", 20, retryable=True
            ) from exc
        return {"run_id": run_id, "status": "running"}
    return _drive(store, run_id, repo, config, rounds)


def resume_workflow(
    runs: Path,
    run_id: str,
    repo: Path | None,
    config: Document | None,
    rounds: int,
    decision: Document | None,
) -> Document:
    if repo is not None and runs.resolve().is_relative_to(repo.resolve()):
        raise _unavailable("Choose a runs directory outside the source repository.")
    if config is not None:
        check_config(config)
    return _drive(RunStore(runs), run_id, repo, config, rounds, decision)
