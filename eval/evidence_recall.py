"""Measure the coverage of independently adjudicated locations in one structure graph."""

import argparse
import json
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from core.validation import ContractLoadError, ContractValidator


class EvaluationInputError(ValueError):
    code = "E_SCHEMA_INVALID"
    retryable = False


def score_evidence(
    graph: dict[str, Any], gold: dict[str, Any], contracts: ContractValidator
) -> dict[str, Any]:
    """Count an anchor when a node with the reviewed kind/name/path covers all its lines."""
    for kind, document in (("structure", graph), ("evidence_gold", gold)):
        errors = contracts.validate(kind, document)
        if errors:
            raise EvaluationInputError(f"{kind}: {' | '.join(errors)}")
    if graph["commit"] != gold["commit"]:
        raise EvaluationInputError("graph and reviewed evidence refer to different commits")

    locations: dict[tuple[str, str, str], list[tuple[int, int]]] = defaultdict(list)
    for node in graph["nodes"]:
        span = node["span"]
        locations[node["kind"], node["name"], span["path"]].append(
            (span["start_line"], span["end_line"])
        )

    counts = {"source": {"located": 0, "expected": 0}, "document": {"located": 0, "expected": 0}}
    missed = []
    for anchor in gold["expected"]:
        category = "document" if anchor["kind"] == "section" else "source"
        counts[category]["expected"] += 1
        span = anchor["span"]
        intervals = locations.get((anchor["kind"], anchor["name"], span["path"]), ())
        if any(start <= span["start_line"] <= span["end_line"] <= end for start, end in intervals):
            counts[category]["located"] += 1
        else:
            missed.append(anchor)
    return {
        "question_id": gold["question_id"],
        "commit": gold["commit"],
        "index_producer": graph["producer"],
        "review_ref": gold["review_ref"],
        "manual_seconds": gold["manual_seconds"],
        "coverage": {
            category: {
                **values,
                "recall": values["located"] / values["expected"] if values["expected"] else None,
            }
            for category, values in counts.items()
        },
        "missed": missed,
    }


def _read_document(path: Path) -> dict[str, Any]:
    root = path.parent.resolve(strict=True)
    target = path.resolve(strict=True)
    if not target.is_relative_to(root) or not target.is_file():
        raise EvaluationInputError("expected a file in the selected directory")
    document = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise EvaluationInputError("expected a JSON object")
    return document


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("structure", type=Path)
    parser.add_argument("gold", type=Path)
    args = parser.parse_args(argv)
    try:
        report = score_evidence(
            _read_document(args.structure), _read_document(args.gold), ContractValidator.bundled()
        )
    except (ContractLoadError, EvaluationInputError) as exc:
        print(json.dumps({"error": {"code": exc.code, "message": str(exc), "retryable": False}}))
        return 30
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        print(
            json.dumps(
                {
                    "error": {
                        "code": "E_SCHEMA_INVALID",
                        "message": "Invalid input file",
                        "retryable": False,
                    }
                }
            )
        )
        return 30
    print(json.dumps(report, ensure_ascii=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
