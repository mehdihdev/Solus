"""SOLUSDEV-330 P5-13: video within decision 21's caps (P5 spec 1.7 R2; ruling 1).

The telemetry writer and every video writer of a run share one budget: at the session cap both
stop, the overview, the sample and the measures go on, and `bench.recording_cap_reached` is
emitted once whichever stopped first (video can reach it with no telemetry packet after). The
project cap sums `recording.bytes` and `recording.sensor_bytes`, each read as 0 when missing.
`MAX_VIDEO_SEGMENTS` stops the video alone. A checkpoint keeps `SENSORS_RESERVE` for 1,024
sensor rows of the longest admitted key: with every other term at its bound it stays under
`MAX_BYTES`.
"""

from __future__ import annotations

import random
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from solus_api.graph.packet import MAX_SIGNALS_PER_PACKET, TelemetryPacket
from solus_api.graph.telemetry import IngestedPacket
from solus_api.livebench.runs import (
    recording_types,
    run_recorder,
    run_video_recorder,
)
from solus_api.livebench.runs.capture import (
    SEGMENTS_RESERVE,
    SENSORS_RESERVE,
    Capture,
    RunCaptureManager,
    _checkpoint_manifest,
    _encoded,
    _fitting,
    _room,
)
from solus_api.livebench.runs.models import (
    MAX_BYTES,
    RunFinding,
    SensorReference,
    encode_manifest,
)
from solus_api.livebench.runs.recording_types import (
    OVERVIEW_BYTES,
    PROJECT_RECORDING_CAP,
    FindingOccurrence,
    RecordingSegment,
    RunCause,
    RunRecording,
    SensorSegment,
)
from solus_api.livebench.runs.run_clock_types import RunClock, RunClockSegment
from solus_api.livebench.runs.run_recorder import RECORDING_CAP_REACHED, recording_bytes_used
from solus_api.livebench.session_stream_types import MEDIA_PRODUCER
from solus_api.models import GraphEntity, utcnow
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_capture_seam import _RCS_BOOT_TIME, _RCS_START, _rcs_bare
from test_run_capture_v3 import _tcv_feed, _tcv_recording, _tcv_start, _tcv_until
from test_run_recorder_video import _trv2_keys, _trv2_run, _trv2_sink, _trv2_stream
from test_run_recording_caps import _tcp_seeded
from test_run_recording_service import _events, _loaded, _RrsRig
from test_run_recording_service import rig as rig
from test_run_video_recorder import _trvr_unit

_TRVC_CAP = 2 * 1024 * 1024


def _trvc_noise(
    rig: _RrsRig, session_id: uuid.UUID, n: int, noise: random.Random
) -> IngestedPacket:
    """A packet of 64 signals of noise from the run's board, 10 ms after the last."""
    values = {f"s{k:02d}": noise.random() for k in range(MAX_SIGNALS_PER_PACKET)}
    at = utcnow() + timedelta(milliseconds=10 * n)
    packet = TelemetryPacket(device_id="usb:CAPTURE-V3-0013", timestamp=at, values=values, units={})
    return IngestedPacket(rig.project, session_id, packet, None, uuid.uuid4(), None)


def _trvc_big_keys(sink: object, count: int) -> None:
    """`count` key units of 64 KiB each, 100 ms apart from now."""
    start = utcnow()
    for n in range(count):
        unit = _trvr_unit(start + timedelta(milliseconds=100 * n), n=n)
        padded = unit.__class__(
            unit.key, unit.capture_us, unit.payload + b"\x11" * 65536, unit.nal_types
        )
        sink.put(padded)  # type: ignore[attr-defined]


