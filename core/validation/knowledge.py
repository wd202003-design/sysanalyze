"""Cross-record constraints for a complete, versioned knowledge review."""

from collections.abc import Iterator
from pathlib import PurePosixPath
from typing import Any

from packaging.licenses import InvalidLicenseExpression, canonicalize_license_expression

from core.sensitive import sensitive_text

type Document = dict[str, Any]


def citations(row: Document) -> Iterator[tuple[str, Document]]:
    for field in ("evidence", "counterevidence"):
        for index, citation in enumerate(row[field]):
            span = citation["span"]
            display_path = "[redacted]" if sensitive_text(span["path"]) else span["path"]
            yield (
                f"{row['id']} {field}[{index}] {display_path}:{span['start_line']}-{span['end_line']}",
                citation,
            )


def knowledge_errors(proposal: Document) -> list[str]:
    ids = [row["id"] for row in proposal["items"]]
    if len(set(ids)) != len(ids):
        return ["duplicate knowledge identifier"]
    for row in proposal["items"]:
        if code := row.get("code"):
            index = code["citation"]
            if (
                index >= len(row["evidence"])
                or row["evidence"][index]["kind"] != "code"
                or not row["evidence"][index]["span"].get("symbol")
            ):
                return ["code classification requires a cited primary symbol"]
        for location, citation in citations(row):
            span = citation["span"]
            path = PurePosixPath(span["path"])
            if (
                str(path) != span["path"]
                or not path.parts
                or ".." in path.parts
                or path.is_absolute()
                or "\x00" in str(path)
                or span["end_line"] < span["start_line"]
            ):
                return [f"{location}: invalid knowledge evidence span"]
    return []


def reviewed_items(batch: Document) -> list[Document]:
    actions = {d["item_id"]: d for d in batch["decision"]["decisions"]}
    result = []
    for row in batch["proposal"]["items"]:
        action = actions[row["id"]]
        if action["action"] not in {"edit", "accept"}:
            continue
        edits = dict(action.get("edits", {}))
        overrides = {key: edits.pop(key) for key in ("code_kind", "reuse_level") if key in edits}
        updated = {**row, **edits}
        if overrides and "code" in row:
            updated["code"] = {**row["code"], **overrides}
        result.append(updated)
    return result


def review_errors(batch: Document) -> list[str]:
    proposal = batch["proposal"]
    errors = knowledge_errors(proposal)
    paths = {
        c["span"]["path"]
        for row in proposal["items"]
        for c in [*row["evidence"], *row["counterevidence"]]
    }
    if set(batch["blobs"]) != paths or batch["commit"] != proposal["commit"]:
        errors.append("proposal and pinned sources differ")
    slices = batch.get("slices", {})
    if set(slices) != {r["id"] for r in proposal["items"] if "code" in r}:
        errors.append("slice inventory differs from code proposals")
    if not errors:
        for row in proposal["items"]:
            if "code" in row:
                snippet = slices[row["id"]]
                if snippet["span"] != row["evidence"][row["code"]["citation"]]["span"]:
                    errors.append("slice differs from cited primary symbol")
    opinions = batch.get("assessment", {}).get("opinions", {})
    if "assessment" in batch:
        if set(opinions) != {r["id"] for r in proposal["items"]}:
            errors.append("missing independent assessment")
        for row in proposal["items"]:
            opinion = opinions.get(row["id"])
            if not opinion:
                continue
            expected = {
                f"S{i}": c for i, c in enumerate([*row["evidence"], *row["counterevidence"]], 1)
            }
            if opinion["sources"] != expected:
                errors.append("model sources differ from pinned review")
            extract, check = opinion["extraction"], opinion["verification"]
            if any(
                set(v[k]) - expected.keys()
                for v in (extract, check)
                for k in ("support", "counter")
            ):
                errors.append("model cited an unavailable source")
            primary = f"S{row['code']['citation'] + 1}" if "code" in row else None
            eligible = bool(
                extract["support"]
                and check["support"]
                and check["verdict"] == "pass"
                and (
                    (
                        primary in extract["support"]
                        and primary in check["support"]
                        and extract["code_kind"] == row["code"]["code_kind"]
                    )
                    if primary
                    else extract["code_kind"] is None
                )
            )
            if opinion["eligible"] != eligible or any(
                extract[k] != row[k] for k in ("statement", "scope", "exceptions")
            ):
                errors.append("independent verdict differs from the proposed claim")
    if decision := batch.get("decision"):
        actions = decision["decisions"]
        if (
            decision["run_id"] != batch["run_id"]
            or decision["interrupt_id"] != "int-002"
            or sorted(a["item_id"] for a in actions) != sorted(r["id"] for r in proposal["items"])
        ):
            errors.append("decision does not match the pending knowledge review")
        for action in actions:
            if action["action"] in {"accept", "edit"} and not opinions.get(
                action["item_id"], {}
            ).get("eligible"):
                errors.append("release requires an independent supported claim")
            edits = action.get("edits", {})
            if (
                ("edits" in action) != (action["action"] == "edit")
                or action["action"] == "edit"
                and not edits
                or edits.keys()
                - {
                    "statement",
                    "scope",
                    "kind",
                    "exceptions",
                    "confidence",
                    "topics",
                    "code_kind",
                    "reuse_level",
                }
            ):
                errors.append("unsupported knowledge edit")
        if not errors:
            for action in actions:
                if (
                    action.get("edits", {}).keys() & {"code_kind", "reuse_level"}
                    and action["item_id"] not in slices
                ):
                    errors.append("textual knowledge cannot authorize code reuse")
            for row in reviewed_items(batch):
                if (
                    "code" in row
                    and row["code"]["reuse_level"] != "reference"
                    and slices[row["id"]]["license"] == "NOASSERTION"
                ):
                    errors.append("unknown license requires reference")
    return errors


