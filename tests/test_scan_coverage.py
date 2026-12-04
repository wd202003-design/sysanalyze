import json
import subprocess
from pathlib import Path, PurePosixPath

import pytest

from cli.main import main
from core.inventory import inventory
from core.validation import ContractValidator


@pytest.mark.parametrize("source,version", [("a.py", "1.1"), ("a.ts", "2.1")])
def test_scan_coverage(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], source: str, version: str
) -> None:
    repo = tmp_path / "repo"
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
    (repo / "only.js").touch()
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "--no-gpg-sign", "-qm", "unsupported only"], check=True)
    assert (
        main(
            [
                "run",
                "--repo",
                str(repo),
                "--goal",
                "learn",
                "--stage",
                "scan_boundary",
                "--runs-dir",
                str(runs),
            ]
        )
        == 30
    )
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == "E_REPO_UNSUPPORTED" and ".js=1" in error["message"]
    (repo / "only.js").unlink()
    for name in (source, "README.md", "logo.svg", "data.json"):
        (repo / name).touch()
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "--no-gpg-sign", "-qm", "no gaps"], check=True)
    common = ["--runs-dir", str(runs)]

    def command(*args: str) -> dict:
        assert main([*args, *common]) == 0
        return json.loads(capsys.readouterr().out)

    def run(stage: str) -> str:
        return command("run", "--repo", str(repo), "--goal", "learn", "--stage", stage)["run_id"]

    def events(rid: str) -> list[dict]:
        assert main(["events", rid, *common]) == 0
        return [json.loads(line) for line in capsys.readouterr().out.splitlines()]

    rid = run("scan_boundary")
    manifest = command("status", rid)
    assert manifest["schema_version"] == version.replace(".1", ".0")
    assert "coverage_gaps" not in manifest["repo"]
    assert all(e["type"] != "warning" for e in events(rid))

    for name in ("B.cs", "C.CS", "client.js", "install.mjs", "app.vue"):
        (repo / name).touch()
    (repo / "linked.js").symlink_to("client.js")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "--no-gpg-sign", "-qm", "mixed sources"], check=True)
    (repo / "untracked.js").touch()
    rid = run("scan_boundary")
    manifest = command("status", rid)
    assert manifest["schema_version"] == version
    assert manifest["repo"]["coverage_gaps"] == {".cs": 2, ".js": 1, ".mjs": 1, ".vue": 1}
    stream = events(rid)
    message = "5 source-like files not covered: .cs=2, .js=1, .mjs=1, .vue=1"
    assert [e["seq"] for e in stream] == list(range(len(stream)))
    assert [e["type"] for e in stream] == [
        "run_started",
        "stage_started",
        "warning",
        "stage_done",
        "run_done",
    ]
    assert stream[2]["stage"] == "scan_boundary"
    assert stream[2]["payload"] == {"code": "W_UNCOVERED_SOURCE", "message": message}
    assert (
        stream[3]["payload"]["summary"]
        == "9 tracked regular files, 1 source files, 1 documents; " + message
    )
    loops = command("show", run("model_systems"), "loops")
    assert loops["schema_version"] == version.replace(".1", ".0")
    assert "coverage_gaps" not in loops["repo"]


def test_gap_inventory_order_independent() -> None:
    paths = [PurePosixPath(p) for p in ("b.JS", "a.lua", "d.pl", "b.cs", "foo.go", "a.js")]
    assert inventory(paths) == inventory(reversed(paths))
    assert dict(inventory(paths).coverage_gaps) == {".cs": 1, ".js": 2, ".lua": 1, ".pl": 1}


def test_coverage_contract_versions() -> None:
    validator = ContractValidator.bundled()
    base = json.loads(
        (Path(__file__).resolve().parents[1] / "examples" / "manifest.example.json").read_text()
    )
    for version, language in [("1.1", "python"), ("2.1", "typescript")]:
        doc = {**base, "schema_version": version}
        repo = {**base["repo"], "languages": [language], "coverage_gaps": {".cs": 1}}
        assert not validator.validate("manifest", {**doc, "repo": repo})
        for bad in (
            {},
            {".js": 0},
            {".js": 1.5},
            {".CS": 1},
            {"js": 1},
            {".js\n": 1},
            {"x/.js": 1},
        ):
            assert validator.validate("manifest", {**doc, "repo": {**repo, "coverage_gaps": bad}})
        for old in ("1.0", "2.0"):
            assert validator.validate("manifest", {**doc, "schema_version": old, "repo": repo})
        assert validator.validate("manifest", {**doc, "repo": {**repo, "extra": "not allowed"}})
    assert validator.validate("manifest", {**doc, "schema_version": "1.1", "repo": repo})
