"""S-09 standalone grammar probe; use the isolated environment in docs/language-backends.md."""

from collections.abc import Iterator
from importlib.metadata import version

import tree_sitter_go
import tree_sitter_java
from tree_sitter import LANGUAGE_VERSION, MIN_COMPATIBLE_LANGUAGE_VERSION, Language, Node, Parser


def walk(node: Node) -> Iterator[Node]:
    yield node
    for child in node.named_children:
        yield from walk(child)


def check(language: Language, source: bytes, declaration: str, call: str, field: str) -> None:
    assert MIN_COMPATIBLE_LANGUAGE_VERSION <= language.abi_version <= LANGUAGE_VERSION
    parser = Parser(language)
    root = parser.parse(source).root_node
    assert not root.has_error
    declarations = []
    calls = []
    for node in walk(root):
        if node.type != declaration:
            continue
        name = node.child_by_field_name("name")
        assert name and name.text
        declarations.append((name.text, node.start_point.row + 1, node.end_point.row + 1))
        for child in walk(node):
            if child.type == call:
                target = child.child_by_field_name(field)
                assert target and target.text
                calls.append((name.text, target.text, child.start_point.row + 1))
    assert declarations == [(b"target", 2, 2), (b"caller", 3, 6)], declarations
    assert calls == [(b"caller", b"target", 5)], calls
    assert parser.parse(source.replace(b"target()", b"target(", 1)).root_node.has_error
    print(
        f"ABI={language.abi_version}; declarations={declarations}; calls={calls}; invalid=detected"
    )


if __name__ == "__main__":
    print(
        f"tree-sitter={version('tree-sitter')}; supported ABI={MIN_COMPATIBLE_LANGUAGE_VERSION}..{LANGUAGE_VERSION}"
    )
    print(f"Go {version('tree-sitter-go')}")
    check(
        Language(tree_sitter_go.language()),
        b'package p\nfunc target() {}\nfunc caller() {\n _ = "target()"\n target()\n}\n',
        "function_declaration",
        "call_expression",
        "function",
    )
    print(f"Java {version('tree-sitter-java')}")
    check(
        Language(tree_sitter_java.language()),
        b'class Probe {\n void target() {}\n void caller() {\n  String s = "target()";\n  target();\n }\n}\n',
        "method_declaration",
        "method_invocation",
        "name",
    )
