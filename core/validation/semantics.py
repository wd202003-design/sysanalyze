"""Semantic checks for documents that have already passed their JSON Schema."""

from collections import Counter
from typing import Any


def _check_loop(loop: dict[str, Any]) -> list[str]:
    loop_id = loop["id"]
    errors: list[str] = []
    element_ids = {element["id"] for element in loop["elements"]}
    if len(element_ids) != len(loop["elements"]):
        errors.append(f"{loop_id}: duplicate element ids")

    incoming: Counter[str] = Counter()
    successor: dict[str, str] = {}
    link_ids: set[str] = set()
    negatives = 0
    for link in loop["links"]:
        link_id = link["id"]
        if link_id in link_ids:
            errors.append(f"{loop_id}: duplicate link id {link_id}")
        link_ids.add(link_id)
        source, target = link["from"], link["to"]
        if source not in element_ids or target not in element_ids:
            errors.append(f"{loop_id}/{link_id}: unknown element in {source} -> {target}")
            continue
        if source in successor:
            errors.append(f"{loop_id}: element {source} has more than one outgoing link")
        successor[source] = target
        incoming[target] += 1
        negatives += link["polarity"] == "-"

    if successor.keys() != element_ids or any(incoming[key] != 1 for key in element_ids):
        errors.append(f"{loop_id}: links must form one simple cycle over all elements")
    else:
        visited: set[str] = set()
        current = loop["elements"][0]["id"]
        while current not in visited:
            visited.add(current)
            current = successor[current]
        if visited != element_ids:
            errors.append(f"{loop_id}: links form more than one cycle")

    expected = "B" if negatives % 2 else "R"
    if loop["type"] != expected:
        errors.append(
            f"{loop_id}: declared type {loop['type']} but polarity parity implies {expected}"
        )
    for delay in loop.get("delays", []):
        if delay["link_id"] not in link_ids:
            errors.append(f"{loop_id}: delay refers to unknown link {delay['link_id']}")
    return errors


def loop_errors(document: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    loop_ids: set[str] = set()
    for loop in document["loops"]:
        if loop["id"] in loop_ids:
            errors.append(f"{loop['id']}: duplicate loop id")
        loop_ids.add(loop["id"])
        errors.extend(_check_loop(loop))

    for archetype in document.get("archetypes", []):
        for link in archetype["loops"]:
            if link not in loop_ids:
                errors.append(f"{archetype['id']}: unknown loop {link}")
    return errors
