import json
from pathlib import Path

import pytest

from core.evidence_lookup import EvidenceLookupError, lookup_evidence
from core.validation import ContractValidator
from eval.lookup import main

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "structure.example.json"


@pytest.fixture(scope="module")
def contracts():
    return ContractValidator.bundled()


@pytest.fixture
def structure():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def test_combines_source_and_document_in_commit_order(structure, contracts):
    filters = {"symbol": "Del", "title": "POLICY"}
    result = lookup_evidence(structure, contracts, **filters)
    assert result["commit"] == structure["commit"]
    assert [n["name"] for n in result["results"]] == ["Retry policy", "delay"]
    assert [n["span"] for n in result["results"]] == [
        {"path": "docs/retry.md", "start_line": 1, "end_line": 5},
        {"path": "retry.py", "start_line": 3, "end_line": 6},
    ]
    assert result["total"] == 2
    structure["nodes"].reverse()
    assert lookup_evidence(structure, contracts, **filters) == result
    truncated = lookup_evidence(structure, contracts, limit=1, **filters)
    assert truncated["total"] == 2 and truncated["results"] == result["results"][:1]


def test_scope_requires_a_segment_boundary(structure, contracts):
    assert lookup_evidence(structure, contracts, path="doc")["total"] == 0
    for path in ("docs", "docs/retry.md"):
        result = lookup_evidence(structure, contracts, path=path, title="retry", symbol="delay")
        assert [n["kind"] for n in result["results"]] == ["section"]
        assert result["warning_count"] == 0
    assert lookup_evidence(structure, contracts, path="docs")["total"] == 2


def test_unindexed_file_warning_survives_empty_result(structure, contracts):
    result = lookup_evidence(structure, contracts, path="plugin.py", symbol="missing")
    assert result["total"] == 0 and result["results"] == []
    assert result["warning_count"] == 1
    assert result["coverage_warnings"] == structure["warnings"]


@pytest.mark.parametrize(
    "filters",
    [
        {"path": "."},
        {"path": "a/../b"},
        {"path": "/a"},
        {"path": "a//b"},
        {"path": ""},
        {"symbol": ""},
        {"title": " "},
        {"limit": 0},
        {"limit": True},
    ],
)
def test_invalid_query_rejected(contracts, structure, filters):
    with pytest.raises(EvidenceLookupError):
        lookup_evidence(structure, contracts, **filters)


def test_contract_checked_before_lookup(contracts, structure):
    structure["edges"][0]["target"] = "no-such-node"
    with pytest.raises(EvidenceLookupError):
        lookup_evidence(structure, contracts, title="irrelevant")


def test_saved_graph_cli(capsys, tmp_path):
    assert main([str(EXAMPLE), "--symbol", "delay", "--title", "retry"]) == 0
    assert json.loads(capsys.readouterr().out)["total"] == 2
    link = tmp_path / "structure.json"
    link.symlink_to(EXAMPLE)
    assert main([str(link)]) == 30
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "E_SCHEMA_INVALID"
