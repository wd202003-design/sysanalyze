"""Schema registration and in-memory validation. References resolve from local resources."""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Self

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from .files import ArtifactCheck, check_contract_file
from .gold import gold_errors
from .knowledge import (
    code_entry_errors,
    knowledge_errors,
    release_errors,
    review_errors,
    reviewed_items,
)
from .semantics import loop_errors
from .structure import structure_errors
from .verification import verification_errors


class ContractLoadError(ValueError):
    """A local contract bundle could not be initialized."""

    code = "E_SCHEMA_INVALID"
    retryable = False


class ContractValidator:
    def __init__(self, schemas: dict[str, dict[str, Any]]) -> None:
        resources = [
            (schema["$id"], Resource.from_contents(schema, default_specification=DRAFT202012))
            for schema in schemas.values()
        ]
        registry: Registry[Any] = Registry().with_resources(resources)
        checker = FormatChecker()
        self._validators = {
            kind: Draft202012Validator(schema, registry=registry, format_checker=checker)
            for kind, schema in schemas.items()
            if kind != "common"
        }

    @classmethod
    def bundled(cls) -> Self:
        return cls.from_directory(Path(__file__).resolve().parents[2] / "schemas")

    @classmethod
    def from_directory(cls, schema_dir: Path) -> Self:
        root = schema_dir.resolve()
        schemas: dict[str, dict[str, Any]] = {}
        try:
            for path in sorted(root.glob("*.schema.json")):
                resolved = path.resolve()
                if not resolved.is_relative_to(root):
                    raise ContractLoadError(f"schema outside bundle: {path.name}")
                schema = json.loads(resolved.read_text(encoding="utf-8"))
                Draft202012Validator.check_schema(schema)
                if not isinstance(schema, dict) or not isinstance(schema.get("$id"), str):
                    raise ContractLoadError(f"schema missing $id: {path.name}")
                schemas[path.name.removesuffix(".schema.json")] = schema
        except (OSError, UnicodeError, json.JSONDecodeError, SchemaError) as exc:
            raise ContractLoadError(f"cannot load schema bundle: {root}") from exc
        if not schemas:
            raise ContractLoadError(f"empty schema bundle: {root}")
        return cls(schemas)

    def validate(self, kind: str, document: object) -> list[str]:
        validator = self._validators.get(kind)
        if validator is None:
            return [f"unknown schema: {kind}"]
        errors = []
        for error in validator.iter_errors(document):
            location = "/".join(map(str, error.absolute_path)) or "<root>"
            # Schema paths identify the failed constraint without copying user data into diagnostics.
            constraint = "/".join(map(str, error.absolute_schema_path))
            errors.append(f"{location}: failed {constraint}")
        if errors or not isinstance(document, dict):
            return errors
        if kind == "keycode" and any(
            row["score"] != sum(row["signals"].values()) for row in document["symbols"]
        ):
            return ["score differs from signal contributions"]
        if kind == "knowledge_release":
            return release_errors(document)
        if kind == "kb_entry":
            return code_entry_errors(document)
        if kind == "knowledge":
            return knowledge_errors(document)
        if kind == "knowledge_review":
            errors = review_errors(document)
            if not errors and "decision" in document and reviewed_items(document):
                return self.validate(
                    "knowledge", {**document["proposal"], "items": reviewed_items(document)}
                )
            return errors
        if kind == "loops":
            return loop_errors(document)
        if kind == "verification":
            return verification_errors(document)
        if kind == "structure":
            return structure_errors(document)
        if kind == "loop_gold":
            cases = document["cases"]
            if len({c["id"] for c in cases}) != len(cases) or any(
                c["span"]["start_line"] > c["span"]["end_line"] for c in cases
            ):
                errors.append("invalid or duplicate adjudicated case")
        if kind == "evidence_gold":
            return gold_errors(document)
        if kind == "domain_sample":
            span = document["evidence"]
            if span["end_line"] < span["start_line"]:
                errors.append("evidence/end_line: precedes start_line")
        return errors

    def event_errors(self, event: object, expected_seq: int) -> list[str]:
        errors = self.validate("events", event)
        if not errors and isinstance(event, dict) and event["seq"] != expected_seq:
            errors.append(f"seq {event['seq']} != {expected_seq}")
        return errors

    def validate_events(self, events: Sequence[object]) -> list[str]:
        return [
            f"line {index + 1}: {message}"
            for index, event in enumerate(events)
            for message in self.event_errors(event, index)
        ]

    def candidates(self, document: object) -> list[str]:
        if not isinstance(document, dict):
            return []
        return sorted(
            kind
            for kind, validator in self._validators.items()
            if not isinstance(validator.schema, bool)
            and (required := validator.schema.get("required"))
            and set(required) <= document.keys()
        )

    def check_file(
        self, path: Path, *, schema: str | None = None, artifact_check: ArtifactCheck | None = None
    ) -> list[str]:
        return check_contract_file(self, path, self._validators.keys(), schema, artifact_check)
