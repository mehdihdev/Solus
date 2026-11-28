"""SOLUSDEV-330 P5b-03: the recorder keeps each camera's share of the video totals (decision 34).

`RunRecording.sensor_devices` holds one `SensorDeviceTotals` a camera device, in the same attr
and commits as the five `sensor_*` totals: every count goes to the device of the stream it came
from (filed bytes, a refused put, a writer's drop, an app gap, an upload that fails, a segment
with no sink, a writer's stop) and to nothing else, so the entries sum to the run totals. Past
16 gaps a camera the last takes in the rest; a 33rd camera drops the share for the run while the
video goes on. A null share is not dumped; an empty one is. A lost run's close stamps each
camera's stop on its own fields. No camera, no device: synthetic units and fake writers.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from solus_api.livebench.media_units import AccessUnit
from solus_api.livebench.runs import run_video_recorder
from solus_api.livebench.runs.models import MAX_RUN_SESSIONS, SensorReference
from solus_api.livebench.runs.recording_types import (
    MAX_DEVICE_GAPS,
    MAX_VIDEO_DEVICES,
    RunRecording,
    SegmentGap,
    SensorDeviceTotals,
    SensorSegment,
    StopReason,
)
from solus_api.livebench.runs.run_recorder import RunRecorder
from solus_api.livebench.runs.run_recording_service import _stopped_recording
from solus_api.livebench.runs.run_video_recorder import VideoStreamSink, _rvr_route
from solus_api.livebench.runs.video_device_totals import VideoDeviceLedger
from solus_api.livebench.runs.video_segment_writer import VideoSegmentClosed, VideoTotals
from solus_api.livebench.session_stream_types import MAX_SESSION_STREAMS, MEDIA_PRODUCER
from solus_api.models import utcnow
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_capture_v3 import _tcv_recording, _tcv_until
from test_run_recorder_video import _trv2_closed, _trv2_keys, _trv2_lost, _trv2_run, _trv2_sink
from test_run_recording_service import _RrsRig
from test_run_recording_service import rig as rig
from test_run_video_recorder import _trvr_stream, _trvr_unit, _trvr_us

_VDT_A, _VDT_B, _VDT_C = "usb:VDT-CAMERA-A", "usb:VDT-CAMERA-B", "usb:VDT-CAMERA-C"
_VDT_T0 = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
#: the keys a run's `recording` attr had before P5b: a null share adds none
_VDT_KEYS = {
    "mode", "segments", "gaps", "bytes", "written", "dropped", "stopped_at", "stop_reason",
    "overview_only_reason", "sensor_bytes", "sensor_dropped", "sensor_gaps",
    "sensor_stopped_at", "sensor_stop_reason",
}  # fmt: skip


def _vdt_at(seconds: float) -> datetime:
    return _VDT_T0 + timedelta(seconds=seconds)


def _vdt_gap(seconds: float, count: int = 1) -> SegmentGap:
    return SegmentGap(from_at=_vdt_at(seconds), to_at=_vdt_at(seconds), count=count)


def _vdt_entry(device: str = _VDT_A, **fields: Any) -> SensorDeviceTotals:
    return SensorDeviceTotals(device_id=device, **fields)


def _vdt_summed(recording: RunRecording) -> list[SensorDeviceTotals]:
    """The share, asserted to sum to the run totals."""
    devices = recording.sensor_devices
    assert devices is not None
    assert sum(entry.bytes for entry in devices) == recording.sensor_bytes
    assert sum(entry.dropped for entry in devices) == recording.sensor_dropped
    return devices


def _vdt_by_device(recording: RunRecording) -> dict[str, SensorDeviceTotals]:
    return {entry.device_id: entry for entry in _vdt_summed(recording)}


# ── the model ────────────────────────────────────────────────────────────────────────────────


def test_a_recording_with_no_share_dumps_exactly_the_keys_it_had_before() -> None:
    recording = RunRecording(mode="full", sensor_bytes=9)

    assert recording.sensor_devices is None
    assert set(recording.model_dump()) == _VDT_KEYS
    assert set(recording.model_dump(mode="json")) == _VDT_KEYS
    assert RunRecording.model_validate({"mode": "full"}).sensor_devices is None  # a stored attr


def test_an_empty_share_is_dumped_and_stays_a_list_through_validate_and_dump() -> None:
    dumped = RunRecording(mode="full", sensor_devices=[]).model_dump(mode="json")

    assert dumped["sensor_devices"] == []
    again = RunRecording.model_validate(dumped)
    assert again.sensor_devices == [] and again.model_dump(mode="json") == dumped


def test_a_share_round_trips_through_its_json_dump() -> None:
    entries = [
        _vdt_entry(bytes=7, dropped=2, gaps=[_vdt_gap(1, 2)]),
        _vdt_entry(_VDT_B, stopped_at=_vdt_at(4), stop_reason="writer_failed"),
    ]
    recording = RunRecording(mode="full", sensor_bytes=7, sensor_dropped=2, sensor_devices=entries)

    dumped = recording.model_dump(mode="json")

    assert set(dumped) == _VDT_KEYS | {"sensor_devices"}
    assert RunRecording.model_validate(dumped) == recording


@pytest.mark.parametrize(
    "fields",
    [
        {"device_id": ""},
        {"device_id": "x" * 513},
        {"device_id": _VDT_A, "bytes": -1},
        {"device_id": _VDT_A, "dropped": -1},
        {"device_id": _VDT_A, "gaps": [_vdt_gap(n) for n in range(MAX_DEVICE_GAPS + 1)]},
        {"device_id": _VDT_A, "stop_reason": "device_limit"},
        {"device_id": _VDT_A, "share": 1},
    ],
)
def test_an_entry_out_of_its_bounds_is_refused(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SensorDeviceTotals.model_validate(fields)


def test_a_share_of_more_than_32_cameras_is_refused_and_32_are_kept() -> None:
    entries = [_vdt_entry(f"usb:VDT-{n}") for n in range(MAX_VIDEO_DEVICES)]

    assert len(RunRecording(mode="full", sensor_devices=entries).sensor_devices or []) == 32
    with pytest.raises(ValidationError):
        RunRecording(mode="full", sensor_devices=[*entries, _vdt_entry("usb:VDT-33")])


def test_the_camera_bound_is_four_sessions_of_eight_streams() -> None:
    assert (MAX_VIDEO_DEVICES, MAX_DEVICE_GAPS) == (32, 16)
    assert MAX_VIDEO_DEVICES == MAX_RUN_SESSIONS * MAX_SESSION_STREAMS


# ── the ledger (pure) ─────────────────────────────────────────────────────────────────────────


def test_each_count_adds_to_its_own_device_and_to_nothing_else() -> None:
    ledger = (
        VideoDeviceLedger()
        .with_bytes(_VDT_A, 5)
        .with_gap(_VDT_B, _vdt_at(1), _vdt_at(2), 3)
        .with_bytes(_VDT_A, 4)
    )

    a, b = ledger.entries() or []
    assert (a.device_id, a.bytes, a.dropped, a.gaps) == (_VDT_A, 9, 0, [])
    assert (b.device_id, b.bytes, b.dropped) == (_VDT_B, 0, 3)
    assert b.gaps == [SegmentGap(from_at=_vdt_at(1), to_at=_vdt_at(2), count=3)]


def test_a_ledger_is_never_changed_in_place() -> None:
    empty = VideoDeviceLedger()

    grown = empty.met(_VDT_A).with_bytes(_VDT_A, 5)

    assert empty.entries() == [] and grown.entries() == [_vdt_entry(bytes=5)]


def test_a_device_met_with_no_count_has_an_empty_entry_in_first_met_order() -> None:
    ledger = VideoDeviceLedger().met(_VDT_B).met(_VDT_A).met(_VDT_B)

    assert ledger.entries() == [_vdt_entry(_VDT_B), _vdt_entry(_VDT_A)]


def test_the_17th_gap_of_one_camera_folds_into_its_16th() -> None:
    ledger = VideoDeviceLedger().with_gap(_VDT_B, _vdt_at(0), _vdt_at(0), 1)
    for n in range(MAX_DEVICE_GAPS + 1):
        ledger = ledger.with_gap(_VDT_A, _vdt_at(10 * n), _vdt_at(10 * n), 1)

    b, a = ledger.entries() or []  # B was met first
    assert len(a.gaps) == MAX_DEVICE_GAPS and a.dropped == MAX_DEVICE_GAPS + 1
    assert (a.gaps[-1].from_at, a.gaps[-1].to_at, a.gaps[-1].count) == (
        _vdt_at(150),
        _vdt_at(160),
        2,
    )
    assert b.gaps == [_vdt_gap(0)]


def test_gaps_within_a_second_of_a_cameras_last_join_it() -> None:
    ledger = VideoDeviceLedger().with_gap(_VDT_A, _vdt_at(0), _vdt_at(0), 1)

    joined = ledger.with_gap(_VDT_A, _vdt_at(0.5), _vdt_at(0.9), 2).entries() or []

    assert joined[0].gaps == [SegmentGap(from_at=_vdt_at(0), to_at=_vdt_at(0.9), count=3)]


def test_a_33rd_device_drops_the_share_for_the_rest_of_the_run() -> None:
    ledger = VideoDeviceLedger()
    for n in range(MAX_VIDEO_DEVICES):
        ledger = ledger.met(f"usb:VDT-{n}")
    assert len(ledger.entries() or []) == 32 and not ledger.overflowed

    dropped = ledger.with_bytes("usb:VDT-33", 1)

    assert dropped.overflowed and dropped.entries() is None
    assert dropped.with_bytes("usb:VDT-0", 1).met("usb:VDT-1").entries() is None


def test_each_devices_stop_is_the_earliest_of_its_writers() -> None:
    ledger = VideoDeviceLedger().met(_VDT_A).met(_VDT_B)
    stops: list[tuple[str, datetime | None, StopReason | None]] = [
        (_VDT_A, _vdt_at(9), "writer_failed"),
        (_VDT_A, _vdt_at(3), "session_cap"),
        (_VDT_B, None, None),
        (_VDT_C, _vdt_at(1), "segment_limit"),  # a device the share never met adds nothing
    ]

    a, b = ledger.entries(stops) or []

    assert (a.stopped_at, a.stop_reason) == (_vdt_at(3), "session_cap")
    assert (b.stopped_at, b.stop_reason) == (None, None)


# ── the recorder ──────────────────────────────────────────────────────────────────────────────


class _VdtWriter:
    """A video writer that takes or refuses every put, stops when told and hands back the
    recorder's two callbacks so a test can play the writer thread."""

    def __init__(self, device_id: str, on_closed: Any, on_dropped: Any) -> None:
        self.device_id, self.on_closed, self.on_dropped = device_id, on_closed, on_dropped
        self.taking = True
        self.stop: tuple[datetime | None, StopReason | None] = (None, None)

    def put(self, unit: AccessUnit) -> bool:
        return self.taking

    def gap(self, from_us: int, to_us: int, count: int) -> None:
        return None

    def close(self, timeout: float = 30.0) -> VideoTotals:
        return self.totals

    @property
    def totals(self) -> VideoTotals:
        return VideoTotals(0, 0, 0, 0, *self.stop)


