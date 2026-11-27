"""Look up repository-relative evidence coordinates in a saved structure graph."""

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from core.evidence_lookup import EvidenceLookupError, lookup_evidence
from core.validation import ContractLoadError, ContractValidator
from eval.evidence_recall import EvaluationInputError, _read_document


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("structure", type=Path)
    parser.add_argument("--path", help="exact Git path or directory")
    parser.add_argument("--symbol", help="substring in a function or class name")
    parser.add_argument("--title", help="substring in a document heading")
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args(argv)
    try:
        result = lookup_evidence(
            _read_document(args.structure),
            ContractValidator.bundled(),
            path=args.path,
            symbol=args.symbol,
            title=args.title,
            limit=args.limit,
        )
    except (EvidenceLookupError, EvaluationInputError, ContractLoadError) as exc:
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
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
