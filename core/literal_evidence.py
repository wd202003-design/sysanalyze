"""Locate literal text in immutable Git blobs without emitting their contents."""

import re
from collections.abc import Iterable, Iterator
from heapq import nsmallest
from pathlib import PurePosixPath
from typing import Any

from core.evidence_lookup import EvidenceLookupError


def lookup_literal(
    commit: str, sources: Iterable[tuple[str, bytes]], text: str, limit: int
) -> dict[str, Any]:
    """Count matching physical lines, returning at most limit locations sorted by path and line."""
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise EvidenceLookupError("expected a full commit ID")
    if not text.strip() or re.search(r"[\x00\r\n\v\f\x1c-\x1e\x85\u2028\u2029]", text):
        raise EvidenceLookupError("expected a nonblank single-line literal")
    if type(limit) is not int or limit < 1:
        raise EvidenceLookupError("limit must be a positive integer")

    total = 0
    warnings: list[dict[str, str]] = []
    seen: set[str] = set()

    def coordinates() -> Iterator[tuple[str, int]]:
        nonlocal total
        for path, blob in sources:
            relpath = PurePosixPath(path)
            if (
                not relpath.parts
                or relpath.is_absolute()
                or ".." in relpath.parts
                or str(relpath) != path
                or "\0" in path
                or path in seen
            ):
                raise EvidenceLookupError("expected unique canonical repository-relative paths")
            seen.add(path)
            if b"\0" in blob:
                warnings.append({"path": path, "reason": "binary_blob"})
                continue
            try:
                content = blob.decode("utf-8-sig")
            except UnicodeDecodeError:
                warnings.append({"path": path, "reason": "invalid_utf8"})
                continue
            # Git line numbers advance at LF, including the LF in a CRLF pair.
            for number, line in enumerate(content.split("\n"), 1):
                if text in line:
                    total += 1
                    yield path, number

    locations = nsmallest(limit, coordinates())
    return {
        "commit": commit,
        "total": total,
        "results": [
            {"span": {"path": path, "start_line": line, "end_line": line}}
            for path, line in locations
        ],
        "coverage_warnings": sorted(warnings, key=lambda warning: warning["path"]),
    }