def _vdt_writers(monkeypatch: pytest.MonkeyPatch) -> list[_VdtWriter]:
    """Every writer the recorder makes from here on, in order."""
    made: list[_VdtWriter] = []

    def make(spool: Path, run_id: uuid.UUID, stream: Any, **kw: Any) -> _VdtWriter:
        made.append(_VdtWriter(stream.device_id, kw["on_closed"], kw["on_dropped"]))
        return made[-1]

    monkeypatch.setattr(run_video_recorder, "VideoSegmentWriter", make)
    return made


def _vdt_row(closed: VideoSegmentClosed) -> SensorReference:
    segment = SensorSegment(
        from_at=closed.from_at, to_at=closed.to_at, codec=closed.codec, producer=MEDIA_PRODUCER
    )
    return SensorReference(
        artifact_id=uuid.uuid4(), timestamp=closed.from_at, kind="camera",
        device_id=closed.device_id, segment=segment,
    )  # fmt: skip


def _vdt_recorder(
    spool: Path, outcomes: dict[str, str] | None = None, *, mode: Any = "full"
) -> RunRecorder:
    """A recorder with no database. A video upload files a row, or by its device's outcome
    answers nothing (`none`) or raises (`raise`)."""
    said = outcomes or {}

    async def upload(closed: Any) -> None:
        return None

    async def video(closed: VideoSegmentClosed) -> SensorReference | None:
        if said.get(closed.device_id) == "raise":
            raise OSError("the store is gone")
        return None if said.get(closed.device_id) == "none" else _vdt_row(closed)

    return RunRecorder(
        run_id=uuid.uuid4(), project_id=uuid.uuid4(), mode=mode, spool_dir=spool,
        upload=upload, loop=asyncio.get_running_loop(), upload_video=video,
    )  # fmt: skip


