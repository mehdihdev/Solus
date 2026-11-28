"""SOLUSDEV-330 P5-13: a run records its camera streams (P5 spec 1.7, R1 to R5).

A recorded run hands each camera stream's units to its recorder's video sink
(`RunCaptureManager.video_sink`). Each closed video segment is filed as a retained
`bench.run_sensor` artifact (never `bench.recording`, which `store._retain_sensors` refuses in
`manifest.sensors`), its bytes counted in `recording.sensor_bytes` in the same commit, and the
next checkpoint lists a `camera` `SensorReference` with its segment. P4's filing rules hold for
video: bytes stored outside the locks, a record closed elsewhere files nothing, a cancelled
filing deletes its bytes, a stop closes every writer before the final save. A lost run's close
stops its video on its own fields (R5). A viewer whose visible manifest lists no camera row
reads the five `sensor_*` fields at their defaults.

The bench is the recording service's own rig: no device, no camera, synthetic units.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.media_units import AccessUnit, VideoSink
from solus_api.livebench.runs import run_recorder, run_recording_service, run_video_recorder, store
from solus_api.livebench.runs.capture import Capture, RunCaptureManager
from solus_api.livebench.runs.models import RunManifest, SensorReference
from solus_api.livebench.runs.recording_types import RunRecording, SensorSegment
from solus_api.livebench.runs.run_overview import OVERVIEW_AHEAD_SLACK
from solus_api.livebench.runs.run_recorder import RunRecorder
from solus_api.livebench.runs.run_visibility import recording_seen, video_whole, without_hidden
from solus_api.livebench.runs.video_segment_writer import VideoTotals
from solus_api.livebench.session_stream_types import MEDIA_PRODUCER, SessionStreamOut
from solus_api.models import Artifact, GraphEntity, utcnow
from solus_api.services.artifacts import RECORDING_TOOL, RUN_SENSOR_TOOL, create_artifact
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_capture_heartbeat import _TchHeldStore
from test_run_capture_v3 import (
    _TCV_REF,
    _tcv_feed,
    _tcv_manager,
    _tcv_recording,
    _tcv_start,
    _tcv_until,
)
from test_run_lost_heartbeat import stale_checkpoint
from test_run_recorder import _trc_objects
from test_run_recorder_closed_elsewhere import _TrceKeyedStore
from test_run_recording_service import _loaded, _RrsRig
from test_run_recording_service import rig as rig
from test_run_video_recorder import _trvr_stream, _trvr_unit, _trvr_us

_TRV2_CAMERA = "usb:BENCH-FIXTURE-CAMERA-0001"


def _trv2_stream(device: str = _TRV2_CAMERA) -> SessionStreamOut:
    return _trvr_stream().model_copy(update={"device_id": device})


async def _trv2_run(
    rig: _RrsRig, db: AsyncSession, spool: Path, artifacts: Any = None
) -> tuple[RunCaptureManager, Capture, uuid.UUID]:
    """Alice records her lone board's session; no checkpoint runs unless the test saves one."""
    manager = RunCaptureManager(
        rig.maker, artifacts or rig.captures.artifacts, rig.manager, checkpoint_seconds=600,
        spool_dir=spool,
    )  # fmt: skip
    run, session_id = await _tcv_start(rig, db, manager)
    return manager, manager.active[run.id], session_id


def _trv2_sink(manager: RunCaptureManager, session_id: uuid.UUID, **kw: Any) -> VideoSink:
    sink = manager.video_sink(session_id, _trv2_stream(**kw))
    assert sink is not None
    return sink


def _trv2_keys(sink: VideoSink, count: int, start: datetime | None = None) -> datetime:
    """`count` key units 100 ms apart from `start` (now); the time of the last."""
    at = start or utcnow()
    for n in range(count):
        assert sink.put(_trvr_unit(at + timedelta(milliseconds=100 * n), n=n))
    return at + timedelta(milliseconds=100 * (count - 1))


