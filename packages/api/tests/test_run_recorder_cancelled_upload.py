"""SOLUSDEV-330 P4 review round 3, U1.4: a cancelled upload leaves nothing behind
(docs/api/bench-runs.md, "Full-rate recording").

An upload task cancelled (the API shutting down) before its segment's commit deletes the bytes it
had stored, shielded, and re-raises: no blob is left without a row, and the segment's messages
are a counted drop with a gap. One cancelled after the commit leaves the segment listed, its
bytes kept, and counts no gap: the messages are stored.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import timedelta
from functools import partial
from pathlib import Path

from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs.capture import Capture, RunCaptureManager
from solus_api.livebench.runs.recording_types import RunRecording
from solus_api.livebench.runs.run_recorder import RunRecorder
from solus_api.models import GraphEntity
from solus_api.storage import ArtifactStore
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_run_recorder import _trc_capture, _trc_item, _trc_objects, _trc_segments
from test_run_subject import _project_of


class _TruHeldPut:
    """The app's artifact store with every put held at `gate` once its bytes are stored."""

    def __init__(self, inner: ArtifactStore) -> None:
        self.inner = inner
        self.backend = inner.backend
        self.entered, self.gate = asyncio.Event(), asyncio.Event()

    async def put(self, key: str, data: bytes) -> None:
        await self.inner.put(key, data)
        self.entered.set()
        await self.gate.wait()

    async def get(self, key: str) -> bytes:
        return await self.inner.get(key)

    async def delete(self, key: str) -> None:
        await self.inner.delete(key)


def _tru_recorder(capture: Capture, manager: RunCaptureManager, spool: Path) -> RunRecorder:
    """The capture's recorder, uploading through `manager` as a capture does, two messages in."""
    recorder = RunRecorder(
        run_id=capture.info.id,
        project_id=capture.project_id,
        mode="full",
        spool_dir=spool,
        upload=partial(manager._upload, capture),
        loop=asyncio.get_running_loop(),
    )
    recorder.put(_trc_item(capture.info.started_at))
    recorder.put(_trc_item(capture.info.started_at + timedelta(seconds=1)))
    capture.recorder = recorder
    return recorder


async def _tru_cancel_upload(recorder: RunRecorder, entered: asyncio.Event) -> RunRecording:
    """Finish the recorder, cancel its upload once it reached `entered`, answer the recording."""
    finishing = asyncio.create_task(recorder.finish())
    await asyncio.wait_for(entered.wait(), timeout=10)
    (upload,) = recorder._uploads
    upload.cancel()
    return await asyncio.wait_for(finishing, timeout=10)


async def test_an_upload_cancelled_before_its_commit_deletes_its_stored_bytes(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    tmp_path: Path,
) -> None:
    project, alice = await _project_of(client, alice_headers)
    capture = await _trc_capture(db, app, project, alice)
    held = _TruHeldPut(app.state.artifact_store)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    manager = RunCaptureManager(maker, held, app.state.bench_sessions)
    before = _trc_objects(app)
    recorder = _tru_recorder(capture, manager, tmp_path)

    recording = await _tru_cancel_upload(recorder, held.entered)

    assert recording.segments == [] and recording.dropped == 2 and len(recording.gaps) == 1
    assert _trc_objects(app) == before  # the stored bytes were deleted
    assert await _trc_segments(db) == 0
    record = await db.get(GraphEntity, capture.info.id, populate_existing=True)
    assert record is not None and "recording" not in record.attrs


@contextlib.asynccontextmanager
async def _tru_closing_held(
    maker: async_sessionmaker[AsyncSession], entered: asyncio.Event, gate: asyncio.Event
) -> AsyncIterator[AsyncSession]:
    """A session whose close, once its body committed, waits for `gate`."""
    async with maker() as session:
        yield session
        entered.set()
        await gate.wait()


async def test_an_upload_cancelled_after_its_commit_keeps_its_segment_listed_and_no_gap(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    tmp_path: Path,
) -> None:
    project, alice = await _project_of(client, alice_headers)
    capture = await _trc_capture(db, app, project, alice)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    entered, gate = asyncio.Event(), asyncio.Event()
    manager = RunCaptureManager(
        partial(_tru_closing_held, maker, entered, gate),  # type: ignore[arg-type]
        app.state.artifact_store,
        app.state.bench_sessions,
    )
    before = _trc_objects(app)
    recorder = _tru_recorder(capture, manager, tmp_path)

    recording = await _tru_cancel_upload(recorder, entered)

    (segment,) = recording.segments
    assert (recording.written, recording.dropped, recording.gaps) == (2, 0, [])
    assert len(_trc_objects(app) - before) == 1 and await _trc_segments(db) == 1
    record = await db.get(GraphEntity, capture.info.id, populate_existing=True)
    assert record is not None
    stored = RunRecording.model_validate(record.attrs["recording"])
    assert [row.artifact_id for row in stored.segments] == [segment.artifact_id]
