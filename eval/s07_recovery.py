"""S-07: compare restart semantics, not speed, of two linear three-stage runners.

Run: uv run --locked python -m eval.s07_recovery

For each runner, start with empty temporary databases. The same stage callback
commits a synthetic output (one SQLite row per stage), then abruptly exits in
stage two, before returning control to the runner to checkpoint. A new Python
process reopens the checkpoint and resumes; a third retries the completed run.
Check the pending stage, actual attempts in order, and committed outputs at each
boundary. Deduplication is provided by the application's unique key, not by the
engine. Counts describe one forced process exit per engine, not crash rates,
power loss, nontransactional remote effects, human decisions or parallel work.
No production engine, Run Store, model, or project artifacts are involved.
"""

import json
import os
import platform
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from contextlib import closing
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypedDict

STAGES = ("prepare", "publish", "finish")
CRASH = 77  # Private worker sentinel; not a CLI status.


def equal(observed: object, expected: object) -> None:
    if observed != expected:
        raise AssertionError(f"observed {observed!r}, expected {expected!r}")


def publish(stage: str, crash: bool) -> None:
    with closing(sqlite3.connect("outputs.db")) as db, db:
        db.execute("INSERT INTO attempts VALUES (?)", (stage,))
        db.execute("INSERT INTO effects VALUES (?) ON CONFLICT(stage) DO NOTHING", (stage,))
    if crash and stage == "publish":
        os._exit(CRASH)


def cursor_worker(phase: str) -> None:
    with closing(sqlite3.connect("cursor.db")) as db:
        if phase == "crash":
            with db:
                db.execute("CREATE TABLE cursor (position INTEGER NOT NULL)")
                db.execute("INSERT INTO cursor VALUES (0)")
        (position,) = db.execute("SELECT position FROM cursor").fetchone()
        equal(position, {"crash": 0, "resume": 1, "retry": 3}[phase])
        for i in range(position, len(STAGES)):
            publish(STAGES[i], phase == "crash")
            with db:
                db.execute("UPDATE cursor SET position = ?", (i + 1,))


class Pointer(TypedDict):
    path: str


def graph_worker(phase: str) -> None:
    from langchain_core.runnables import RunnableConfig
    from langgraph.checkpoint.sqlite import SqliteSaver
    from langgraph.graph import END, START, StateGraph

    def node(stage: str) -> Callable[[Pointer], Pointer]:
        def run(pointer: Pointer) -> Pointer:
            publish(stage, phase == "crash")
            return pointer

        return run

    builder = StateGraph(Pointer)
    previous = START
    for stage in STAGES:
        builder.add_node(stage, node(stage))
        builder.add_edge(previous, stage)
        previous = stage
    builder.add_edge(previous, END)
    config: RunnableConfig = {"configurable": {"thread_id": "s07"}}
    with SqliteSaver.from_conn_string("graph.db") as saver:
        graph = builder.compile(checkpointer=saver)
        state = graph.get_state(config)
        if phase == "crash":
            equal(state.values, {})
            graph.invoke({"path": "outputs.db"}, config, durability="sync")
        else:
            equal(state.values, {"path": "outputs.db"})
            equal(state.next, ("publish",) if phase == "resume" else ())
            graph.invoke(None, config, durability="sync")
            equal(graph.get_state(config).next, ())


def experiment(engine: str) -> dict[str, object]:
    with TemporaryDirectory(prefix="s07-") as directory:
        path = Path(directory) / "outputs.db"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE attempts (stage TEXT NOT NULL)")
            db.execute("CREATE TABLE effects (stage TEXT PRIMARY KEY)")
        measurements = {}
        for phase in ("crash", "resume", "retry"):
            proc = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), engine, phase],
                cwd=directory,
                timeout=60,
                check=False,
            )
            equal(proc.returncode, CRASH if phase == "crash" else 0)
            with closing(sqlite3.connect(path)) as db:
                attempts = [s for (s,) in db.execute("SELECT stage FROM attempts ORDER BY rowid")]
                effects = [s for (s,) in db.execute("SELECT stage FROM effects ORDER BY rowid")]
            equal(
                attempts,
                ["prepare", "publish"] + ([] if phase == "crash" else ["publish", "finish"]),
            )
            equal(effects, list(STAGES[:2] if phase == "crash" else STAGES))
            measurements[phase] = {"attempts": attempts, "effects": effects}
        return measurements


def main() -> None:
    if len(sys.argv) == 1:
        print(
            json.dumps(
                {
                    "python": platform.python_version(),
                    "sqlite": sqlite3.sqlite_version,
                    "langgraph": version("langgraph"),
                    "langgraph-checkpoint-sqlite": version("langgraph-checkpoint-sqlite"),
                    "runs": {engine: experiment(engine) for engine in ("langgraph", "cursor")},
                },
                indent=2,
            )
        )
    else:
        engine, phase = sys.argv[1:]
        if phase not in ("crash", "resume", "retry"):
            raise ValueError("unknown worker phase")
        {"cursor": cursor_worker, "langgraph": graph_worker}[engine](phase)


if __name__ == "__main__":
    main()
