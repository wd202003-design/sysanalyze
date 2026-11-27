"""Syntax-derived symbol slices and conservative SPDX identification for pinned source."""

import ast
import hashlib
import json
import re
from collections import Counter
from pathlib import PurePosixPath
from typing import Any

from core.source_index import parse_python_source
from core.typescript_index import parse_typescript_source

type Document = dict[str, Any]

# Recognize complete, simple identifiers from this reviewed set. Compound expressions stay unknown.
_LICENSES = frozenset(
    {
        "MIT",
        "Apache-2.0",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "ISC",
        "MPL-2.0",
        "GPL-2.0-only",
        "GPL-3.0-only",
        "LGPL-3.0-only",
        "Unlicense",
        "CC0-1.0",
    }
)


_MIT_BODY = 'Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions: The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software. THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.'


def detect_license(source: bytes, licenses: list[bytes]) -> str:
    identifiers: set[str] = set()
    header = re.compile(
        r"\s*(?:#|//|/\*+|\*|<!--)?\s*SPDX-License-Identifier:\s*([A-Za-z0-9.-]+)\s*(?:\*/|-->)?\s*"
    )
    for idx, blob in enumerate([source, *licenses]):
        lines = blob.decode("utf-8", errors="replace").splitlines()
        found = False
        for line in lines[:40]:
            stripped = line.strip()
            if (
                idx == 0
                and stripped
                and not stripped.startswith(("#", "//", "/*", "*", "*/", "<!--"))
            ):
                break
            if "SPDX-License-Identifier:" in line:
                match = header.fullmatch(line)
                identifiers.add(match[1] if match and match[1] in _LICENSES else "NOASSERTION")
                found = True
        if idx and not found:
            body = " ".join(
                line.strip()
                for line in lines
                if line.strip()
                and line.strip() not in {"MIT License", "The MIT License (MIT)"}
                and not line.strip().lower().startswith("copyright ")
            )
            identifiers.add("MIT" if body == _MIT_BODY else "NOASSERTION")
    return next(iter(identifiers)) if len(identifiers) == 1 else "NOASSERTION"


def ast_hash(language: str, syntax: str) -> str:
    payload = json.dumps(
        ["sysanalyze-symbol-v1", language, syntax], ensure_ascii=True, separators=(",", ":")
    )
    return "sha256:" + hashlib.sha256(payload.encode()).hexdigest()


def symbol_syntax(path: str, source: bytes, span: Document) -> tuple[str, str, list[str], str]:
    """Require an exact declaration range. Return language, normalized syntax and unresolved names."""
    first, last, name = span["start_line"], span["end_line"], span["symbol"]
    if path.endswith(".py"):
        tree = parse_python_source(path, source)
        for node in ast.walk(tree):
            if (
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and node.name == name
                and min([node.lineno, *[d.lineno for d in node.decorator_list]]) == first
                and node.end_lineno == last
            ):
                # Keep all loaded names, even when another nested scope binds the same name.
                # A loaded name is a reference for follow-up, never proof of resolution.
                names = {
                    n.id
                    for n in ast.walk(node)
                    if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
                }
                names.update(n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute))
                text = source.decode("utf-8-sig").replace("\r\n", "\n")
                prefix = text.split("\n")[first - 1 : node.lineno - 1]
                snippet = ast.get_source_segment(text, node)
                if not snippet:
                    raise ValueError("Missing Python source segment.")
                return (
                    "python",
                    ast.dump(node, include_attributes=False),
                    sorted(names),
                    "\n".join([*prefix, snippet]),
                )
    elif PurePosixPath(path).suffix in {".ts", ".tsx", ".mts", ".cts"}:
        root = parse_typescript_source(path, source).root_node
        if root.has_error:
            raise ValueError("Invalid syntax.")
        pending = [root]
        while pending:
            current = pending.pop()
            declared = current.child_by_field_name("name")
            if (
                current.type
                in {
                    "function_declaration",
                    "class_declaration",
                    "method_definition",
                    "variable_declarator",
                }
                and declared
                and declared.text == name.encode()
                and current.start_point.row + 1 == first
                and current.end_point.row + 1 == last
            ):
                tokens = []
                names = set()
                stack = [current]
                while stack:
                    child = stack.pop()
                    if child.type == "comment":
                        continue
                    tokens.append(
                        (
                            child.type,
                            len([c for c in child.children if c.type != "comment"]),
                            (child.text or b"").decode() if not child.children else None,
                        )
                    )
                    if child.type in {"identifier", "property_identifier", "type_identifier"}:
                        names.add((child.text or b"").decode())
                    stack.extend(reversed(child.children))
                return (
                    "typescript",
                    json.dumps(tokens, ensure_ascii=True),
                    sorted(names - {name}),
                    (current.text or b"").decode(),
                )
            pending.extend(current.named_children)
    raise ValueError("Citation does not match one supported complete named declaration.")


def score_symbols(graph: Document, loops: list[Document]) -> list[Document]:
    calls: Counter[str] = Counter()
    for edge in graph["edges"]:
        if edge["kind"] == "calls":
            calls.update((edge["source"], edge["target"]))
    ranked = []
    for node in graph["nodes"]:
        if node["kind"] not in {"function", "class"}:
            continue
        span = node["span"]
        signals = {
            "loop_member": 0,
            "stock_write": 0,
            "boundary": 0,
            "call_degree": calls[node["id"]],
        }

        def covers(citation: Document) -> bool:
            location = citation.get("span", {})
            return bool(
                location
                and location["path"] == span["path"]
                and span["start_line"]
                <= location["start_line"]
                <= location["end_line"]
                <= span["end_line"]
            )

        for loop in loops:
            roles = {element["id"]: element["role"] for element in loop["elements"]}
            if any(covers(c) for c in loop.get("evidence", [])):
                signals["loop_member"] = 1
            for link in loop["links"]:
                if any(covers(c) for c in link.get("evidence", [])):
                    signals["loop_member"] = 1
                    if roles[link["to"]] == "stock" and link["kind"] == "data":
                        signals["stock_write"] = 1
                    if "boundary" in {roles[link["from"]], roles[link["to"]]}:
                        signals["boundary"] = 1
        ranked.append(
            {
                "symbol": node["name"],
                "span": span,
                "signals": signals,
                "score": sum(signals.values()),
            }
        )
    return sorted(
        ranked, key=lambda r: (-r["score"], r["span"]["path"], r["span"]["start_line"], r["symbol"])
    )
