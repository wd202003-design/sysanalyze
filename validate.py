#!/usr/bin/env python3
"""Validate specified artifacts, or check bundled examples and negative regressions."""

import sys
from collections.abc import Sequence
from pathlib import Path

from core.validation import ContractLoadError, ContractValidator


def main(argv: Sequence[str]) -> int:
    try:
        contracts = ContractValidator.bundled()
    except ContractLoadError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if argv:
        failed = False
        for filename in argv:
            errors = contracts.check_file(Path(filename))
            print(f"{'FAIL' if errors else 'OK  '} {filename}")
            for error in errors:
                print("   ", error)
            failed |= bool(errors)
        return int(failed)

    from tests.validation_cases import negative_cases

    examples = Path(__file__).resolve().parent / "examples"
    failures = 0
    print("Examples:")
    for path in sorted(examples.iterdir()):
        errors = contracts.check_file(path)
        print(f"  [{'FAIL' if errors else 'ok'}] {path.name}")
        for error in errors:
            print("      ", error)
        failures += bool(errors)
    print("Negative self-tests:")
    for name, rejected in negative_cases(contracts, examples):
        print(f"  [{'ok' if rejected else 'FAIL'}] rejected: {name}")
        failures += not rejected
    print("ALL GOOD" if not failures else f"{failures} problem(s)")
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