async def test_video_and_the_full_rate_stop_together_at_the_session_cap(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_recorder, "SESSION_RECORDING_CAP", _TRVC_CAP)
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    recorder = capture.recorder
    assert recorder is not None
    _trvc_big_keys(_trv2_sink(manager, session_id), 48)  # 3 MiB of video
    await _tcv_until(lambda: recorder.state().sensor_stop_reason is not None)
    noise = random.Random(13)
    for n in range(400):  # telemetry after the cap: its first segment stops it
        manager.ingest(_trvc_noise(rig, session_id, n, noise))
    await _tcv_until(lambda: recorder.state().stop_reason is not None)

    await manager.persist(capture, final=False)
    await manager.persist(capture, final=False)
    await manager.stop(capture.info.id)

    recording = await _tcv_recording(db, capture.info.id)
    assert (recording.stop_reason, recording.sensor_stop_reason) == ("session_cap", "session_cap")
    assert recording.sensor_dropped > 0 and recording.dropped > 0
    manifest = await _loaded(db, rig, capture.info.id)
    assert manifest.overview and manifest.overview[0].count == 400  # the overview went on
    reached = await _events(db, rig, RECORDING_CAP_REACHED)
    assert len(reached) == 1 and reached[0]["bytes"] >= _TRVC_CAP


async def test_video_alone_reaching_the_cap_announces_it_once_with_the_budgets_bytes(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_recorder, "SESSION_RECORDING_CAP", _TRVC_CAP)
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    recorder = capture.recorder
    assert recorder is not None
    _trvc_big_keys(_trv2_sink(manager, session_id), 48)
    await _tcv_until(lambda: recorder.state().sensor_stop_reason is not None)
    await _tcv_until(lambda: all(task.done() for task in recorder.video.uploads))

    await manager.persist(capture, final=False)
    await manager.persist(capture, final=False)

    reached = await _events(db, rig, RECORDING_CAP_REACHED)
    assert reached == [
        {"run_id": str(capture.info.id), "cap": "session", "bytes": recorder.budget.used}
    ]
    assert recorder.state().stop_reason is None  # no telemetry packet came after it
    await manager.aclose()


async def _trvc_stated(db: AsyncSession, record: GraphEntity, stated: dict[str, object]) -> None:
    record.attrs = {**record.attrs, "recording": stated}
    await db.commit()


