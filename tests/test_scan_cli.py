import json
import subprocess
from pathlib import Path, PurePosixPath

import pytest

from cli.main import main
from core.inventory import Inventory, inventory


def test_inventory_is_deterministic() -> None:
    paths = [PurePosixPath(name) for name in ("A.java", "a.go", "a.py", "README", "x.rst", "x.svg")]
    expected = Inventory(6, 3, 2, ("go", "java", "python"))
    assert inventory(paths) == inventory(reversed(paths)) == expected


def test_scan_pinned_tree_and_read_results(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    runs = tmp_path / "runs"
    repo.mkdir()
    for name in ("program.py", "notes.md"):
        (repo / name).write_text("raise AssertionError('never execute')", encoding="utf-8")
    (repo / "link.go").symlink_to(repo / "program.py")
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run(
        [
            *git,
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgSign=false",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    commit = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    (repo / "program.py").unlink()
    (repo / "Untracked.java").touch()
    args = ["run", "--repo", str(repo), "--stage", "scan_boundary", "--goal", "learn", "--runs-dir"]
    assert main([*args, str(repo / "forbidden")]) == 30
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "E_SCHEMA_INVALID"
    assert not (repo / "forbidden").exists()
    assert main([*args, str(runs)]) == 0
    run_id = json.loads(capsys.readouterr().out)["run_id"]
    tail = [run_id, "--runs-dir", str(runs)]
    assert main(["status", *tail]) == 0
    manifest = json.loads(capsys.readouterr().out)
    assert manifest["repo"] == {"name": "repo", "commit": commit, "languages": ["python"]}
    assert main(["events", *tail, "--since-seq", "1"]) == 0
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [event["seq"] for event in events] == [2, 3]
    assert events[0]["payload"]["summary"] == "2 tracked regular files, 1 source files, 1 documents"
    assert main(["events", *tail, "--since-seq", "3"]) == 0
    assert capsys.readouterr().out == ""


def test_scan_unversioned_input(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        main(["run", "--repo", str(tmp_path), "--goal", "learn", "--stage", "scan_boundary"]) == 30
    )
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "E_REPO_UNSUPPORTED"
