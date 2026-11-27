"""Deterministic inventory of ordinary files in a pinned Git tree."""

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath


@dataclass(frozen=True)
class Inventory:
    files: int
    sources: int
    documents: int
    languages: tuple[str, ...]


def inventory(paths: Iterable[PurePosixPath]) -> Inventory:
    """Paths are relative to the analyzed repository root."""
    extensions = {
        ".go": "go",
        ".py": "python",
        ".java": "java",
        ".ts": "typescript",
        ".tsx": "typescript",
        ".mts": "typescript",
        ".cts": "typescript",
    }
    languages: set[str] = set()
    files = sources = documents = 0
    for path in paths:
        files += 1
        suffix = path.suffix.lower()
        if language := extensions.get(suffix):
            sources += 1
            languages.add(language)
        elif suffix in {".md", ".rst", ".txt"} or path.name.casefold() == "readme":
            documents += 1
    return Inventory(files, sources, documents, tuple(sorted(languages)))
