"""Conservative, syntax-backed feedback candidates for bounded Set admission."""

from collections.abc import Iterable, Iterator
from pathlib import PurePosixPath
from typing import Any

from tree_sitter import Node

from core.typescript_index import parse_typescript_source


def _walk(root: Node) -> Iterator[Node]:
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        pending.extend(reversed(node.named_children))


def _children(node: Node) -> list[Node]:
    return [child for child in node.named_children if child.type != "comment"]


def _token(node: Node, field: str) -> bytes | None:
    child = node.child_by_field_name(field)
    return None if child is None else child.text


def _member(node: Node | None, name: bytes) -> bytes | None:
    if node is None or node.type != "member_expression" or _token(node, "property") != name:
        return None
    obj = node.child_by_field_name("object")
    if obj is None or obj.type != "identifier" or node.child_by_field_name("optional_chain"):
        return None
    return obj.text


def _condition(branch: Node) -> Node | None:
    cond = branch.child_by_field_name("condition")
    if cond is None or cond.type != "parenthesized_expression":
        return None
    exprs = _children(cond)
    return exprs[0] if len(exprs) == 1 else None


def _guard(branch: Node) -> bytes | None:
    if branch.type != "if_statement" or branch.child_by_field_name("alternative"):
        return None
    cond = _condition(branch)
    body = branch.child_by_field_name("consequence")
    if cond is None or cond.type != "binary_expression" or _token(cond, "operator") != b">=":
        return None
    limit = cond.child_by_field_name("right")
    if limit is None or limit.type != "number":
        return None
    literal = limit.text or b""
    if not literal.isdigit() or not literal.strip(b"0"):
        return None
    statements = _children(body) if body and body.type == "statement_block" else [body]
    if len(statements) == 1 and statements[0] and statements[0].type == "throw_statement":
        return _member(cond.child_by_field_name("left"), b"size")
    return None


def _writer(statement: Node, item: bytes) -> bytes | None:
    exprs = _children(statement)
    if statement.type != "expression_statement" or len(exprs) != 1:
        return None
    call = exprs[0]
    if call.type != "call_expression" or call.child_by_field_name("optional_chain"):
        return None
    args = call.child_by_field_name("arguments")
    values = _children(args) if args else []
    if len(values) != 1:
        return None
    value = values[0]
    if value.type == "member_expression":
        obj = value.child_by_field_name("object")
        if obj is None or obj.type != "identifier" or obj.text != item:
            return None
    elif value.type != "identifier" or value.text != item:
        return None
    return _member(call.child_by_field_name("function"), b"add")


def _declarations(statements: list[Node], iterable: Node) -> dict[bytes, Node]:
    sets = {}
    for statement in statements:
        if statement.type != "lexical_declaration" or _token(statement, "kind") != b"const":
            continue
        for decl in _children(statement):
            init, name = decl.child_by_field_name("value"), decl.child_by_field_name("name")
            if init is None or name is None or name.type != "identifier" or not name.text:
                continue
            if init.type == "new_expression" and _token(init, "constructor") == b"Set":
                arguments = init.child_by_field_name("arguments")
                if arguments and any(
                    n.type == "identifier" and n.text == iterable.text for n in _walk(arguments)
                ):
                    continue
                sets[name.text] = name
    return sets


def _straight_line(statement: Node, depth: int = 0) -> bool:
    """Require a possible ordinary fall-through; opaque control flow causes abstention."""
    if depth > 24:
        return False
    if statement.type in {"expression_statement", "lexical_declaration", "empty_statement"}:
        return True
    if statement.type == "statement_block":
        return all(_straight_line(child, depth + 1) for child in _children(statement))
    if statement.type != "if_statement":
        return False
    cond = _condition(statement)
    if cond is None:
        return False
    then = statement.child_by_field_name("consequence")
    alt = statement.child_by_field_name("alternative")
    # Model ordinary dynamic guards only. More complex constant expressions could force a branch.
    if cond.type in {
        "identifier",
        "binary_expression",
        "member_expression",
        "unary_expression",
        "call_expression",
    }:
        if any(n.type in {"true", "false"} for n in _walk(cond)):
            return False
        if not any(
            n.type == "identifier" and n.text not in {b"undefined", b"NaN", b"Infinity"}
            for n in _walk(cond)
        ):
            return False
        if alt is None:
            return True
        return bool(then and _straight_line(then, depth + 1)) or any(
            _straight_line(child, depth + 1) for child in _children(alt)
        )
    return False


def _blocks(loop_body: Node, item: bytes) -> Iterator[list[Node]]:
    """Admit one nested item-dependent branch with a path back to the loop head."""
    body = _children(loop_body)
    yield body
    for i, branch in enumerate(body):
        if branch.type != "if_statement" or branch.child_by_field_name("alternative"):
            continue
        if not all(_straight_line(s) for s in body[:i] + body[i + 1 :]):
            continue
        cond, then = _condition(branch), branch.child_by_field_name("consequence")
        if cond is None or then is None or then.type != "statement_block":
            continue
        if cond.type != "binary_expression" or _token(cond, "operator") not in {b"===", b"!=="}:
            continue
        left, right = cond.child_by_field_name("left"), cond.child_by_field_name("right")
        if left is None or left.type != "member_expression" or _token(left, "object") != item:
            continue
        if right is not None and right.type in {"string", "number", "true", "false"}:
            yield _children(then)


