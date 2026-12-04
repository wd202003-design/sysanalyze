import copy
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

from cli.main import main
from core.findings import findings
from core.validation import ContractValidator
from eval.m2_replay import ROOT, fixture_repository
from eval.m3_replay import fixture_config
from orchestration.knowledge import checked_knowledge_blobs
from orchestration.run_store import RunStore, RunStoreError
from orchestration.scan import ScanError, cited_blobs
from orchestration.workflow import resume_workflow, start_workflow


def example(name):
    return json.loads((ROOT / f"examples/{name}.example.json").read_text())


@pytest.mark.parametrize("goal", ["learn", "audit", "refactor"])
def test_only_confirmed_findings_with_support(goal):
    report = example("loops")
    loop = report["loops"][0]
    loop["human_review"] = {"decision": "accept"}
    assert findings(report, goal)["findings"][0]["evidence"]
    for changes in [
        {"evidence": []},
        {"status": "speculative"},
        {"human_review": {"decision": "reject"}},
    ]:
        row = {**loop, **changes}
        assert not findings({**report, "loops": [row]}, goal)["findings"]


def begin(repo, runs, doc):
    config = fixture_config(repo, doc, revised_scope="Domestic shipped orders")
    result = start_workflow(
        repo, runs, "learn", doc["commit"], config, 2, stage="store_to_kb", knowledge=doc
    )
    assert result["status"] == "paused" and result["pending_interrupt"] == "int-002"
    return result["run_id"]


def decide(doc, rid):
    return {
        "schema_version": "1.0",
        "run_id": rid,
        "interrupt_id": "int-002",
        "decided_by": "synthetic-review",
        "decided_at": "2026-11-20T00:00:00Z",
        "decisions": [{"item_id": i["id"], "action": "accept"} for i in doc["items"]],
    }


def test_two_commit_team_publication(tmp_path, capsys):
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, fixture="m3")
    runs = tmp_path / "runs"
    kb = tmp_path / "kb"
    proposal = example("knowledge")
    assert proposal["commit"] == commit
    rid = begin(repo, runs, proposal)
    decision = decide(proposal, rid)
    bad = copy.deepcopy(decision)
    bad["decisions"][0].update(action="edit", edits={"statement": ""})
    with pytest.raises(RunStoreError):
        resume_workflow(runs, rid, None, None, 2, bad)
    assert not kb.exists()
    decision["decisions"][0].update(action="edit", edits={"scope": "Domestic shipped orders"})
    with ThreadPoolExecutor(2) as pool:
        assert all(
            r["status"] == "done"
            for r in pool.map(
                lambda _: resume_workflow(
                    runs,
                    rid,
                    repo,
                    fixture_config(repo, proposal, revised_scope="Domestic shipped orders"),
                    2,
                    decision,
                ),
                range(2),
            )
        )
    assert RunStore(runs).decision(rid, "reuse_decision") == decision

    def query(*args):
        assert main(["kb", *args, "--kb-dir", str(kb)]) == 0
        return json.loads(capsys.readouterr().out)

    assert len(query("search")["results"]) == 4
    assert query("get", "kb-0004", "--with-snippet")["snippet"].startswith("def refund")
    assert (
        len(
            query("search", "--lang", "python", "--code-kind", "algorithm", "--license-ok", "MIT")[
                "results"
            ]
        )
        == 1
    )
    assert query("get", "kb-0001")["scope"] == "Domestic shipped orders"
    assert query("search", "--kind", "algorithm")["results"][0]["id"] == "kb-0003"
    assert query("check", "kb-0001", "--repo", str(repo))["source_changed"] is False
    (repo / "README.md").write_text("# Cache lifetime\nSee the new implementation.\n")
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qam",
            "update contract",
        ],
        check=True,
    )
    commit2 = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    assert query("check", "kb-0001", "--repo", str(repo))["source_changed"]
    second = {**proposal, "commit": commit2, "previous": rid, "items": proposal["items"][1:]}
    second_id = begin(repo, runs, second)
    competing = begin(repo, runs, second)
    resume_workflow(runs, second_id, None, None, 2, decide(second, second_id))
    with pytest.raises(RunStoreError):
        resume_workflow(runs, competing, None, None, 2, decide(second, competing))
    (kb / "index.sqlite").unlink()
    assert query("rebuild") == {"versions": 2}
    assert (
        len(query("search")["results"]) == 3
        and query("get", "kb-0001", "--version", rid)["commit"] == commit
    )
    assert query("search", "--kind", "specification")["results"] == []