def code_entry_errors(entry: Document) -> list[str]:
    if entry["license"] not in {"UNKNOWN", "NOASSERTION"}:
        try:
            canonicalize_license_expression(entry["license"])
        except InvalidLicenseExpression:
            return ["expected an SPDX license identifier or expression"]
    source = entry["source"]
    path = PurePosixPath(source["path"])
    if str(path) != source["path"] or path.is_absolute() or not path.parts or ".." in path.parts:
        return ["invalid slice source path"]
    if source["start_line"] > source["end_line"]:
        return ["invalid slice interval"]
    for c in entry["evidence"]:
        span = c.get("span", {})
        if (
            c["kind"] == "code"
            and span.get("path") == source["path"]
            and source["start_line"] <= span["start_line"] <= span["end_line"] <= source["end_line"]
            and c.get("commit", source["commit"]) == source["commit"]
        ):
            return []
    return ["classification needs code evidence in the extracted source interval"]


def release_errors(release: Document) -> list[str]:
    claims = [row["claim"] for row in release["entries"]]
    errors = knowledge_errors({"items": claims})
    if errors:
        return errors
    for record in release["entries"]:
        row = record["claim"]
        opinion = record["assessment"]
        sources = {f"S{i}": c for i, c in enumerate([*row["evidence"], *row["counterevidence"]], 1)}
        check = record.get("edit_verification", opinion["verification"])
        if (
            ("edit_verification" in record) != (record["review"]["action"] == "edit")
            or not opinion["eligible"]
            or opinion["sources"] != sources
            or check["verdict"] != "pass"
            or not check["support"]
            or (set(check["support"]) | set(check["counter"])) - sources.keys()
        ):
            return ["published claim lacks matching independent verification"]
        if ("entry" in record) != ("code" in row):
            return ["missing or unexpected classified slice"]
        if "entry" not in record:
            if record.keys() & {"snippet_hash", "license_files", "references"}:
                return ["unexpected code metadata"]
            continue
        entry = record["entry"]
        source = entry["source"]
        span = row["evidence"][row["code"]["citation"]]["span"]
        if (
            entry["id"] != row["id"]
            or source["commit"] != release["commit"]
            or source["repo"] != release["repository"]
            or any(source[k] != span[k] for k in ("path", "start_line", "end_line"))
            or any(
                entry[k] != row["code"][k] for k in ("code_kind", "reuse_level", "patterns", "role")
            )
            or entry["evidence"] != row["evidence"]
            or "license_files" not in record
            or "references" not in record
        ):
            return ["code entry differs from the reviewed claim"]
        if entry["reuse_level"] != "reference":
            expected = f"kb/{release['run_id']}/{entry['id']}/snippet{PurePosixPath(source['path']).suffix}"
            if entry.get("snippet_path") != expected or "snippet_hash" not in record:
                return ["invalid published snippet reference"]
        elif "snippet_path" in entry or "snippet_hash" in record:
            return ["reference-only release includes a snippet"]
        errors.extend(code_entry_errors(entry))
    return errors
