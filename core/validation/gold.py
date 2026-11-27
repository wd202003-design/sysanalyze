"""Additional invariants for independently reviewed evidence locations."""

from pathlib import PurePosixPath
from typing import Any


def gold_errors(document: dict[str, Any]) -> list[str]:
    """Check repository-relative paths, inclusive intervals and duplicate annotations."""
    seen: set[tuple[str, str, str, int, int]] = set()
    errors = []
    for index, entry in enumerate(document["expected"]):
        span = entry["span"]
        path = span["path"]
        if path == "." or PurePosixPath(path).as_posix() != path or "\0" in path:
            errors.append(f"expected/{index}/span/path: expected a canonical Git path")
        start, end = span["start_line"], span["end_line"]
        if end < start:
            errors.append(f"expected/{index}/span/end_line: precedes start_line")
        key = (entry["kind"], entry["name"], path, start, end)
        if key in seen:
            errors.append(f"expected/{index}: duplicate evidence annotation")
        seen.add(key)
    return errors
