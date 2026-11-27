"""T-091: pinned blobs share a parser launch, never declarations across files."""

import subprocess
from pathlib import Path

import pytest

from orchestration import slicing
from orchestration.native_slicing import native_batch


@pytest.mark.parametrize("language", ["go", "java"])
def test_batch_preserves_symbol_rows_and_empty_files(language, monkeypatch):
    if language == "go":
        prefix, suffix = "package p\n", "\n"
        text, syntax = "func Value() int { return 7 }", "func Value() int {\n\treturn 7\n}"
        name, names = "Value", ["int"]
    else:
        prefix, suffix = "class Number {\n ", "\n}\n"
        text, syntax = "int value(){ return 7; }", "\nint value() {\n    return 7;\n}"
        name, names = "value", ["enclosing Java type"]

    empty = f"empty/Number.{language}"
    sources = {empty: (prefix + suffix).encode()}
    for n in [7, 8, 9]:
        sources[f"space {n}/Number.{language}"] = (
            prefix + text.replace("7", str(n)) + suffix
        ).encode()

    launches = []
    popen = subprocess.Popen

    def launch(args, *rest, **kwargs):
        launches.append(args)
        return popen(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", launch)
    rows = native_batch(language, sources)
    assert 1 <= len(launches) <= 2, launches  # A separate build and execution are also valid.
    assert rows.keys() == sources.keys()
    assert rows[empty] == []
    for n in [7, 8, 9]:
        (row,) = rows[f"space {n}/Number.{language}"]
        assert row["Version"]
        assert row == {
            "Name": name,
            "First": 2,
            "Last": 2,
            "Text": text.replace("7", str(n)),
            "Syntax": syntax.replace("7", str(n)),
            "Names": names,
            "Version": row["Version"],
        }


def test_extract_groups_unique_cited_blobs_by_language(monkeypatch, tmp_path):
    blobs = {f"{n}/Same.{lang}": b"blob" for n in range(3) for lang in ("java", "go")}
    calls = []

    def batch(language, sources):
        calls.append((language, sources))
        return {
            path: [
                {
                    "Name": "f",
                    "First": 1,
                    "Last": 1,
                    "Version": "fixture",
                    "Text": "f",
                    "Syntax": "f",
                    "Names": [],
                }
            ]
            for path in sources
        }

    monkeypatch.setattr(slicing, "native_batch", batch)
    monkeypatch.setattr(slicing, "cited_blobs", lambda *_: blobs)
    paths = [*blobs, *blobs]
    items = [
        {
            "id": str(n),
            "code": {"citation": 0},
            "evidence": [{"span": {"path": path, "symbol": "f", "start_line": 1, "end_line": 1}}],
        }
        for n, path in enumerate(paths)
    ]
    slicing.extract(tmp_path, "pinned", {"items": items})
    assert len(calls) == 2
    assert dict(calls) == {
        lang: {p: b for p, b in blobs.items() if Path(p).suffix == f".{lang}"}
        for lang in ("go", "java")
    }
