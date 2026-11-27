"""Look up source symbols and document headings in one committed structure graph."""

from pathlib import PurePosixPath
from typing import Any

from core.validation import ContractValidator


class EvidenceLookupError(ValueError):
    code = "E_SCHEMA_INVALID"
    retryable = False


def lookup_evidence(
    graph: dict[str, Any],
    contracts: ContractValidator,
    *,
    path: str | None = None,
    symbol: str | None = None,
    title: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Look up anchors and return checked repository-relative locations for this commit."""
    errors = contracts.validate("structure", graph)
    if errors:
        raise EvidenceLookupError("invalid structure: " + " | ".join(errors))
    if path is not None:
        parsed = PurePosixPath(path)
        if (
            not parsed.parts
            or parsed.is_absolute()
            or ".." in parsed.parts
            or parsed.as_posix() != path
            or "\x00" in path
        ):
            raise EvidenceLookupError("path must be a canonical repository-relative path")
    if any(value is not None and not value.strip() for value in (symbol, title)):
        raise EvidenceLookupError("symbol and title filters must contain text")
    if type(limit) is not int or limit < 1:
        raise EvidenceLookupError("limit must be a positive integer")

    def in_scope(candidate: str) -> bool:
        return path is None or candidate == path or candidate.startswith(path + "/")

    symbol_filter = symbol.casefold() if symbol is not None else None
    title_filter = title.casefold() if title is not None else None
    matches = []
    for node in graph["nodes"]:
        if not in_scope(node["span"]["path"]):
            continue
        if symbol_filter is not None or title_filter is not None:
            if node["kind"] in ("function", "class"):
                needle = symbol_filter
            elif node["kind"] == "section":
                needle = title_filter
            else:
                continue
            if needle is None or needle not in node["name"].casefold():
                continue
        matches.append(node)
    matches.sort(
        key=lambda n: (
            n["span"]["path"],
            n["span"]["start_line"],
            n["span"]["end_line"],
            n["kind"],
            n["name"],
            n["id"],
        )
    )
    # A failed parser can produce no nodes, so keep coverage warnings independently of name hits.
    warnings = sorted(
        (warning for warning in graph["warnings"] if in_scope(warning["path"])),
        key=lambda warning: (warning["path"], warning["reason"]),
    )
    return {
        "commit": graph["commit"],
        "total": len(matches),
        "results": [{**node, "span": dict(node["span"])} for node in matches[:limit]],
        "warning_count": len(warnings),
        "coverage_warnings": [dict(warning) for warning in warnings[:limit]],
    }
