import json
from pathlib import Path

import pytest

from core.structure import StructureError, to_graph
from core.validation import ContractValidator

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/structure.example.json"


@pytest.fixture(scope="module")
def contracts() -> ContractValidator:
    return ContractValidator.bundled()


@pytest.fixture()
def document():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def test_parallel_calls_and_containment_keep_separate_evidence(document, contracts):
    second_call = dict(
        document["edges"][2], span={"path": "retry.py", "start_line": 2, "end_line": 2}
    )
    document["edges"].append(second_call)
    graph = to_graph(document, contracts)
    assert graph.number_of_nodes() == 4
    between = list(graph["mod"]["fn"].values())
    assert [edge["kind"] for edge in between] == ["contains", "calls", "calls"]
    assert [edge["span"]["start_line"] for edge in between] == [3, 7, 2]
    graph.nodes["fn"]["span"]["start_line"] = 1
    assert document["nodes"][1]["span"]["start_line"] == 3
    assert graph.graph["warnings"] == document["warnings"]


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("schema_version",), "1.1"),
        (("commit",), "0" * 39),
        (("commit",), "Z" * 40),
        (("producer", "name"), ""),
        (("producer", "version"), " "),
        (("producer", "model"), "inference-engine"),
        (("nodes", 0, "kind"), "made_up"),
        (("nodes", 0, "name"), ""),
        (("nodes", 0, "id"), " "),
        (("nodes", 1, "id"), "mod"),
        (("nodes", 0, "span", "end_line"), 0),
        (("nodes", 0, "span", "start_line"), 10),
        (("nodes", 0, "span", "path"), "./main.py"),
        (("edges", 0, "kind"), "made_up"),
        (("edges", 0, "source"), "unknown"),
        (("edges", 0, "target"), "unknown"),
        (("edges", 0, "target"), "mod"),
        (("edges", 0, "confidence"), "certain"),
        (("edges", 0, "span", "path"), "/absolute"),
        (("edges", 0, "span", "path"), "src//main.py"),
        (("edges", 0, "span", "start_line"), 9),
        (("warnings", 0, "path"), "../main.py"),
        (("warnings", 0, "path"), "src/./main.py"),
        (("warnings", 0, "reason"), " "),
    ],
)
def test_invalid_graph(document, contracts, path, value):
    current = document
    for segment in path[:-1]:
        current = current[segment]
    current[path[-1]] = value
    assert contracts.validate("structure", document)
    with pytest.raises(StructureError):
        to_graph(document, contracts)


@pytest.mark.parametrize("collection", ["edges", "warnings"])
def test_repeated_relationship_or_warning_rejected(document, contracts, collection):
    document[collection].append(document[collection][0].copy())
    assert contracts.validate("structure", document)


def test_recursive_calls_allowed_but_recursive_containment_rejected(document, contracts):
    edge = dict(document["edges"][2], source="fn", target="fn")
    document["edges"].append(edge)
    assert not contracts.validate("structure", document)
    document["edges"].append(dict(document["edges"][0], source="fn", target="mod"))
    assert contracts.validate("structure", document)


@pytest.mark.parametrize("extra", [True, False])
@pytest.mark.parametrize(
    "location",
    [(), ("producer",), ("nodes", 0), ("edges", 0), ("warnings", 0), ("nodes", 0, "span")],
)
def test_strict_contract_objects(document, contracts, location, extra):
    current = document
    for segment in location:
        current = current[segment]
    if extra:
        current["unexpected"] = 1
    else:
        current.pop(next(iter(current)))
    assert contracts.validate("structure", document)
