"""Build a bounded evidence package and bind structured opinions to deterministic facts."""

from copy import deepcopy
from typing import Any

from .gateway import Document

CHECKS = ("sensing", "decision", "actuation", "closes_on_source")
ROLES = ("sensor", "controller", "actuator", "plant", "stock", "delay", "boundary")


def _object(properties: Document) -> Document:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(properties),
        "properties": properties,
    }


def response_schema(task: str, loop: Document, ids: list[str]) -> Document:
    references = {"type": "array", "items": {"enum": ids}, "uniqueItems": True}
    if task in {"knowledge", "knowledge_verifier"}:
        anchors = {"support": references, "counter": references}
        if task == "knowledge_verifier":
            return _object({"verdict": {"enum": ["pass", "fail", "uncertain"]}, **anchors})
        return _object(
            {
                "statement": {"type": "string", "minLength": 1},
                "scope": {"type": "string", "minLength": 1},
                "exceptions": {"type": "array", "items": {"type": "string", "minLength": 1}},
                "code_kind": {"enum": [None, "framework", "algorithm", "business"]},
                **anchors,
            }
        )
    if task == "modeler":
        return _object(
            {
                "roles": _object({e["id"]: {"enum": list(ROLES)} for e in loop["elements"]}),
                "links": _object(
                    {
                        link["id"]: _object(
                            {"polarity": {"enum": ["+", "-"]}, "evidence": references}
                        )
                        for link in loop["links"]
                    }
                ),
            }
        )
    return _object(
        {
            "verdict": {"enum": ["pass", "fail", "uncertain"]},
            "checks": _object({key: references for key in CHECKS}),
            "counterevidence": references,
        }
    )


def evidence_package(
    loop: Document, blobs: dict[str, bytes], commit: str, context: list[Document] | None = None
) -> tuple[Document, Document]:
    """Number the rule's exact spans. Inputs are untrusted text, limited to cited physical lines."""
    evidence: Document = {}
    ids: dict[tuple[str, int, int], str] = {}
    entries: list[Document] = []
    lines: dict[str, list[bytes]] = {}

    def register(record: Document) -> str:
        span = record["span"]
        path, first, last = (span[key] for key in ("path", "start_line", "end_line"))
        location = (path, first, last)
        if location not in ids:
            identifier = f"S{len(ids) + 1}"
            ids[location] = identifier
            evidence[identifier] = record
            if path not in lines:
                lines[path] = blobs[path].split(b"\n")
            source = b"\n".join(lines[path][first - 1 : last]).decode("utf-8")
            entries.append({"id": identifier, "span": span, "text": source})
        return ids[location]

    links = [
        {
            "id": link["id"],
            "from": link["from"],
            "to": link["to"],
            "polarity": link["polarity"],
            "claim": link["mechanism"],
            "sources": list(dict.fromkeys(register(item) for item in link["evidence"])),
        }
        for link in loop["links"]
    ]
    for record in loop.get("evidence", []):
        register(record)
    for record in context or []:
        register(record)
    return {
        "commit": commit,
        "pattern": loop["pattern"],
        "elements": loop["elements"],
        "links": links,
        "evidence": entries,
    }, evidence


def apply_model(loop: Document, output: Document, evidence: Document) -> Document | None:
    result = deepcopy(loop)
    for element in result["elements"]:
        element["role"] = output["roles"][element["id"]]
    for link in result["links"]:
        change = output["links"][link["id"]]
        if not change["evidence"]:
            return None
        link.update(polarity=change["polarity"], evidence=[evidence[k] for k in change["evidence"]])
    result["type"] = "B" if sum(k["polarity"] == "-" for k in result["links"]) % 2 else "R"
    return result


def coherent_verdict(value: dict[str, Any]) -> bool:
    if value["verdict"] == "pass":
        return all(value["checks"].values()) and not value["counterevidence"]
    if value["verdict"] == "fail":
        return bool(value["counterevidence"]) or not all(value["checks"].values())
    return True