async def _trv2_rows(db: AsyncSession, tool: str) -> list[Artifact]:
    found = await db.scalars(select(Artifact).where(Artifact.source_tool == tool))
    return list(found)


def _trv2_recorder(capture: Capture) -> RunRecorder:
    assert capture.recorder is not None
    return capture.recorder


# ── filing (R1) ──────────────────────────────────────────────────────────────────────────────


async def test_a_camera_stream_files_retained_sensor_segments_the_checkpoint_lists(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_video_recorder, "SEGMENT_MAX_BYTES", 1)  # each key unit cuts
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    recorder = _trv2_recorder(capture)
    stream = _trv2_stream()
    sink = manager.video_sink(session_id, stream)
    assert sink is not None and manager.video_sink(session_id, stream) is sink  # one a stream

    _trv2_keys(sink, 3)  # segments 0 and 1 close; 2 stays open
    await _tcv_until(lambda: len(recorder.sensors()) == 2)
    (first, second) = recorder.sensors()
    rows = {row.id: row for row in await _trv2_rows(db, RUN_SENSOR_TOOL)}
    assert set(rows) == {first.artifact_id, second.artifact_id}
    assert all(row.retained for row in rows.values()) and await _trv2_rows(db, RECORDING_TOOL) == []
    held = await _tcv_recording(db, capture.info.id)
    assert held.sensor_bytes == sum(row.size_bytes or 0 for row in rows.values())

    await manager.persist(capture, final=False)  # no 404 from `_retain_sensors`
    listed = (await _loaded(db, rig, capture.info.id)).sensors
    assert [row.artifact_id for row in listed] == [first.artifact_id, second.artifact_id]
    segment = listed[0].segment
    assert listed[0].kind == "camera" and listed[0].device_id == _TRV2_CAMERA
    assert segment is not None and (segment.codec, segment.producer) == (
        "avc1.42E01F",
        MEDIA_PRODUCER,
    )
    assert (segment.width, segment.height, segment.frame_count) == (640, 360, 1)
    assert segment.from_at <= segment.to_at
    record = await db.get(GraphEntity, capture.info.id, populate_existing=True)
    assert record is not None and str(first.artifact_id) in record.attrs[store.SENSOR_IDS]

    await manager.stop(capture.info.id)  # the open segment is filed before the final save
    final = await _loaded(db, rig, capture.info.id)
    assert len(final.sensors) == 3 and (await _tcv_recording(db, capture.info.id)).sensor_bytes > 0
    assert list((tmp_path / "spool").glob("*.mcap")) == []


