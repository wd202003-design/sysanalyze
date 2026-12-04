import json
import subprocess
from pathlib import Path

import pytest

from cli.main import main

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def test_schema_selection(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    proposal = json.loads((EXAMPLES / "knowledge.example.json").read_text())
    path = tmp_path / "p.json"
    path.write_text(json.dumps(proposal))
    args = ["schema", "validate", str(path)]
    for extra in ([], ["--schema", "knowledge"]):
        assert main(args + extra) == 0
        assert json.loads(capsys.readouterr().out)["evidence_checked"] is False
    for kind in ("loops", "common", "../knowledge"):
        assert main([*args, "--schema", kind]) == 30
        assert json.loads(capsys.readouterr().out)["errors"]
    named = tmp_path / "loops.json"
    named.write_text(json.dumps(proposal))
    assert main(["schema", "validate", str(named)]) == 30
    capsys.readouterr()
    assert main(["schema", "validate", str(named), "--schema", "knowledge"]) == 0
    capsys.readouterr()
    path.write_text(json.dumps({**proposal, "unexpected": True}))
    assert main(args) == 30
    assert "additionalProperties" in str(json.loads(capsys.readouterr().out)["errors"])
    path.write_text(
        json.dumps(proposal | json.loads((EXAMPLES / "loops.example.json").read_text()))
    )
    assert main(args) == 30
    error = str(json.loads(capsys.readouterr().out)["errors"])
    assert all(word in error for word in ("knowledge", "loops", "--schema"))


def test_malformed_scope_returns_typed_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "incomplete.json"
    path.write_text("{}")
    assert main(["kb", "scope", "--repo", str(tmp_path), "--knowledge", str(path)]) == 30
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "E_SCHEMA_INVALID"


def test_repo_rejects_unsupported_schema(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["schema", "validate", str(EXAMPLES / "loops.example.json"), "--repo", "."]) == 30
    assert json.loads(capsys.readouterr().out)["evidence_checked"] is False


def test_check_pinned_knowledge_coordinates(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("private source line\nline two\n")
    (repo / "link.md").symlink_to("README.md")
    git = [
        "git",
        "-C",
        str(repo),
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgSign=false",
        "-c",
        "core.hooksPath=/dev/null",
    ]
    for cmd in (["init", "-q"], ["add", "."], ["commit", "-qm", "fixture"]):
        subprocess.run(git + cmd, check=True)
    proposal = json.loads((EXAMPLES / "knowledge.example.json").read_text())
    proposal["commit"] = subprocess.check_output(git + ["rev-parse", "HEAD"], text=True).strip()
    proposal["items"] = proposal["items"][:1]
    row = proposal["items"][0]
    target = tmp_path / "p.json"
    target.write_text(json.dumps(proposal))
    args = ["schema", "validate", str(target), "--repo", str(repo)]
    (repo / "README.md").write_text("worktree differs\n")
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out) == {
        "ok": True,
        "errors": [],
        "evidence_checked": True,
    }
    (repo / "nope.md").write_text("worktree only\n")
    for name, end, display in (
        ("nope.md", 9001, "nope.md"),
        ("README.md", 3, "README.md"),
        ("link.md", 1, "link.md"),
        ("contact/person@example.invalid.md", 5, "[redacted]"),
        ("tokens/sk-abcdefghijkl.md", 7, "[redacted]"),
    ):
        row["counterevidence"] = [
            {**row["evidence"][0], "span": {"path": name, "start_line": 1, "end_line": end}}
        ]
        target.write_text(json.dumps(proposal))
        for command in (args, ["kb", "scope", "--repo", str(repo), "--knowledge", str(target)]):
            assert main(command) == 30
            captured = capsys.readouterr()
            if display != name:
                assert Path(name).stem not in captured.out + captured.err
            output = json.loads(captured.out)
            if command == args:
                assert output["evidence_checked"] is False
                error = str(output["errors"])
            else:
                assert output["error"]["code"] == "E_SCHEMA_INVALID"
                error = output["error"]["message"]
            assert f"kb-0001 counterevidence[0] {display}:1-{end}" in error
            assert "private source line" not in error
    row["counterevidence"] = []
    proposal["commit"] = subprocess.check_output(
        git + ["rev-parse", "HEAD^{tree}"], text=True
    ).strip()
    target.write_text(json.dumps(proposal))
    assert main(args) == 30
    assert "commit object" in str(json.loads(capsys.readouterr().out)["errors"])


def test_explicit_jsonl_checks_event_sequence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lines = (EXAMPLES / "events.example.jsonl").read_text().splitlines()
    path = tmp_path / "stream.jsonl"
    path.write_text("\n".join(lines))
    args = ["schema", "validate", str(path), "--schema", "events"]
    assert main(args) == 0
    capsys.readouterr()
    assert main([*args, "--repo", "."]) == 30
    assert not json.loads(capsys.readouterr().out)["evidence_checked"]
    path.write_text(lines[0] + "\n" + lines[0])
    assert main(args) == 30
    assert "seq" in str(json.loads(capsys.readouterr().out)["errors"])
