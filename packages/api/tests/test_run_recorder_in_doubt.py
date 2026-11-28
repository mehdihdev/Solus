"""SOLUSDEV-330 fix lane X5: a full-rate segment's filing keeps its bytes when its COMMIT is in
doubt (docs/api/bench-runs.md, "No manifest without a row", the run's save rule).

Everything but the COMMIT is flushed explicitly first. A failure or a cancel before the COMMIT
(the flush included) cannot have applied anything: the stored bytes are dropped, shielded and
bounded. Any failure or cancel while the COMMIT is in flight keeps them: the commit may have
applied and the record would list a segment whose bytes are gone. One fixed-word warning with
ids says so. The caller's outcome is unchanged: a failed filing answers None.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph.read_scope import system_view
from solus_api.livebench.runs import run_recorder, store_saving
from solus_api.livebench.runs.capture import Capture
from solus_api.livebench.runs.recording_types import RunRecording
from solus_api.livebench.runs.recording_writer import SegmentClosed
from solus_api.livebench.runs.run_recorder import RunRecorder
from solus_api.models import Artifact, GraphEntity
from solus_api.storage import ArtifactStore
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_run_recorder import _trc_capture
from test_run_subject import _project_of

_TX5_DATA = b"\x89MCAP0\r\n-segment-"
_TX5_WAIT = 10


class _Tx5Spy:
    """The app's artifact store, noting every key put and every key deleted."""

    def __init__(self, inner: ArtifactStore) -> None:
        self.inner = inner
        self.backend = inner.backend
        self.puts: list[str] = []
        self.deleted: list[str] = []

    async def put(self, key: str, data: bytes) -> None:
        self.puts.append(key)
        await self.inner.put(key, data)

    async def get(self, key: str) -> bytes:
        return await self.inner.get(key)

    async def delete(self, key: str) -> None:
        self.deleted.append(key)
        await self.inner.delete(key)


class _Tx5Rig:
    """A running record with its capture, a spy on the store and a session maker."""

    def __init__(self, capture: Capture, app: FastAPI, engine: AsyncEngine, alice: uuid.UUID):
        self.capture, self.alice = capture, alice
        self.spy = _Tx5Spy(app.state.artifact_store)
        self.maker = async_sessionmaker(engine, expire_on_commit=False)

    async def stored(self, key: str) -> bool:
        try:
            await self.spy.inner.get(key)
        except Exception:
            return False
        return True

    async def artifact(self, key: str) -> Artifact | None:
        async with self.maker() as fresh:
            return await fresh.get(Artifact, uuid.UUID(key))

    async def recording(self) -> dict[str, Any] | None:
        async with self.maker() as fresh:
            record = await fresh.get(GraphEntity, self.capture.info.id)
            assert record is not None
            stated = record.attrs.get("recording")
            return stated if isinstance(stated, dict) else None


@pytest.fixture
async def _tx5_rig(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
) -> _Tx5Rig:
    project, alice = await _project_of(client, alice_headers)
    capture = await _trc_capture(db, app, project, alice)
    return _Tx5Rig(capture, app, engine, alice)


def _tx5_recorder(capture: Capture, spool: Path) -> RunRecorder:
    async def upload(closed: Any) -> None:
        return None

    return RunRecorder(
        run_id=capture.info.id,
        project_id=capture.project_id,
        mode="full",
        spool_dir=spool,
        upload=upload,
        loop=asyncio.get_running_loop(),
    )


def _tx5_closed(capture: Capture, spool: Path) -> SegmentClosed:
    start = capture.info.started_at
    return SegmentClosed(
        path=spool / "never-read.mcap",
        index=0,
        from_at=start,
        to_at=start + timedelta(seconds=1),
        message_count=2,
        bytes=len(_TX5_DATA),
    )


def _tx5_dirty_record(session: AsyncSession) -> bool:
    """Whether the session holds the record's update (the flush that precedes the COMMIT)."""
    return any(isinstance(row, GraphEntity) for row in session.sync_session.dirty)


