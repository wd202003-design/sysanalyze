"""Check model citations against physical lines of ordinary files in a pinned Git tree."""

from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any


def citation_errors(loop: dict[str, Any], commit: str, lines: Mapping[str, int]) -> list[str]:
    """Validate source coordinates in a schema-checked loop against repository-root paths."""
    errors = []

    def check_span(span: dict[str, Any], location: str) -> None:
        path = span["path"]
        parsed = PurePosixPath(path)
        if (
            not parsed.parts
            or parsed.is_absolute()
            or ".." in parsed.parts
            or str(parsed) != path
            or not 1 <= span["start_line"] <= span["end_line"] <= lines.get(path, 0)
        ):
            errors.append(location)

    for element in loop["elements"]:
        for index, span in enumerate(element.get("spans", [])):
            check_span(span, f"{element['id']}/spans/{index}")
    for owner in [loop, *loop["links"], *loop.get("delays", [])]:
        for index, evidence in enumerate(owner.get("evidence", [])):
            location = f"{owner.get('id', owner.get('link_id'))}/evidence/{index}"
            if evidence.get("commit", commit) != commit or "span" not in evidence:
                errors.append(location)
            else:
                check_span(evidence["span"], location)
    return errors


def line_count(blob: bytes) -> int:
    """Git coordinates advance at LF. A trailing newline does not create another line."""
    if b"\0" in blob:
        return 0
    return blob.count(b"\n") + int(bool(blob) and not blob.endswith(b"\n"))
