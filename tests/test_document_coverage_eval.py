"""ISS-053: distinguish heading inventory, supplied text, and replayed citations."""

import json
from pathlib import Path

import pytest

from core.source_index import build_structure
from eval.m2_replay import ROOT, fixture_repository
from eval.m3_replay import fixture_config
from orchestration.knowledge_model import packages
from orchestration.run_store import RunStore
from orchestration.scan import cited_blobs
from orchestration.workflow import start_workflow


@pytest.mark.parametrize("end_line", [2, 5], ids=["prefix-only", "whole-document"])
def test_builtin_knowledge_document_scope(tmp_path: Path, end_line: int) -> None:
    repo, runs = tmp_path / "repo", tmp_path / "runs"
    commit = fixture_repository(repo, fixture="document-coverage")
    path = "README.md"
    blobs = cited_blobs(repo, commit, {path})
    graph = build_structure(commit, blobs.items())
    sections = [
        (n["name"], n["span"]["start_line"], n["span"]["end_line"])
        for n in graph["nodes"]
        if n["kind"] == "section"
    ]
    assert sections == [("Replication", 1, 3), ("UDP authentication", 4, 5)]

    proposal = json.loads((ROOT / "examples/knowledge.example.json").read_text())
    row = proposal["items"][0]
    proposal.update(repository="fixtures/document-coverage", commit=commit, items=[row])
    row.update(statement="The sender copies records in one direction.", scope="Fixture sender")
    row["topics"] = ["replication"]
    row["evidence"][0]["span"]["end_line"] = end_line
    ((data, _),) = packages(repo, proposal)
    (source,) = data["evidence"]
    assert source["text"].splitlines() == blobs[path].decode().splitlines()[:end_line]

    result = start_workflow(
        repo,
        runs,
        "learn",
        commit,
        fixture_config(repo, proposal),
        2,
        stage="store_to_kb",
        knowledge=proposal,
    )
    assert result["pending_interrupt"] == "int-002"
    store = RunStore(runs)
    review = store.artifact(result["run_id"], "knowledge_review")
    opinion = review["assessment"]["opinions"][row["id"]]
    assert [c["prompt"] for c in review["assessment"]["calls"]] == [
        "knowledge-1.0",
        "knowledge_verifier-1.0",
    ]
    assert opinion["extraction"]["support"] == opinion["verification"]["support"] == ["S1"]
    span = opinion["sources"]["S1"]["span"]
    assert span == {"path": path, "start_line": 1, "end_line": end_line}
    intersecting = [
        title for title, a, b in sections if a <= span["end_line"] and b >= span["start_line"]
    ]
    assert intersecting == (
        ["Replication"] if end_line == 2 else ["Replication", "UDP authentication"]
    )
    assert review["proposal"]["items"][0]["statement"] == row["statement"]
    if end_line == 2:
        assert "UDP authentication" not in json.dumps(review)
    assert path in review["blobs"]
    assert not [e for e in store.events(result["run_id"]) if e["type"] == "warning"]
