"""SOLUSDEV-330 P4 review round 4, V1.2 and V1.3 (docs/api/bench-runs.md, "Full-rate recording"
and "The final save").

V1.2: a capture whose record another process closed stops recording. Its next checkpoint finds
the record not `running`, aborts the recorder (the writer thread ends, its spool files go) and
only then lets the capture go; a segment filed after the close never rewrites the closed
record's `recording` attr (its `interrupted` stop stays as the close wrote it), and the bytes it
stored are deleted.

V1.3: a segment's artifact row is added and flushed only once the capture's lock is held, so a
filing that waits for that lock holds no lock on the project row (an artifact row's foreign key
takes one): `lock_project` in another session is granted at once meanwhile.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs import run_recorder
from solus_api.livebench.runs.capture import RunCaptureManager
from solus_api.services.solus_graph import lock_project
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_run_capture_heartbeat import _TchHeldStore
from test_run_capture_v3 import _tcv_feed, _tcv_manager, _tcv_recording, _tcv_start, _tcv_until
from test_run_recorder import _trc_capture, _trc_objects, _trc_segments
from test_run_recorder_cancelled_upload import _tru_recorder, _TruHeldPut
from test_run_recording_service import _RrsRig
from test_run_recording_service import rig as rig
from test_run_subject import _project_of


class _TrceKeyedStore(_TchHeldStore):
    """The held store, keeping the key of every segment it stored."""

    def __init__(self, inner: object) -> None:
        super().__init__(inner)  # type: ignore[arg-type]
        self.keys: list[str] = []

    async def put(self, key: str, data: bytes) -> None:
        if data.startswith(b"\x89MCAP"):
            self.keys.append(key)
        await super().put(key, data)


async def _trce_close_elsewhere(rig: _RrsRig, tmp_path: Path, run_id: object) -> None:
    """An explicit Stop that lands on another API process: it closes the record as lost."""
    other = _tcv_manager(rig, tmp_path / "other")
    closed = await rig.stop(run_id=run_id, deps=replace(rig.deps, captures=other))
    assert closed.status == "interrupted"


async def test_a_checkpoint_that_finds_its_run_closed_elsewhere_ends_its_writer(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> None:
    spool = tmp_path / "spool"
    manager = _tcv_manager(rig, spool, every=0.1)
    run, session_id = await _tcv_start(rig, db, manager)
    _tcv_feed(manager, rig, session_id, 3)
    recorder = manager.active[run.id].recorder
    assert recorder is not None and recorder._writer is not None

    await _trce_close_elsewhere(rig, tmp_path, run.id)
    closed = await _tcv_recording(db, run.id)
    await _tcv_until(lambda: not manager.contains(run.id))

    assert not recorder._writer._thread.is_alive()  # the writer ended before the release
    assert list(spool.glob(f"{run.id}-*.mcap")) == []
    assert await _tcv_recording(db, run.id) == closed
    assert closed.stop_reason == "interrupted"
    await manager.aclose()


async def test_a_segment_filed_after_its_run_was_closed_elsewhere_changes_nothing(
    rig: _RrsRig,
    db: AsyncSession,
    app: FastAPI,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(run_recorder, "SEGMENT_MAX_BYTES", 1)  # each packet closes a segment
    held = _TrceKeyedStore(rig.captures.artifacts)
    manager = RunCaptureManager(
        rig.maker, held, rig.manager, checkpoint_seconds=0.1, spool_dir=tmp_path / "spool"
    )
    run, session_id = await _tcv_start(rig, db, manager)
    recorder = manager.active[run.id].recorder
    assert recorder is not None
    _tcv_feed(manager, rig, session_id, 2)  # the second packet closes segment 0
    await asyncio.wait_for(held.entered.wait(), timeout=10)  # its bytes stored, its put held

    await _trce_close_elsewhere(rig, tmp_path, run.id)
    closed = await _tcv_recording(db, run.id)
    held.gate.set()
    await _tcv_until(lambda: not manager.contains(run.id))
    await _tcv_until(lambda: all(task.done() for task in recorder._uploads))

    assert (closed.stop_reason, closed.segments) == ("interrupted", [])
    assert await _tcv_recording(db, run.id) == closed
    assert held.keys and not set(held.keys) & _trc_objects(app)  # no stored bytes left
    assert await _trc_segments(db) == 0
    await manager.aclose()


async def test_a_filing_waiting_for_the_capture_lock_holds_no_project_lock(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    tmp_path: Path,
) -> None:
    project, alice = await _project_of(client, alice_headers)
    capture = await _trc_capture(db, app, project, alice)
    stored = _TruHeldPut(app.state.artifact_store)
    stored.gate.set()  # puts pass; `entered` says the bytes are stored
    maker = async_sessionmaker(engine, expire_on_commit=False)
    manager = RunCaptureManager(maker, stored, app.state.bench_sessions)
    recorder = _tru_recorder(capture, manager, tmp_path)
    await capture.lock.acquire()  # a checkpoint holds the capture's lock
    finishing = asyncio.create_task(recorder.finish())
    await asyncio.wait_for(stored.entered.wait(), timeout=10)
    await asyncio.sleep(0.3)  # the filing goes on to wait for the capture's lock

    granted = await _trce_project_lock_granted(maker, project)
    capture.lock.release()
    recording = await asyncio.wait_for(finishing, timeout=10)

    assert granted
    assert len(recording.segments) == 1 and await _trc_segments(db) == 1


async def _trce_project_lock_granted(
    maker: async_sessionmaker[AsyncSession], project: uuid.UUID
) -> bool:
    """Whether `lock_project` in a fresh session is granted within 2 s (released at once)."""
    async with maker() as other:
        try:
            await asyncio.wait_for(lock_project(other, project), timeout=2)
        except TimeoutError:
            return False
        finally:
            await other.rollback()
    return True