async def test_the_project_cap_counts_video_and_a_missing_key_never_hides_the_other(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> None:
    half = PROJECT_RECORDING_CAP // 2
    first = await _tcp_seeded(db, rig, half)
    second = await _tcp_seeded(db, rig, 0)
    await _trvc_stated(db, first, {**first.attrs["recording"], "sensor_bytes": 1_000})
    await _trvc_stated(db, second, {"mode": "full", "sensor_bytes": half - 1_000})  # no `bytes`
    odd = await _tcp_seeded(db, rig, 0)
    await _trvc_stated(db, odd, {"mode": "full", "bytes": "many", "sensor_bytes": None})

    assert await recording_bytes_used(db, rig.project) == PROJECT_RECORDING_CAP

    manager = RunCaptureManager(rig.maker, rig.captures.artifacts, rig.manager, spool_dir=tmp_path)
    run, session_id = await _tcv_start(rig, db, manager)
    assert run.recording_mode == "overview_only"
    assert manager.video_sink(session_id, _trv2_stream()) is None
    await manager.aclose()


async def test_the_video_segment_limit_stops_the_video_alone(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recording_types, "MAX_VIDEO_SEGMENTS", 2)
    monkeypatch.setattr(run_video_recorder, "SEGMENT_MAX_BYTES", 1)  # each key unit cuts
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    _trv2_keys(_trv2_sink(manager, session_id), 4)
    _tcv_feed(manager, rig, session_id, 5)

    await manager.stop(capture.info.id)

    recording = await _tcv_recording(db, capture.info.id)
    assert (recording.sensor_stop_reason, recording.stop_reason) == ("segment_limit", None)
    assert len((await _loaded(db, rig, capture.info.id)).sensors) == 2
    assert recording.written == 5 and recording.sensor_dropped == 2


def _trvc_sensor(n: int) -> SensorReference:
    at = _RCS_START + timedelta(seconds=n)
    segment = SensorSegment(
        from_at=at, to_at=at, codec="avc1.42E01F", producer=MEDIA_PRODUCER, width=640,
        height=360, frame_count=2**53 - 1,
    )  # fmt: skip
    return SensorReference(
        artifact_id=uuid.uuid4(), timestamp=at, kind="camera", device_id="c" * 512, segment=segment
    )


def _trvc_finding(n: int) -> RunFinding:
    at = _RCS_START + timedelta(seconds=n)
    windows = [FindingOccurrence(from_at=at, to_at=at + timedelta(seconds=k)) for k in range(16)]
    cause = RunCause(kind="k" * 64, evidence_for=["f" * 240] * 4, evidence_against=["a" * 240] * 4)
    return RunFinding(
        finding_id=uuid.uuid4(), rule_id="r" * 128, subjects=[uuid.uuid4() for _ in range(64)],
        severity="critical", count=10**9, first_seen=at, last_seen=at, headline="h" * 512,
        occurrences=windows, causes=[cause] * 8,
    )  # fmt: skip


def _trvc_clock(n: int) -> RunClock:
    segments = [RunClockSegment(from_seq=2**32, offset_us=-(2**53 - 1)) for _ in range(8)]
    return RunClock(
        source="s" * 256, device_id=f"{n:03d}".ljust(512, "d"), basis="since_boot",
        stamped_by="device", method="m" * 32, offset_us=-(2**53 - 1), jitter_us=2**53 - 1,
        modulus_us=2**32, wraps=2**53 - 1, resets=2**53 - 1, segments=segments,
    )  # fmt: skip


def _trvc_full(rig: _RrsRig) -> Capture:
    """A bare capture whose sample keeps no more, whose devices fill their reserve, and whose
    recorder lists 1,024 sensor rows of a 512-character ASCII key."""
    session = uuid.uuid4()
    bare, capture = _rcs_bare(rig, session)
    names = [f"{index:03d}".ljust(128, "s") for index in range(MAX_SIGNALS_PER_PACKET)]
    packet = TelemetryPacket(
        device_id="usb:" + "B" * 508, timestamp=_RCS_START + timedelta(seconds=1), seq=2**53 - 1,
        values=dict.fromkeys(names, -1.2345678901234567e-300), units=dict.fromkeys(names, "u" * 32),
    )  # fmt: skip
    kept = -1
    while kept < len(capture.sample.packets()):
        kept = len(capture.sample.packets())
        moved = packet.model_copy(
            update={"timestamp": packet.timestamp + timedelta(hours=capture.recorded)}
        )
        bare.ingest(IngestedPacket(rig.project, session, moved, _RCS_BOOT_TIME, uuid.uuid4(), None))
    for n in range(4096):  # devices up to their reserve (no packet of theirs kept)
        capture.devices.setdefault(f"usb:{n:04d}".ljust(512, "x"), None)
        capture.devices_bytes += 515
        if capture.devices_bytes > 64 * 1024 - 515:
            break
    return capture


def test_a_checkpoint_at_every_bound_with_1024_long_sensor_rows_stays_under_max_bytes(
    rig: _RrsRig, tmp_path: Path
) -> None:
    capture = _trvc_full(rig)
    recorder = run_recorder.RunRecorder.__new__(run_recorder.RunRecorder)  # no writer, no loop
    video = run_video_recorder._RvrVideo(recorder, None)
    video.sensors = tuple(_trvc_sensor(n) for n in range(1024))
    recorder.video = video
    capture.recorder = recorder
    segments = [
        RecordingSegment(
            artifact_id=uuid.uuid4(),
            index=n,
            from_at=_RCS_START,
            to_at=_RCS_START,
            message_count=10**9,
            bytes=32 * 1024 * 1024,
        )  # fmt: skip
        for n in range(1024)
    ]
    recording = RunRecording(mode="full", segments=segments)

    manifest, room = _checkpoint_manifest(capture, recording), _room(capture)
    clocks = [_trvc_clock(n) for n in range(64)]
    while clocks and _encoded(clocks) > room:
        clocks = clocks[:-1]
    manifest.clocks = clocks
    manifest.findings = _fitting([_trvc_finding(n) for n in range(64)], room - _encoded(clocks))

    assert len(manifest.sensors) == 1024 and manifest.findings
    assert len(encode_manifest(manifest)) < MAX_BYTES


def test_the_room_keeps_the_sensors_reserve_beside_the_segments_reserve(rig: _RrsRig) -> None:
    _, capture = _rcs_bare(rig, uuid.uuid4())
    held = capture.start_bytes + capture.sample.byte_count + capture.devices_bytes

    assert SENSORS_RESERVE == 1024 * 1024
    assert (
        _room(capture)
        == MAX_BYTES - 1024 - held - OVERVIEW_BYTES - SEGMENTS_RESERVE - SENSORS_RESERVE
    )
