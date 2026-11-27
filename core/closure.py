"""Collect statically bound same-file Python helpers and report outstanding dependencies."""

import ast
import builtins
import symtable
from pathlib import PurePosixPath
from typing import Any

from core.source_index import parse_python_source, python_name_bindings

type Document = dict[str, Any]


def python_closure(source: bytes, span: Document) -> tuple[list[Document], list[str]]:
    path = span["path"]
    tree = parse_python_source(path, source)
    text = source.decode("utf-8-sig")
    names = python_name_bindings(tree)
    definitions = {
        n.name: n
        for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        and names[n.name] == 1
        and "*" not in names
    }
    root = symtable.symtable(text, path, "exec")
    tables = {(t.get_name(), t.get_lineno()): t for t in root.get_children()}
    start = definitions.get(span["symbol"])
    # A method's receiver and containing class are required even when the method parses alone.
    if start is None or start.end_lineno != span["end_line"]:
        return [], [f"{PurePosixPath(path).name}: enclosing definition or dynamic binding"]
    pending = [start]
    visited = set()
    missing = set()
    pieces = []
    while pending:
        node = pending.pop()
        if node.name in visited:
            continue
        visited.add(node.name)
        table = tables.get((node.name, node.lineno))
        if table is None:
            missing.add(f"{node.name}: unresolved scope")
            continue
        deps: set[str] = set()
        todo = [table]
        while todo:
            t = todo.pop()
            deps.update(
                s.get_name() for s in t.get_symbols() if s.is_global() and s.is_referenced()
            )
            todo.extend(t.get_children())
        # Names in decorators, default values and annotations can resolve at definition time.
        for expr in [*node.decorator_list, node.args, node.returns]:
            if expr is not None:
                deps.update(n.id for n in ast.walk(expr) if isinstance(n, ast.Name))
        for child in ast.walk(node):
            if isinstance(child, ast.Import):
                missing.update(a.name for a in child.names)
            if isinstance(child, ast.ImportFrom):
                missing.add("." * child.level + (child.module or ""))
            if isinstance(child, ast.Attribute):
                missing.add("attribute:" + child.attr)
        for dep in sorted(deps):
            if dep in definitions:
                pending.append(definitions[dep])
            elif dep in names or not hasattr(builtins, dep):
                missing.add(dep)
        if node is not start:
            first = min([node.lineno, *[d.lineno for d in node.decorator_list]])
            body = ast.get_source_segment(text, node)
            if body is None:
                raise ValueError("Missing dependency source.")
            pieces.append(
                {
                    "span": {
                        "path": path,
                        "symbol": node.name,
                        "start_line": first,
                        "end_line": node.end_lineno,
                    },
                    "text": "\n".join([*text.split("\n")[first - 1 : node.lineno - 1], body]),
                }
            )
    return sorted(pieces, key=lambda p: p["span"]["start_line"]), sorted(missing)
