import json

import pytest

from core.evidence_lookup import EvidenceLookupError
from core.literal_evidence import lookup_literal

COMMIT = "abcde" * 8


def test_literal_across_source_test_and_documentation():
    files = [
        ("service.ts", b'\xef\xbb\xbfexport const guard = "draft.[1]";\r\n'),
        ("test.ts", b"// draft1\r\n// draft.[1] draft.[1]\r\n"),
        ("README.md", b"# Usage\r\nA draft.[1] example\r\nA DRAFT.[1] example\n"),
    ]
    result = lookup_literal(COMMIT, iter(files), "draft.[1]", 5)
    assert result == {
        "commit": COMMIT,
        "total": 3,
        "results": [
            {"span": {"path": "README.md", "start_line": 2, "end_line": 2}},
            {"span": {"path": "service.ts", "start_line": 1, "end_line": 1}},
            {"span": {"path": "test.ts", "start_line": 2, "end_line": 2}},
        ],
        "coverage_warnings": [],
    }
    assert "draft.[1]" not in json.dumps(result)
    truncated = lookup_literal(COMMIT, reversed(files), "draft.[1]", 2)
    assert truncated["total"] == 3 and truncated["results"] == result["results"][:2]


def test_unicode_and_git_physical_line_numbers():
    assert lookup_literal(COMMIT, [("docs.md", "x\u2028术语\n\n术语\n".encode())], "术语", 5)[
        "results"
    ] == [
        {"span": {"path": "docs.md", "start_line": 1, "end_line": 1}},
        {"span": {"path": "docs.md", "start_line": 3, "end_line": 3}},
    ]


def test_coverage_warnings_no_partial_hits_or_text():
    result = lookup_literal(
        COMMIT,
        [("z.ts", b"\xffsensitive\n"), ("a.ts", b"sensitive\0"), ("ok.ts", b"some text")],
        "sensitive",
        1,
    )
    assert result["results"] == [] and result["total"] == 0
    assert result["coverage_warnings"] == [
        {"path": "a.ts", "reason": "binary_blob"},
        {"path": "z.ts", "reason": "invalid_utf8"},
    ]
    assert "sensitive" not in json.dumps(result)


@pytest.mark.parametrize("text", ["", " ", "a\nb", "a\rb", "a\0b", "a\u2028b"])
def test_rejects_invalid_literal(text):
    with pytest.raises(EvidenceLookupError):
        lookup_literal(COMMIT, [], text, 1)


@pytest.mark.parametrize("limit", [True, 0, -1, 1.5])
def test_rejects_invalid_limit(limit):
    with pytest.raises(EvidenceLookupError):
        lookup_literal(COMMIT, [], "draft", limit)


@pytest.mark.parametrize("path", [".", "../x", "dir//x", "/root", "a\0b"])
def test_rejects_invalid_source_paths(path):
    with pytest.raises(EvidenceLookupError):
        lookup_literal(COMMIT, [(path, b"x")], "x", 1)


def test_rejects_duplicate_input_and_invalid_commit():
    with pytest.raises(EvidenceLookupError):
        lookup_literal(COMMIT, [("a", b"x"), ("a", b"x")], "x", 1)
    with pytest.raises(EvidenceLookupError):
        lookup_literal("HEAD", [], "x", 1)
