"""Cross-record rules for independently reviewed domain supervision."""

from collections.abc import Iterable
from typing import Any

from core.validation import ContractValidator


def validate_dataset(records: Iterable[tuple[str, Any]], validator: ContractValidator) -> list[str]:
    """Validate a complete proposed dataset together, including its repository split."""
    errors: list[str] = []
    splits: dict[str, str] = {}
    seen: set[tuple[str, str, str, str, int, int]] = set()
    for name, record in records:
        problems = validator.validate("domain_sample", record)
        if problems:
            errors.extend(f"{name}: {problem}" for problem in problems)
            continue
        repo = record["repo_id"]
        if record["split"] != splits.setdefault(repo, record["split"]):
            errors.append(f"{name}: a repository must belong to a single dataset split")
        span = record["evidence"]
        key = (
            repo,
            record["commit"],
            record["task"],
            span["path"],
            span["start_line"],
            span["end_line"],
        )
        if key in seen:
            errors.append(f"{name}: duplicate supervision for the same source span and task")
        seen.add(key)
    return errors