@pytest.mark.parametrize(
    ("path", "symbol", "first", "last"),
    [("orders.go", "Refund", 4, 7), ("Orders.java", "refund", 3, 5)],
)
def test_missing_native_tool_retains_only_file_evidence(
    tmp_path, monkeypatch, path, symbol, first, last
):
    import shutil

    repo = tmp_path / "repo"
    commit = fixture_repository(repo, fixture="m3")
    proposal = example("knowledge")
    row = proposal["items"][-1]
    row["evidence"][0]["span"].update(path=path, symbol=symbol, start_line=first, end_line=last)
    proposal["items"] = [row]

    # Replay only the file-level claim: no model response endorses a parser-less symbol.
    expected = copy.deepcopy(proposal)
    degraded = expected["items"][0]
    del degraded["code"], degraded["evidence"][0]["span"]["symbol"]
    config = fixture_config(repo, expected)
    which = shutil.which
    monkeypatch.setattr(
        shutil,
        "which",
        lambda exe, *a, **kw: None if exe in {"go", "java", "javac"} else which(exe, *a, **kw),
    )
    runs = tmp_path / "runs"
    result = start_workflow(
        repo, runs, "learn", commit, config, 2, stage="store_to_kb", knowledge=proposal
    )
    assert result["pending_interrupt"] == "int-002"
    rid = result["run_id"]
    store = RunStore(runs)
    warnings = [event["payload"] for event in store.events(rid) if event["type"] == "warning"]
    assert any(
        w["code"] == "W_PARTIAL_BUILD"
        and path in w["message"]
        and "install" in w["message"].lower()
        for w in warnings
    )
    review = store.artifact(rid, "knowledge_review")
    assert not review.get("slices")
    assert review["blobs"][path]
    assert review["proposal"]["items"][0]["evidence"] == degraded["evidence"]

    assert resume_workflow(runs, rid, None, None, 2, decide(expected, rid))["status"] == "done"
    published = tmp_path / "kb" / rid
    (record,) = json.loads((published / "knowledge_release.json").read_text())["entries"]
    assert record["claim"]["evidence"] == degraded["evidence"]
    assert "code" not in record["claim"] and "entry" not in record
    assert not list(published.rglob("snippet*"))


def test_bad_coordinates_cannot_enter_review(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, fixture="m3")
    proposal = example("knowledge")
    proposal["items"][0]["evidence"][0]["span"]["end_line"] = 9000
    with pytest.raises(RunStoreError):
        begin(repo, tmp_path / "runs", proposal)

    span = proposal["items"][0]["evidence"][0]["span"]
    span.update(path="absent.md", start_line=1, end_line=1)
    with pytest.raises(RunStoreError, match="no such text range") as absent:
        checked_knowledge_blobs(repo, proposal)
    assert absent.value.code == "E_SCHEMA_INVALID"

    span["path"] = "README.md"
    (repo / "README.md").write_bytes(b"x" * (2 * 1024**2) + b"\n")
    git = [
        "git",
        "-C",
        str(repo),
        "-c",
        "user.name=fixture",
        "-c",
        "user.email=test@example.invalid",
    ]
    subprocess.run([*git, "commit", "-qam", "oversized citation"], check=True)
    proposal["commit"] = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    assert cited_blobs(repo, proposal["commit"], {"README.md"}) == {}
    with pytest.raises(ScanError, match="2 MiB") as oversized:
        checked_knowledge_blobs(repo, proposal)
    assert oversized.value.code == "E_BUDGET_EXCEEDED"


def test_new_schemas_and_semantics():
    validator = ContractValidator.bundled()
    for name in ("findings", "knowledge", "knowledge_review", "kb_entry"):
        assert not validator.validate(name, example(name))
    for change in (
        {"schema_version": "1.1"},
        {"schema_version": "1.0"},
        {"evidence": []},
        {"code_kind": "unknown"},
    ):
        assert validator.validate("kb_entry", {**example("kb_entry"), **change})
    doc = example("knowledge")
    for fault in ("path", "reverse", "duplicate", "type", "scope", "evidence"):
        bad = copy.deepcopy(doc)
        row = bad["items"][0]
        if fault == "path":
            row["evidence"][0]["span"]["path"] = "a/../b"
        if fault == "reverse":
            row["evidence"][0]["span"].update(start_line=2, end_line=1)
        if fault == "duplicate":
            bad["items"].append(row)
        if fault == "type":
            row["kind"] = "unknown"
        if fault == "scope":
            row["scope"] = ""
        if fault == "evidence":
            row["evidence"] = []
        assert validator.validate("knowledge", bad)


