"""Construct the immutable public portion of a human-reviewed run snapshot."""

import json
from pathlib import PurePosixPath

from core.validation.knowledge import reviewed_items
from orchestration.run_store import Document, content_hash


def release(batch: Document) -> tuple[Document, dict[str, str]]:
    proposal = batch["proposal"]
    decision = batch["decision"]
    run_id = batch["run_id"]
    actions = {a["item_id"]: a for a in decision["decisions"]}
    files = {}
    entries = []
    for row in reviewed_items(batch):
        identifier = row["id"]
        action = actions[identifier]
        review = {
            "by": decision["decided_by"],
            "at": decision["decided_at"],
            "action": action["action"],
        }
        if "note" in action:
            review["note"] = action["note"]
        record: Document = {
            "claim": row,
            "review": review,
            "assessment": batch["assessment"]["opinions"][identifier],
        }
        if action["action"] == "edit":
            record["edit_verification"] = batch["edit_verification"][identifier]
        if code := row.get("code"):
            piece = batch["slices"][identifier]
            span = piece["span"]
            entry = {
                "schema_version": "2.0",
                "id": identifier,
                "status": "active",
                "source": {
                    "repo": proposal["repository"],
                    "commit": batch["commit"],
                    **{k: span[k] for k in ("path", "start_line", "end_line")},
                },
                "dependencies": {
                    "internal": [p["span"]["symbol"] for p in piece.get("helpers", [])],
                    "spans": [p["span"] for p in piece.get("helpers", [])],
                    "unresolved": piece["references"],
                },
                "language": piece["language"],
                "license": piece["license"],
                "ast_hash": piece["ast_hash"],
                **(
                    {"parser_version": piece["parser_version"]} if "parser_version" in piece else {}
                ),
                "confidence": row["confidence"],
                "summary": row["statement"],
                "topics": row["topics"],
                "evidence": row["evidence"],
                "human_reviewed": True,
                "review": {"reviewer": review["by"], "at": review["at"]},
                "created_at": review["at"],
                "updated_at": review["at"],
                **{key: code[key] for key in ("code_kind", "role", "reuse_level", "patterns")},
            }
            if code["reuse_level"] != "reference":
                rel = identifier + "/snippet" + PurePosixPath(span["path"]).suffix
                entry["snippet_path"] = "kb/" + run_id + "/" + rel
                content = "\n\n".join(
                    [*(p["text"] for p in piece.get("helpers", [])), piece["text"]]
                )
                record["snippet_hash"] = content_hash(content)
                files[rel] = content
            files[identifier + "/entry.json"] = json.dumps(entry, sort_keys=True, indent=2) + "\n"
            record.update(
                entry=entry, references=piece["references"], license_files=piece["license_files"]
            )
        entries.append(record)
    return {
        "schema_version": "1.0",
        "repository": proposal["repository"],
        "previous": proposal["previous"],
        "producer": proposal["producer"],
        "commit": batch["commit"],
        "parents": batch["parents"],
        "run_id": run_id,
        "entries": entries,
        "mode": batch["assessment"]["mode"],
        "decision_hash": content_hash(json.dumps(decision, sort_keys=True, separators=(",", ":"))),
    }, files
