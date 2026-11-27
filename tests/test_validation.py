import json
from pathlib import Path

import pytest

from core.validation import ContractValidator

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def contracts() -> ContractValidator:
    return ContractValidator.bundled()


@pytest.mark.parametrize(
    ("text", "line_number"), [("{}\n", 1), ("null\n", 1), ("[]\n", 1), ("{\n", 1), ("\n{\n", 2)]
)
def test_invalid_event_line_reports_error(
    contracts: ContractValidator, tmp_path: Path, text: str, line_number: int
) -> None:
    path = tmp_path / "events.jsonl"
    path.write_text(text, encoding="utf-8")
    errors = contracts.check_file(path)
    assert errors and errors[0].startswith(f"line {line_number}:")


def test_runtime_artifact_names(contracts: ContractValidator, tmp_path: Path) -> None:
    for actual, example in [
        ("entry.json", "kb_entry.example.json"),
        ("int-001.json", "decision.example.json"),
        ("decision.json", "decision.example.json"),
        ("loops.json", "loops.example.json"),
    ]:
        target = tmp_path / actual
        target.write_bytes((ROOT / "examples" / example).read_bytes())
        assert contracts.check_file(target) == []


def test_sequence_checked_after_event_schema(contracts: ContractValidator) -> None:
    events = [
        json.loads(line)
        for line in (ROOT / "examples/events.example.jsonl").read_text().splitlines()
    ]
    assert not contracts.validate_events(events)
    events[1]["seq"] = 10
    assert any("seq" in error for error in contracts.validate_events(events))


def test_file_errors_are_local_to_each_input(contracts: ContractValidator, tmp_path: Path) -> None:
    malformed = tmp_path / "manifest.json"
    malformed.write_text("{", encoding="utf-8")
    assert contracts.check_file(malformed)
    malformed.unlink()
    assert contracts.check_file(malformed)
    assert contracts.check_file(tmp_path / "unknown.json")
    assert contracts.check_file(ROOT / "examples/manifest.example.json") == []


def test_input_symlink_cannot_escape_root(contracts: ContractValidator, tmp_path: Path) -> None:
    link = tmp_path / "manifest.json"
    link.symlink_to(ROOT / "examples/manifest.example.json")
    assert contracts.check_file(link)


def test_inverted_domain_sample_evidence(contracts: ContractValidator) -> None:
    sample = json.loads((ROOT / "examples/domain_sample.example.json").read_text())
    sample["evidence"]["end_line"] = sample["evidence"]["start_line"] - 1
    assert contracts.validate("domain_sample", sample)


@pytest.mark.parametrize("version", ["1.0", "1.1", "2.0"])
@pytest.mark.parametrize("evidence", [None, []])
def test_copy_requires_evidence_even_without_classification(contracts, version, evidence):
    entry = json.loads((ROOT / "examples/kb_entry.example.json").read_text())
    del entry["code_kind"]
    entry["schema_version"] = version
    entry.pop("evidence")
    if evidence is not None:
        entry["evidence"] = evidence
    assert contracts.validate("kb_entry", entry)
