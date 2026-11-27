import json
from operator import add
from typing import Annotated, TypedDict

import pytest
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from core.diagram import diagram_sources
from core.references import citation_errors, line_count
from eval.m2_replay import ROOT
from orchestration.review import reviewed_report


@pytest.mark.parametrize(
    ("blob", "expected"), [(b"", 0), (b"a", 1), (b"a\n", 1), (b"a\r\nb", 2), (b"a\0b", 0)]
)
def test_physical_line_count(blob, expected):
    assert line_count(blob) == expected


@pytest.mark.parametrize(
    "fault", ["escape", "missing", "inverted", "end", "commit", "delay", "element", "no_span"]
)
def test_reject_unresolvable_citations(fault):
    loop = json.loads((ROOT / "examples/loops.example.json").read_text())["loops"][0]
    path = "pkg/cb/breaker.go"
    commit = "a" * 40
    assert not citation_errors(loop, commit, {path: 100})
    record = loop["links"][0]["evidence"][0]
    if fault == "escape":
        record["span"]["path"] = "../" + path
    if fault == "missing":
        record["span"]["path"] = "other"
    if fault == "inverted":
        record["span"]["start_line"] = 50
    if fault == "end":
        record["span"]["end_line"] = 101
    if fault == "commit":
        record["commit"] = "b" * 40
    if fault == "delay":
        loop["delays"][0]["evidence"][0]["span"]["path"] = "elsewhere"
    if fault == "element":
        loop["elements"][0]["spans"][0]["path"] = "./" + path
    if fault == "no_span":
        record.pop("span")
    assert citation_errors(loop, commit, {path: 100})


def test_diagram_names_are_data_and_deferred_loops_are_omitted():
    report = json.loads((ROOT / "examples/loops.example.json").read_text())
    dec = json.loads((ROOT / "examples/decision.example.json").read_text())
    dec["decisions"][0].update(
        action="edit", edits={"name": 'x"]\nend\nclick 42', "polarities": {"K1": "-"}}
    )
    dec["decisions"][1].update(action="defer")
    dec["decisions"][1].pop("edits")
    model = reviewed_report(report, dec, ["L001", "L002"])
    mermaid, dot = diagram_sources(model)
    assert model["loops"][0]["type"] == "R" and "verification" not in model["loops"][0]
    assert "L002" not in mermaid + dot
    assert "\nclick" not in mermaid + dot and mermaid.count(" -->|-| ") == 2


class BranchState(TypedDict):
    paths: Annotated[list[str], add]


def test_langgraph_send_fans_out_artifact_pointers():
    builder = StateGraph(BranchState)
    builder.add_node("inspect", lambda state: {"paths": [state["path"]]})
    builder.add_conditional_edges(
        START, lambda state: [Send("inspect", {"path": p}) for p in ("a.json", "b.json")]
    )
    builder.add_edge("inspect", END)
    assert sorted(builder.compile().invoke({"paths": []})["paths"]) == ["a.json", "b.json"]


def test_gateway_retries_malformed_transport_json_and_rejects_duplicate_fields():
    from core.llm.gateway import Endpoint, ModelError, infer

    calls = []

    def request(key, body):
        calls.append(key)
        if len(calls) == 1:
            raise ModelError("E_LLM_OUTPUT_INVALID", "Malformed JSON.", retryable=False)
        return {
            "choices": [{"finish_reason": "stop", "message": {"content": '{"ok":false,"ok":true}'}}]
        }

    with pytest.raises(ModelError, match="structured model output"):
        infer(
            Endpoint("local", "fixture", "http://localhost", 10),
            "v1",
            "JSON",
            {},
            {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
            lambda value: True,
            lookup=lambda _: None,
            save=lambda *args: None,
            request=request,
            attempts=2,
        )
    assert len(calls) == 2


@pytest.mark.parametrize(
    "url",
    [
        "https://[broken",
        "https://api.example.invalid:99999",
        "https://user:key@api.example.invalid/v1",
        "http://example.invalid/chat",
    ],
)
def test_invalid_endpoint_is_a_typed_configuration_error(url):
    from core.llm.gateway import ModelError
    from orchestration.models import check_config

    config = json.loads((ROOT / "examples/model_config.example.json").read_text())
    config["participants"][0]["url"] = url
    with pytest.raises(ModelError) as caught:
        check_config(config)
    assert caught.value.code == "E_SCHEMA_INVALID"


def test_literal_secret_is_refused_before_delivery():
    import sqlite3

    from core.llm.gateway import ModelError
    from orchestration.models import Gateway

    config = json.loads((ROOT / "examples/model_config.example.json").read_text())
    data = {"commit": "a" * 40, "evidence": [{"text": "contact private.person@example.invalid"}]}
    with sqlite3.connect(":memory:") as conn, pytest.raises(ModelError, match="sensitive"):
        Gateway(config, conn).call("verifier", config["participants"][0], data, {}, {})


def test_cache_hit_and_approved_live_transport(monkeypatch):
    import sqlite3

    from core.llm.gateway import digest
    from orchestration.models import Gateway

    config = json.loads((ROOT / "examples/model_config.example.json").read_text())
    primary = config["participants"][0]
    package = {
        "commit": "a" * 40,
        "evidence": [
            {
                "id": "S1",
                "span": {"path": "f.py", "start_line": 1, "end_line": 1},
                "text": "return value",
            }
        ],
    }
    primary.update(
        allowed_commits=[package["commit"]],
        approved_inputs=[digest([package["commit"], package["evidence"]])],
    )
    config.update(mode="live", max_calls=1)
    content = {
        "verdict": "pass",
        "checks": {k: ["S1"] for k in ("sensing", "actuation", "decision", "closes_on_source")},
        "counterevidence": [],
    }
    deliveries = []

    def post(endpoint, body):
        deliveries.append(body)
        return {
            "choices": [{"message": {"content": json.dumps(content)}, "finish_reason": "stop"}],
            "usage": {"total_tokens": 124},
        }

    monkeypatch.setattr("orchestration.models._post", post)
    with sqlite3.connect(":memory:") as db:
        gateway = Gateway(config, db)
        for _ in range(2):
            assert gateway.call("verifier", primary, package, {}, {"S1": {}}) == content
        assert len(deliveries) == 1 and gateway.calls()[0]["total_tokens"] == 124
        assert "return value" not in json.dumps(gateway.calls())
