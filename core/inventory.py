"""Deterministic inventory of ordinary files in a pinned Git tree."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath


@dataclass(frozen=True)
class Inventory:
    files: int
    sources: int
    documents: int
    languages: tuple[str, ...]
    coverage_gaps: tuple[tuple[str, int], ...] = ()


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
    # An explicit heuristic avoids counting arbitrary assets as unsupported source.
    source_like = {
        ".c",
        ".cc",
        ".cpp",
        ".cxx",
        ".h",
        ".hpp",
        ".cs",
        ".js",
        ".jsx",
        ".cjs",
        ".mjs",
        ".vue",
        ".lua",
        ".pl",
        ".pm",
        ".rs",
        ".rb",
        ".php",
        ".kt",
        ".kts",
        ".swift",
    }
    gaps: Counter[str] = Counter()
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
        elif suffix in source_like:
            gaps[suffix] += 1
    return Inventory(
        files, sources, documents, tuple(sorted(languages)), tuple(sorted(gaps.items()))
    )
