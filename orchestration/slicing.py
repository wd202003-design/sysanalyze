"""Run trusted syntax readers on pinned blobs. Never build or load the target application."""

from importlib.metadata import version
from pathlib import Path, PurePosixPath
from platform import python_version

from core.closure import python_closure
from core.keycode import ast_hash, detect_license, symbol_syntax
from core.sensitive import sensitive_text
from orchestration.native_slicing import native_batch
from orchestration.run_store import Document, RunStoreError, content_hash
from orchestration.scan import cited_blobs


def license_paths(path: str) -> list[str]:
    return [
        str(parent / name)
        for parent in PurePosixPath(path).parents
        for name in ("LICENSE", "LICENSE.txt", "LICENSE.md", "COPYING", "COPYING.txt")
    ]


def extract(repo: Path, commit: str, proposal: Document) -> tuple[Document, dict[str, str]]:
    items = [r for r in proposal["items"] if "code" in r]
    paths = set()
    code_paths: set[str] = set()
    for row in items:
        path = row["evidence"][row["code"]["citation"]]["span"]["path"]
        code_paths.add(path)
        paths.update([path, *license_paths(path)])
    blobs = cited_blobs(repo, commit, paths) if items else {}
    slices = {}
    parsed: dict[str, list[Document]] = {}
    unavailable: dict[str, str] = {}
    for language in ("go", "java"):
        sources = {
            p: blobs[p] for p in sorted(code_paths) if p in blobs and p.endswith("." + language)
        }
        if sources:
            try:
                parsed.update(native_batch(language, sources))
            except RunStoreError as exc:
                if exc.code != "E_TOOL_MISSING":
                    raise
                unavailable.update(dict.fromkeys(sources, str(exc)))
    for row in items:
        span = row["evidence"][row["code"]["citation"]]["span"]
        path = span["path"]
        if path in unavailable:
            continue
        try:
            source = blobs[path]
            if path.endswith((".go", ".java")):
                lang = "go" if path.endswith(".go") else "java"
                matches = [
                    r
                    for r in parsed[path]
                    if (r["Name"], r["First"], r["Last"])
                    == (span["symbol"], span["start_line"], span["end_line"])
                ]
                if len(matches) != 1:
                    raise ValueError
                parser_version = matches[0]["Version"]
                syntax, names, snippet = (
                    matches[0]["Syntax"],
                    matches[0]["Names"],
                    matches[0]["Text"],
                )
            else:
                lang, syntax, names, snippet = symbol_syntax(path, source, span)
                parser_version = (
                    python_version()
                    if lang == "python"
                    else version("tree-sitter-typescript")
                    + " (tree-sitter "
                    + version("tree-sitter")
                    + ")"
                )

        except (ValueError, KeyError, UnicodeError, SyntaxError, RecursionError) as exc:
            raise RunStoreError(
                "E_SCHEMA_INVALID",
                "Code citation must identify a complete UTF-8 declaration.",
                30,
                retryable=False,
            ) from exc
        helpers: list[Document] = []
        if lang == "python":
            try:
                helpers, missing = python_closure(source, span)
            except (SyntaxError, ValueError, UnicodeError, RecursionError) as exc:
                raise RunStoreError(
                    "E_SCHEMA_INVALID",
                    "Cannot determine the Python dependency scope.",
                    30,
                    retryable=False,
                ) from exc
        else:
            missing = names
        if sensitive_text(snippet) or any(sensitive_text(p["text"]) for p in helpers):
            raise RunStoreError(
                "E_SCHEMA_INVALID", "Selected snippet contains sensitive text.", 30, retryable=False
            )
        licenses = {
            p: content_hash(blobs[p].decode("utf-8", errors="replace"))
            for p in license_paths(path)
            if p in blobs
        }
        license_id = detect_license(source, [blobs[p] for p in licenses])
        slices[row["id"]] = {
            "language": lang,
            "span": span,
            "license": license_id,
            "license_files": licenses,
            "ast_hash": ast_hash(lang, syntax),
            "text": snippet,
            "references": missing,
            "helpers": helpers,
            "closure": "unverified",
            "normalizer": "sysanalyze-symbol-v1",
            "parser_version": parser_version,
        }
    return slices, unavailable
