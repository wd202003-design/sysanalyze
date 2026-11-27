"""Render the human-confirmed subset of a validated causal loop report."""

from typing import Any


def _mermaid_label(text: str) -> str:
    # Mermaid entity codes keep repository-controlled names inside their quoted label.
    return "".join(c if c.isalnum() or c in " -_" else f"#{ord(c)};" for c in text)


def diagram_sources(report: dict[str, Any]) -> tuple[str, str]:
    """Produce Mermaid and Graphviz inputs from the same reviewed nodes and signed edges."""
    mermaid = ["flowchart LR"]
    dot = ["digraph CLD {", "rankdir=LR;"]

    def quote(label: str) -> str:
        return '"' + label.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'

    for loop in report["loops"]:
        if loop.get("human_review", {}).get("decision") not in {"accept", "edit"}:
            continue
        if loop["status"] in {"rejected", "speculative"}:
            continue
        lid = loop["id"]
        title = f"{lid} ({loop['type']}) {loop['name']}"
        mermaid.append(f'  subgraph {lid}["{_mermaid_label(title)}"]')
        dot.extend([f"subgraph cluster_{lid} {{", f"label={quote(title)};"])
        for element in loop["elements"]:
            node = f"{lid}_{element['id']}"
            label = element["name"]
            mermaid.append(f'    {node}["{_mermaid_label(label)}"]')
            dot.append(f"{node} [label={quote(label)}];")
        for link in loop["links"]:
            source, target = (f"{lid}_{link[k]}" for k in ("from", "to"))
            sign = link["polarity"]
            mermaid.append(f"    {source} -->|{sign}| {target}")
            dot.append(f'{source} -> {target} [label="{sign}"];')
        mermaid.append("  end")
        dot.append("}")
    dot.append("}")
    return "\n".join(mermaid) + "\n", "\n".join(dot) + "\n"
