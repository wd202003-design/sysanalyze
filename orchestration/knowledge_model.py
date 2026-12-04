"""Evidence-scoped extraction and independent claim verification via the run gateway."""

from pathlib import Path

from core.llm.gateway import digest
from core.sensitive import sensitive_text
from core.validation import ContractValidator
from core.validation.knowledge import citations
from orchestration.knowledge import checked_knowledge_blobs, invalid
from orchestration.models import Gateway
from orchestration.run_store import Document

TASKS = {"knowledge": "1.0", "knowledge_verifier": "1.0"}


def packages(repo: Path, proposal: Document) -> list[tuple[Document, Document]]:
    if errors := ContractValidator.bundled().validate("knowledge", proposal):
        raise invalid(f"Invalid knowledge input: {errors[0]}")
    commit = proposal["commit"]
    blobs = checked_knowledge_blobs(repo, proposal)
    result = []
    for row in proposal["items"]:
        refs = {}
        evidence = []
        for n, (location, c) in enumerate(citations(row), 1):
            key = f"S{n}"
            span = c["span"]
            lines = blobs[span["path"]].removesuffix(b"\n").split(b"\n")
            try:
                text = b"\n".join(lines[span["start_line"] - 1 : span["end_line"]]).decode()
            except UnicodeError as exc:
                raise invalid(f"{location}: knowledge evidence must be UTF-8.") from exc
            refs[key] = c
            evidence.append({"id": key, "kind": c["kind"], "span": span, "text": text})
        primary = f"S{row['code']['citation'] + 1}" if "code" in row else None
        result.append(
            (
                {"commit": commit, "kind": row["kind"], "primary": primary, "evidence": evidence},
                refs,
            )
        )
    return result


def scope(repo: Path, proposal: Document) -> Document:
    checked = packages(repo, proposal)
    return {
        "commit": proposal["commit"],
        "packages": [
            {
                "id": row["id"],
                "evidence_hash": digest([data["commit"], data["evidence"]]),
                "sources": [{k: v for k, v in e.items() if k != "text"} for e in data["evidence"]],
            }
            for row, (data, _) in zip(proposal["items"], checked, strict=True)
        ],
    }


def assess(repo: Path, batch: Document, gateway: Gateway) -> Document:
    proposal = batch["proposal"]
    rows = []
    opinions = {}
    model = gateway.config["participants"][0]
    for row, (data, refs) in zip(proposal["items"], packages(repo, proposal), strict=True):
        extracted = gateway.call("knowledge", model, data, {}, refs)
        claim = {
            k: extracted[k]
            for k in ("statement", "scope", "exceptions", "code_kind", "support", "counter")
        }
        verdict = gateway.call("knowledge_verifier", model, {**data, "claim": claim}, {}, refs)
        if sensitive_text(str(extracted)):
            raise invalid("Model claim contains sensitive text.")
        support = extracted["support"]
        primary = data["primary"]
        eligible = bool(
            support
            and verdict["support"]
            and verdict["verdict"] == "pass"
            and (
                (
                    primary in support
                    and primary in verdict["support"]
                    and extracted["code_kind"] is not None
                )
                if primary
                else extracted["code_kind"] is None
            )
        )
        updated = {**row, **{k: extracted[k] for k in ("statement", "scope", "exceptions")}}
        # Keep all submitted source anchors visible; model votes reference these stable IDs.
        if eligible and primary:
            updated["code"] = {**row["code"], "code_kind": extracted["code_kind"]}
        rows.append(updated)
        opinions[row["id"]] = {
            "eligible": eligible,
            "extraction": extracted,
            "verification": verdict,
            "sources": refs,
        }
    relevant = [
        c for c in gateway.calls() if c["prompt"] in {"knowledge-1.0", "knowledge_verifier-1.0"}
    ]
    return {
        **batch,
        "proposal": {
            **proposal,
            "items": rows,
            "producer": {
                "name": "sysanalyze-knowledge",
                "version": "1.0",
                "model": model["model"],
                "prompt_versions": TASKS,
            },
        },
        "assessment": {"mode": gateway.config["mode"], "opinions": opinions, "calls": relevant},
    }


def verify_edits(repo: Path, batch: Document, gateway: Gateway) -> Document:
    from core.validation.knowledge import reviewed_items

    rows = {row["id"]: row for row in reviewed_items(batch)}
    edits = {d["item_id"] for d in batch["decision"]["decisions"] if d["action"] == "edit"}
    opinions = {}
    for original, (data, refs) in zip(
        batch["proposal"]["items"], packages(repo, batch["proposal"]), strict=True
    ):
        key = original["id"]
        if key not in edits:
            continue
        updated = rows[key]
        claim = {
            **batch["assessment"]["opinions"][key]["extraction"],
            **{field: updated[field] for field in ("statement", "scope", "exceptions")},
            "code_kind": updated.get("code", {}).get("code_kind"),
        }
        result = gateway.call(
            "knowledge_verifier",
            gateway.config["participants"][0],
            {**data, "kind": updated["kind"], "claim": claim},
            {},
            refs,
        )
        if (
            result["verdict"] != "pass"
            or not result["support"]
            or (data["primary"] and data["primary"] not in result["support"])
        ):
            raise invalid("Edited knowledge lacks independent support. Revise or defer.")
        opinions[key] = result
    return {
        **batch,
        "edit_verification": opinions,
        "assessment": {
            **batch["assessment"],
            "calls": [
                c
                for c in gateway.calls()
                if c["prompt"] in {"knowledge-1.0", "knowledge_verifier-1.0"}
            ],
        },
    }
