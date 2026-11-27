import copy
import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from cli.main import main
from core.validation import ContractValidator
from eval.m2_replay import CONFIG, ROOT, exercise, fixture_repository
from orchestration.run_store import RunStore


@pytest.fixture
def pilot(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo)
    runs = tmp_path / "runs"
    return repo, runs


def start(repo, runs, config=CONFIG, *extra):
    return main(
        [
            "run",
            "--repo",
            str(repo),
            "--goal",
            "learn",
            "--runs-dir",
            str(runs),
            "--model-config",
            str(config),
            *extra,
        ]
    )


def decide(rid, action="accept"):
    return {
        "schema_version": "1.0",
        "run_id": rid,
        "interrupt_id": "int-001",
        "decided_by": "reviewer",
        "decided_at": "2026-11-20T08:00:00Z",
        "decisions": [
            {"item_id": "L001", "action": action},
            {"item_id": "L002", "action": "reject"},
        ],
    }


def test_frozen_replay_new_processes_and_gold(tmp_path):
    result = exercise(tmp_path)
    assert result["before"] == {"tp": 1, "fp": 1, "fn": 0, "precision": 0.5, "recall": 1.0}
    assert result["after"] == {"tp": 1, "fp": 0, "fn": 0, "precision": 1.0, "recall": 1.0}
    assert result["verified_coverage"] == 1 and result["valid_spans"] == result["cited_spans"] == 18
    assert result["participants"] == [4, 4, 4] and result["calls"] == 11


def test_pause_cursors_hashes_review_and_idempotence(pilot, capsys):
    repo, runs = pilot
    assert start(repo, runs) == 10
    rid = json.loads(capsys.readouterr().out)["run_id"]
    store = RunStore(runs)
    tail = [rid, "--runs-dir", str(runs)]
    events = store.events(rid)
    cursor = events[-1]["seq"]
    assert events[-1]["type"] == "interrupt"
    assert not (runs / rid / "cld.svg").exists()
    assert main(["events", *tail, "--follow", "--since-seq", str(cursor - 1)]) == 0
    assert json.loads(capsys.readouterr().out) == events[-1]
    with SqliteSaver.from_conn_string(str(runs / rid / "checkpoints.sqlite")) as saver:
        checkpoint = saver.get({"configurable": {"thread_id": rid}})
        values = checkpoint["channel_values"]
        assert values["manifest_path"] == "manifest.json"
        assert len(values["manifest_hash"]) == 71 and len(values["config_hash"]) == 64
        assert len(json.dumps(values)) < 600
    path = runs.parent / "decision.json"
    command = ["resume", *tail, "--decision", str(path)]
    for fault in ("wrong_run", "extra", "duplicate", "missing", "unknown_edit"):
        bad = decide(rid)
        if fault == "wrong_run":
            bad["run_id"] = "run-20261120T000000Z-ffffff"
        if fault == "extra":
            bad["decisions"].append({"item_id": "L999", "action": "accept"})
        if fault == "missing":
            bad["decisions"].pop()
        if fault == "duplicate":
            bad["decisions"].append(bad["decisions"][0])
        if fault == "unknown_edit":
            bad["decisions"][0].update(action="edit", edits={"evidence": []})
        path.write_text(json.dumps(bad))
        assert main(command) == 30
        capsys.readouterr()
        assert store.events(rid) == events
    accepted = decide(rid)
    accepted["decisions"][0].update(action="edit", edits={"name": "Revised name"})
    path.write_text(json.dumps(accepted))
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(lambda _: main(command), range(2))) == [0, 0]
    capsys.readouterr()
    assert store.decision(rid) == accepted
    events = store.events(rid, since_seq=cursor)
    assert [e["type"] for e in events] == [
        "resumed",
        "stage_started",
        "stage_done",
        "stage_started",
        "stage_done",
        "stage_started",
        "stage_done",
        "run_done",
    ]
    assert store.artifact(rid, "findings")["findings"][0]["loop_id"] == "L001"
    assert store.artifact(rid, "verified")["loops"][0].get("human_review") is None
    assert main(["show", rid, "cld", "--runs-dir", str(runs), "--format", "md"]) == 0
    assert capsys.readouterr().out == store.diagram(rid)["mermaid"]
    assert "Revised name" in store.diagram(rid)["svg"]
    (runs / rid / "cld.svg").write_text("changed")
    assert main(["show", rid, "cld", "--runs-dir", str(runs)]) == 30


