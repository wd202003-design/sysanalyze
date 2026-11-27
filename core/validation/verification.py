"""Validate comparison completeness, unique participants and per-opinion references."""

from typing import Any

from core.llm.assessment import coherent_verdict


def verification_errors(document: dict[str, Any]) -> list[str]:
    errors = []
    rounds: dict[str, int] = {}
    for record in document["rounds"]:
        lid = record["loop_id"]
        if record["round"] != rounds.get(lid, 0) + 1:
            errors.append(f"{lid}: non-contiguous verification round")
        rounds[lid] = record["round"]
        locs = record["evidence"]
        ids = {e["id"] for e in locs}
        if len(ids) != len(locs) or any(
            e["span"]["end_line"] < e["span"]["start_line"] for e in locs
        ):
            errors.append(f"{lid}: invalid evidence index")
        opinions = record["opinions"]
        planned = len(opinions)
        valid = sum(o["status"] == "ok" for o in opinions)
        comparison = "complete" if valid == planned else "partial"
        if valid < 2:
            comparison = "single" if planned == valid == 1 else "incomplete"
        if (record["planned"], record["valid"], record["failed"], record["comparison"]) != (
            planned,
            valid,
            planned - valid,
            comparison,
        ):
            errors.append(f"{lid}: inconsistent participation")
        if len({(o["endpoint_hash"], o["model"]) for o in opinions}) != planned:
            errors.append(f"{lid}: duplicate deployment")
        for opinion in opinions:
            fields = {"checks", "counterevidence", "verdict"}
            if opinion["status"] != "ok":
                if fields.intersection(opinion):
                    errors.append(f"{lid}: failed deployment supplied an opinion")
            elif not fields.issubset(opinion) or not coherent_verdict(opinion):
                errors.append(f"{lid}: inconsistent verdict")
            elif any(
                ref not in ids
                for refs in [*opinion["checks"].values(), opinion["counterevidence"]]
                for ref in refs
            ):
                errors.append(f"{lid}: foreign evidence id")
    return errors