def _vdt_closed(
    tmp_path: Path, device: str, *, index: int = 0, frames: int = 2, size: int = 100
) -> VideoSegmentClosed:
    path = tmp_path / f"vdt-{uuid.uuid4().hex[:8]}.mcap"
    path.write_bytes(b"\x00")
    return VideoSegmentClosed(
        path=path, index=index, stream_id=uuid.uuid4(), device_id=device, from_at=_vdt_at(index),
        to_at=_vdt_at(index + 1), frame_count=frames, bytes=size, codec="avc1.42E01F",
        width=640, height=360,
    )  # fmt: skip


def _vdt_stream(device: str) -> Any:
    return _trvr_stream().model_copy(update={"device_id": device})


async def _vdt_settled(recorder: RunRecorder) -> None:
    """The loop's scheduled callbacks run, then every video upload is done."""
    for _ in range(3):
        await asyncio.sleep(0)
    await asyncio.gather(*recorder.video.uploads, return_exceptions=True)


async def test_filed_bytes_go_to_the_rows_device_and_the_filing_commit_adds_its_own(
    tmp_path: Path,
) -> None:
    recorder = _vdt_recorder(tmp_path)
    video = recorder.video
    video.list_row(_vdt_row(_vdt_closed(tmp_path, _VDT_A)), 0, 7)
    video.list_row(_vdt_row(_vdt_closed(tmp_path, _VDT_B, index=1)), 1, 3)

    committing = recorder.with_sensor(5, _VDT_A)

    assert {d: e.bytes for d, e in _vdt_by_device(committing).items()} == {_VDT_A: 12, _VDT_B: 3}
    assert committing.sensor_bytes == 15
    assert {d: e.bytes for d, e in _vdt_by_device(recorder.state()).items()} == {
        _VDT_A: 7,
        _VDT_B: 3,
    }