def test_independent_nodes_and_missing_or_partial_participants(pilot, capsys):
    repo, runs = pilot
    cfg = json.loads(CONFIG.read_text())
    cfg["responses"] = {k: v for k, v in cfg["responses"].items() if "candidates" not in v}
    file = runs.parent / "config.json"
    file.write_text(json.dumps(cfg))
    assert start(repo, runs, file, "--stage", "model_systems") == 0
    source = json.loads(capsys.readouterr().out)["run_id"]
    assert start(repo, runs, file, "--stage", "verify_loops", "--from-run", source) == 0
    rid = json.loads(capsys.readouterr().out)["run_id"]
    rows = RunStore(runs).artifact(rid, "verification")["rounds"]
    assert all(
        (r["comparison"], r["planned"], r["valid"], r["failed"]) == ("partial", 4, 3, 1)
        for r in rows
    )
    assert rows[0]["opinions"][-1]["status"] == "missing"
    cfg["responses"] = {k: v for k, v in cfg["responses"].items() if "output" in v}
    file.write_text(json.dumps(cfg))
    assert start(repo, runs, file, "--stage", "verify_loops", "--from-run", source) == 0
    rid = json.loads(capsys.readouterr().out)["run_id"]
    row = RunStore(runs).artifact(rid, "verification")["rounds"][0]
    assert (row["comparison"], row["valid"], row["failed"]) == ("incomplete", 1, 3)


@pytest.mark.parametrize(
    "fault,code",
    [
        ("tokens", "E_BUDGET_EXCEEDED"),
        ("calls", "E_BUDGET_EXCEEDED"),
        ("bad_response", "E_LLM_OUTPUT_INVALID"),
        ("live_denied", "E_REPO_UNSUPPORTED"),
        ("bad_span", "E_SCHEMA_INVALID"),
    ],
)
def test_failures_are_bounded_and_auditable(pilot, capsys, fault, code):
    repo, runs = pilot
    cfg = json.loads(CONFIG.read_text())
    if fault == "tokens":
        cfg["token_budget"] = 10
    if fault == "calls":
        cfg["max_calls"] = 1
    if fault == "live_denied":
        cfg["mode"] = "live"
    if fault == "bad_span":
        cfg["context"][0]["span"]["end_line"] = 9999
    if fault == "bad_response":
        for response in cfg["responses"].values():
            if "output" in response:
                response["output"][0]["content"][0]["text"] = "{}"
    p = repo.parent / "config.json"
    p.write_text(json.dumps(cfg))
    assert start(repo, runs, p) in (20, 30)
    assert json.loads(capsys.readouterr().out)["error"]["code"] == code
    rid = next(runs.glob("run-*")).name
    events = RunStore(runs).events(rid)
    assert events[-2]["payload"]["code"] == code and events[-1]["payload"]["status"] == "failed"
    with sqlite3.connect(runs / rid / "model-cache.sqlite") as db:
        if fault != "bad_span":
            count = db.execute("SELECT COUNT(*) FROM model_calls").fetchone()[0]
            assert count == {"bad_response": 2, "calls": 1}.get(fault, 0)


def test_crash_mid_publication_resumes_from_previous_checkpoint(pilot, capsys):
    repo, runs = pilot
    script = """
import os,sys
from cli.main import main
from orchestration import run_store
replace=os.replace
def crash(src,dst,**kwargs):
    result=replace(src,dst,**kwargs)
    if str(dst)=="structure.json":
        os._exit(73)
    return result
run_store.os.replace=crash
main(sys.argv[1:])
"""
    args = [
        "run",
        "--repo",
        str(repo),
        "--goal",
        "learn",
        "--runs-dir",
        str(runs),
        "--model-config",
        str(CONFIG),
    ]
    stopped = subprocess.run([sys.executable, "-c", script, *args], cwd=ROOT)
    assert stopped.returncode == 73
    rid = next(runs.glob("run-*")).name
    store = RunStore(runs)
    assert store.manifest(rid)["status"] == "running"
    assert (
        main(
            [
                "resume",
                rid,
                "--runs-dir",
                str(runs),
                "--repo",
                str(repo),
                "--model-config",
                str(CONFIG),
            ]
        )
        == 10
    )
    stream = store.events(rid)
    assert [e["seq"] for e in stream] == list(range(len(stream)))
    assert sum(e["type"] == "stage_done" and e["stage"] == "build_graph" for e in stream) == 1
    assert stream[-1]["type"] == "interrupt"


