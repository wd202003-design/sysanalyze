import errno
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from orchestration.run_store import Document, RunStore, RunStoreError, new_run_id

ID = "run-20261120T152000Z-abc123"
OTHER_ID = "run-20261120T152000Z-abc456"
TIME = "2026-11-20T15:20:00Z"


@pytest.fixture
def snapshot() -> tuple[Document, list[Document]]:
    shared = {"schema_version": "1.0", "run_id": ID}
    manifest = {
        **shared,
        "repo": {"name": "fixture", "commit": "dea1bea", "languages": ["go"]},
        "goal": "learn",
        "created_at": TIME,
        "updated_at": TIME,
        "status": "done",
        "environment": {"tool_versions": {}},
        "artifacts": {},
        "stages": [],
    }
    events = [
        {**shared, "ts": TIME, "seq": 0, "type": "run_started", "payload": {"goal": "learn"}},
        {
            **shared,
            "ts": TIME,
            "seq": 1,
            "type": "run_done",
            "payload": {"status": "done", "artifacts": []},
        },
    ]
    return manifest, events


def test_atomic_create_and_read_from_cursor(
    tmp_path: Path, snapshot: tuple[Document, list[Document]]
) -> None:
    store = RunStore(tmp_path)
    manifest, events = snapshot
    store.create(manifest, events)
    assert store.manifest(ID) == manifest
    assert store.events(ID) == events
    assert store.events(ID, since_seq=0) == events[1:]
    assert store.events(ID, since_seq=1) == []
    assert [path.name for path in tmp_path.iterdir()] == [ID]


@pytest.mark.parametrize("broken", ["manifest", "sequence", "foreign_event"])
def test_invalid_snapshot_writes_nothing(
    tmp_path: Path, snapshot: tuple[Document, list[Document]], broken: str
) -> None:
    manifest, events = snapshot
    if broken == "manifest":
        manifest["artifacts"] = {"graph": {"path": "../outside", "sha256": ""}}
    elif broken == "sequence":
        events[1]["seq"] = 8
    else:
        events[1]["run_id"] = OTHER_ID
    with pytest.raises(RunStoreError) as error:
        RunStore(tmp_path).create(manifest, events)
    assert (error.value.code, error.value.retryable) == ("E_SCHEMA_INVALID", False)
    assert list(tmp_path.iterdir()) == []


def test_concurrent_retries_are_idempotent(
    tmp_path: Path, snapshot: tuple[Document, list[Document]]
) -> None:
    store = RunStore(tmp_path)
    manifest, events = snapshot
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(store.create, manifest, events) for _ in range(6)]
        for job in jobs:
            job.result()
    with pytest.raises(RunStoreError) as error:
        store.create(dict(manifest, repo=dict(manifest["repo"], name="different")), events)
    assert error.value.exit_code == 50
    assert store.manifest(ID) == manifest
    assert store.events(ID) == events


def test_interrupted_publish_can_retry(
    tmp_path: Path, snapshot: tuple[Document, list[Document]], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = RunStore(tmp_path)

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "simulated full disk")

    with monkeypatch.context() as patch:
        patch.setattr(os, "rename", fail)
        with pytest.raises(RunStoreError) as error:
            store.create(*snapshot)
        assert error.value.retryable
        assert list(tmp_path.iterdir()) == []

    store.create(*snapshot)
    assert store.manifest(ID) == snapshot[0]


def test_reader_rejects_bad_ids_and_symlinks(
    tmp_path: Path, snapshot: tuple[Document, list[Document]]
) -> None:
    store = RunStore(tmp_path / "runs")
    store.create(*snapshot)
    for invalid in ("../outside", ID + "/", "/" + ID):
        with pytest.raises(RunStoreError, match="identifier"):
            store.manifest(invalid)
    external = tmp_path / "external"
    external.mkdir()
    (store.root / OTHER_ID).symlink_to(external, target_is_directory=True)
    with pytest.raises(RunStoreError) as run_error:
        store.manifest(OTHER_ID)
    assert run_error.value.exit_code == 30

    file = store.root / ID / "events.jsonl"
    file.rename(external / "original.jsonl")
    file.symlink_to(external / "original.jsonl")
    with pytest.raises(RunStoreError) as file_error:
        store.events(ID)
    assert file_error.value.exit_code == 30


