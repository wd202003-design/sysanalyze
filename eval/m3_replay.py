"""Build a synthetic one-model replay from independently specified fixture responses."""

import json
from importlib.resources import files
from pathlib import Path
from typing import Any

from core.llm.assessment import response_schema
from core.llm.gateway import Endpoint, digest, wire_request
from orchestration.knowledge_model import packages

type Document = dict[str, Any]


def fixture_config(
    repo: Path,
    proposal: Document,
    *,
    revised_scope: str | None = None,
    endpoint: Endpoint | None = None,
) -> Document:
    """Only for synthetic tests. The supplied fixture describes the expected canned answers."""
    endpoint = endpoint or Endpoint(
        "gpt", "synthetic-review-v1", "https://example.invalid/v1/responses", 512
    )
    responses = {}
    for row, (data, refs) in zip(proposal["items"], packages(repo, proposal), strict=True):
        support = [f"S{i + 1}" for i in range(len(row["evidence"]))]
        counter = [f"S{i + 1}" for i in range(len(support), len(refs))]
        claim = {
            **{k: row[k] for k in ("statement", "scope", "exceptions")},
            "code_kind": row.get("code", {}).get("code_kind"),
            "support": support,
            "counter": counter,
        }
        check = {"verdict": "pass", "support": support, "counter": counter}
        cases = [
            ("knowledge", data, claim),
            ("knowledge_verifier", {**data, "claim": claim}, check),
        ]
        if revised_scope:
            cases.append(
                ("knowledge_verifier", {**data, "claim": {**claim, "scope": revised_scope}}, check)
            )
        for task, payload, answer in cases:
            prompt = files("core.llm").joinpath("prompts", f"{task}-1.0.txt").read_text()
            key = digest(
                [
                    endpoint.family,
                    endpoint.model,
                    endpoint.url,
                    task + "-1.0",
                    wire_request(endpoint, prompt, payload),
                    response_schema(task, {}, list(refs)),
                ]
            )
            responses[key] = {
                "status": "completed",
                "usage": {"total_tokens": 32},
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": json.dumps(answer)}],
                    }
                ],
            }
    return {
        "schema_version": "1.0",
        "mode": "replay",
        "participants": [
            {
                "family": endpoint.family,
                "url": endpoint.url,
                "model": endpoint.model,
                "allowed_commits": [],
                "approved_inputs": [],
            }
        ],
        "max_calls": 100,
        "token_budget": 1000000,
        "output_tokens": 512,
        "responses": responses,
    }


