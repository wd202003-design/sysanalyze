"""Locate source symbols and Markdown sections in blobs from one pinned Git tree."""

import ast
import codecs
import io
import platform
import re
import tokenize
import warnings
from collections import Counter
from collections.abc import Iterable
from importlib.metadata import version
from pathlib import PurePosixPath
from typing import Any

from core.typescript_index import index_typescript

_DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*)|$)")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


class _FileGraph:
    def __init__(self, path: str) -> None:
        self.path = path
        self.nodes: list[dict[str, Any]] = []
        self.edges: list[dict[str, Any]] = []
        self.reasons: set[str] = set()
        self.call_sites: set[tuple[str, str, int, int]] = set()

    def node(
        self,
        kind: str,
        name: str,
        first: int,
        last: int,
        parent: str = "",
        *,
        byte_offset: int | None = None,
    ) -> str:
        location = str(first) if byte_offset is None else f"{first}@{byte_offset}"
        node_id = f"{kind}:{location}:{self.path}"
        span = {"path": self.path, "start_line": first, "end_line": last}
        self.nodes.append({"id": node_id, "kind": kind, "name": name, "span": span})
        if parent:
            self.edges.append(
                {
                    "source": parent,
                    "target": node_id,
                    "kind": "contains",
                    "confidence": "high",
                    "span": dict(span),
                }
            )
        return node_id

    def call(self, caller: str, callee: str, call: ast.Call) -> None:
        last = call.end_lineno or call.lineno
        key = (caller, callee, call.lineno, last)
        # The contract distinguishes call sites at line granularity.
        if key not in self.call_sites:
            self.call_sites.add(key)
            self.edges.append(
                {
                    "source": caller,
                    "target": callee,
                    "kind": "calls",
                    "confidence": "low",
                    "span": {"path": self.path, "start_line": call.lineno, "end_line": last},
                }
            )


