"""Read an explicitly selected artifact under its containing directory."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Collection
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO

type ArtifactCheck = Callable[[str, dict[str, Any]], list[str]]

if TYPE_CHECKING:
    from .contracts import ContractValidator


def _file_kind(name: str, kinds: Collection[str]) -> str | None:
    if name == "entry.json":
        return "kb_entry"
    if re.fullmatch(r"int-[0-9]{3,}\.json", name):
        return "decision"
    return next(
        (kind for kind in sorted(kinds, key=len, reverse=True) if name.startswith(kind)), None
    )


def _check_stream(contracts: ContractValidator, stream: TextIO) -> list[str]:
    errors = []
    seq = 0
    for line_number, line in enumerate(stream, 1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"line {line_number}: invalid JSON at column {exc.colno}")
        else:
            errors.extend(
                f"line {line_number}: {msg}" for msg in contracts.event_errors(event, seq)
            )
        seq += 1
    return errors


def check_contract_file(
    contracts: ContractValidator,
    path: Path,
    kinds: Collection[str],
    schema: str | None,
    artifact_check: ArtifactCheck | None,
) -> list[str]:
    if schema is not None and schema not in kinds:
        return [f"unknown artifact schema; choose from: {', '.join(sorted(kinds))}"]
    kind = schema if schema is not None else _file_kind(path.name, kinds)
    try:
        root = path.parent.resolve(strict=True)
        target = path.resolve(strict=True)
        if not target.is_relative_to(root) or not target.is_file():
            return ["selected path is not a file in the allowed directory"]
        with target.open(encoding="utf-8") as stream:
            if path.suffix == ".jsonl":
                if artifact_check is not None:
                    return ["repository evidence checking is not supported for JSONL"]
                if kind is None:
                    return ["cannot infer JSONL schema; use --schema events"]
                if kind != "events":
                    return [f"JSONL is not supported for {kind}"]
                return _check_stream(contracts, stream)
            document = json.load(stream)
            if kind is None:
                matches = contracts.candidates(document)
                if len(matches) != 1:
                    return [
                        f"cannot infer schema; candidates: {', '.join(matches) or 'none'}; use --schema"
                    ]
                kind = matches[0]
            errors = contracts.validate(kind, document)
            if not errors and artifact_check is not None:
                return artifact_check(kind, document)
            return errors
    except json.JSONDecodeError as exc:
        return [f"invalid JSON at line {exc.lineno}, column {exc.colno}"]
    except (OSError, UnicodeError) as exc:
        return [f"cannot read file: {type(exc).__name__}"]
