"""Apply human decisions to the exact pending loop IDs after validating every action."""

from copy import deepcopy

from core.validation import ContractValidator
from orchestration.run_store import Document, RunStoreError


def reviewed_report(report: Document, decision: Document, pending: list[str]) -> Document:
    validator = ContractValidator.bundled()

    def invalid() -> RunStoreError:
        return RunStoreError(
            "E_SCHEMA_INVALID",
            "Decision does not match the pending loop review.",
            30,
            retryable=False,
        )

    if (
        validator.validate("decision", decision)
        or decision["run_id"] != report["run_id"]
        or decision["interrupt_id"] != "int-001"
    ):
        raise invalid()
    actions = {item["item_id"]: item for item in decision["decisions"]}
    if len(actions) != len(decision["decisions"]) or set(actions) != set(pending):
        raise invalid()
    result = deepcopy(report)
    for loop in result["loops"]:
        if loop["id"] not in actions:
            continue
        item = actions[loop["id"]]
        action = item["action"]
        if ("edits" in item) != (action == "edit"):
            raise invalid()
        if action == "defer":
            continue
        if action == "edit":
            edits = item["edits"]
            if not edits or edits.keys() - {"name", "description", "confidence", "polarities"}:
                raise invalid()
            loop.update({k: v for k, v in edits.items() if k != "polarities"})
            if "polarities" in edits:
                changes = edits["polarities"]
                if (
                    not isinstance(changes, dict)
                    or not changes
                    or changes.keys() - {link["id"] for link in loop["links"]}
                    or any(value not in ("+", "-") for value in changes.values())
                ):
                    raise invalid()
                for link in loop["links"]:
                    link["polarity"] = changes.get(link["id"], link["polarity"])
                loop["type"] = (
                    "B" if sum(link["polarity"] == "-" for link in loop["links"]) % 2 else "R"
                )
                # The independent verdict covered the original signs.
                loop["status"] = "candidate"
                loop["confidence"] = "low"
                loop.pop("verification", None)
        loop["human_review"] = {
            "decision": action,
            "reviewer": decision["decided_by"],
            "at": decision["decided_at"],
        }
        if "note" in item:
            loop["human_review"]["note"] = item["note"]
    if validator.validate("loops", result):
        raise invalid()
    return result
