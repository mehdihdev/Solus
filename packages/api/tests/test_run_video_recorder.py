"""SOLUSDEV-330 P5-13: the recorder's video half (P5 spec 1.7, `run_video_recorder.py`).

`VideoStreamSink` is the recorder's `VideoSink` for one stream: a put its writer refuses is one
dropped unit, joined into the run's `sensor_gaps` by R3's rule (within 1 s of the last gap, else a
new one); an app's own gap reaches `SegmentGap` with its times bounded to now plus the slack and in
order; the segments one stream closes upload one at a time, in index order. No database.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from solus_api.livebench.media_units import AccessUnit
from solus_api.livebench.runs import run_video_recorder
from solus_api.livebench.runs.models import SensorReference
from solus_api.livebench.runs.recording_types import SensorSegment
from solus_api.livebench.runs.recording_writer import SpoolRefusedError
from solus_api.livebench.runs.run_overview import OVERVIEW_AHEAD_SLACK
from solus_api.livebench.runs.run_recorder import RunRecorder
from solus_api.livebench.runs.run_video_recorder import VideoStreamSink
from solus_api.livebench.runs.video_segment_writer import VideoSegmentClosed, VideoTotals
from solus_api.livebench.session_stream_types import (
    MEDIA_CODEC,
    MEDIA_PRODUCER,
    SessionStreamOut,
    StreamClockOut,
)
from solus_api.models import utcnow

_TRVR_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_TRVR_DEVICE = "usb:BENCH-FIXTURE-CAMERA-0001"


def _trvr_us(moment: datetime) -> int:
    return (moment - _TRVR_EPOCH) // timedelta(microseconds=1)


def _trvr_unit(at: datetime, *, key: bool = True, n: int = 0) -> AccessUnit:
    header = b"\x65" if key else b"\x41"
    payload = b"\x00\x00\x00\x01" + header + str(n).encode()
    return AccessUnit(
        key=key, capture_us=_trvr_us(at), payload=payload, nal_types=(5 if key else 1,)
    )


def _trvr_stream() -> SessionStreamOut:
    return SessionStreamOut(
        stream_id=uuid.uuid4(),
        part_id=uuid.uuid4(),
        device_id=_TRVR_DEVICE,
        kind="video",
        codec=MEDIA_CODEC,
        width=640,
        height=360,
        fps=15.0,
        clock=StreamClockOut(basis="wall", stamped_by="host"),
        producer=MEDIA_PRODUCER,
        status="live",
        started_at=utcnow(),
    )


class _TrvrUploads:
    """A scripted video upload: the order it is handed segments, a delay per index first."""

    def __init__(self, delays: dict[int, float] | None = None) -> None:
        self.delays = delays or {}
        self.order: list[int] = []
        self.done: list[int] = []

    async def __call__(self, closed: VideoSegmentClosed) -> SensorReference | None:
        self.order.append(closed.index)
        await asyncio.sleep(self.delays.get(closed.index, 0))
        self.done.append(closed.index)
        segment = SensorSegment(
            from_at=closed.from_at,
            to_at=closed.to_at,
            codec=closed.codec,
            producer=MEDIA_PRODUCER,
            width=closed.width,
            height=closed.height,
            frame_count=closed.frame_count,
        )
        return SensorReference(
            artifact_id=uuid.uuid4(),
            timestamp=closed.from_at,
            kind="camera",
            device_id=closed.device_id,
            segment=segment,
        )


def _trvr_recorder(spool: Path, uploads: _TrvrUploads | None = None) -> RunRecorder:
    async def upload(closed: VideoSegmentClosed) -> SensorReference | None:
        return None

    return RunRecorder(
        run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        mode="full",
        spool_dir=spool,
        upload=upload,  # type: ignore[arg-type]
        loop=asyncio.get_running_loop(),
        upload_video=uploads or _TrvrUploads(),
    )


class _TrvrRefusing:
    """A writer that refuses every put (a full queue, a stopped writer)."""

    def __init__(self) -> None:
        self.puts = 0

    def put(self, unit: AccessUnit) -> bool:
        self.puts += 1
        return False

    def gap(self, from_us: int, to_us: int, count: int) -> None:
        return None

    def close(self, timeout: float = 30.0) -> VideoTotals:
        return self.totals

    @property
    def totals(self) -> VideoTotals:
        return VideoTotals(self.puts, 0, 0, 0, None, None)


async def test_a_refused_put_is_one_dropped_unit_joined_by_the_gap_rule(tmp_path: Path) -> None:
    recorder = _trvr_recorder(tmp_path)
    writer = _TrvrRefusing()
    sink = VideoStreamSink(recorder, _trvr_stream(), writer)  # type: ignore[arg-type]
    start = utcnow()

    taken = [
        sink.put(_trvr_unit(start)),
        sink.put(_trvr_unit(start + timedelta(milliseconds=500), key=False)),
        sink.put(_trvr_unit(start + timedelta(seconds=5))),
    ]

    assert taken == [False, False, False] and writer.puts == 3
    state = recorder.state()
    assert state.sensor_dropped == 3 and state.dropped == 0
    first, second = state.sensor_gaps
    assert (first.count, second.count) == (2, 1)
    assert first.to_at - first.from_at == timedelta(milliseconds=500)
    assert state.gaps == []  # the telemetry's gaps are untouched


async def test_a_put_after_the_sink_closed_is_refused_and_counted_nowhere(tmp_path: Path) -> None:
    recorder = _trvr_recorder(tmp_path)
    sink = VideoStreamSink(recorder, _trvr_stream(), _TrvrRefusing())  # type: ignore[arg-type]
    await sink.close()

    assert sink.put(_trvr_unit(utcnow())) is False
    assert recorder.state().sensor_dropped == 0


async def test_an_app_gap_reaches_the_gaps_bounded_and_in_order(tmp_path: Path) -> None:
    recorder = _trvr_recorder(tmp_path)
    sink = recorder.open_video(_trvr_stream())
    assert sink is not None
    ahead = utcnow() + timedelta(minutes=10)

    sink.gap(_trvr_us(ahead), _trvr_us(ahead - timedelta(seconds=2)), 7)  # ends swapped
    await asyncio.sleep(0.05)
    state = recorder.state()
    await sink.close()

    (gap,) = state.sensor_gaps
    assert gap.count == 7 and state.sensor_dropped == 7
    assert gap.from_at <= gap.to_at <= utcnow() + OVERVIEW_AHEAD_SLACK


async def test_the_segments_of_one_stream_upload_in_index_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_video_recorder, "SEGMENT_MAX_BYTES", 1)  # each key unit cuts
    uploads = _TrvrUploads(delays={0: 0.3})
    recorder = _trvr_recorder(tmp_path, uploads)
    sink = recorder.open_video(_trvr_stream())
    assert sink is not None
    start = utcnow()

    for n in range(4):
        assert sink.put(_trvr_unit(start + timedelta(milliseconds=100 * n), n=n))
    await sink.close()

    assert len(uploads.order) == 4
    assert uploads.order == uploads.done == sorted(uploads.order)
    rows = recorder.sensors()
    assert [row.segment.frame_count for row in rows if row.segment] == [1, 1, 1, 1]
    assert recorder.state().sensor_bytes > 0
    assert list(tmp_path.glob("*.mcap")) == []  # every uploaded spool file is deleted


class _TrvrHeldUploads(_TrvrUploads):
    """A video upload held until the test lets it go."""

    def __init__(self) -> None:
        super().__init__()
        self.entered, self.gate = asyncio.Event(), asyncio.Event()

    async def __call__(self, closed: VideoSegmentClosed) -> SensorReference | None:
        self.entered.set()
        await self.gate.wait()
        return await super().__call__(closed)


async def test_a_cancelled_waiter_of_a_sinks_close_never_cancels_its_upload(
    tmp_path: Path,
) -> None:
    """Round 2, R2 to R4: a waiter of `close()` that is cancelled (the media socket's end) only
    stops waiting; the upload goes on under the recorder, whose `finish` files the camera row."""
    uploads = _TrvrHeldUploads()
    recorder = _trvr_recorder(tmp_path, uploads)
    sink = recorder.open_video(_trvr_stream())
    assert sink is not None and sink.put(_trvr_unit(utcnow()))
    waiter = asyncio.create_task(sink.close())
    await asyncio.wait_for(uploads.entered.wait(), timeout=10)  # the last segment's upload
    await asyncio.sleep(0.05)  # the waiter is past the seal, waiting on the upload

    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    (upload,) = recorder.video.uploads
    assert not upload.done() and list(tmp_path.glob("*.mcap"))  # still in flight, its file kept
    uploads.gate.set()
    final = await recorder.finish()

    assert not upload.cancelled() and uploads.done == [0]
    (row,) = recorder.sensors()
    assert row.kind == "camera" and row.segment is not None and row.segment.frame_count == 1
    assert final.sensor_dropped == 0 and final.sensor_gaps == [] and final.sensor_bytes > 0
    assert list(tmp_path.glob("*.mcap")) == []  # deleted the normal way, after the filing


async def test_a_refused_spool_is_tried_once_for_the_run_and_logged_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Entries 32 and 33: the socket asks for its sink every 0.5 s. A spool the writer refuses
    is the run's: the first refusal is one error line with the run id, the stream id and the
    reason; every later open of the run, any stream's, answers none and tries nothing."""
    attempts: list[uuid.UUID] = []

    def refusing(*args: object, **kwargs: object) -> None:
        attempts.append(uuid.uuid4())
        raise SpoolRefusedError("the spool is a link")

    monkeypatch.setattr(run_video_recorder, "VideoSegmentWriter", refusing)
    recorder = _trvr_recorder(tmp_path)
    stream, other = _trvr_stream(), _trvr_stream()

    with caplog.at_level(logging.DEBUG, logger="solus_api.livebench.runs.run_video_recorder"):
        sinks = [recorder.open_video(stream) for _ in range(5)] + [recorder.open_video(other)]

    assert sinks == [None] * 6 and len(attempts) == 1
    (line,) = caplog.records
    assert line.levelno == logging.ERROR
    assert line.getMessage() == (
        f"run video refused: run={recorder.run_id} stream={stream.stream_id} "
        "why=spool_refused error=SpoolRefusedError"
    )