Patch = Callable[[AsyncSession, pytest.MonkeyPatch], None]


def _tx5_applied_then_lost(session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """The COMMIT applies, then the connection is lost on its reply."""
    real = session.commit

    async def commit() -> None:
        await real()
        raise OperationalError("COMMIT", None, ConnectionError("connection lost"))

    monkeypatch.setattr(session, "commit", commit)


def _tx5_not_applied(session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """The COMMIT raises and nothing applied (the session rolls back on close)."""

    async def commit() -> None:
        raise OperationalError("COMMIT", None, ConnectionError("connection lost"))

    monkeypatch.setattr(session, "commit", commit)


def _tx5_flush_fails(session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """The flush of the record's update fails, wherever it is called from (before any COMMIT)."""
    sync = session.sync_session
    real = sync.flush

    def flush(*args: Any, **kwargs: Any) -> None:
        if _tx5_dirty_record(session):
            raise OperationalError("UPDATE", None, ConnectionError("connection lost"))
        real(*args, **kwargs)

    monkeypatch.setattr(sync, "flush", flush)


async def _tx5_file(
    rig: _Tx5Rig, spool: Path, monkeypatch: pytest.MonkeyPatch, patch: Patch
) -> tuple[RunRecorder, Any]:
    """File one segment through `file_segment` on a session `patch` doubles."""
    recorder = _tx5_recorder(rig.capture, spool)
    with system_view():
        async with rig.maker() as session:
            patch(session, monkeypatch)
            answer = await recorder.file_segment(
                session, rig.spy, rig.alice, _tx5_closed(rig.capture, spool), _TX5_DATA
            )
    return recorder, answer


def _tx5_warnings(caplog: pytest.LogCaptureFixture, logger: str) -> list[str]:
    return [
        r.getMessage() for r in caplog.records if r.name == logger and r.levelno == logging.WARNING
    ]


_TX5_LOGGER = run_recorder.__name__


async def test_a_commit_that_applied_then_lost_its_connection_keeps_the_bytes(
    _tx5_rig: _Tx5Rig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=_TX5_LOGGER)

    recorder, answer = await _tx5_file(_tx5_rig, tmp_path, monkeypatch, _tx5_applied_then_lost)

    assert answer is None and recorder.state().segments == []  # a failed filing, as before
    (key,) = _tx5_rig.spy.puts
    assert _tx5_rig.spy.deleted == [] and await _tx5_rig.stored(key)
    assert await _tx5_rig.artifact(key) is not None
    stated = await _tx5_rig.recording()
    assert stated is not None
    listed = RunRecording.model_validate(stated).segments
    assert [str(row.artifact_id) for row in listed] == [key]
    run_id = _tx5_rig.capture.info.id
    assert _tx5_warnings(caplog, _TX5_LOGGER) == [
        f"run segment commit in doubt, bytes kept: run={run_id} index=0 artifact={key}"
    ]


async def test_a_commit_that_raised_without_applying_keeps_the_bytes_in_doubt(
    _tx5_rig: _Tx5Rig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=_TX5_LOGGER)

    _, answer = await _tx5_file(_tx5_rig, tmp_path, monkeypatch, _tx5_not_applied)

    assert answer is None
    (key,) = _tx5_rig.spy.puts
    assert _tx5_rig.spy.deleted == [] and await _tx5_rig.stored(key)
    assert await _tx5_rig.artifact(key) is None and await _tx5_rig.recording() is None
    run_id = _tx5_rig.capture.info.id
    assert _tx5_warnings(caplog, _TX5_LOGGER) == [
        f"run segment commit in doubt, bytes kept: run={run_id} index=0 artifact={key}"
    ]


async def test_a_flush_that_fails_before_the_commit_drops_the_bytes(
    _tx5_rig: _Tx5Rig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=_TX5_LOGGER)

    _, answer = await _tx5_file(_tx5_rig, tmp_path, monkeypatch, _tx5_flush_fails)

    assert answer is None
    (key,) = _tx5_rig.spy.puts
    assert _tx5_rig.spy.deleted == [key] and not await _tx5_rig.stored(key)
    assert await _tx5_rig.artifact(key) is None and await _tx5_rig.recording() is None
    assert not any("in doubt" in line for line in _tx5_warnings(caplog, _TX5_LOGGER))


@contextlib.asynccontextmanager
async def _tx5_held(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, step: str
) -> AsyncIterator[asyncio.Event]:
    """`session`'s `step` (`flush` of the record's update, or `commit`) held until cancelled."""
    entered, gate = asyncio.Event(), asyncio.Event()
    real: Callable[..., Awaitable[None]] = getattr(session, step)

    async def held(*args: Any, **kwargs: Any) -> None:
        if step == "commit" or _tx5_dirty_record(session):
            entered.set()
            await gate.wait()
        await real(*args, **kwargs)

    monkeypatch.setattr(session, step, held)
    try:
        yield entered
    finally:
        gate.set()


async def _tx5_cancel_at(
    rig: _Tx5Rig, spool: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """File one segment, cancel it once its `step` is entered, see the cancel come out."""
    recorder = _tx5_recorder(rig.capture, spool)
    with system_view():
        async with rig.maker() as session, _tx5_held(session, monkeypatch, step) as entered:
            filing = asyncio.create_task(
                recorder.file_segment(
                    session, rig.spy, rig.alice, _tx5_closed(rig.capture, spool), _TX5_DATA
                )
            )
            try:
                await asyncio.wait_for(entered.wait(), timeout=_TX5_WAIT)
            finally:
                filing.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(filing, timeout=_TX5_WAIT)


async def test_a_cancel_during_the_flush_drops_the_bytes(
    _tx5_rig: _Tx5Rig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=_TX5_LOGGER)

    await _tx5_cancel_at(_tx5_rig, tmp_path, monkeypatch, "flush")

    (key,) = _tx5_rig.spy.puts
    assert _tx5_rig.spy.deleted == [key] and not await _tx5_rig.stored(key)
    run_id = _tx5_rig.capture.info.id
    assert _tx5_warnings(caplog, _TX5_LOGGER) == [
        f"run segment filing cancelled: run={run_id} index=0"
    ]


async def test_a_cancel_during_the_commit_keeps_the_bytes(
    _tx5_rig: _Tx5Rig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=_TX5_LOGGER)

    await _tx5_cancel_at(_tx5_rig, tmp_path, monkeypatch, "commit")

    (key,) = _tx5_rig.spy.puts
    assert _tx5_rig.spy.deleted == [] and await _tx5_rig.stored(key)
    run_id = _tx5_rig.capture.info.id
    assert _tx5_warnings(caplog, _TX5_LOGGER) == [
        f"run segment commit cancelled: run={run_id} index=0 artifact={key}"
    ]


class _Tx5HangingDelete:
    """A store whose delete never returns until released."""

    def __init__(self) -> None:
        self.gate = asyncio.Event()

    async def delete(self, key: str) -> None:
        await self.gate.wait()


async def test_the_drop_of_a_failed_filing_is_bounded(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=_TX5_LOGGER)
    monkeypatch.setattr(store_saving, "_SAVE_DROP_SECONDS", 0.05)
    hanging, run_id = _Tx5HangingDelete(), uuid.uuid4()

    try:
        await asyncio.wait_for(
            run_recorder._rrec_drop_bytes(hanging, run_id, "runs/abc"),  # type: ignore[arg-type]
            timeout=_TX5_WAIT,
        )
    finally:
        hanging.gate.set()

    assert _tx5_warnings(caplog, _TX5_LOGGER) == [
        f"run segment cleanup timed out, bytes kept: run={run_id} artifact=runs/abc"
    ]
