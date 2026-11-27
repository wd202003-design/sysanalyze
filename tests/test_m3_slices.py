import json
from pathlib import Path

import pytest

from core.keycode import ast_hash, detect_license, score_symbols, symbol_syntax
from orchestration.native_slicing import native_batch

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("source", "licenses", "result"),
    [
        (b"# SPDX-License-Identifier: MIT", [], "MIT"),
        (b"// SPDX-License-Identifier: GPL-2.0-only", [b"Unrecognized"], "NOASSERTION"),
        (b"# SPDX-License-Identifier: MIT OR ISC", [], "NOASSERTION"),
        (
            b"# SPDX-License-Identifier: MIT",
            [b"SPDX-License-Identifier: Apache-2.0"],
            "NOASSERTION",
        ),
        (b'x = """\n# SPDX-License-Identifier: MIT\n"""', [], "NOASSERTION"),
        (b"", [], "NOASSERTION"),
    ],
)
def test_license(source, licenses, result):
    assert detect_license(source, licenses) == result


def test_normalizer_and_score():
    span = {"start_line": 1, "end_line": 2, "symbol": "f"}
    src = b"def f(x):\n    return x+1"
    lang, syntax, _, snippet = symbol_syntax("source.py", src, span)
    assert snippet == src.decode()
    assert ast_hash(lang, syntax) == ast_hash(
        lang, symbol_syntax("source.py", src.replace(b"+1", b" + 1 # note"), span)[1]
    )
    assert ast_hash(lang, syntax) != ast_hash(
        lang, symbol_syntax("source.py", src.replace(b"+1", b"+2"), span)[1]
    )
    graph = json.loads((ROOT / "examples/structure.example.json").read_text())
    ranked = score_symbols(graph, [])
    assert ranked[0]["score"] == ranked[0]["signals"]["call_degree"] == 1


@pytest.mark.parametrize(
    ("language", "source", "name"),
    [
        ("go", b"package p\nfunc Double(x int) int { return 2*x }\n", "Double"),
        ("java", b"class MathExample { int twice(int x) {return 2*x;} }", "twice"),
    ],
)
def test_native_parser_extracts_exact_declaration(language, source, name):
    row = native_batch(language, {"source": source})["source"][0]
    assert row["Name"] == name and row["First"] == row["Last"]
    assert row["Text"].encode() in source
    assert "class MathExample" not in row["Text"]
    assert "x" in row["Names"]


def test_ts_normalizer_preserves_literal_values_and_omits_comments():
    code = b"export function twice(x: number){return 2*x;}"
    span = {"start_line": 1, "end_line": 1, "symbol": "twice"}
    result = symbol_syntax("value.ts", code, span)
    assert result[3].startswith("function twice")
    assert (
        result[1]
        == symbol_syntax("value.ts", code.replace(b"return", b"/* note */ return"), span)[1]
    )
    assert result[1] != symbol_syntax("value.ts", code.replace(b"2*x", b"3*x"), span)[1]


def test_transitive_same_file_dependency_and_unresolved_import():
    from core.closure import python_closure

    src = b"from other import external\ndef leaf(x): return external(x)\ndef helper(x): return leaf(x)\ndef main(x): return helper(x)"
    pieces, missing = python_closure(
        src, {"path": "s.py", "symbol": "main", "start_line": 4, "end_line": 4}
    )
    assert [p["span"]["symbol"] for p in pieces] == ["leaf", "helper"]
    assert missing == ["external"]


def test_semantic_hash_matches_formatting_and_keeps_language():
    syntax = "(same tree)"
    assert ast_hash("go", syntax) != ast_hash("java", syntax)
