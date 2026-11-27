import json

import pytest

from core.source_index import build_structure

COMMIT = "1" * 40


def test_golden_symbols_sections_and_calls() -> None:
    sources = [
        (
            "src/service.py",
            b"def helper():\n    pass\nclass Service:\n    async def run(self):\n        def inner():\n            helper()\n        return inner()\n",
        ),
        (
            "guide.md",
            b"# Behavior\r\nSee implementation.\r\n## Retry ###\r\nTry again.\r\n# Notes\r\n",
        ),
    ]
    graph = build_structure(COMMIT, sources)
    assert graph == build_structure(COMMIT, reversed(sources))
    assert graph["commit"] == COMMIT
    assert [
        (n["kind"], n["name"], n["span"]["start_line"], n["span"]["end_line"])
        for n in graph["nodes"]
    ] == [
        ("file", "guide.md", 1, 5),
        ("section", "Behavior", 1, 4),
        ("section", "Retry", 3, 4),
        ("section", "Notes", 5, 5),
        ("function", "helper", 1, 2),
        ("module", "src/service.py", 1, 7),
        ("class", "Service", 3, 7),
        ("function", "run", 4, 7),
        ("function", "inner", 5, 6),
    ]
    names = {n["id"]: n["name"] for n in graph["nodes"]}
    assert {
        (names[e["source"]], names[e["target"]], e["confidence"], e["span"]["start_line"])
        for e in graph["edges"]
        if e["kind"] == "calls"
    } == {("inner", "helper", "low", 6)}
    assert {
        (names[e["source"]], names[e["target"]]) for e in graph["edges"] if e["kind"] == "contains"
    } == {
        ("guide.md", "Behavior"),
        ("Behavior", "Retry"),
        ("guide.md", "Notes"),
        ("src/service.py", "helper"),
        ("src/service.py", "Service"),
        ("Service", "run"),
        ("run", "inner"),
    }
    assert graph["warnings"] == [
        {"path": "src/service.py", "reason": "Unresolved Python call targets were omitted"}
    ]


def test_ambiguous_calls_and_decorators() -> None:
    code = b"""def apply():
    pass
def other():
    pass
@apply()
def sample(other):
    other()
    obj.apply()
    apply(); apply()
    return [apply() for i in things]
"""
    graph = build_structure(COMMIT, [("code.py", code)])
    calls = [e for e in graph["edges"] if e["kind"] == "calls"]
    assert {(e["source"], e["span"]["start_line"]) for e in calls} == {
        ("module:1:code.py", 5),
        ("function:6:code.py", 9),
    }
    assert len(calls) == 2
    assert {w["reason"] for w in graph["warnings"]} == {
        "Unresolved Python call targets were omitted",
        "Calls inside implicit Python scopes were omitted",
    }


def test_markdown_fences_comments_and_duplicates() -> None:
    text = b"""# About
````python
# ignored
```
 # still ignored
````
    # indented
<!--
# hidden
-->
# About ##
~~~ 
## fenced
~~~
"""
    graph = build_structure(COMMIT, [("UPPER.MD", text)])
    titles = [node for node in graph["nodes"] if node["kind"] == "section"]
    assert [(n["name"], n["span"]["start_line"], n["span"]["end_line"]) for n in titles] == [
        ("About", 1, 10),
        ("About", 11, 14),
    ]
    assert len({n["id"] for n in titles}) == 2


def test_partial_files_remain_auditable_without_false_spans() -> None:
    graph = build_structure(
        COMMIT,
        [
            ("Empty.py", b""),
            ("broken.py", b"def secret_TOKEN(:\n"),
            ("README.md", b"\xff\n"),
            ("Source.JAVA", b"class Source {}\n"),
            ("page.rst", b"Document"),
        ],
    )
    reasons = {w["path"]: w["reason"] for w in graph["warnings"]}
    assert reasons == {
        "Empty.py": "Empty file has no evidence lines",
        "broken.py": "Python syntax or encoding could not be parsed",
        "README.md": "Markdown source is not UTF-8",
        "Source.JAVA": "Only file-level evidence is indexed for this format",
        "page.rst": "Only file-level evidence is indexed for this format",
    }
    assert all(n["span"]["start_line"] == n["span"]["end_line"] == 1 for n in graph["nodes"])
    assert "Empty.py" not in {n["span"]["path"] for n in graph["nodes"]}
    assert "secret_TOKEN" not in json.dumps(graph)


@pytest.mark.parametrize("path", ["", ".", "./a/b", "/a", "a/../b", "a//b"])
def test_requires_canonical_paths(path: str) -> None:
    with pytest.raises(ValueError, match="canonical"):
        build_structure(COMMIT, [(path, b"pass")])


def test_duplicate_path_rejected() -> None:
    with pytest.raises(ValueError, match="Duplicate"):
        build_structure(COMMIT, [("a.py", b""), ("a.py", b"pass")])


def test_source_codec_cannot_introduce_phantom_evidence_lines() -> None:
    blob = b"# coding: unicode_escape\n# data\\ndef phantom(): pass\n"
    graph = build_structure(COMMIT, [("text.py", blob)])
    assert [(n["kind"], n["span"]["end_line"]) for n in graph["nodes"]] == [("module", 2)]
    assert graph["warnings"]


def test_latin1_symbols_use_physical_source_lines() -> None:
    graph = build_structure(COMMIT, [("a.py", b"# coding: latin-1\rdef caf\xe9(): pass\r")])
    assert graph["nodes"][-1]["name"] == "caf\xe9"
    assert graph["nodes"][-1]["span"]["start_line"] == 2


def test_empty_header_closes_section_and_html_block_is_skipped() -> None:
    blob = b"# Match\n## child\ntext\n#\nmore\n\n<div>\n## false\n</div>\n\n## Next\n"
    graph = build_structure(COMMIT, [("x.md", blob)])
    titles = {n["name"]: n["span"]["end_line"] for n in graph["nodes"] if n["kind"] == "section"}
    assert titles == {"Match": 3, "child": 3, "Next": 11}
    assert {g["reason"] for g in graph["warnings"]} >= {"Untitled Markdown heading"}


def test_markdown_reports_unsupported_setext_and_skips_front_matter() -> None:
    text = b"---\n# metadata comment\ntype: guide\n---\nTitle\n=====\n\n# Policy\ntext\n"
    graph = build_structure(COMMIT, [("guide.md", text)])
    assert [n["name"] for n in graph["nodes"] if n["kind"] == "section"] == ["Policy"]
    assert any("Setext" in gap["reason"] for gap in graph["warnings"])
