"""Syntax-only TypeScript/TSX declaration and test-callback locations."""

from pathlib import PurePosixPath
from typing import TYPE_CHECKING

import tree_sitter_typescript
from tree_sitter import Language, Node, Parser, Tree

if TYPE_CHECKING:
    from core.source_index import _FileGraph

_FUNCTIONS = frozenset({"function_expression", "arrow_function", "generator_function"})
_NAMES = frozenset(
    {"identifier", "type_identifier", "property_identifier", "private_property_identifier"}
)


def _text(node: Node) -> str:
    # Trees here are immutable and were created with an in-memory bytes source.
    raw = node.text
    assert raw is not None
    return raw.decode("utf-8")


def _test_label(node: Node) -> str | None:
    callee = node.child_by_field_name("function")
    args = node.child_by_field_name("arguments")
    if callee is None or args is None:
        return None
    if callee.type == "member_expression":
        base = callee.child_by_field_name("object")
        modifier = callee.child_by_field_name("property")
        if base is None or modifier is None or _text(modifier) not in {"only", "skip"}:
            return None
    else:
        base = callee
        modifier = None
    if base.type != "identifier":
        return None
    registration = _text(base)
    if registration not in {"describe", "it", "test"}:
        return None
    values = [arg for arg in args.named_children if arg.type != "comment"]
    if len(values) < 2 or values[0].type != "string" or values[1].type not in _FUNCTIONS:
        return None
    # Preserve the literal's spelling; never interpret escapes or execute title expressions.
    title = _text(values[0])[1:-1]
    if not title.strip():
        return None
    if modifier is not None:
        registration += "." + _text(modifier)
    return f"{registration}: {title}"


def _declared_name(node: Node) -> tuple[str, str] | None:
    if node.type in {"class_declaration", "abstract_class_declaration", "class"}:
        kind = "class"
        field = "name"
    elif node.type in {
        "function_declaration",
        "generator_function_declaration",
        "method_definition",
        "function_expression",
        "generator_function",
    }:
        kind = "function"
        field = "name"
    elif node.type in {"variable_declarator", "public_field_definition", "pair"}:
        value = node.child_by_field_name("value")
        if value is None or value.type not in _FUNCTIONS:
            return None
        kind = "function"
        field = "key" if node.type == "pair" else "name"
    else:
        return None
    name = node.child_by_field_name(field)
    if name is None or name.type not in _NAMES:
        return None
    return kind, _text(name)


def parse_typescript_source(path: str, source: bytes) -> Tree:
    """Return a complete, UTF-8 syntax tree with normalized physical CR/LF lines."""
    try:
        source.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("TypeScript source is not UTF-8") from exc
    grammar = (
        tree_sitter_typescript.language_tsx
        if PurePosixPath(path).suffix.lower() == ".tsx"
        else tree_sitter_typescript.language_typescript
    )
    tree = Parser(Language(grammar())).parse(source.replace(b"\r\n", b"\n").replace(b"\r", b"\n"))
    if tree.root_node.has_error:
        raise ValueError("TypeScript syntax could not be parsed completely")
    return tree


def index_typescript(graph: "_FileGraph", source: bytes, lines: int) -> None:
    """Index syntax contained in this module; dynamic calls are outside this profile."""
    root = graph.node("module", graph.path, 1, lines)
    path = PurePosixPath(graph.path)
    try:
        tree = parse_typescript_source(graph.path, source)
    except ValueError as exc:
        graph.reasons.add(str(exc))
        return

    segments = {p.lower() for p in path.parts[:-1]}
    is_test = bool(
        segments.intersection({"test", "tests", "__tests__"})
    ) or path.stem.lower().endswith((".test", ".spec"))
    pending = [(tree.root_node, root)]
    while pending:
        node, scope = pending.pop()
        symbol = _declared_name(node)
        if node.type == "call_expression":
            graph.reasons.add("TypeScript call targets were not resolved")
            label = _test_label(node) if is_test else None
            if label:
                symbol = ("function", label)
        if symbol is not None:
            kind, name = symbol
            # Tree-sitter end points are exclusive. An end at column zero belongs to the prior line.
            last = node.end_point.row + int(node.end_point.column != 0)
            scope = graph.node(
                kind, name, node.start_point.row + 1, last, scope, byte_offset=node.start_byte
            )
        pending.extend((child, scope) for child in reversed(node.named_children))
