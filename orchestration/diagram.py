"""Render a signed CLD with a bounded Graphviz subprocess."""

import subprocess
from xml.etree import ElementTree

from core.diagram import diagram_sources
from orchestration.run_store import Document, RunStoreError


def render_diagram(report: Document) -> tuple[dict[str, str], str]:
    mermaid, dot = diagram_sources(report)
    try:
        version = subprocess.run(
            ["dot", "-V"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=True,
            timeout=10,
            text=True,
        ).stdout.strip()
        result = subprocess.run(
            ["dot", "-Tsvg"], input=dot.encode(), capture_output=True, check=True, timeout=60
        )
        svg = result.stdout.decode("utf-8")
        if ElementTree.fromstring(svg).tag != "{http://www.w3.org/2000/svg}svg":
            raise ValueError("expected SVG")
    except FileNotFoundError as exc:
        raise RunStoreError(
            "E_TOOL_MISSING", "Install Graphviz and place dot on PATH.", 40, retryable=True
        ) from exc
    except (OSError, ValueError, ElementTree.ParseError, subprocess.SubprocessError) as exc:
        raise RunStoreError(
            "E_TOOL_FAILED", "Graphviz rendering failed.", 20, retryable=True
        ) from exc
    return {"mermaid": mermaid, "svg": svg}, version