def _private_set(owner: Node, decl: Node, loop: Node, guard: Node, write: Node) -> bool:
    """Reject aliases, shadowing, additional writers and mutation through escaped references."""
    for node in _walk(owner):
        if (
            node.type
            not in {
                "identifier",
                "shorthand_property_identifier",
                "shorthand_property_identifier_pattern",
            }
            or node.text != decl.text
            or node == decl
        ):
            continue
        parent = node.parent
        if parent is None:
            return False
        if node.start_byte >= loop.end_byte and parent.type == "spread_element":
            continue
        if parent.type != "member_expression" or parent.child_by_field_name("object") != node:
            return False
        prop = _token(parent, "property")
        if prop == b"size" and parent.parent == _condition(guard):
            continue
        invocation = parent.parent
        if (
            invocation is None
            or invocation.type != "call_expression"
            or invocation.child_by_field_name("function") != parent
        ):
            return False
        if prop != b"add" or invocation.parent != write:
            return False
    return True


def _record(path: str, decl: Node, loop: Node, guard: Node, write: Node) -> dict[str, Any]:
    def evidence(node: Node, explanation: str) -> dict[str, Any]:
        return {
            "kind": "code",
            "note": explanation,
            "span": {
                "path": path,
                "start_line": node.start_point.row + 1,
                "end_line": node.end_point.row + int(node.end_point.column != 0),
            },
        }

    reject = "At or above the positive size limit the guard throws before admission."
    change = (
        "Adding a previously absent iteration key increases the size tested on a later iteration."
    )
    return {
        "id": "L001",
        "name": "Bounded set admission",
        "type": "B",
        "pattern": "other",
        "status": "candidate",
        "confidence": "low",
        "elements": [
            {"id": "E1", "name": "Admitted distinct keys", "role": "stock"},
            {"id": "E2", "name": "Admission of another key", "role": "actuator"},
        ],
        "links": [
            {
                "id": "K1",
                "from": "E1",
                "to": "E2",
                "kind": "control",
                "polarity": "-",
                "mechanism": reject,
                "evidence": [evidence(guard, reject)],
            },
            {
                "id": "K2",
                "from": "E2",
                "to": "E1",
                "kind": "data",
                "polarity": "+",
                "mechanism": change,
                "evidence": [evidence(write, change)],
            },
        ],
        "evidence": [
            evidence(decl, "This local Set is created before the iteration."),
            evidence(loop, "A for-of iteration reuses the same collection."),
        ],
    }


def detect_typescript_loops(
    sources: Iterable[tuple[str, bytes]], *, warnings: list[dict[str, str]]
) -> list[dict[str, Any]]:
    found = []
    for path, source in sources:
        if PurePosixPath(path).suffix.lower() not in {".ts", ".tsx"}:
            continue
        try:
            tree = parse_typescript_source(path, source)
        except ValueError as exc:
            warnings.append({"path": path, "reason": str(exc)})
            continue
        root = tree.root_node
        # Any local value binding named Set could replace the builtin constructor.
        if any(
            (
                node.type == "identifier"
                or (
                    node.type == "type_identifier"
                    and node.parent
                    and node.parent.type
                    in {
                        "class",
                        "class_declaration",
                        "abstract_class_declaration",
                        "enum_declaration",
                    }
                )
            )
            and node.text == b"Set"
            and not (
                node.parent
                and node.parent.type == "new_expression"
                and node.parent.child_by_field_name("constructor") == node
            )
            for node in _walk(root)
        ):
            continue
        for loop in _walk(root):
            if loop.type != "for_in_statement" or _token(loop, "operator") != b"of":
                continue
            body, owner = loop.child_by_field_name("body"), loop.parent
            item, iterable = loop.child_by_field_name("left"), loop.child_by_field_name("right")
            if not (
                body
                and body.type == "statement_block"
                and owner
                and owner.type == "statement_block"
                and owner.parent
                and owner.parent.type
                in {
                    "function_declaration",
                    "method_definition",
                    "arrow_function",
                    "function_expression",
                }
                and item
                and item.type == "identifier"
                and item.text
                and iterable
                and iterable.type == "identifier"
            ):
                continue
            statements = _children(owner)
            prefix = statements[: statements.index(loop)]
            if not all(_straight_line(stmt) for stmt in prefix):
                continue
            sets = _declarations(prefix, iterable)
            for block in _blocks(body, item.text):
                for i, (guard, write) in enumerate(zip(block, block[1:])):
                    name = _guard(guard)
                    if not name or name not in sets or _writer(write, item.text) != name:
                        continue
                    if not all(_straight_line(s) for s in block[:i] + block[i + 2 :]):
                        continue
                    if _private_set(owner, sets[name], loop, guard, write):
                        found.append(
                            (path, write.start_byte, _record(path, sets[name], loop, guard, write))
                        )
    ordered = [record for _, _, record in sorted(found, key=lambda item: (item[0], item[1]))]
    for index, record in enumerate(ordered, 1):
        record["id"] = f"L{index:03d}"
    return ordered
