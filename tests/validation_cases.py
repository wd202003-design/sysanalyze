"""Contract regressions also exercised by the standalone example validator."""

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.validation import ContractValidator


def negative_cases(contracts: ContractValidator, examples: Path) -> list[tuple[str, bool]]:
    def example(name: str) -> dict[str, Any]:
        value: dict[str, Any] = json.loads(
            (examples / f"{name}.example.json").read_text(encoding="utf-8")
        )
        return value

    loops = example("loops")
    kb = example("kb_entry")
    dec = example("decision")
    structure = example("structure")
    results: list[tuple[str, bool]] = []

    def reject(
        name: str, kind: str, base: dict[str, Any], mutate: Callable[[dict[str, Any]], object]
    ) -> None:
        document = copy.deepcopy(base)
        mutate(document)
        results.append((name, bool(contracts.validate(kind, document))))

    config = example("model_config")
    for field, value in [
        ("participants", []),
        ("mode", "auto"),
        ("token_budget", 0),
        ("output_tokens", 0),
        ("max_calls", -1),
        ("schema_version", "2.0"),
    ]:
        reject(
            f"invalid model config {field}",
            "model_config",
            config,
            lambda d: d.update({field: value}),
        )
    reject(
        "raw credential field",
        "model_config",
        config,
        lambda d: d["participants"][0].update(api_key="placeholder"),
    )
    reject(
        "short approval hash",
        "model_config",
        config,
        lambda d: d["participants"][0].update(approved_inputs=["abc"]),
    )
    reject(
        "unknown provider",
        "model_config",
        config,
        lambda d: d["participants"][0].update(family="unknown"),
    )
    reject("invalid replay key", "model_config", config, lambda d: d.update(responses={"x": {}}))
    reject(
        "verification without commit",
        "verification",
        example("verification"),
        lambda d: d.pop("commit"),
    )
    reject(
        "verification missing participants",
        "verification",
        example("verification"),
        lambda d: d.update(rounds=[{}]),
    )
    reject(
        "empty frozen loop cases", "loop_gold", example("loop_gold"), lambda d: d.update(cases=[])
    )
    reject(
        "duplicate frozen case",
        "loop_gold",
        example("loop_gold"),
        lambda d: d["cases"].append(d["cases"][0]),
    )
    reject(
        "inverted frozen case",
        "loop_gold",
        example("loop_gold"),
        lambda d: d["cases"][0]["span"].update(end_line=1),
    )

    review = example("verification")
    reject(
        "unresolvable opinion citation",
        "verification",
        review,
        lambda d: d["rounds"][0]["opinions"][0]["checks"].update(sensing=["S999"]),
    )
    reject(
        "misreported participation",
        "verification",
        review,
        lambda d: d["rounds"][0].update(failed=1),
    )
    reject(
        "structure edge without a target node",
        "structure",
        structure,
        lambda d: d["edges"][0].update(target="missing"),
    )
    reject(
        "duplicate structure call site",
        "structure",
        structure,
        lambda d: d["edges"].append(d["edges"][-1].copy()),
    )
    reject(
        "structure evidence with inverted lines",
        "structure",
        structure,
        lambda d: d["nodes"][0]["span"].update(start_line=100),
    )
    reject(
        "verified loop without evidence", "loops", loops, lambda d: d["loops"][0].pop("evidence")
    )
    reject(
        "verified loop with failing check",
        "loops",
        loops,
        lambda d: d["loops"][0]["verification"]["checks"].update(closes_on_source=False),
    )
    reject(
        "code evidence without span",
        "loops",
        loops,
        lambda d: d["loops"][0]["links"][0]["evidence"][0].pop("span"),
    )
    reject(
        "speculative with high confidence",
        "loops",
        loops,
        lambda d: d["loops"][1].update(status="speculative", confidence="high"),
    )
    reject(
        "loop type contradicts polarity parity",
        "loops",
        loops,
        lambda d: d["loops"][0].update(type="R"),
    )
    reject(
        "link to unknown element",
        "loops",
        loops,
        lambda d: d["loops"][0]["links"][0].update(to="E9"),
    )
    reject("links not a single cycle", "loops", loops, lambda d: d["loops"][0]["links"].pop())
    reject(
        "archetype with unknown loop",
        "loops",
        loops,
        lambda d: d["archetypes"][0]["loops"].append("L999"),
    )
    reject(
        "copy-level kb entry not reviewed", "kb_entry", kb, lambda d: d.update(human_reviewed=False)
    )
    reject(
        "copy-level kb entry with unknown license",
        "kb_entry",
        kb,
        lambda d: d.update(license="UNKNOWN"),
    )
    reject(
        "unknown license but reuse=adapt",
        "kb_entry",
        kb,
        lambda d: d.update(license="NOASSERTION", reuse_level="adapt", human_reviewed=False),
    )
    reject("unknown code kind", "kb_entry", kb, lambda d: d.update(code_kind="controller"))
    reject(
        "version 1.0 entry with code kind", "kb_entry", kb, lambda d: d.update(schema_version="1.0")
    )
    reject("classified entry without evidence", "kb_entry", kb, lambda d: d.pop("evidence"))
    reject("classified entry with empty evidence", "kb_entry", kb, lambda d: d.update(evidence=[]))
    reject(
        "classified entry without code evidence",
        "kb_entry",
        kb,
        lambda d: d.update(evidence=[{"kind": "doc", "note": "Project overview"}]),
    )
    reject("bad ast_hash", "kb_entry", kb, lambda d: d.update(ast_hash="abc"))
    reject("path escapes root", "kb_entry", kb, lambda d: d.update(snippet_path="../etc/passwd"))
    reject("edit decision without edits", "decision", dec, lambda d: d["decisions"][1].pop("edits"))
    reject(
        "reversed domain sample evidence",
        "domain_sample",
        example("domain_sample"),
        lambda d: d["evidence"].update(end_line=d["evidence"]["start_line"] - 1),
    )

    events = [
        json.loads(line)
        for line in (examples / "events.example.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    reject("stage_started without stage", "events", events[1], lambda d: d.pop("stage"))
    reject("interrupt without options", "events", events[5], lambda d: d["payload"].pop("options"))
    reject("error with bad code", "events", events[7], lambda d: d["payload"].update(code="oops"))
    events[3]["seq"] = 9
    results.append(("non-contiguous seq", bool(contracts.validate_events(events))))
    claim = example("knowledge")
    review = example("knowledge_review")
    release = example("knowledge_release")
    reject(
        "obsolete knowledge code protocol", "kb_entry", kb, lambda d: d.update(schema_version="1.1")
    )
    reject(
        "non-SPDX code license", "kb_entry", kb, lambda d: d.update(license="made-up-permission")
    )
    reject(
        "code classification cites another source",
        "kb_entry",
        kb,
        lambda d: d["source"].update(path="another.go"),
    )
    reject(
        "claim without evidence", "knowledge", claim, lambda d: d["items"][0].update(evidence=[])
    )
    reject("duplicate claim IDs", "knowledge", claim, lambda d: d["items"].append(d["items"][0]))
    reject(
        "inverted knowledge citation",
        "knowledge",
        claim,
        lambda d: d["items"][0]["evidence"][0]["span"].update(end_line=1, start_line=2),
    )
    reject(
        "classification points past evidence",
        "knowledge",
        claim,
        lambda d: d["items"][1]["code"].update(citation=99),
    )
    reject("slice inventory mismatch", "knowledge_review", review, lambda d: d.pop("slices"))
    reject(
        "unresolved independent knowledge reference",
        "knowledge_review",
        review,
        lambda d: d["assessment"]["opinions"]["kb-0001"]["verification"].update(support=["S999"]),
    )
    reject(
        "missing reviewed source hash",
        "knowledge_review",
        review,
        lambda d: d["blobs"].pop("orders.py"),
    )
    reject(
        "unsupported published claim",
        "knowledge_release",
        release,
        lambda d: d["entries"][0]["assessment"]["verification"].update(verdict="fail"),
    )
    reject(
        "missing approved snippet digest",
        "knowledge_release",
        release,
        lambda d: d["entries"][1].pop("snippet_hash"),
    )
    reject(
        "score differs from its contributions",
        "keycode",
        example("keycode"),
        lambda d: d["symbols"][0].update(score=99),
    )
    reject(
        "finding lacks source evidence",
        "findings",
        example("findings"),
        lambda d: d["findings"][0].update(evidence=[]),
    )
    return results
