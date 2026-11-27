"""Enforce the one-way Python package dependencies from ARCH.md."""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("layer", "forbidden"),
    [
        ("core", {"orchestration", "cli", "integrations"}),
        ("orchestration", {"cli", "integrations"}),
        ("cli", {"integrations"}),
        ("integrations", {"core", "orchestration", "cli"}),
    ],
)
def test_layer_imports(layer: str, forbidden: set[str]) -> None:
    violations = []
    for source in sorted((ROOT / layer).rglob("*.py")):
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                modules = [node.module]
            else:
                continue
            for module in modules:
                if module.partition(".")[0] in forbidden:
                    violations.append(f"{source.relative_to(ROOT)}:{node.lineno} imports {module}")

    assert not violations, "\n".join(violations)
