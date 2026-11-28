"""SOLUSDEV-330 P4 review round 1, S1.3 to S1.5: a run's final save (docs/api/bench-runs.md,
"The final save" and "Recording").

- A second stop that comes while the first drains the writer answers as a stopped run and emits
  no second `bench.run_stopped` (P1's rule: one a run).
- A run `_lost` closes files the segments its record lists into its final manifest, so a segment
  uploaded after the last checkpoint is still read and exported.
- A failed final save keeps the capture (K3): the next stop retries it from the finished
  recorder, and the run is filed as stopped, never through `_lost`.

The bench is the recording service's rig; managers with their own spool are the v3 tests'.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from solus_api.livebench.runs import capture as capture_module
from solus_api.livebench.runs import store
from solus_api.livebench.runs.capture import RUN_STOPPED
from solus_api.livebench.runs.models import RunFinding
from solus_api.livebench.runs.recording_types import RunRecording
from solus_api.models import Artifact
from solus_api.services.artifacts import RECORDING_TOOL
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_capture_v3 import (
    _tcv_feed,
    _tcv_manager,
    _tcv_record,
    _tcv_recording,
    _tcv_start,
    _tcv_until,
)
from test_run_recording_service import _events, _loaded, _RrsRig
from test_run_recording_service import rig as rig


async def test_a_second_stop_during_the_drain_answers_stopped_and_emits_nothing_again(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, _ = await _tcv_start(rig, db)
    recorder = rig.captures.active[run.id].recorder
    assert recorder is not None
    draining, released = asyncio.Event(), asyncio.Event()
    finish = recorder.finish

    async def held() -> RunRecording:
        draining.set()
        await released.wait()  # the writer's drain, held open
        return await finish()

    monkeypatch.setattr(recorder, "finish", held)
    first = asyncio.create_task(rig.stop(run_id=run.id))
    await asyncio.wait_for(draining.wait(), timeout=10)
    second = asyncio.create_task(rig.stop(run_id=run.id))
    await asyncio.sleep(0.05)  # the second stop is in flight too
    released.set()
    answers = await asyncio.wait_for(asyncio.gather(first, second), timeout=30)

    assert [answer.status for answer in answers] == ["completed", "completed"]
    assert await _events(db, rig, RUN_STOPPED) == [{"run_id": str(run.id), "status": "completed"}]


async def test_a_lost_run_files_the_segments_its_record_lists_in_its_manifest(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _tcv_manager(rig, tmp_path, every=0.05)
    run, session_id = await _tcv_start(rig, db, manager)

    async def broken(*args: Any) -> list[RunFinding]:
        raise RuntimeError("graph went away")

    monkeypatch.setattr(capture_module, "findings_during", broken)
    _tcv_feed(manager, rig, session_id, 3)
    # K4: the failed checkpoint seals and uploads the open segment after the last checkpoint
    await _tcv_until(lambda: not manager.contains(run.id))
    recording = await _tcv_recording(db, run.id)
    assert len(recording.segments) == 1

    lost = await rig.stop(run_id=run.id, deps=replace(rig.deps, captures=manager))

    assert lost.status == "interrupted"
    manifest = await _loaded(db, rig, run.id)
    assert manifest.segments == recording.segments
    assert (await _tcv_recording(db, run.id)).segments == recording.segments


async def test_a_failed_final_save_keeps_the_capture_and_the_next_stop_files_it(
    rig: _RrsRig,
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    manager = _tcv_manager(rig, tmp_path)
    told: list[object] = []
    manager.on_stopped = lambda project_id, run_id: told.append(run_id)
    run, session_id = await _tcv_start(rig, db, manager)
    _tcv_feed(manager, rig, session_id, 3)
    saved = store.save
    failed: list[bool] = []

    async def once(*args: Any, **kwargs: Any) -> None:
        if kwargs["final"] and not failed:
            failed.append(True)
            raise RuntimeError("commit failed")
        await saved(*args, **kwargs)

    monkeypatch.setattr(store, "save", once)
    with pytest.raises(RuntimeError):
        await manager.stop(run.id)

    assert manager.contains(run.id)  # K3: the record is still running, the capture held
    assert store.summary(await _tcv_record(db, run.id)).status == "running"
    caplog.set_level(logging.INFO)
    stopped = await manager.stop(run.id)

    assert stopped is not None and stopped.status == "completed"
    assert not manager.contains(run.id) and told == [run.id]
    record = await _tcv_record(db, run.id)
    assert store.summary(record).status == "completed"  # not `_lost`'s interrupted
    assert record.attrs["write_up"]["state"] == "writing"
    recording = await _tcv_recording(db, run.id)
    assert recording.written == 3 and len(recording.segments) == 1
    assert (await _loaded(db, rig, run.id)).segments == recording.segments
    assert not any("lost capture closed" in r.getMessage() for r in caplog.records)


async def test_a_stop_during_the_loops_own_final_save_waits_for_it_and_its_upload(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review round 2, T1.3: every session ended, so the checkpoint loop's final save is
    uploading the last segment when Stop comes. The Stop waits for that save (never cancels the
    upload): the segment is listed, nothing is dropped, and no artifact is left unlisted."""
    manager = _tcv_manager(rig, tmp_path, every=0.05)
    entered, gate = asyncio.Event(), asyncio.Event()
    upload = manager._upload

    async def held(capture: Any, closed: Any) -> Any:
        entered.set()
        await gate.wait()
        return await upload(capture, closed)

    monkeypatch.setattr(manager, "_upload", held)
    run, session_id = await _tcv_start(rig, db, manager)
    _tcv_feed(manager, rig, session_id, 3)
    await rig.manager.stop(rig.project, session_id)  # the loop finalises the run itself
    await asyncio.wait_for(entered.wait(), timeout=10)
    loop_task = manager.active[run.id].task
    assert loop_task is not None
    deps = replace(rig.deps, captures=manager)
    stopping = asyncio.create_task(rig.stop(run_id=run.id, deps=deps))
    await asyncio.sleep(0.1)  # the Stop is in flight while the upload is held
    gate.set()
    answer = await asyncio.wait_for(stopping, timeout=30)

    assert loop_task.done() and not loop_task.cancelled()  # U1.5: the Stop waited, never cancelled
    recording = await _tcv_recording(db, run.id)
    assert (recording.written, recording.dropped, len(recording.segments)) == (3, 0, 1)
    assert not manager.contains(run.id)
    assert answer.status == "interrupted"  # the loop's own final save filed it; the Stop waited
    assert store.summary(await _tcv_record(db, run.id)).status == "interrupted"
    assert await _events(db, rig, RUN_STOPPED) == [{"run_id": str(run.id), "status": "interrupted"}]
    stored = await db.scalars(
        select(Artifact.id).where(
            Artifact.project_id == rig.project,
            Artifact.source_tool == RECORDING_TOOL,
            Artifact.deleted_at.is_(None),
        )
    )
    assert set(stored) == {segment.artifact_id for segment in recording.segments}


