"""Goal-specific conclusions derived from reviewed, cited loops in the current run."""

from typing import Any

type Document = dict[str, Any]

_SECTIONS = {
    "learn": "反馈机制与系统角色",
    "audit": "控制链与查证依据",
    "refactor": "反馈路径与变更影响",
}


def findings(report: Document, goal: str) -> Document:
    rows = []
    for loop in report["loops"]:
        if (
            loop.get("human_review", {}).get("decision") not in {"accept", "edit"}
            or loop["status"] in {"speculative", "rejected"}
            or not loop.get("evidence")
        ):
            continue
        if goal == "learn":
            detail = "；".join(f"{e['role']} · {e['name']}" for e in loop["elements"])
        elif goal == "audit":
            detail = "；".join(link["mechanism"] for link in loop["links"])
        else:
            detail = "；".join(
                f"{link['from']} → {link['to']} ({link['polarity']}) {link['mechanism']}"
                for link in loop["links"]
            )
        evidence = list(loop["evidence"])
        for link in loop["links"]:
            for citation in link.get("evidence", []):
                if citation not in evidence:
                    evidence.append(citation)
        rows.append(
            {
                "loop_id": loop["id"],
                "statement": loop.get("description") or loop["name"],
                "detail": detail,
                "evidence": evidence,
                "confidence": loop["confidence"],
            }
        )
    return {
        "schema_version": "1.0",
        "run_id": report["run_id"],
        "commit": report["repo"]["commit"],
        "goal": goal,
        "section": _SECTIONS[goal],
        "producer": {"name": "sysanalyze-findings", "version": "1.0"},
        "findings": rows,
    }


def markdown(report: Document) -> str:
    lines = [f"# {report['section']}", "", f"Git commit `{report['commit']}`"]
    for row in report["findings"]:
        lines.extend(
            [
                "",
                f"## {row['loop_id']}",
                "",
                row["statement"],
                "",
                row["detail"],
                "",
                f"置信度 {row['confidence']}",
                "",
            ]
        )
        for evidence in row["evidence"]:
            if span := evidence.get("span"):
                lines.append(f"- `{span['path']}` L{span['start_line']}–{span['end_line']}")
            else:
                lines.append(f"- {evidence['kind']} · {evidence['note']}")
    if not report["findings"]:
        lines.extend(["", "本次运行没有经人工确认且证据充分的回路。"])
    return "\n".join(lines) + "\n"
