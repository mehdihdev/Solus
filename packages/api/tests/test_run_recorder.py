"""SOLUSDEV-330 P4-13: the recorder of a run (P4 spec 1.7, rules C1 to C4).

`RunRecorder` hands every packet a run takes to its segment writer and keeps what the record
says of the recording: the segments uploaded, in index order, one at a time; the messages no
segment holds (`dropped`) with the gaps they leave. A refused put is a drop; an overview-only run
drops every put into one gap. `recording_bytes_used` sums the project's live run records'
`recording.bytes`, never an artifact by its `source_tool`.

The capture's upload (C3) files a closed segment as a retained `bench.recording` artifact and
lists it in the record's `recording` attr in one commit; a failure before the COMMIT leaves no
row and no blob behind; a COMMIT that fails leaves no row and keeps the blob (it may have applied).
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.telemetry import IngestedPacket
from solus_api.livebench.runs import run_recorder
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.capture import Capture, RunCaptureManager
from solus_api.livebench.runs.models import RunManifest
from solus_api.livebench.runs.recording_types import (
    MAX_RUN_GAPS,
    RecordingSegment,
    RunRecording,
)
from solus_api.livebench.runs.recording_writer import SegmentClosed
from solus_api.livebench.runs.run_recorder import RunRecorder, recording_bytes_used
from solus_api.models import Artifact, GraphEntity, utcnow
from solus_api.services.artifacts import RECORDING_TOOL, create_artifact
from solus_api.storage import LocalArtifactStore
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_run_subject import _project_of, _rs_summary, _saved

_TRC_START = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
_TRC_DEVICE = "usb:RECORDER-0013"


def _trc_item(at: datetime, device: str = _TRC_DEVICE, **values: float) -> IngestedPacket:
    packet = TelemetryPacket(
        device_id=device, timestamp=at, values=values or {"position": 1.0}, units={}
    )
    return IngestedPacket(uuid.uuid4(), uuid.uuid4(), packet, None, uuid.uuid4(), None)


class _TrcUploads:
    """A scripted upload: records the order of the segments it is handed, waits `delays[index]`
    seconds first, and fails the indexes in `failing` (None back, as the capture's does)."""

    def __init__(
        self, *, delays: dict[int, float] | None = None, failing: frozenset[int] = frozenset()
    ) -> None:
        self.delays = delays or {}
        self.failing = failing
        self.order: list[int] = []
        self.done: list[int] = []

    async def __call__(self, closed: SegmentClosed) -> RecordingSegment | None:
        self.order.append(closed.index)
        await asyncio.sleep(self.delays.get(closed.index, 0))
        self.done.append(closed.index)
        if closed.index in self.failing:
            return None
        return RecordingSegment(
            artifact_id=uuid.uuid4(),
            index=closed.index,
            from_at=closed.from_at,
            to_at=closed.to_at,
            message_count=closed.message_count,
            bytes=closed.bytes,
        )


def _trc_recorder(
    spool: Path, upload: Callable[[SegmentClosed], Any], *, mode: str = "full"
) -> RunRecorder:
    return RunRecorder(
        run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        mode="full" if mode == "full" else "overview_only",
        spool_dir=spool,
        upload=upload,
        loop=asyncio.get_running_loop(),
        overview_only_reason=None if mode == "full" else "project_cap",
    )


def _trc_feed(recorder: RunRecorder, count: int, *, step_ms: int = 10) -> None:
    for n in range(count):
        recorder.put(_trc_item(_TRC_START + timedelta(milliseconds=n * step_ms)))


# ── the recorder alone ───────────────────────────────────────────────────────────────────────


async def test_segments_upload_one_at_a_time_in_index_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Small segments, the first upload slow: the second waits for it."""
    monkeypatch.setattr(run_recorder, "SEGMENT_MAX_BYTES", 1)
    uploads = _TrcUploads(delays={0: 0.2})
    recorder = _trc_recorder(tmp_path, uploads)

    _trc_feed(recorder, 4)
    recording = await recorder.finish()

    assert uploads.order == uploads.done == sorted(uploads.order)
    assert len(uploads.order) >= 2
    assert [segment.index for segment in recording.segments] == uploads.order
    assert recording.written == 4 and recording.dropped == 0
    assert recording.bytes == sum(segment.bytes for segment in recording.segments)
    assert list(tmp_path.iterdir()) == []  # every uploaded spool file is deleted


async def test_finish_waits_for_every_upload(tmp_path: Path) -> None:
    uploads = _TrcUploads(delays={0: 0.3})
    recorder = _trc_recorder(tmp_path, uploads)

    _trc_feed(recorder, 3)
    recording = await recorder.finish()

    assert uploads.done == [0]
    assert [segment.index for segment in recording.segments] == [0]
    assert recording.mode == "full" and recording.stop_reason is None
    assert recorder.totals is not None and recorder.totals.written == 3


async def test_a_failed_upload_counts_its_messages_dropped_with_a_gap(tmp_path: Path) -> None:
    uploads = _TrcUploads(failing=frozenset({0}))
    recorder = _trc_recorder(tmp_path, uploads)

    _trc_feed(recorder, 5)
    recording = await recorder.finish()

    assert recording.segments == [] and recording.written == 0
    assert recording.dropped == 5
    (gap,) = recording.gaps
    assert (gap.from_at, gap.to_at, gap.count) == (
        _TRC_START,
        _TRC_START + timedelta(milliseconds=40),
        5,
    )
    assert list(tmp_path.iterdir()) == []


async def test_an_upload_that_raises_is_a_failed_upload(tmp_path: Path) -> None:
    async def broken(closed: SegmentClosed) -> RecordingSegment | None:
        raise RuntimeError("store went away")

    recorder = _trc_recorder(tmp_path, broken)
    _trc_feed(recorder, 2)
    recording = await recorder.finish()

    assert (recording.dropped, len(recording.gaps), recording.segments) == (2, 1, [])


def _trc_held(gate: asyncio.Event, entered: asyncio.Event, inner: _TrcUploads) -> Any:
    """An upload that says it began, then waits for `gate`, then uploads through `inner`."""

    async def held(closed: SegmentClosed) -> RecordingSegment | None:
        entered.set()
        await gate.wait()
        return await inner(closed)

    return held


async def test_cancelling_finish_leaves_its_uploads_running(tmp_path: Path) -> None:
    """Review round 2, T1.3: a Stop cancelling the task that awaits `finish` (the checkpoint
    loop's final save) never cancels an upload in flight; the next `finish` waits for it."""
    gate, entered, uploads = asyncio.Event(), asyncio.Event(), _TrcUploads()
    recorder = _trc_recorder(tmp_path, _trc_held(gate, entered, uploads))
    _trc_feed(recorder, 3)
    finishing = asyncio.create_task(recorder.finish())
    await asyncio.wait_for(entered.wait(), timeout=10)
    await asyncio.sleep(0.1)  # `finish` now waits for the upload
    finishing.cancel()
    await asyncio.gather(finishing, return_exceptions=True)
    gate.set()

    recording = await asyncio.wait_for(recorder.finish(), timeout=10)

    assert uploads.done == [0] and len(recording.segments) == 1
    assert (recording.written, recording.dropped, recording.gaps) == (3, 0, [])


async def test_a_cancelled_upload_counts_its_messages_dropped_with_a_gap(tmp_path: Path) -> None:
    """An upload task cancelled anyway (the loop shutting down) still counts its segment's
    messages: never lost without a trace."""
    gate, entered, uploads = asyncio.Event(), asyncio.Event(), _TrcUploads()
    recorder = _trc_recorder(tmp_path, _trc_held(gate, entered, uploads))
    _trc_feed(recorder, 4)
    finishing = asyncio.create_task(recorder.finish())
    await asyncio.wait_for(entered.wait(), timeout=10)
    for task in recorder._uploads:
        task.cancel()

    recording = await asyncio.wait_for(finishing, timeout=10)

    assert recording.segments == [] and uploads.done == []
    assert recording.dropped == 4 and sum(gap.count for gap in recording.gaps) == 4


async def test_abort_uploads_what_closed_and_deletes_every_spool_file_of_the_run(
    tmp_path: Path,
) -> None:
    uploads = _TrcUploads()
    recorder = _trc_recorder(tmp_path, uploads)
    _trc_feed(recorder, 3)
    left = tmp_path / f"{recorder.run_id}-00099.mcap"  # a file no upload took
    left.write_bytes(b"partial")
    other = tmp_path / f"{uuid.uuid4()}-00000.mcap"
    other.write_bytes(b"another run")

    recording = await recorder.abort()

    assert uploads.done == [0] and len(recording.segments) == 1
    assert sorted(tmp_path.iterdir()) == [other]


async def test_overview_only_writes_nothing_and_drops_every_put_in_one_gap(
    tmp_path: Path,
) -> None:
    uploads = _TrcUploads()
    recorder = _trc_recorder(tmp_path, uploads, mode="overview_only")

    _trc_feed(recorder, 50, step_ms=5_000)  # far apart: still one gap
    recording = await recorder.finish()

    assert recorder.totals is None and uploads.order == []
    assert (recording.mode, recording.overview_only_reason) == ("overview_only", "project_cap")
    assert recording.dropped == 50 and recording.segments == []
    (gap,) = recording.gaps
    assert (gap.from_at, gap.count) == (_TRC_START, 50)
    assert gap.to_at == _TRC_START + timedelta(seconds=49 * 5)
    assert list(tmp_path.iterdir()) == []


async def test_drops_within_a_second_extend_a_gap_and_the_last_absorbs_the_rest(
    tmp_path: Path,
) -> None:
    recorder = _trc_recorder(tmp_path, _TrcUploads())
    recorder.note_drop(_TRC_START)
    recorder.note_drop(_TRC_START + timedelta(milliseconds=900))
    for n in range(MAX_RUN_GAPS + 5):
        recorder.note_drop(_TRC_START + timedelta(seconds=10 * (n + 1)))

    recording = recorder.state()
    await recorder.finish()

    assert len(recording.gaps) == MAX_RUN_GAPS
    first, last = recording.gaps[0], recording.gaps[-1]
    assert (first.count, first.to_at) == (2, _TRC_START + timedelta(milliseconds=900))
    assert last.count == 7 and last.to_at == _TRC_START + timedelta(seconds=10 * (MAX_RUN_GAPS + 5))
    assert recording.dropped == 2 + MAX_RUN_GAPS + 5


async def test_put_never_raises_on_an_odd_packet(tmp_path: Path) -> None:
    """A packet stamped before 1970 cannot be packed: a counted drop, and the next is written."""
    recorder = _trc_recorder(tmp_path, _TrcUploads())
    odd = TelemetryPacket.model_construct(
        device_id=_TRC_DEVICE,
        timestamp=datetime(1969, 12, 31, tzinfo=UTC),
        seq=None,
        values={"position": 1.0},
        units={},
    )
    recorder.put(IngestedPacket(uuid.uuid4(), uuid.uuid4(), odd, None, None, None))
    recorder.put(_trc_item(_TRC_START))
    recording = await recorder.finish()

    assert (recording.dropped, recording.written) == (1, 1)


async def test_a_segment_whose_last_message_is_earlier_than_its_first_is_uploaded_whole(
    tmp_path: Path,
) -> None:
    """A board at T, then a lagging simulator at T - 400 ms: the segment is listed with the
    earliest and latest times, nothing is dropped, the spool file is deleted."""
    uploads = _TrcUploads()
    recorder = _trc_recorder(tmp_path, uploads)
    later = _TRC_START + timedelta(milliseconds=400)
    recorder.put(_trc_item(later, "usb:BOARD"))
    recorder.put(_trc_item(_TRC_START, "sim:arm"))

    recording = await recorder.finish()

    (segment,) = recording.segments
    assert (segment.from_at, segment.to_at, segment.message_count) == (_TRC_START, later, 2)
    assert (recording.dropped, recording.gaps, recording.written) == (0, [], 2)
    assert list(tmp_path.iterdir()) == []


# ── the project's bytes ─────────────────────────────────────────────────────────────────────


async def _trc_run(
    db: AsyncSession, app: FastAPI, project: uuid.UUID, user: uuid.UUID, used: int | None
) -> GraphEntity:
    """A saved run record of `project` whose `recording` states `used` bytes (None: no attr)."""
    info = _rs_summary(status="completed")
    record = await _saved(db, app, project, user, info, final=False)
    if used is not None:
        recording = RunRecording(mode="full", bytes=used)
        record.attrs = {**record.attrs, "recording": recording.model_dump(mode="json")}
        await db.commit()
    return record


async def test_recording_bytes_used_sums_the_projects_live_run_records_only(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    project, alice = await _project_of(client, alice_headers)
    elsewhere, bob = await _project_of(client, bob_headers)
    await _trc_run(db, app, project, alice, 1_000)
    await _trc_run(db, app, project, alice, 2_500)
    await _trc_run(db, app, project, alice, None)
    deleted = await _trc_run(db, app, project, alice, 7_000)
    deleted.deleted_at = utcnow()
    await _trc_run(db, app, elsewhere, bob, 9_000)
    # a member's upload, of any source_tool, never counts
    for tool in (None, "bench.capture", RECORDING_TOOL):
        await create_artifact(
            db,
            app.state.artifact_store,
            project_id=project,
            created_by=alice,
            data=b"x" * 4096,
            media_type="application/x-mcap",
            source_tool=tool,
            tool_call_id=None,
        )
    await db.commit()

    assert await recording_bytes_used(db, project) == 3_500
    assert await recording_bytes_used(db, elsewhere) == 9_000
    assert await recording_bytes_used(db, uuid.uuid4()) == 0


async def test_project_runs_among_keeps_the_projects_run_records_of_the_ids_only(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """K34 (c): the run folders under `<spool>/robot/` whose held bytes count against `project`'s
    cap: its run records (a deleted one's parts still held), never another project's."""
    project, alice = await _project_of(client, alice_headers)
    elsewhere, bob = await _project_of(client, bob_headers)
    mine, deleted = (
        await _trc_run(db, app, project, alice, 1),
        await _trc_run(db, app, project, alice, 1),
    )
    deleted.deleted_at = utcnow()
    theirs = await _trc_run(db, app, elsewhere, bob, 1)
    await db.commit()
    unknown = uuid.uuid4()

    ids = [mine.id, deleted.id, theirs.id, unknown]
    assert await run_recorder.project_runs_among(db, project, ids) == {mine.id, deleted.id}
    assert await run_recorder.project_runs_among(db, elsewhere, ids) == {theirs.id}
    assert await run_recorder.project_runs_among(db, project, []) == frozenset()


# ── the capture's upload (C3) ───────────────────────────────────────────────────────────────


def _trc_objects(app: FastAPI) -> set[str]:
    store = app.state.artifact_store
    assert isinstance(store, LocalArtifactStore)
    return {path.name for path in store.root.iterdir()}


async def _trc_capture(
    db: AsyncSession, app: FastAPI, project: uuid.UUID, user: uuid.UUID
) -> Capture:
    info = _rs_summary(status="running", origin="live")
    await _saved(db, app, project, user, info, final=False)
    manifest = RunManifest(robot_id=info.robot_id, started_at=info.started_at)
    return Capture(project, user, info, manifest, 100, recording_mode="full")


async def _trc_segments(db: AsyncSession) -> int:
    count = await db.scalar(
        select(func.count()).select_from(Artifact).where(Artifact.source_tool == RECORDING_TOOL)
    )
    return int(count or 0)


async def test_a_closed_segment_is_a_retained_recording_listed_in_the_record(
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
    manager = RunCaptureManager(maker, app.state.artifact_store, app.state.bench_sessions)
    capture.recorder = RunRecorder(
        run_id=capture.info.id,
        project_id=project,
        mode="full",
        spool_dir=tmp_path,
        upload=partial(manager._upload, capture),
        loop=asyncio.get_running_loop(),
    )
    for n in range(3):
        capture.recorder.put(_trc_item(capture.info.started_at + timedelta(seconds=n)))

    recording = await capture.recorder.finish()

    (segment,) = recording.segments
    artifact = await db.get(Artifact, segment.artifact_id, populate_existing=True)
    assert artifact is not None
    assert (artifact.source_tool, artifact.media_type, artifact.retained) == (
        RECORDING_TOOL,
        "application/x-mcap",
        True,
    )
    assert artifact.size_bytes == segment.bytes and segment.message_count == 3
    record = await db.get(GraphEntity, capture.info.id, populate_existing=True)
    assert record is not None
    stored = RunRecording.model_validate(record.attrs["recording"])
    assert [row.artifact_id for row in stored.segments] == [segment.artifact_id]
    assert stored.bytes == segment.bytes and stored.written == 3
    assert await recording_bytes_used(db, project) == segment.bytes
    assert list(tmp_path.iterdir()) == []


@contextlib.asynccontextmanager
async def _trc_refusing(
    maker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncSession]:
    """A session whose commit raises: the record update of an upload fails."""
    async with maker() as session:

        async def refused() -> None:
            raise RuntimeError("database went away")

        monkeypatch.setattr(session, "commit", refused)
        yield session


async def test_an_upload_whose_commit_fails_leaves_no_row_and_keeps_its_blob_in_doubt(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, alice = await _project_of(client, alice_headers)
    capture = await _trc_capture(db, app, project, alice)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    manager = RunCaptureManager(
        partial(_trc_refusing, maker, monkeypatch),  # type: ignore[arg-type]
        app.state.artifact_store,
        app.state.bench_sessions,
    )
    before, used = _trc_objects(app), await recording_bytes_used(db, project)
    capture.recorder = RunRecorder(
        run_id=capture.info.id,
        project_id=project,
        mode="full",
        spool_dir=tmp_path,
        upload=partial(manager._upload, capture),
        loop=asyncio.get_running_loop(),
    )
    capture.recorder.put(_trc_item(capture.info.started_at))
    capture.recorder.put(_trc_item(capture.info.started_at + timedelta(seconds=1)))

    recording = await capture.recorder.finish()

    assert recording.segments == [] and recording.dropped == 2 and len(recording.gaps) == 1
    assert await _trc_segments(db) == 0
    assert len(_trc_objects(app) - before) == 1  # the COMMIT was in flight: kept, logged
    assert await recording_bytes_used(db, project) == used
    record = await db.get(GraphEntity, capture.info.id, populate_existing=True)
    assert record is not None and "recording" not in record.attrs
    assert list(tmp_path.iterdir()) == []
    assert run_store.RECORDING == "recording"


@contextlib.asynccontextmanager
async def _trc_unflushable(
    maker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncSession]:
    """A session whose flush raises: the artifact row of an upload is never written."""
    async with maker() as session:

        async def refused(*_: Any, **__: Any) -> None:
            raise RuntimeError("database went away")

        monkeypatch.setattr(session, "flush", refused)
        yield session


async def test_an_upload_whose_artifact_row_fails_to_flush_leaves_no_blob(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, alice = await _project_of(client, alice_headers)
    capture = await _trc_capture(db, app, project, alice)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    manager = RunCaptureManager(
        partial(_trc_unflushable, maker, monkeypatch),  # type: ignore[arg-type]
        app.state.artifact_store,
        app.state.bench_sessions,
    )
    before = _trc_objects(app)
    capture.recorder = RunRecorder(
        run_id=capture.info.id,
        project_id=project,
        mode="full",
        spool_dir=tmp_path,
        upload=partial(manager._upload, capture),
        loop=asyncio.get_running_loop(),
    )
    capture.recorder.put(_trc_item(capture.info.started_at))
    capture.recorder.put(_trc_item(capture.info.started_at + timedelta(seconds=1)))

    recording = await capture.recorder.finish()

    assert recording.segments == [] and recording.dropped == 2 and len(recording.gaps) == 1
    assert _trc_objects(app) == before  # the stored bytes were deleted
    assert await _trc_segments(db) == 0
    record = await db.get(GraphEntity, capture.info.id, populate_existing=True)
    assert record is not None and "recording" not in record.attrs
    assert list(tmp_path.iterdir()) == []