def test_verification_contract_rejects_false_counts_and_foreign_sources(pilot, capsys):
    repo, runs = pilot
    assert start(repo, runs) == 10
    rid = json.loads(capsys.readouterr().out)["run_id"]
    report = RunStore(runs).artifact(rid, "verification")
    validator = ContractValidator.bundled()
    for fault in ("foreign", "count", "failed", "pass", "repeat", "round", "range"):
        doc = copy.deepcopy(report)
        row = doc["rounds"][0]
        opinion = row["opinions"][0]
        if fault == "foreign":
            opinion["checks"]["sensing"] = ["S999"]
        if fault == "count":
            row["valid"] = 0
        if fault == "failed":
            opinion["status"] = "missing"
        if fault == "pass":
            opinion["counterevidence"] = ["S1"]
        if fault == "repeat":
            row["opinions"][1] = opinion
        if fault == "round":
            row["round"] = 4
        if fault == "range":
            row["evidence"][0]["span"]["end_line"] = 1
        assert validator.validate("verification", doc)


def test_detached_live_follow_restart_and_offline_replay(pilot, capfd):
    repo, runs = pilot
    assert start(repo, runs, CONFIG, "--detach") == 0
    first = json.loads(capfd.readouterr().out)
    assert first["status"] == "running"
    rid = first["run_id"]
    args = ["events", rid, "--runs-dir", str(runs), "--follow"]
    result = subprocess.run(
        [sys.executable, "-m", "cli", *args], capture_output=True, text=True, timeout=30, check=True
    )
    online = [json.loads(line) for line in result.stdout.splitlines()]
    assert online == RunStore(runs).events(rid)
    assert online[-1]["type"] == "interrupt"
    assert main([*args, "--since-seq", str(online[-1]["seq"])]) == 0
    assert not capfd.readouterr().out


def test_missing_renderer_retries_same_decision_without_duplicate_events(
    pilot, capsys, monkeypatch
):
    repo, runs = pilot
    assert start(repo, runs) == 10
    rid = json.loads(capsys.readouterr().out)["run_id"]
    path = runs.parent / "decision.json"
    path.write_text(json.dumps(decide(rid)))
    command = ["resume", rid, "--decision", str(path), "--runs-dir", str(runs)]
    with monkeypatch.context() as patch:
        patch.setenv("PATH", str(runs.parent / "empty"))
        assert main(command) == 40
        assert json.loads(capsys.readouterr().out)["error"]["retryable"]
    assert main(command) == 0
    stream = RunStore(runs).events(rid)
    assert sum(e["type"] == "resumed" for e in stream) == 1
    assert stream[-1]["payload"]["status"] == "done"
    assert sum(e["type"] == "stage_started" and e["stage"] == "render_cld" for e in stream) == 2


def test_resume_on_m1_snapshot_leaves_directory_unchanged(pilot, capsys):
    repo, runs = pilot
    assert (
        main(
            [
                "run",
                "--repo",
                str(repo),
                "--goal",
                "learn",
                "--stage",
                "scan_boundary",
                "--runs-dir",
                str(runs),
            ]
        )
        == 0
    )
    rid = json.loads(capsys.readouterr().out)["run_id"]
    before = set((runs / rid).iterdir())
    assert main(["resume", rid, "--runs-dir", str(runs)]) == 50
    assert set((runs / rid).iterdir()) == before


def test_missing_checkpoint_cannot_accept_a_decision(pilot, capsys):
    repo, runs = pilot
    assert start(repo, runs) == 10
    rid = json.loads(capsys.readouterr().out)["run_id"]
    (runs / rid / "checkpoints.sqlite").rename(runs.parent / "original.sqlite")
    path = runs.parent / "decision.json"
    path.write_text(json.dumps(decide(rid)))
    assert main(["resume", rid, "--decision", str(path), "--runs-dir", str(runs)]) == 30
    assert RunStore(runs).manifest(rid)["status"] == "paused"


def test_scope_preview_matches_exact_reviewed_commit(pilot, capsys):
    repo, runs = pilot
    assert (
        main(
            [
                "run",
                "--repo",
                str(repo),
                "--goal",
                "learn",
                "--stage",
                "model_systems",
                "--runs-dir",
                str(runs),
            ]
        )
        == 0
    )
    rid = json.loads(capsys.readouterr().out)["run_id"]
    assert (
        main(
            [
                "show",
                rid,
                "scope",
                "--repo",
                str(repo),
                "--model-config",
                str(CONFIG),
                "--runs-dir",
                str(runs),
            ]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert (
        len(result["packages"]) == 2
        and len(set(p["evidence_hash"] for p in result["packages"])) == 2
    )
    assert all(any(source["kind"] == "doc" for source in p["sources"]) for p in result["packages"])
    assert "return self" not in json.dumps(result)