def test_two_distinct_interrupts_in_a_full_run(tmp_path):
    from core.llm.gateway import Endpoint
    from eval.m2_replay import CONFIG

    repo = tmp_path / "repo"
    commit = fixture_repository(repo)
    runs = tmp_path / "runs"
    proposal = example("knowledge")
    row = proposal["items"][0]
    row["scope"] = "Synthetic fixture cache"
    row["statement"] = "Cache retains the value within the same instance."
    proposal.update(commit=commit, repository="fixtures/cache", items=[row])
    config = json.loads(CONFIG.read_text())
    first = config["participants"][0]
    cfg = fixture_config(
        repo,
        proposal,
        endpoint=Endpoint(first["family"], first["model"], first["url"], config["output_tokens"]),
    )
    config["responses"].update(cfg["responses"])
    result = start_workflow(repo, runs, "learn", commit, config, 2, knowledge=proposal)
    assert result["pending_interrupt"] == "int-001"
    rid = result["run_id"]
    loop_decision = decide(proposal, rid)
    loop_decision.update(
        interrupt_id="int-001",
        decisions=[
            {"item_id": "L001", "action": "accept"},
            {"item_id": "L002", "action": "reject"},
        ],
    )
    assert (
        resume_workflow(runs, rid, repo, config, 2, loop_decision)["pending_interrupt"] == "int-002"
    )
    assert (
        resume_workflow(runs, rid, None, None, 2, loop_decision)["pending_interrupt"] == "int-002"
    )
    reuse = decide(proposal, rid)
    assert resume_workflow(runs, rid, None, None, 2, reuse)["status"] == "done"
    store = RunStore(runs)
    assert store.decision(rid) == loop_decision and store.decision(rid, "reuse_decision") == reuse
    assert [e["payload"]["interrupt_id"] for e in store.events(rid) if e["type"] == "resumed"] == [
        "int-001",
        "int-002",
    ]


def test_unverified_claim_cannot_be_published_and_rejected_slice_stays_private(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, fixture="m3")
    runs = tmp_path / "runs"
    proposal = example("knowledge")
    proposal["items"] = proposal["items"][-1:]
    config = fixture_config(repo, proposal)
    reply = next(
        r for r in config["responses"].values() if "verdict" in r["output"][0]["content"][0]["text"]
    )
    reply["output"][0]["content"][0]["text"] = json.dumps(
        {"verdict": "fail", "counter": ["S1"], "support": []}
    )
    rid = start_workflow(
        repo, runs, "learn", proposal["commit"], config, 2, stage="store_to_kb", knowledge=proposal
    )["run_id"]
    decision = decide(proposal, rid)
    with pytest.raises(RunStoreError):
        resume_workflow(runs, rid, None, None, 2, decision)
    assert RunStore(runs).manifest(rid)["status"] == "paused"
    decision["decisions"][0]["action"] = "reject"
    resume_workflow(runs, rid, None, None, 2, decision)
    version = tmp_path / "kb" / rid
    assert [p.name for p in version.iterdir()] == ["knowledge_release.json"]
    assert json.loads((version / "knowledge_release.json").read_text())["entries"] == []


def test_retry_after_version_installed_before_index(tmp_path, monkeypatch):
    from orchestration.knowledge import KnowledgeStore

    repo = tmp_path / "repo"
    fixture_repository(repo, fixture="m3")
    runs = tmp_path / "runs"
    proposal = example("knowledge")
    rid = begin(repo, runs, proposal)
    decision = decide(proposal, rid)

    def fail(*args):
        raise OSError("injected index write failure")

    with monkeypatch.context() as m:
        m.setattr(KnowledgeStore, "_index", fail)
        with pytest.raises(RunStoreError) as failed:
            resume_workflow(runs, rid, None, None, 2, decision)
        assert failed.value.retryable
    assert resume_workflow(runs, rid, None, None, 2, decision)["status"] == "done"
    assert len(list((tmp_path / "kb").glob("run-*"))) == 1
    assert sum(e["type"] == "resumed" for e in RunStore(runs).events(rid)) == 1
