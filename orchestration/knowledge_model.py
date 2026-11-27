"""Evidence-scoped extraction and independent claim verification via the run gateway."""

from pathlib import Path

from core.llm.gateway import digest
from core.sensitive import sensitive_text
from core.validation import ContractValidator
from orchestration.knowledge import invalid
from orchestration.models import Gateway
from orchestration.run_store import Document
from orchestration.scan import cited_blobs

TASKS = {"knowledge": "1.0", "knowledge_verifier": "1.0"}


def packages(repo: Path, proposal: Document) -> list[tuple[Document, Document]]:
    if ContractValidator.bundled().validate("knowledge", proposal):
        raise invalid("Invalid knowledge input.")
    commit = proposal["commit"]
    paths = {
        c["span"]["path"]
        for row in proposal["items"]
        for c in [*row["evidence"], *row["counterevidence"]]
    }
    blobs = cited_blobs(repo, commit, paths)
    result = []
    for row in proposal["items"]:
        refs = {}
        evidence = []
        for n, c in enumerate([*row["evidence"], *row["counterevidence"]], 1):
            key = f"S{n}"
            span = c["span"]
            blob = blobs.get(span["path"], b"")
            lines = blob.removesuffix(b"\n").split(b"\n") if blob else []
            if b"\0" in blob or span["end_line"] > len(lines):
                raise invalid("Missing knowledge evidence coordinate.")
            try:
                text = b"\n".join(lines[span["start_line"] - 1 : span["end_line"]]).decode()
            except UnicodeError as exc:
                raise invalid("Knowledge evidence must be UTF-8.") from exc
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
    return {
        "commit": proposal["commit"],
        "packages": [
            {
                "id": row["id"],
                "evidence_hash": digest([data["commit"], data["evidence"]]),
                "sources": [{k: v for k, v in e.items() if k != "text"} for e in data["evidence"]],
            }
            for row, (data, _) in zip(proposal["items"], packages(repo, proposal), strict=True)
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