async def test_a_stop_during_the_loops_own_final_store_save_never_cancels_that_save(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review round 3, U1.5: the checkpoint loop is inside its final `store.save` when Stop
    comes. The Stop waits: that save completes once, is never cancelled and files the run with
    its one `bench.run_stopped`; the Stop answers the run it filed."""
    manager = _tcv_manager(rig, tmp_path, every=0.05)
    entered, gate = asyncio.Event(), asyncio.Event()
    saved, finals = store.save, []

    async def held(*args: Any, **kwargs: Any) -> None:
        if not kwargs["final"]:
            await saved(*args, **kwargs)
            return
        finals.append("entered")
        entered.set()
        await gate.wait()
        await saved(*args, **kwargs)
        finals.append("completed")

    monkeypatch.setattr(store, "save", held)
    run, session_id = await _tcv_start(rig, db, manager)
    _tcv_feed(manager, rig, session_id, 3)
    await rig.manager.stop(rig.project, session_id)  # the loop finalises the run itself
    await asyncio.wait_for(entered.wait(), timeout=10)
    capture = manager.active[run.id]
    loop_task = capture.task
    assert loop_task is not None and capture.finalizing
    stopping = asyncio.create_task(
        rig.stop(run_id=run.id, deps=replace(rig.deps, captures=manager))
    )
    await asyncio.sleep(0.1)  # the Stop is in flight while the loop's final save is held
    gate.set()
    answer = await asyncio.wait_for(stopping, timeout=30)

    assert loop_task.done() and not loop_task.cancelled()
    assert finals == ["entered", "completed"]  # one final save, completed, none cancelled
    assert answer.status == "interrupted" and not manager.contains(run.id)
    assert await _events(db, rig, RUN_STOPPED) == [{"run_id": str(run.id), "status": "interrupted"}]