def exercise(root: Path) -> Document:
    """Publish two adjacent synthetic revisions through both model calls and human test decisions."""
    import os
    import subprocess

    from eval.m2_replay import ROOT, fixture_repository
    from orchestration.knowledge import KnowledgeStore
    from orchestration.run_store import RunStore
    from orchestration.workflow import resume_workflow, start_workflow

    repo = root / "repo"
    runs = root / "runs"
    commit = fixture_repository(repo, fixture="m3")
    proposal = json.loads((ROOT / "examples/knowledge.example.json").read_text())
    assert commit == proposal["commit"]
    for path, spans in [
        (
            "orders.go",
            [
                (4, 7, "Refund", "business"),
                (9, 12, "Maximum", "algorithm"),
                (14, 16, "Dispatch", "framework"),
            ],
        ),
        (
            "Orders.java",
            [
                (3, 5, "refund", "business"),
                (6, 8, "maximum", "algorithm"),
                (9, 11, "dispatch", "framework"),
            ],
        ),
        ("orders.ts", [(2, 4, "refund", "business")]),
    ]:
        for first, last, symbol, kind in spans:
            statement = {
                "business": "Shipped orders receive a zero refund.",
                "algorithm": "Return the greater of two input values.",
                "framework": "Invoke the handler registered for the event key.",
            }[kind]
            proposal["items"].append(
                {
                    "id": f"kb-{len(proposal['items']) + 1:04d}",
                    "kind": "architecture" if kind == "framework" else kind,
                    "statement": statement,
                    "scope": "Fixture order service",
                    "exceptions": [],
                    "topics": ["orders"],
                    "confidence": "low",
                    "counterevidence": [],
                    "code": {
                        "citation": 0,
                        "code_kind": kind,
                        "role": "other",
                        "reuse_level": "copy",
                        "patterns": [],
                    },
                    "evidence": [
                        {
                            "kind": "code",
                            "span": {
                                "path": path,
                                "start_line": first,
                                "end_line": last,
                                "symbol": symbol,
                            },
                            "note": "Synthetic source declaration.",
                        }
                    ],
                }
            )
    kb = KnowledgeStore(root / "kb")

    def search(**kwargs: Any) -> Document:
        return kb.query(
            **{
                "repository": None,
                "version": None,
                "identifier": None,
                "kind": None,
                "text": None,
                "limit": 100,
                **kwargs,
            }
        )

    def run(doc: Document, fixture: str) -> tuple[str, Document]:
        config = json.loads((ROOT / "eval/fixtures/m3" / fixture).read_text())
        result = start_workflow(repo, runs, "learn", doc["commit"], config, 2, knowledge=doc)
        assert result["pending_interrupt"] == "int-002"
        rid = result["run_id"]
        decision = {
            "schema_version": "1.0",
            "run_id": rid,
            "interrupt_id": "int-002",
            "decided_by": "synthetic-test",
            "decided_at": "2026-11-20T00:10:00Z",
            "decisions": [
                {
                    "item_id": row["id"],
                    "action": "reject"
                    if fixture == "second-replay.json" and row["id"] == "kb-0001"
                    else "accept",
                }
                for row in doc["items"]
            ],
        }
        assert resume_workflow(runs, rid, None, None, 2, decision)["status"] == "done"
        return rid, RunStore(runs).artifact(rid, "knowledge_review")

    rid, batch = run(proposal, "first-replay.json")
    entries = search()["results"]
    assert len(entries) == 11
    slices = [r for r in entries if "code_entry" in r]
    assert len(slices) == 10
    for row in slices:
        expected = next(i for i in proposal["items"] if i["id"] == row["id"])
        selected = search(identifier=row["id"], with_snippet=True)
        assert selected["snippet"] in (repo / expected["evidence"][0]["span"]["path"]).read_text()
        assert row["code_entry"]["code_kind"] == expected["code"]["code_kind"]
        assert kb.check(row, repo)["license_ok"] and row["references"] is not None
    (repo / "README.md").write_text(
        "# Refund eligibility\nShipped orders require a manual review.\n"
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "--no-gpg-sign",
            "-qam",
            "Change documented refund policy",
        ],
        check=True,
        env={
            **os.environ,
            "GIT_AUTHOR_DATE": "2026-11-20T00:20:00Z",
            "GIT_COMMITTER_DATE": "2026-11-20T00:20:00Z",
        },
    )
    second = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    assert kb.check(search(identifier="kb-0001"), repo)["source_changed"]
    rid2, batch2 = run({**proposal, "commit": second, "previous": rid}, "second-replay.json")
    assert {r["id"] for r in search()["results"]} == {r["id"] for r in slices}
    assert search(identifier="kb-0001", version=rid)["commit"] == commit
    positives = {r["id"] for r in slices}
    predictions = {k for k, v in batch2["assessment"]["opinions"].items() if v["eligible"]}
    tp = len(positives & predictions)
    return {
        "second_verification": {
            "tp": tp,
            "fp": len(predictions - positives),
            "fn": len(positives - predictions),
            "tn": int("kb-0001" not in predictions),
        },
        "corpus": "synthetic-orders",
        "commits": [commit, second],
        "runs": [rid, rid2],
        "knowledge_kinds": sorted({r["kind"] for r in entries}),
        "slices_checked": len(slices),
        "classifications_matched": len(slices),
        "license_checks_passed": len(slices),
        "languages": sorted({r["code_entry"]["language"] for r in slices}),
        "reference_checks": sum(
            len(r["evidence"]) + len(r["counterevidence"])
            for r in [*proposal["items"], *proposal["items"]]
        ),
        "replay_calls": [len(b["assessment"]["calls"]) for b in (batch, batch2)],
        "stale_excluded": 1,
        "unchanged_retained": len(slices),
        "prior_versions_read": 1,
        "human_accuracy": None,
        "human_minutes_saved": None,
    }


if __name__ == "__main__":
    import argparse
    from tempfile import TemporaryDirectory

    parser = argparse.ArgumentParser()
    parser.add_argument("--work-dir", type=Path)
    arguments = parser.parse_args()
    if arguments.work_dir:
        arguments.work_dir.mkdir(exist_ok=False, parents=True)
        print(json.dumps(exercise(arguments.work_dir)))
    else:
        with TemporaryDirectory() as temporary:
            print(json.dumps(exercise(Path(temporary))))
