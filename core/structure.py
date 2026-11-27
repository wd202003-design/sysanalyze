"""Materialize a validated structure artifact for graph algorithms."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import networkx as nx

from core.validation import ContractValidator


class StructureError(ValueError):
    code = "E_SCHEMA_INVALID"
    retryable = False


def to_graph(document: dict[str, Any], validator: ContractValidator) -> nx.MultiDiGraph[str]:
    """Retain parallel call sites, relationship evidence, and the source revision."""
    errors = validator.validate("structure", document)
    if errors:
        raise StructureError("; ".join(errors))
    graph: nx.MultiDiGraph[str] = nx.MultiDiGraph()
    graph.graph.update(
        schema_version=document["schema_version"],
        commit=document["commit"],
        producer=deepcopy(document["producer"]),
        warnings=deepcopy(document["warnings"]),
    )
    for node in document["nodes"]:
        graph.add_node(node["id"], kind=node["kind"], name=node["name"], span=dict(node["span"]))
    for edge in document["edges"]:
        graph.add_edge(
            edge["source"],
            edge["target"],
            kind=edge["kind"],
            confidence=edge["confidence"],
            span=dict(edge["span"]),
        )
    return graph
