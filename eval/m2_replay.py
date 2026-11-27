"""Reproduce the offline M2 engineering evaluation in an isolated synthetic Git repository."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "examples/model_config.replay.example.json"


def fixture_repository(root: Path, *, fixture: str = "m2") -> str:
    root.mkdir()
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "Fixture",
        "GIT_COMMITTER_NAME": "Fixture",
        "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
        "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        "GIT_AUTHOR_DATE": "2026-11-20T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-11-20T00:00:00Z",
    }

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(root), "-c", "core.hooksPath=/dev/null", *args], env=env, text=True
        ).strip()

    git("init", "-q", "--object-format=sha1")
    for path in (ROOT / "eval/fixtures" / fixture).iterdir():
        if path.is_file() and path.suffix in {".py", ".md", ".go", ".java", ".ts"}:
            (root / path.name).write_bytes(path.read_bytes())
    git("add", ".")
    git(
        "commit",
        "--no-gpg-sign",
        "-qm",
        "M2 synthetic cache fixtures" if fixture == "m2" else "Synthetic refund policy",
    )
    return git("rev-parse", "HEAD")


def exercise(root: Path) -> dict[str, Any]:
    repo = root / "repo"
    commit = fixture_repository(repo)
    runs = root / "runs"

    def cli(*args: str, code: int = 0) -> Any:
        result = subprocess.run(
            [sys.executable, "-m", "cli", *args, "--runs-dir", str(runs)],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        if result.returncode != code:
            raise RuntimeError(f"CLI exited {result.returncode}: {result.stdout} {result.stderr}")
        return json.loads(result.stdout)

    paused = cli(
        "run", "--repo", str(repo), "--goal", "learn", "--model-config", str(CONFIG), code=10
    )
    rid = paused["run_id"]
    from eval.verification import evaluate
    from orchestration.run_store import RunStore

    verdicts = cli("show", rid, "verification")
    decision = {
        "schema_version": "1.0",
        "run_id": rid,
        "interrupt_id": paused["pending_interrupt"],
        "decided_by": "synthetic-test",
        "decided_at": "2026-11-20T00:05:00Z",
        "decisions": [
            {"item_id": "L001", "action": "accept"},
            {"item_id": "L002", "action": "reject"},
        ],
    }
    path = root / "decision.json"
    path.write_text(json.dumps(decision))
    cli("resume", rid, "--decision", str(path))
    diagram = cli("show", rid, "cld")
    assert "L001" in diagram["mermaid"] and "L002" not in diagram["mermaid"]
    assert "L001" in diagram["svg"] and "L002" not in diagram["svg"]
    gold = json.loads((ROOT / "examples/loop_gold.example.json").read_text())
    result = evaluate(RunStore(runs), rid, gold, repo)
    return {
        k: result[k]
        for k in (
            "before",
            "after",
            "verified",
            "verified_coverage",
            "cited_spans",
            "valid_spans",
            "calls",
            "known_tokens",
            "mode",
        )
    } | {
        "commit": commit,
        "corpus": "synthetic-cache-v1",
        "rounds": len(verdicts["rounds"]),
        "participants": [row["valid"] for row in verdicts["rounds"]],
        "status": "done",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--work-dir", type=Path, help="retain the fixture and run in a fresh directory"
    )
    args = parser.parse_args()
    if args.work_dir is not None:
        args.work_dir.mkdir(exist_ok=False)
        print(json.dumps(exercise(args.work_dir)))
    else:
        with TemporaryDirectory() as tmp:
            print(json.dumps(exercise(Path(tmp))))
