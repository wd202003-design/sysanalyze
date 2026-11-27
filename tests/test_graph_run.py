import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from cli.main import main
from core.validation import ContractValidator


def test_two_revisions_graph_and_candidate_snapshots(tmp_path, capsys):
    repo = tmp_path / "source"
    runs = tmp_path / "runs"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "core.hooksPath=/dev/null",
                "-C",
                str(repo),
                *args,
            ],
            text=True,
        ).strip()

    def command(*args):
        assert main([*args, "--runs-dir", str(runs)]) == 0
        return json.loads(capsys.readouterr().out)

    git("init", "-q")
    (repo / "a.py").write_text("def before():\n    return 42\n")
    (repo / "README.md").write_text("# Before\ntext\n")
    git("add", ".")
    git("commit", "--no-gpg-sign", "-qm", "one")
    first = git("rev-parse", "HEAD")
    (repo / "a.py").write_text("def after():\n    return 53\n")
    git("commit", "-a", "--no-gpg-sign", "-qm", "two")
    (repo / "a.py").write_text("raise Exception('never load worktree')\n")
    for revision, expected in [(first, "before"), (git("rev-parse", "HEAD"), "after")]:
        common = ["run", "--repo", str(repo), "--goal", "learn", "--commit", revision, "--stage"]
        rid = command(*common, "build_graph")["run_id"]
        graph = command("show", rid, "structure")
        assert graph["commit"] == revision
        assert expected in [node["name"] for node in graph["nodes"]]
        details = command("show", rid, "evidence", "--symbol", expected)
        assert details["total"] == 1 and details["commit"] == revision
        text_hits = command(
            "show", rid, "evidence", "--repo", str(repo), "--path", "a.py", "--text", expected
        )
        assert text_hits["results"] == [{"span": {"path": "a.py", "start_line": 1, "end_line": 1}}]
        record = command("status", rid)["artifacts"]["structure_graph"]
        artifact = runs / rid / record["path"]
        assert record["sha256"] == "sha256:" + hashlib.sha256(artifact.read_bytes()).hexdigest()
        artifact.write_bytes(artifact.read_bytes().replace(b"\n", b"\r\n"))
        assert main(["show", rid, "structure", "--runs-dir", str(runs)]) == 30
        assert json.loads(capsys.readouterr().out)["error"]["code"] == "E_SCHEMA_INVALID"
        loop_run = command(*common, "model_systems")["run_id"]
        report = command("show", loop_run, "loops")
        assert report["repo"]["commit"] == revision and report["loops"] == []
        assert main(["show", loop_run, "structure", "--runs-dir", str(runs)]) == 50
        capsys.readouterr()


@pytest.mark.parametrize("revision", ["HEAD:README.md", "--all"])
def test_commit_requires_full_sha(tmp_path: Path, revision: str, capsys):
    (tmp_path / ".git").mkdir()
    assert (
        main(
            [
                "run",
                "--repo",
                str(tmp_path),
                "--goal",
                "learn",
                "--stage",
                "build_graph",
                f"--commit={revision}",
                "--runs-dir",
                str(tmp_path.parent),
            ]
        )
        == 30
    )
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "E_SCHEMA_INVALID"


@pytest.mark.parametrize("kind", ["manifest", "loops"])
def test_typescript_artifact_migration(kind):
    contracts = ContractValidator.bundled()
    path = Path(__file__).resolve().parents[1] / "examples" / f"{kind}.typescript.example.json"
    document = json.loads(path.read_text())
    assert not contracts.validate(kind, document)
    assert contracts.validate(kind, dict(document, schema_version="1.0"))
    assert contracts.validate(
        kind, dict(document, repo=dict(document["repo"], languages=["invented"]))
    )


def test_m1_structure_and_loops_in_typescript_only_repo(tmp_path, capsys):
    repo = tmp_path / "portal"
    runs = tmp_path / "runs"
    repo.mkdir()
    git = [
        "git",
        "-C",
        str(repo),
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "core.hooksPath=/dev/null",
    ]
    subprocess.run([*git, "init", "-q"], check=True)
    (repo / "app.ts").write_text("export function execute() { return 7; }\n")
    subprocess.run([*git, "add", "app.ts"], check=True)
    subprocess.run([*git, "commit", "--no-gpg-sign", "-qm", "source"], check=True)
    for stage, kind in [("build_graph", "structure"), ("model_systems", "loops")]:
        assert (
            main(
                [
                    "run",
                    "--goal",
                    "learn",
                    "--repo",
                    str(repo),
                    "--stage",
                    stage,
                    "--runs-dir",
                    str(runs),
                ]
            )
            == 0
        )
        rid = json.loads(capsys.readouterr().out)["run_id"]
        manifest = json.loads((runs / rid / "manifest.json").read_text())
        assert manifest["schema_version"] == "2.0"
        assert manifest["repo"]["languages"] == ["typescript"]
        assert main(["show", rid, kind, "--runs-dir", str(runs)]) == 0
        output = json.loads(capsys.readouterr().out)
        if kind == "loops":
            assert output["schema_version"] == "2.0" and output["loops"] == []
        else:
            assert any(n["name"] == "execute" for n in output["nodes"])
