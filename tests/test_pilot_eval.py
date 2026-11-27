import json
from copy import deepcopy
from pathlib import Path

import pytest

from core.validation import ContractValidator
from eval.evidence_recall import EvaluationInputError, main, score_evidence

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def contracts():
    return ContractValidator.bundled()


@pytest.fixture
def gold():
    return json.loads((ROOT / "examples/evidence_gold.example.json").read_text(encoding="utf-8"))


@pytest.fixture
def graph(gold):
    nodes = []
    for i, entry in enumerate(gold["expected"]):
        node = deepcopy(entry)
        node["id"] = f"n{i}"
        node["span"]["start_line"] -= 1
        nodes.append(node)
    return {
        "schema_version": "1.0",
        "commit": gold["commit"],
        "producer": {"name": "fictional", "version": "1"},
        "nodes": nodes,
        "edges": [],
        "warnings": [],
    }


def test_scores_anchors_using_name_kind_path_and_interval(graph, gold, contracts):
    report = score_evidence(graph, gold, contracts)
    assert report["coverage"]["source"] == {"expected": 1, "located": 1, "recall": 1}
    assert report["coverage"]["document"] == {"expected": 1, "located": 1, "recall": 1}
    assert report["missed"] == []
    assert report["commit"] == gold["commit"]
    assert report["review_ref"] == gold["review_ref"]
    assert report["manual_seconds"] == gold["manual_seconds"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("kind", "file"),
        ("name", "other"),
        ("path", "other.py"),
        ("start_line", 5),
        ("end_line", 4),
    ],
)
def test_file_or_partial_overlaps_do_not_earn_credit(graph, gold, contracts, field, value):
    node = graph["nodes"][0]
    target = node["span"] if field in {"path", "start_line", "end_line"} else node
    target[field] = value
    report = score_evidence(graph, gold, contracts)
    assert report["coverage"]["source"]["recall"] == 0
    assert report["missed"] == [gold["expected"][0]]


def test_one_sided_gold_has_no_score_for_absent_type(graph, gold, contracts):
    gold["expected"].pop()
    report = score_evidence(graph, gold, contracts)
    assert report["coverage"]["document"] == {"expected": 0, "located": 0, "recall": None}


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema_version", "1.1"),
        ("expected", []),
        ("commit", "a" * 39),
        ("question_id", "two words"),
        ("review_ref", " "),
        ("manual_seconds", 0),
        ("extra", "x"),
    ],
)
def test_gold_requires_version_review_and_anchors(graph, gold, contracts, field, value):
    gold[field] = value
    with pytest.raises(EvaluationInputError):
        score_evidence(graph, gold, contracts)


@pytest.mark.parametrize(
    "field,value",
    [
        ("path", "./src/a.py"),
        ("path", "../a.py"),
        ("path", "."),
        ("path", "a\0b.py"),
        ("path", "/a.py"),
        ("end_line", 2),
        ("start_line", 0),
        ("kind", "file"),
        ("name", ""),
        ("extra", "x"),
    ],
)
def test_gold_requires_canonical_evidence(contracts, gold, field, value):
    anchor = gold["expected"][0]
    target = anchor["span"] if field in {"path", "end_line", "start_line"} else anchor
    target[field] = value
    assert contracts.validate("evidence_gold", gold)


def test_commit_duplicate_and_malformed_graph_rejected(graph, gold, contracts):
    with pytest.raises(EvaluationInputError, match="different commits"):
        score_evidence(graph, dict(gold, commit="b" * 40), contracts)
    with pytest.raises(EvaluationInputError, match="duplicate"):
        score_evidence(graph, dict(gold, expected=gold["expected"] * 2), contracts)
    with pytest.raises(EvaluationInputError, match="structure"):
        score_evidence(dict(graph, edges=[{}]), gold, contracts)


def test_cli_reports_scores_and_invalid_file(tmp_path, graph, gold, capsys):
    structure = tmp_path / "structure.json"
    truth = tmp_path / "gold.json"
    structure.write_text(json.dumps(graph), encoding="utf-8")
    truth.write_text(json.dumps(gold), encoding="utf-8")
    assert main([str(structure), str(truth)]) == 0
    assert json.loads(capsys.readouterr().out)["coverage"]["source"]["recall"] == 1
    truth.write_text("not json", encoding="utf-8")
    assert main([str(structure), str(truth)]) == 30
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "E_SCHEMA_INVALID"
