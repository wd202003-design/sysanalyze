"""S-05: run once per size in a fresh process: python -m eval.graph_benchmark N."""

import argparse
import json
import platform
import resource
import sys
from importlib.metadata import version
from time import perf_counter
from typing import Any

from core.structure import to_graph
from core.validation import ContractValidator


def synthetic_document(size: int) -> dict[str, Any]:
    """A sparse call graph with two distinct call sites per adjacent function pair."""
    nodes, edges = [], []
    for index in range(size):
        start = 3 * index + 1
        path = f"part{index // 100}.py"
        start = (start - 1) % 300 + 1
        span = {"path": path, "start_line": start, "end_line": start + 2}
        nodes.append({"id": str(index), "kind": "function", "name": f"f{index}", "span": span})
        if index + 1 < size:
            for call_line in (start + 1, start + 2):
                edges.append(
                    {
                        "source": str(index),
                        "target": str(index + 1),
                        "kind": "calls",
                        "confidence": "low",
                        "span": {"path": path, "start_line": call_line, "end_line": call_line},
                    }
                )
    return {
        "schema_version": "1.0",
        "commit": "0" * 40,
        "producer": {"name": "synthetic-scale-benchmark", "version": "1"},
        "nodes": nodes,
        "edges": edges,
        "warnings": [],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("nodes", type=int)
    size = parser.parse_args().nodes
    if size < 2:
        parser.error("at least two nodes are required")
    validator = ContractValidator.bundled()
    document = synthetic_document(size)
    json_bytes = len(json.dumps(document, separators=(",", ":")).encode())
    start = perf_counter()
    graph = to_graph(document, validator)
    elapsed = perf_counter() - start
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(
        json.dumps(
            {
                "python": platform.python_version(),
                "networkx": version("networkx"),
                "platform": f"{platform.system()} {platform.machine()}",
                "nodes": graph.number_of_nodes(),
                "edges": graph.number_of_edges(),
                "json_bytes": json_bytes,
                "validate_and_build_s": round(elapsed, 3),
                "process_peak_mib": round(
                    peak / (1024**2 if sys.platform == "darwin" else 1024), 1
                ),
            }
        )
    )


if __name__ == "__main__":
    main()
