"""Cross-record checks on a schema-valid structure graph."""

from graphlib import CycleError, TopologicalSorter
from typing import Any


def _canonical_path(path: str) -> bool:
    return "\x00" not in path and all(part not in ("", ".", "..") for part in path.split("/"))


def _span_errors(span: dict[str, Any], location: str) -> list[str]:
    errors = []
    if not _canonical_path(span["path"]):
        errors.append(f"{location}/path: expected canonical repository-relative file path")
    if span["start_line"] > span["end_line"]:
        errors.append(f"{location}/end_line: precedes start_line")
    return errors


def structure_errors(document: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    nodes = set()
    for index, node in enumerate(document["nodes"]):
        if node["id"] in nodes:
            errors.append(f"nodes/{index}/id: duplicate node id")
        nodes.add(node["id"])
        errors.extend(_span_errors(node["span"], f"nodes/{index}/span"))

    sites = set()
    containment: TopologicalSorter[str] = TopologicalSorter()
    for index, edge in enumerate(document["edges"]):
        location = f"edges/{index}"
        span = edge["span"]
        errors.extend(_span_errors(span, f"{location}/span"))
        source, target = edge["source"], edge["target"]
        if source not in nodes or target not in nodes:
            errors.append(f"{location}: unknown endpoint")
        if edge["kind"] == "contains":
            containment.add(target, source)
        site = (source, target, edge["kind"], span["path"], span["start_line"], span["end_line"])
        if site in sites:
            errors.append(f"{location}: duplicate relation at this source span")
        sites.add(site)

    try:
        containment.prepare()
    except CycleError:
        errors.append("edges: contains relations form a cycle")

    warnings = set()
    for index, warning in enumerate(document["warnings"]):
        if not _canonical_path(warning["path"]):
            errors.append(
                f"warnings/{index}/path: expected canonical repository-relative file path"
            )
        key = warning["path"], warning["reason"]
        if key in warnings:
            errors.append(f"warnings/{index}: duplicate file warning")
        warnings.add(key)
    return errors