def python_name_bindings(tree: ast.Module) -> Counter[str]:
    """Count possible bindings conservatively, including those from inner scopes."""
    # Overcount shadowing across scopes so a local or imported name cannot appear as a fact.
    counts: Counter[str] = Counter()
    for item in ast.walk(tree):
        if isinstance(item, _DEFINITIONS):
            counts[item.name] += 1
        elif isinstance(item, ast.Name) and isinstance(item.ctx, (ast.Store, ast.Del)):
            counts[item.id] += 1
        elif isinstance(item, ast.arg):
            counts[item.arg] += 1
        elif isinstance(item, ast.alias):
            counts[item.asname or item.name.partition(".")[0]] += 1
        elif isinstance(item, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and item.name:
            counts[item.name] += 1
        elif isinstance(item, ast.MatchMapping) and item.rest:
            counts[item.rest] += 1
    return counts


def parse_python_source(path: str, blob: bytes) -> ast.Module:
    """Parse physical source lines using the same encoding profile for indexing and rules."""
    normalized = blob.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    encoding, _ = tokenize.detect_encoding(io.BytesIO(normalized).readline)
    if codecs.lookup(encoding).name not in {"utf-8", "utf-8-sig", "ascii", "iso8859-1", "cp1252"}:
        # Some codecs synthesize newlines from literal source characters.
        raise ValueError("Unsupported physical-line encoding")
    with warnings.catch_warnings():
        # Parser warnings can quote source text.
        warnings.simplefilter("ignore", SyntaxWarning)
        return ast.parse(normalized.decode(encoding), filename=path)


def _python(graph: _FileGraph, blob: bytes, lines: int) -> None:
    module = graph.node("module", graph.path, 1, lines)
    try:
        tree = parse_python_source(graph.path, blob)
    except (SyntaxError, ValueError, UnicodeError, RecursionError):
        graph.reasons.add("Python syntax or encoding could not be parsed")
        return

    counts = python_name_bindings(tree)
    targets = {
        item.name: f"function:{item.lineno}:{graph.path}"
        for item in tree.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and counts[item.name] == 1
    }
    if "*" in counts:
        targets.clear()

    # Traverse iteratively: nested input must not exhaust the indexer's Python call stack.
    pending: list[tuple[ast.AST, str]] = [(tree, module)]
    while pending:
        item, scope = pending.pop()
        if isinstance(item, _DEFINITIONS):
            kind = "class" if isinstance(item, ast.ClassDef) else "function"
            owner = graph.node(kind, item.name, item.lineno, item.end_lineno or item.lineno, scope)
            # Decorators, annotations and defaults are evaluated outside the definition body.
            body = set(item.body)
            for child in reversed(list(ast.iter_child_nodes(item))):
                pending.append((child, owner if child in body else scope))
        elif isinstance(
            item, (ast.Lambda, ast.GeneratorExp, ast.ListComp, ast.DictComp, ast.SetComp)
        ):
            if any(isinstance(expr, ast.Call) for expr in ast.walk(item)):
                graph.reasons.add("Calls inside implicit Python scopes were omitted")
        else:
            if isinstance(item, ast.Call):
                target = targets.get(item.func.id) if isinstance(item.func, ast.Name) else None
                if target:
                    graph.call(scope, target, item)
                else:
                    graph.reasons.add("Unresolved Python call targets were omitted")
            pending.extend((child, scope) for child in reversed(list(ast.iter_child_nodes(item))))


def _markdown(graph: _FileGraph, text: str, owner: str) -> None:
    # Split only physical CR/LF lines so spans match Git source viewers and the Python parser.
    lines = text.removesuffix("\n").split("\n")
    sections: list[tuple[int, str, int]] = []
    metadata_end = 0
    if lines[0] == "---":
        metadata_end = next(
            (i for i, value in enumerate(lines[1:], 2) if value in {"---", "..."}), 0
        )
    fence = ""
    html_end = ""
    html_until_blank = False
    for number, line in enumerate(lines, 1):
        if number <= metadata_end:
            continue
        stripped = line.lstrip(" ")
        if fence:
            possible = stripped.rstrip(" \t")
            if (
                len(line) - len(stripped) <= 3
                and len(possible) >= len(fence)
                and set(possible) == {fence[0]}
            ):
                fence = ""
            continue
        if html_end:
            if html_end in line.lower():
                html_end = ""
            continue
        if html_until_blank:
            html_until_blank = bool(line.strip())
            continue
        match = _FENCE.match(line)
        if match and not (match[1][0] == "`" and "`" in match[2]):
            fence = match[1]
            continue
        if len(line) - len(stripped) <= 3 and stripped.startswith("<!--"):
            if "-->" not in stripped[4:]:
                html_end = "-->"
            continue
        raw = re.match(r"^ {0,3}<(pre|script|style|textarea)(?:[ >]|$)", line, re.I)
        if raw:
            end_tag = f"</{raw[1].lower()}>"
            if end_tag not in line.lower():
                html_end = end_tag
            continue
        if re.match(r"^ {0,3}</?[a-zA-Z][a-zA-Z0-9-]*(?:[ \t/>]|$)", line):
            # Conservative coverage of standalone HTML blocks and embedded markup.
            html_until_blank = True
            graph.reasons.add("HTML blocks omitted from Markdown section indexing")
            continue
        if (
            number > 1
            and lines[number - 2].strip()
            and re.fullmatch(r" {0,3}(?:=+|-+)[ \t]*", line)
        ):
            graph.reasons.add("Possible Setext heading outside the ATX indexing profile")
        heading = _ATX.match(line)
        if heading:
            title = re.sub(r"(?:^|[ \t]+)#+[ \t]*$", "", heading[2] or "").strip()
            sections.append((len(heading[1]), title, number))
            if not title:
                graph.reasons.add("Untitled Markdown heading")
    # The first subsequent heading of equal or lesser depth closes the evidence span.
    ending = [len(lines)] * len(sections)
    stack: list[int] = []
    parents: list[str] = []
    for i, (depth, _, line_number) in enumerate(sections):
        while stack and sections[stack[-1]][0] >= depth:
            ending[stack.pop()] = line_number - 1
        parent = next((j for j in reversed(stack) if sections[j][1]), None)
        parents.append(
            f"section:{sections[parent][2]}:{graph.path}" if parent is not None else owner
        )
        stack.append(i)
    for i, (_, title, number) in enumerate(sections):
        if title:
            graph.node("section", title, number, ending[i], parents[i])


def _index_blob(path: str, blob: bytes) -> _FileGraph:
    graph = _FileGraph(path)
    if not blob:
        graph.reasons.add("Empty file has no evidence lines")
        return graph
    physical = blob.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    lines = physical.count(b"\n") + int(not physical.endswith(b"\n"))
    suffix = PurePosixPath(path).suffix.lower()
    if suffix == ".py":
        _python(graph, physical, lines)
        return graph

    if suffix in {".ts", ".tsx", ".mts", ".cts"}:
        index_typescript(graph, physical, lines)
        return graph

    owner = graph.node("file", path, 1, lines)
    if suffix != ".md":
        graph.reasons.add("Only file-level evidence is indexed for this format")
        return graph
    try:
        text = physical.decode("utf-8-sig")
    except UnicodeDecodeError:
        graph.reasons.add("Markdown source is not UTF-8")
        return graph
    _markdown(graph, text, owner)
    return graph


def build_structure(commit: str, sources: Iterable[tuple[str, bytes]]) -> dict[str, Any]:
    """Index unique, repository-relative paths. The caller pins and reads their Git blobs."""
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    gaps: list[dict[str, str]] = []
    seen: set[str] = set()
    for path, blob in sources:
        relpath = PurePosixPath(path)
        if (
            not relpath.parts
            or relpath.is_absolute()
            or ".." in relpath.parts
            or str(relpath) != path
        ):
            raise ValueError("Expected a canonical repository-relative path")
        if path in seen:
            raise ValueError("Duplicate input path")
        seen.add(path)
        graph = _index_blob(path, blob)
        nodes.extend(graph.nodes)
        edges.extend(graph.edges)
        gaps.extend({"path": path, "reason": reason} for reason in graph.reasons)
    producer_version = f"1.0+python.{platform.python_version()}"
    if any(PurePosixPath(path).suffix.lower() in {".ts", ".tsx", ".mts", ".cts"} for path in seen):
        producer_version += (
            f".tree-sitter.{version('tree-sitter')}.typescript.{version('tree-sitter-typescript')}"
        )
    return {
        "schema_version": "1.0",
        "commit": commit,
        "producer": {
            "name": "sysanalyze-source-index",
            "version": producer_version,
        },
        "nodes": sorted(nodes, key=lambda n: (n["span"]["path"], n["span"]["start_line"], n["id"])),
        "edges": sorted(
            edges,
            key=lambda e: (
                e["source"],
                e["target"],
                e["kind"],
                e["span"]["start_line"],
                e["span"]["end_line"],
            ),
        ),
        "warnings": sorted(gaps, key=lambda w: (w["path"], w["reason"])),
    }
