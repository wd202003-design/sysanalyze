import json
from pathlib import Path

import pytest

from cli.main import main
from core.domain_dataset import validate_dataset
from core.validation import ContractValidator

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "domain_sample.example.json"


@pytest.fixture(scope="module")
def validator() -> ContractValidator:
    return ContractValidator.bundled()


@pytest.mark.parametrize("label", ("framework", "algorithm", "business"))
def test_labels(validator, label):
    sample = json.loads(EXAMPLE.read_text())
    assert not validator.validate("domain_sample", dict(sample, label=label))


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema_version", "2.0"),
        ("repo_id", ""),
        ("commit", "latest"),
        ("task", "free_text"),
        ("label", "service"),
        ("review_ref", ""),
        ("usage_ref", ""),
        ("rationale", ""),
        ("split", "all"),
        ("extra", True),
        ("evidence", {"path": "../x", "start_line": 1, "end_line": 2}),
        ("evidence", {"path": "./src//main.py", "start_line": 1, "end_line": 2}),
        ("evidence", {"path": "a.py", "start_line": 2, "end_line": 1}),
    ],
)
def test_invalid_supervision(validator, field, value):
    sample = json.loads(EXAMPLE.read_text())
    assert validator.validate("domain_sample", dict(sample, **{field: value}))


def test_dataset_rejects_duplicate_labels_and_repository_leakage(validator):
    sample = json.loads(EXAMPLE.read_text())
    assert (
        len(validate_dataset([("a", sample), ("b", dict(sample, label="business"))], validator))
        == 1
    )
    other_commit = dict(sample, commit="1" * 40, split="test")
    assert len(validate_dataset([("a", sample), ("b", other_commit)], validator)) == 1
    other_commit["repo_id"] = "different/project"
    assert not validate_dataset([("a", sample), ("b", other_commit)], validator)


def test_dataset_command(tmp_path, capsys):
    assert main(["dataset", "validate", str(EXAMPLE)]) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True, "errors": []}
    assert main(["dataset", "validate", str(EXAMPLE), str(EXAMPLE)]) == 30
    assert "duplicate" in json.loads(capsys.readouterr().out)["errors"][0]
    assert main(["dataset", "validate", str(tmp_path / "absent")]) == 30
    assert not json.loads(capsys.readouterr().out)["ok"]