async def test_a_refused_put_counts_in_its_streams_device_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writers = _vdt_writers(monkeypatch)
    recorder = _vdt_recorder(tmp_path)
    assert recorder.open_video(_vdt_stream(_VDT_A)) is not None
    refused = VideoStreamSink(recorder, _vdt_stream(_VDT_B), writers[0])  # type: ignore[arg-type]
    writers[0].taking = False

    assert refused.put(_trvr_unit(utcnow())) is False

    by_device = _vdt_by_device(recorder.state())
    assert (by_device[_VDT_A].dropped, by_device[_VDT_B].dropped) == (0, 1)
    assert by_device[_VDT_A].gaps == [] and len(by_device[_VDT_B].gaps) == 1


async def test_a_writers_own_drop_counts_in_its_device(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writers = _vdt_writers(monkeypatch)
    recorder = _vdt_recorder(tmp_path)
    for device in (_VDT_A, _VDT_B):
        assert recorder.open_video(_vdt_stream(device)) is not None

    writers[1].on_dropped(_vdt_at(2), 3)  # from the writer thread
    await _vdt_settled(recorder)

    by_device = _vdt_by_device(recorder.state())
    assert (by_device[_VDT_A].dropped, by_device[_VDT_B].dropped) == (0, 3)
    assert by_device[_VDT_B].gaps == [_vdt_gap(2, 3)]


async def test_an_app_gap_counts_in_its_device(tmp_path: Path) -> None:
    recorder = _vdt_recorder(tmp_path)
    sink = recorder.open_video(_vdt_stream(_VDT_B))
    assert sink is not None
    start = utcnow()

    sink.gap(_trvr_us(start), _trvr_us(start + timedelta(seconds=1)), 7)
    await _tcv_until(lambda: recorder.state().sensor_dropped == 7)
    await sink.close()

    (entry,) = _vdt_summed(recorder.state())
    assert (entry.device_id, entry.dropped, len(entry.gaps)) == (_VDT_B, 7, 1)


async def test_uploads_that_fail_or_file_nothing_count_in_the_segments_device(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writers = _vdt_writers(monkeypatch)
    recorder = _vdt_recorder(tmp_path, {_VDT_A: "none", _VDT_B: "raise"})
    streams = [_vdt_stream(device) for device in (_VDT_A, _VDT_B, _VDT_C)]
    for n, stream in enumerate(streams):
        assert recorder.open_video(stream) is not None
        closed = _vdt_closed(tmp_path, stream.device_id, index=n, frames=n + 2, size=50)
        writers[n].on_closed(closed.__class__(**{**closed.__dict__, "stream_id": stream.stream_id}))

    await _vdt_settled(recorder)

    by_device = _vdt_by_device(recorder.state())
    assert [(e.bytes, e.dropped, len(e.gaps)) for e in by_device.values()] == [
        (0, 2, 1),
        (0, 3, 1),
        (50, 0, 0),
    ]
    assert list(tmp_path.glob("vdt-*.mcap")) == []


async def test_a_closed_segment_with_no_sink_counts_in_its_device(tmp_path: Path) -> None:
    recorder = _vdt_recorder(tmp_path)

    _rvr_route(recorder.video, _vdt_closed(tmp_path, _VDT_C, frames=4))

    (entry,) = _vdt_summed(recorder.state())
    assert (entry.device_id, entry.bytes, entry.dropped) == (_VDT_C, 0, 4)


async def test_a_writers_stop_is_its_own_devices_and_the_run_stop_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writers = _vdt_writers(monkeypatch)
    recorder = _vdt_recorder(tmp_path)
    for device in (_VDT_A, _VDT_B):
        assert recorder.open_video(_vdt_stream(device)) is not None

    writers[1].stop = (_vdt_at(5), "writer_failed")

    state = recorder.state()
    by_device = _vdt_by_device(state)
    assert (by_device[_VDT_A].stopped_at, by_device[_VDT_A].stop_reason) == (None, None)
    assert (by_device[_VDT_B].stopped_at, by_device[_VDT_B].stop_reason) == (
        _vdt_at(5),
        "writer_failed",
    )
    assert (state.sensor_stopped_at, state.sensor_stop_reason) == (_vdt_at(5), "writer_failed")


async def test_two_cameras_of_one_session_and_two_sessions_of_one_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Session one streams cameras A and B; session two streams A again (a second stream of the
    same device) and C. A's single entry holds both of its streams' counts."""
    writers = _vdt_writers(monkeypatch)
    recorder = _vdt_recorder(tmp_path)
    for device in (_VDT_A, _VDT_B, _VDT_A, _VDT_C):
        assert recorder.open_video(_vdt_stream(device)) is not None

    writers[0].on_dropped(_vdt_at(1), 1)
    writers[2].on_dropped(_vdt_at(30), 2)
    writers[3].on_dropped(_vdt_at(40), 5)
    await _vdt_settled(recorder)
    recorder.video.list_row(_vdt_row(_vdt_closed(tmp_path, _VDT_A)), 0, 11)
    recorder.video.list_row(_vdt_row(_vdt_closed(tmp_path, _VDT_B, index=1)), 1, 13)

    entries = _vdt_summed(recorder.state())
    assert [(e.device_id, e.bytes, e.dropped, len(e.gaps)) for e in entries] == [
        (_VDT_A, 11, 3, 2),
        (_VDT_B, 13, 0, 0),
        (_VDT_C, 0, 5, 1),
    ]


async def test_the_share_sums_to_the_run_totals_after_a_mixed_sequence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writers = _vdt_writers(monkeypatch)
    recorder = _vdt_recorder(tmp_path, {_VDT_B: "none"})
    streams = [_vdt_stream(device) for device in (_VDT_A, _VDT_B)]
    sinks = [recorder.open_video(stream) for stream in streams]
    assert all(sinks)
    writers[0].taking = False

    for n in range(5):
        assert sinks[0] is not None and not sinks[0].put(_trvr_unit(_vdt_at(n)))
    writers[1].on_dropped(_vdt_at(7), 4)
    closed = _vdt_closed(tmp_path, _VDT_B, frames=6)
    writers[1].on_closed(closed.__class__(**{**closed.__dict__, "stream_id": streams[1].stream_id}))
    _rvr_route(recorder.video, _vdt_closed(tmp_path, _VDT_C, index=2, frames=2))
    recorder.video.list_row(_vdt_row(_vdt_closed(tmp_path, _VDT_A, index=3)), 3, 900)
    await _vdt_settled(recorder)

    state = recorder.with_sensor(100, _VDT_C)
    assert (state.sensor_bytes, state.sensor_dropped) == (1000, 17)
    assert [(e.bytes, e.dropped) for e in _vdt_summed(state)] == [(900, 5), (0, 10), (100, 2)]


async def test_a_33rd_camera_drops_the_share_and_the_video_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    writers = _vdt_writers(monkeypatch)
    recorder = _vdt_recorder(tmp_path)
    for n in range(MAX_VIDEO_DEVICES):
        assert recorder.open_video(_vdt_stream(f"usb:VDT-{n}")) is not None
    assert len(_vdt_summed(recorder.state())) == 32

    with caplog.at_level(logging.DEBUG, logger="solus_api.livebench.runs.run_video_recorder"):
        assert recorder.open_video(_vdt_stream("usb:VDT-33")) is not None  # no refusal
        assert recorder.open_video(_vdt_stream("usb:VDT-34")) is not None
    writers[32].on_dropped(_vdt_at(1), 2)
    await _vdt_settled(recorder)

    state = recorder.state()
    assert state.sensor_devices is None and state.sensor_dropped == 2
    assert "sensor_devices" not in state.model_dump(mode="json")
    (line,) = caplog.records
    assert line.levelno == logging.WARNING
    assert line.getMessage() == f"run video share dropped: run={recorder.run_id} devices=33"


async def test_an_overview_only_run_has_an_empty_share(tmp_path: Path) -> None:
    recorder = _vdt_recorder(tmp_path, mode="overview_only")

    assert recorder.state().sensor_devices == []
    assert recorder.open_video(_vdt_stream(_VDT_A)) is None


async def test_a_filing_commit_stores_the_share_with_the_totals(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_video_recorder, "SEGMENT_MAX_BYTES", 1)  # each key unit cuts
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    sink = _trv2_sink(manager, session_id, device=_VDT_A)

    _trv2_keys(sink, 3)  # segments 0 and 1 close and are filed
    await _tcv_until(lambda: capture.recorder is not None and len(capture.recorder.sensors()) == 2)
    held = await _tcv_recording(db, capture.info.id)

    (entry,) = _vdt_summed(held)
    assert entry.device_id == _VDT_A and entry.bytes == held.sensor_bytes > 0
    await manager.stop(capture.info.id)
    final = await _tcv_recording(db, capture.info.id)
    assert [e.device_id for e in _vdt_summed(final)] == [_VDT_A]


# ── a lost run's close ───────────────────────────────────────────────────────────────────────


def _vdt_camera_row(device: str, end: float) -> SensorReference:
    segment = SensorSegment(
        from_at=_vdt_at(end - 1), to_at=_vdt_at(end), codec="avc1.42E01F", producer=MEDIA_PRODUCER
    )
    return SensorReference(
        artifact_id=uuid.uuid4(), timestamp=_vdt_at(end - 1), kind="camera", device_id=device,
        segment=segment,
    )  # fmt: skip


def test_a_lost_close_stamps_each_cameras_stop_and_keeps_a_stop_it_had() -> None:
    """A has bytes and two rows; B stopped earlier; C has bytes and no row; D has drops only."""
    ledger = [
        _vdt_entry(bytes=10),
        _vdt_entry(_VDT_B, bytes=5, stopped_at=_vdt_at(3), stop_reason="writer_failed"),
        _vdt_entry(_VDT_C, bytes=1),
        _vdt_entry("usb:VDT-D", dropped=4),
    ]
    recording = RunRecording(mode="full", sensor_bytes=16, sensor_dropped=4, sensor_devices=ledger)
    rows = [_vdt_camera_row(_VDT_A, 8), _vdt_camera_row(_VDT_A, 12), _vdt_camera_row(_VDT_B, 20)]

    closed = _stopped_recording(recording, _vdt_at(0), rows)

    assert closed is not None and closed.sensor_devices is not None
    assert [(e.stopped_at, e.stop_reason) for e in closed.sensor_devices] == [
        (_vdt_at(12), "interrupted"),
        (_vdt_at(3), "writer_failed"),
        (_vdt_at(0), "interrupted"),
        (None, None),
    ]
    assert (closed.sensor_stopped_at, closed.sensor_stop_reason) == (_vdt_at(20), "interrupted")
    assert [(e.bytes, e.dropped) for e in closed.sensor_devices] == [
        (10, 0),
        (5, 0),
        (1, 0),
        (0, 4),
    ]


def test_a_lost_close_leaves_a_missing_share_missing() -> None:
    recording = RunRecording(mode="full", sensor_bytes=16)

    closed = _stopped_recording(recording, _vdt_at(0), [_vdt_camera_row(_VDT_A, 8)])

    assert closed is not None and closed.sensor_devices is None
    assert set(closed.model_dump(mode="json")) == _VDT_KEYS


async def test_a_lost_runs_close_stores_each_cameras_stop(rig: _RrsRig, db: AsyncSession) -> None:
    start = utcnow() - timedelta(minutes=2)
    ends = [start + timedelta(seconds=10), start + timedelta(seconds=20)]
    camera = _trvr_stream().device_id  # the device of `_trv2_lost`'s rows
    ledger = [
        _vdt_entry(camera, bytes=2000),
        _vdt_entry(_VDT_B, bytes=48, stopped_at=start, stop_reason="session_cap"),
    ]
    stated = RunRecording(mode="full", sensor_bytes=2048, sensor_devices=ledger)
    run_id = await _trv2_lost(db, rig, stated, ends)

    await rig.stop(run_id=run_id)

    _, recording = await _trv2_closed(db, run_id)
    assert recording.sensor_devices is not None
    assert [(e.stopped_at, e.stop_reason) for e in recording.sensor_devices] == [
        (ends[1], "interrupted"),
        (start, "session_cap"),
    ]