def test_reads_classify_missing_and_corrupt_runs(
    tmp_path: Path, snapshot: tuple[Document, list[Document]]
) -> None:
    store = RunStore(tmp_path)
    with pytest.raises(RunStoreError) as missing:
        store.events(ID)
    assert missing.value.exit_code == 50
    store.create(*snapshot)
    (tmp_path / ID / "manifest.json").write_text(json.dumps(dict(snapshot[0], run_id=OTHER_ID)))
    with pytest.raises(RunStoreError, match="different run"):
        store.manifest(ID)
    (tmp_path / ID / "manifest.json").write_text(json.dumps(snapshot[0]))
    (tmp_path / ID / "events.jsonl").write_bytes(b"{")
    with pytest.raises(RunStoreError) as corrupt:
        store.events(ID, since_seq=6)
    assert corrupt.value.exit_code == 30


def test_run_ids_use_utc_and_reject_naive_dates() -> None:
    instant = datetime(2026, 11, 20, 15, 20, tzinfo=UTC)
    local = instant.astimezone(timezone(timedelta(hours=8)))
    assert re.fullmatch(r"run-20261120T152000Z-[a-z0-9]{6}", new_run_id(local))
    with pytest.raises(RunStoreError):
        new_run_id(local.replace(tzinfo=None))


@pytest.mark.parametrize(
    "fault",
    [
        "empty",
        "no_start",
        "double_start",
        "early_end",
        "wrong_end",
        "open_with_end",
        "missing_end",
        "foreign_stage",
        "false_stage_done",
        "unrecorded_stage_done",
    ],
)
def test_snapshot_refuses_inconsistent_lifecycle(
    tmp_path: Path, snapshot: tuple[Document, list[Document]], fault: str
) -> None:
    manifest, events = snapshot
    shared = {"schema_version": "1.0", "ts": TIME, "run_id": ID}
    if fault == "empty":
        events.clear()
    if fault == "no_start":
        events.pop(0)
    if fault == "double_start":
        events.insert(1, dict(events[0]))
    if fault == "early_end":
        events.insert(1, dict(events[-1]))
    if fault == "wrong_end":
        events[-1]["payload"]["status"] = "failed"
    if fault == "open_with_end":
        manifest["status"] = "running"
    if fault == "missing_end":
        events.pop()
    if fault == "false_stage_done":
        manifest["stages"] = [{"name": "scan_boundary", "status": "done"}]
    if fault in ("foreign_stage", "unrecorded_stage_done"):
        if fault == "unrecorded_stage_done":
            manifest["stages"] = [{"name": "scan_boundary", "status": "running"}]
        events.insert(
            1,
            {
                **shared,
                "type": "stage_done",
                "stage": "scan_boundary",
                "payload": {"duration_ms": 0, "artifacts": []},
            },
        )
    for seq, event in enumerate(events):
        event["seq"] = seq
    with pytest.raises(RunStoreError) as invalid:
        RunStore(tmp_path).create(manifest, events)
    assert invalid.value.exit_code == 30
    assert list(tmp_path.iterdir()) == []


def test_paused_snapshot_requires_the_corresponding_interrupt(
    tmp_path: Path, snapshot: tuple[Document, list[Document]]
) -> None:
    manifest, events = snapshot
    manifest.update(status="paused", pending_interrupt="int-001")
    events[1].update(
        type="interrupt",
        payload={
            "interrupt_id": "int-002",
            "kind": "provide_input",
            "prompt": "Confirm input",
            "options": [{"id": "accept", "label": "Accept"}],
        },
    )
    store = RunStore(tmp_path)
    with pytest.raises(RunStoreError, match="pending interrupt"):
        store.create(manifest, events)
    events[1]["payload"]["interrupt_id"] = manifest["pending_interrupt"]
    store.create(manifest, events)
    assert store.manifest(ID)["status"] == "paused"


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_reader_rejects_non_json_constants(
    tmp_path: Path, snapshot: tuple[Document, list[Document]], constant: str
) -> None:
    store = RunStore(tmp_path)
    store.create(*snapshot)
    path = tmp_path / ID / "events.jsonl"
    path.write_text(
        path.read_text().replace('"goal": "learn"', f'"goal": "learn", "other": {constant}')
    )
    with pytest.raises(RunStoreError, match="Non-finite"):
        store.events(ID)
    with pytest.raises(RunStoreError, match="Non-finite"):
        store.manifest(ID)


def test_status_does_not_report_done_for_inconsistent_disk_snapshot(
    tmp_path: Path, snapshot: tuple[Document, list[Document]]
) -> None:
    store = RunStore(tmp_path)
    manifest, events = snapshot
    store.create(manifest, events)
    manifest["stages"] = [{"name": "scan_boundary", "status": "running"}]
    (tmp_path / ID / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(RunStoreError, match="running or failed"):
        store.manifest(ID)