async def test_video_sink_answers_none_where_no_full_run_records_the_session(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    assert manager.video_sink(uuid.uuid4(), _trv2_stream()) is None  # no run records it
    sink = _trv2_sink(manager, session_id)
    _trv2_keys(sink, 1)

    await manager.stop(capture.info.id)

    assert manager.video_sink(session_id, _trv2_stream()) is None  # after the stop
    assert sink.put(_trvr_unit(utcnow())) is False
    assert len((await _loaded(db, rig, capture.info.id)).sensors) == 1  # closed before the save
    monkeypatch.setattr(run_recording_service, "PROJECT_RECORDING_CAP", 0)
    over, over_session = await _tcv_start(rig, db, manager)
    assert over.recording_mode == "overview_only"
    assert manager.video_sink(over_session, _trv2_stream()) is None
    await manager.aclose()


async def test_a_stop_closes_every_video_writer_before_the_final_save(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> None:
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    recorder = _trv2_recorder(capture)
    first = _trv2_sink(manager, session_id)
    second = _trv2_sink(manager, session_id, device="usb:BENCH-FIXTURE-CAMERA-0002")
    _trv2_keys(first, 2)
    _trv2_keys(second, 2)

    await manager.stop(capture.info.id)

    assert all(not sink._writer._thread.is_alive() for sink in recorder.video.sinks.values())
    devices = sorted(row.device_id for row in (await _loaded(db, rig, capture.info.id)).sensors)
    assert devices == [_TRV2_CAMERA, "usb:BENCH-FIXTURE-CAMERA-0002"]
    assert (await _tcv_recording(db, capture.info.id)).sensor_dropped == 0


async def test_a_filing_whose_record_was_closed_elsewhere_files_nothing_and_deletes_its_bytes(
    rig: _RrsRig, db: AsyncSession, app: FastAPI, tmp_path: Path
) -> None:
    held = _TrceKeyedStore(rig.captures.artifacts)
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool", held)
    recorder = _trv2_recorder(capture)
    closing = asyncio.create_task(_trv2_close_one(manager, session_id))
    await asyncio.wait_for(held.entered.wait(), timeout=10)  # its bytes stored, its put held

    other = _tcv_manager(rig, tmp_path / "other")
    closed = await rig.stop(run_id=capture.info.id, deps=replace(rig.deps, captures=other))
    assert closed.status == "interrupted"
    held.gate.set()
    await asyncio.wait_for(closing, timeout=10)

    assert recorder.sensors() == [] and await _trv2_rows(db, RUN_SENSOR_TOOL) == []
    assert held.keys and not set(held.keys) & _trc_objects(app)  # no stored bytes left
    stated = await _tcv_recording(db, capture.info.id)
    assert stated.sensor_bytes == 0 and recorder.state().sensor_dropped == 1
    await manager.aclose()


async def _trv2_close_one(manager: RunCaptureManager, session_id: uuid.UUID) -> None:
    sink = _trv2_sink(manager, session_id)
    _trv2_keys(sink, 1)
    await sink.close()


async def test_a_filing_cancelled_before_its_commit_deletes_its_bytes(
    rig: _RrsRig, db: AsyncSession, app: FastAPI, tmp_path: Path
) -> None:
    held = _TchHeldStore(rig.captures.artifacts)
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool", held)
    recorder = _trv2_recorder(capture)
    before = _trc_objects(app)
    closing = asyncio.create_task(_trv2_close_one(manager, session_id))
    await asyncio.wait_for(held.entered.wait(), timeout=10)

    (upload,) = recorder.video.uploads
    upload.cancel()
    await asyncio.wait_for(closing, timeout=10)

    assert _trc_objects(app) == before and await _trv2_rows(db, RUN_SENSOR_TOOL) == []
    state = recorder.state()
    assert state.sensor_dropped == 1 and len(state.sensor_gaps) == 1 and recorder.sensors() == []
    held.gate.set()
    await manager.aclose()


async def test_a_checkpoint_waiting_on_the_capture_lock_during_a_filing_lists_the_new_row(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> None:
    held = _TchHeldStore(rig.captures.artifacts)
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool", held)
    await capture.lock.acquire()
    closing = asyncio.create_task(_trv2_close_one(manager, session_id))
    await asyncio.wait_for(held.entered.wait(), timeout=10)
    held.gate.set()
    await asyncio.sleep(0.3)  # the filing waits for the capture's lock now
    checkpoint = asyncio.create_task(manager.persist(capture, final=False))
    await asyncio.sleep(0.1)
    capture.lock.release()
    await asyncio.wait_for(asyncio.gather(closing, checkpoint), timeout=10)

    (row,) = (await _loaded(db, rig, capture.info.id)).sensors
    assert row.artifact_id == _trv2_recorder(capture).sensors()[0].artifact_id
    await manager.aclose()


async def test_any_other_failure_once_stored_deletes_the_bytes_and_counts_a_gap(
    rig: _RrsRig, db: AsyncSession, app: FastAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    recorder = _trv2_recorder(capture)
    before = _trc_objects(app)

    async def refused(*_: Any, **__: Any) -> Any:
        raise RuntimeError("database went away")

    monkeypatch.setattr(store, "record", refused)  # the record's lock under the capture's
    await _trv2_close_one(manager, session_id)
    monkeypatch.undo()

    assert _trc_objects(app) == before and await _trv2_rows(db, RUN_SENSOR_TOOL) == []
    state = recorder.state()
    assert (state.sensor_dropped, len(state.sensor_gaps), state.sensor_bytes) == (1, 1, 0)
    await manager.aclose()


async def test_a_record_closed_by_another_process_aborts_the_video_at_the_next_checkpoint(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> None:
    spool = tmp_path / "spool"
    manager = _tcv_manager(rig, spool, every=0.1)
    run, session_id = await _tcv_start(rig, db, manager)
    recorder = _trv2_recorder(manager.active[run.id])
    sink = _trv2_sink(manager, session_id)
    _trv2_keys(sink, 2)
    stray = spool / f"{run.id}-v0badcafe-00099.mcap"
    stray.write_bytes(b"x")

    other = _tcv_manager(rig, tmp_path / "other")
    await rig.stop(run_id=run.id, deps=replace(rig.deps, captures=other))
    await _tcv_until(lambda: not manager.contains(run.id))
    await _tcv_until(lambda: all(task.done() for task in recorder.video.uploads))

    assert sink.put(_trvr_unit(utcnow())) is False
    assert manager.video_sink(session_id, _trv2_stream()) is None
    assert list(spool.glob(f"{run.id}-v*.mcap")) == []  # abort's sweep, after every writer
    assert recorder.sensors() == []
    await manager.aclose()


async def test_open_video_while_finish_is_in_flight_answers_none_and_finish_closes_the_rest(
    tmp_path: Path,
) -> None:
    recorder = _trv2_bare(tmp_path)
    sink = recorder.open_video(_trv2_stream())
    assert sink is not None
    _trv2_keys(sink, 1)

    finishing = asyncio.create_task(recorder.finish())
    await asyncio.sleep(0)
    assert recorder.open_video(_trv2_stream(device="usb:LATE-0001")) is None
    recording = await finishing

    assert all(not s._writer._thread.is_alive() for s in recorder.video.sinks.values())
    assert recording.sensor_dropped == 0 and len(recorder.sensors()) == 1


async def test_a_far_future_unit_files_a_row_and_a_stop_bounded_by_the_arrival(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_recorder, "SESSION_RECORDING_CAP", 1)  # its one unit stops it
    recorder = _trv2_bare(tmp_path)
    sink = recorder.open_video(_trv2_stream())
    assert sink is not None
    arrival = utcnow()

    sink.put(_trvr_unit(arrival + timedelta(minutes=10)))
    recording = await recorder.finish()

    (row,) = recorder.sensors()
    bound = utcnow() + OVERVIEW_AHEAD_SLACK
    assert row.segment is not None and row.segment.to_at <= bound
    assert recording.sensor_stop_reason == "session_cap"
    assert recording.sensor_stopped_at is not None and recording.sensor_stopped_at <= bound


async def test_a_refused_spool_records_no_video_while_the_telemetry_records(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    spool = tmp_path / "spool"
    manager, capture, session_id = await _trv2_run(rig, db, spool)
    real = tmp_path / "real"
    spool.rename(real)
    spool.symlink_to(real)  # the writer's claim refuses a linked spool
    stream = _trv2_stream()

    with caplog.at_level(logging.WARNING):
        assert manager.video_sink(session_id, stream) is None
    _tcv_feed(manager, rig, session_id, 3)
    await manager.stop(capture.info.id)

    said = [record.getMessage() for record in caplog.records]
    refused = f"run video refused: run={capture.info.id} stream={stream.stream_id}"
    assert sum(line.startswith(refused) for line in said) == 1
    recording = await _tcv_recording(db, capture.info.id)
    assert recording.segments and recording.written == 3 and recording.sensor_bytes == 0


async def test_app_gaps_and_a_full_queue_add_to_the_video_drops(tmp_path: Path) -> None:
    recorder = _trv2_bare(tmp_path)
    sink = recorder.open_video(_trv2_stream())
    assert sink is not None
    at = utcnow()
    big = _trvr_unit(at)
    huge = AccessUnit(
        key=True,
        capture_us=big.capture_us,
        payload=big.payload + b"\x11" * (9 << 20),
        nal_types=(5,),
    )

    sink.gap(_trvr_us(at - timedelta(seconds=10)), _trvr_us(at - timedelta(seconds=9)), 4)
    assert sink.put(huge) is False  # more than the writer's byte queue holds
    await asyncio.sleep(0.05)
    recording = await recorder.finish()

    assert recording.sensor_dropped == 5 and len(recording.sensor_gaps) == 2


async def test_a_recorder_without_upload_video_opens_no_video(tmp_path: Path) -> None:
    recorder = _trv2_bare(tmp_path, upload_video=False)

    assert recorder.open_video(_trv2_stream()) is None
    assert recorder.state().sensor_bytes == 0


class _Trv2SlowWriter:
    """A writer whose close sleeps 0.5 s (a thread joining)."""

    def __init__(self) -> None:
        self.closes = 0

    def put(self, unit: AccessUnit) -> bool:
        return True

    def gap(self, from_us: int, to_us: int, count: int) -> None:
        return None

    def close(self, timeout: float = 30.0) -> VideoTotals:
        self.closes += 1
        time.sleep(0.5)
        return VideoTotals(0, 0, 0, 0, None, None)

    @property
    def totals(self) -> VideoTotals:
        return VideoTotals(0, 0, 0, 0, None, None)


async def test_a_sinks_close_runs_the_writers_close_off_the_loop_once(tmp_path: Path) -> None:
    recorder = _trv2_bare(tmp_path)
    writer = _Trv2SlowWriter()
    sink = run_video_recorder.VideoStreamSink(recorder, _trv2_stream(), writer)  # type: ignore[arg-type]
    ticks = 0

    async def ticking() -> None:
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0)

    beat = asyncio.create_task(ticking())
    await sink.close()
    seen = ticks
    started = time.monotonic()
    await sink.close()
    beat.cancel()

    assert seen > 10 and writer.closes == 1 and time.monotonic() - started < 0.1


async def test_a_stream_whose_row_would_pass_its_bound_gets_no_sink(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    recorder = _trv2_bare(tmp_path)
    stream = _trv2_stream(device="\U0001f4f7" * 512)  # 2,048 bytes of key alone
    ascii_key = _trv2_stream(device="c" * 512)

    with caplog.at_level(logging.WARNING):
        assert recorder.open_video(stream) is None
        assert recorder.open_video(stream) is None  # logged once
    assert recorder.open_video(ascii_key) is not None  # about 870 bytes: admitted
    await recorder.finish()

    said = [r.getMessage() for r in caplog.records if "run video refused" in r.getMessage()]
    assert said == [
        f"run video refused: run={recorder.run_id} stream={stream.stream_id} why=row_too_large"
    ]
    assert all(row.device_id == ascii_key.device_id for row in recorder.sensors())


def _trv2_bare(tmp_path: Path, *, upload_video: bool = True) -> RunRecorder:
    """A recorder with no database: video rows are made up by the upload, as a capture's."""

    async def upload(closed: Any) -> None:
        return None

    async def video(closed: Any) -> SensorReference | None:
        segment = SensorSegment(
            from_at=closed.from_at, to_at=closed.to_at, codec=closed.codec,
            producer=MEDIA_PRODUCER, frame_count=closed.frame_count,
        )  # fmt: skip
        return SensorReference(
            artifact_id=uuid.uuid4(), timestamp=closed.from_at, kind="camera",
            device_id=closed.device_id, segment=segment,
        )  # fmt: skip

    return RunRecorder(
        run_id=uuid.uuid4(), project_id=uuid.uuid4(), mode="full", spool_dir=tmp_path / "spool",
        upload=upload, loop=asyncio.get_running_loop(),
        upload_video=video if upload_video else None,
    )  # fmt: skip


# ── a lost run's video (R5) ─────────────────────────────────────────────────────────────────


async def _trv2_lost(
    db: AsyncSession, rig: _RrsRig, recording: RunRecording, ends: list[datetime]
) -> uuid.UUID:
    """A running record started a second before the first of `ends` whose last checkpoint lists
    a camera row ending at each of them, its `recording` attr as given, its capture gone and its
    checkpoint stale."""
    from solus_api.livebench.runs.models import RunSummary

    info = RunSummary(
        id=uuid.uuid4(), robot_id=uuid.uuid4(), name="Lost camera", origin="live",
        status="running", started_at=min(ends) - timedelta(seconds=1),
    )  # fmt: skip
    record = store.new_record(rig.project, info, rig.alice.id)
    db.add(record)
    await db.flush()
    rows = [await _trv2_sensor_row(db, rig, info.started_at, end) for end in ends]
    manifest = RunManifest(robot_id=info.robot_id, started_at=info.started_at, sensors=rows)
    await store.save(
        db, rig.captures.artifacts, record, info, manifest, rig.alice.id, final=False,
        recording=recording,
    )  # fmt: skip
    await db.commit()
    await stale_checkpoint(db, info.id)
    return info.id


async def _trv2_sensor_row(
    db: AsyncSession, rig: _RrsRig, start: datetime, end: datetime
) -> SensorReference:
    artifact = await create_artifact(
        db, rig.captures.artifacts, project_id=rig.project, created_by=rig.alice.id,
        data=b"\x89MCAP0\r\n", media_type="application/x-mcap", source_tool=None, tool_call_id=None,
    )  # fmt: skip
    segment = SensorSegment(from_at=start, to_at=end, codec="avc1.42E01F", producer=MEDIA_PRODUCER)
    return SensorReference(
        artifact_id=artifact.id, timestamp=start, kind="camera", device_id=_TRV2_CAMERA,
        segment=segment,
    )  # fmt: skip


async def _trv2_closed(db: AsyncSession, run_id: uuid.UUID) -> tuple[Any, RunRecording]:
    record = await db.get(GraphEntity, run_id, populate_existing=True)
    assert record is not None
    return store.summary(record), RunRecording.model_validate(record.attrs[store.RECORDING])


async def test_a_lost_run_stops_its_video_at_its_last_listed_camera_row(
    rig: _RrsRig, db: AsyncSession
) -> None:
    start = utcnow() - timedelta(minutes=2)
    ends = [start + timedelta(seconds=10), start + timedelta(seconds=20)]
    stated = RunRecording(mode="full", sensor_bytes=2048)
    run_id = await _trv2_lost(db, rig, stated, ends)

    await rig.stop(run_id=run_id)

    info, recording = await _trv2_closed(db, run_id)
    assert (recording.sensor_stopped_at, recording.sensor_stop_reason) == (ends[1], "interrupted")
    assert info.status == "interrupted" and info.ended_at is not None and info.ended_at >= ends[1]


async def test_a_lost_runs_video_stops_on_its_own_fields_whatever_the_telemetry_did(
    rig: _RrsRig, db: AsyncSession
) -> None:
    start = utcnow() - timedelta(minutes=2)
    ends = [start + timedelta(seconds=30)]
    telemetry_stop = start + timedelta(seconds=5)
    stated = RunRecording(
        mode="full", sensor_bytes=1024, stopped_at=telemetry_stop, stop_reason="segment_limit"
    )
    run_id = await _trv2_lost(db, rig, stated, ends)

    await rig.stop(run_id=run_id)

    _, recording = await _trv2_closed(db, run_id)
    assert (recording.stopped_at, recording.stop_reason) == (telemetry_stop, "segment_limit")
    assert (recording.sensor_stopped_at, recording.sensor_stop_reason) == (ends[0], "interrupted")


async def test_a_lost_runs_video_stopped_earlier_keeps_its_stop(
    rig: _RrsRig, db: AsyncSession
) -> None:
    start = utcnow() - timedelta(minutes=2)
    video_stop = start + timedelta(seconds=3)
    stated = RunRecording(
        mode="full", sensor_bytes=1024, sensor_stopped_at=video_stop,
        sensor_stop_reason="segment_limit",
    )  # fmt: skip
    run_id = await _trv2_lost(db, rig, stated, [start + timedelta(seconds=9)])

    await rig.stop(run_id=run_id)

    _, recording = await _trv2_closed(db, run_id)
    assert (recording.sensor_stopped_at, recording.sensor_stop_reason) == (
        video_stop,
        "segment_limit",
    )
    assert recording.stop_reason == "interrupted"  # the telemetry had not stopped


# ── who reads the video ─────────────────────────────────────────────────────────────────────


def test_a_hidden_cameras_rows_leave_the_visible_manifest_by_device() -> None:
    from solus_api.livebench.runs.models import PartEvidence

    camera, start = uuid.uuid4(), utcnow()
    row = SensorReference(
        artifact_id=uuid.uuid4(), timestamp=start, kind="camera", device_id=_TRV2_CAMERA
    )
    part = PartEvidence.model_construct(entity_id=camera, device_id=_TRV2_CAMERA)
    manifest = RunManifest(robot_id=uuid.uuid4(), started_at=start).model_copy(
        update={"parts": [part], "sensors": [row]}
    )

    seen = without_hidden(manifest, frozenset({camera}))

    assert seen.sensors == []
    filled = RunRecording(
        mode="full", sensor_bytes=9, sensor_dropped=2, sensor_stop_reason="session_cap"
    )
    assert video_whole(manifest, manifest) and not video_whole(manifest, seen)
    assert recording_seen(filled, video_whole(manifest, seen)) == RunRecording(mode="full")
    assert recording_seen(filled, video_whole(manifest, manifest)) == filled
    assert recording_seen(None, True) is None


def test_a_reader_shown_one_camera_of_two_reads_no_video_total() -> None:
    """A run recorded before P5b has no per-camera share: its five `sensor_*` fields are the
    run's totals over every camera, so a reader from whom one camera's rows are hidden would read
    its share in them, and they read the defaults (decision 17: nothing of hidden hardware
    reaches a teammate)."""
    from solus_api.livebench.runs.models import PartEvidence

    shown, hidden, start = uuid.uuid4(), uuid.uuid4(), utcnow()
    keys = {shown: "usb:TRV2-CAMERA-SHOWN", hidden: "usb:TRV2-CAMERA-HIDDEN"}
    rows = [
        SensorReference(artifact_id=uuid.uuid4(), timestamp=start, kind="camera", device_id=key)
        for key in keys.values()
    ]
    parts = [PartEvidence.model_construct(entity_id=k, device_id=v) for k, v in keys.items()]
    manifest = RunManifest(robot_id=uuid.uuid4(), started_at=start).model_copy(
        update={"parts": parts, "sensors": rows}
    )

    seen = without_hidden(manifest, frozenset({hidden}))

    assert [row.device_id for row in seen.sensors] == [keys[shown]]
    assert not video_whole(manifest, seen)
    filled = RunRecording(
        mode="full", bytes=7, sensor_bytes=9, sensor_dropped=2, sensor_stop_reason="session_cap"
    )
    assert recording_seen(filled, video_whole(manifest, seen)) == RunRecording(mode="full", bytes=7)


def test_a_run_that_lists_no_camera_row_has_no_whole_video() -> None:
    bare = RunManifest(robot_id=uuid.uuid4(), started_at=utcnow())
    assert not video_whole(bare, bare)


async def test_a_teammate_who_sees_no_camera_row_reads_the_video_fields_at_their_defaults(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str], bob_headers: dict[str, str],
) -> None:  # fmt: skip
    """The camera's key is no part of the run's: in a recording of a real session its rows are
    the recorder's alone (`recorder_only_devices`), so the teammate's manifest lists none."""
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    _trv2_keys(_trv2_sink(manager, session_id), 2)
    await manager.stop(capture.info.id)
    url = rig.team.url("bench", "runs", str(capture.info.id))

    hers = (await client.get(url, headers=alice_headers)).json()["data"]
    his = (await client.get(url, headers=bob_headers)).json()["data"]

    assert hers["recording"]["sensor_bytes"] > 0 and len(hers["manifest"]["sensors"]) == 1
    assert his["manifest"]["sensors"] == []
    defaults = RunRecording(mode="full").model_dump(mode="json")
    assert {k: his["recording"][k] for k in defaults if k.startswith("sensor_")} == {
        k: v for k, v in defaults.items() if k.startswith("sensor_")
    }
    assert (await _tcv_recording(db, capture.info.id)).sensor_bytes > 0  # the record is filled


async def test_a_teammate_shown_one_camera_of_two_reads_that_cameras_video_totals(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str], bob_headers: dict[str, str],
) -> None:  # fmt: skip
    """One stream is the board's own key (a part of the run: the teammate reads its rows); the
    other camera's key is no part of the run's, so its rows are the recorder's alone. The
    recorder reads the totals whole; the teammate reads the board camera's own share of them
    (P5b, decision 34), nothing of the other's."""
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    _trv2_keys(_trv2_sink(manager, session_id, device=_TCV_REF), 2)
    _trv2_keys(_trv2_sink(manager, session_id), 2)
    await manager.stop(capture.info.id)
    url = rig.team.url("bench", "runs", str(capture.info.id))

    hers = (await client.get(url, headers=alice_headers)).json()["data"]
    his = (await client.get(url, headers=bob_headers)).json()["data"]

    assert len(hers["manifest"]["sensors"]) == 2 and hers["recording"]["sensor_bytes"] > 0
    assert [row["device_id"] for row in his["manifest"]["sensors"]] == [_TCV_REF]
    share = (await _tcv_recording(db, capture.info.id)).sensor_devices or []
    board = next(entry for entry in share if entry.device_id == _TCV_REF)
    seen = his["recording"]
    assert seen["sensor_bytes"] == board.bytes
    assert 0 < seen["sensor_bytes"] < hers["recording"]["sensor_bytes"]
    assert (seen["sensor_dropped"], seen["sensor_stop_reason"]) == (0, None)


async def test_no_video_artifact_is_ever_a_recording_artifact(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Entry 34: the run files video in this test, then holds a `bench.run_sensor` artifact for
    each filed segment and no video artifact of `bench.recording`."""
    monkeypatch.setattr(run_video_recorder, "SEGMENT_MAX_BYTES", 1)  # each key unit cuts
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    _trv2_keys(_trv2_sink(manager, session_id), 3)
    await manager.stop(capture.info.id)

    filed = {row.artifact_id for row in (await _loaded(db, rig, capture.info.id)).sensors}
    sensors = await db.scalars(select(Artifact.id).where(Artifact.source_tool == RUN_SENSOR_TOOL))
    assert len(filed) == 3 and set(sensors) == filed
    recordings = select(func.count()).select_from(Artifact)
    named = recordings.where(Artifact.source_tool == RECORDING_TOOL, Artifact.id.in_(filed))
    assert int(await db.scalar(named) or 0) == 0
    recorded = (await _tcv_recording(db, capture.info.id)).segments
    assert not filed & {segment.artifact_id for segment in recorded}
