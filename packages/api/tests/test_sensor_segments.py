"""SOLUSDEV-330 P6-08: the child's sensor segment writer (P6 spec 1.11).

One MCAP file a segment, one channel whose topic is the device id, uncompressed chunks, a summary
and a chunk index, so the committed frames guard reads it. Segments age by recorded time (60 s)
and size (16 MiB) as live, with a hard cut under the child's file-size limit; the run's budget
and its 1,024 sensor segments are shared by every device.
"""

from __future__ import annotations

import io
import os
import re
import stat
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import numpy as np
import pytest
from mcap.reader import SeekingReader
from solus_api.livebench.media_units import MEDIA_FLAG_KEY
from solus_api.livebench.recordings import convert_media as cm
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings import sensor_segments as ss
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import video_frames as vf
from solus_api.livebench.runs.recording_budget import RecordingBudget

_TSS_START = b"\x00\x00\x00\x01"
_TSS_SPS = _TSS_START + b"\x67\x42\xe0\x1f\x8d\x68"
_TSS_PPS = _TSS_START + b"\x68\xce\x3c\x80"
_TSS_IDR = b"\x00\x00\x01" + b"\x65\x88\x84\x00\x33\xff"
_TSS_SLICE = _TSS_START + b"\x41\x9a\x24\x6c\x42"
_TSS_KEY = _TSS_SPS + _TSS_PPS + _TSS_IDR
_TSS_T0 = 1_763_715_600 * 1_000_000
_TSS_SECOND = 1_000_000
_TSS_MIB = 1024 * 1024
_TSS_FILE = re.compile(r"^[0-9a-f-]{36}-s[0-9]{3}-[0-9]{5}\.mcap$")


def _tss_writer(tmp_path: Path, **options: Any) -> tuple[ss.SensorSegmentWriter, UUID]:
    run_id = uuid4()
    budget = options.pop("budget", RecordingBudget())
    return ss.SensorSegmentWriter(tmp_path / "out", run_id, budget=budget, **options), run_id


def _tss_picture(
    size: int = 512, *, codec: int = cm.CODEC_JPEG, width: int = 64, height: int = 36
) -> cm.StoredPicture:
    data = np.random.default_rng(size).integers(0, 256, size, dtype=np.uint8).tobytes()
    return cm.StoredPicture(codec, data, width, height, thumb=b"", luma=b"")


def _tss_messages(path: Path) -> list[tuple[str, str, int, bytes]]:
    """The file's messages through the committed frames guard's structure checks."""
    data = path.read_bytes()
    indexes = vf._vf_chunk_indexes(data)
    for index in indexes:
        vf._vf_plain(data, index)
    reader = SeekingReader(io.BytesIO(data))
    vf._vf_agreed(reader, indexes)
    summary = reader.get_summary()
    assert summary is not None and len(summary.channels) == 1
    assert all(index.compression == "" for index in summary.chunk_indexes)
    return [
        (channel.topic, channel.message_encoding, message.log_time, message.data)
        for _schema, channel, message in reader.iter_messages(log_time_order=True)
    ]


def _tss_devices(outcome: ss.SensorOutcome) -> tuple[rt.SensorDeviceTotals, ...]:
    assert outcome.devices is not None
    return outcome.devices


def _tss_out(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "out").iterdir())


def _tss_pictures(
    writer: ss.SensorSegmentWriter, device: str, count: int, step_us: int, size: int = 512
) -> list[bool]:
    picture = _tss_picture(size)
    return [writer.put_picture(device, _TSS_T0 + i * step_us, picture) for i in range(count)]


# ── each kind of segment, read back through the frames guard ────────────────────────────────


def test_an_image_segment_passes_the_frames_guard_and_reads_back(tmp_path: Path) -> None:
    writer, run_id = _tss_writer(tmp_path)
    pictures = [_tss_picture(300 + i) for i in range(5)]
    for i, picture in enumerate(pictures):
        assert writer.put_picture("/camera/front", _TSS_T0 + i * 100_000, picture)

    outcome = writer.close()

    (path,) = _tss_out(tmp_path)
    assert path.name == f"{run_id}-s000-00000.mcap" and _TSS_FILE.match(path.name)
    assert stat.S_IMODE(os.lstat(path).st_mode) == 0o600
    messages = _tss_messages(path)
    assert [m[3] for m in messages] == [bytes([p.codec]) + p.data for p in pictures]
    assert {(m[0], m[1]) for m in messages} == {("/camera/front", ss.IMAGE_MESSAGE_ENCODING)}
    assert [m[2] for m in messages] == [(_TSS_T0 + i * 100_000) * 1000 for i in range(5)]
    (row,) = outcome.sensors
    assert (row.kind, row.device_id, row.segment.file) == ("camera", "/camera/front", path.name)
    assert row.sensor.codec == "image/jpeg" and row.sensor.producer == ss.SENSOR_PRODUCER
    assert (row.sensor.width, row.sensor.height, row.sensor.frame_count) == (64, 36, 5)
    assert row.segment.message_count == 5 and row.segment.bytes == path.stat().st_size
    assert row.sensor.to_at > row.sensor.from_at == row.segment.from_at


def test_a_scan_segment_and_a_points_segment_read_back(tmp_path: Path) -> None:
    writer, _ = _tss_writer(tmp_path)
    scan = cm.pack_scan(-1.0, 0.01, np.linspace(1.0, 2.0, 200))
    points = cm.pack_points(np.ones((50, 3)))
    for i in range(3):
        assert writer.put_scan("/scan", _TSS_T0 + i * 100_000, scan)
        assert writer.put_points("/points", _TSS_T0 + i * 500_000, points)

    outcome = writer.close()

    by_device = {row.device_id: row for row in outcome.sensors}
    assert by_device["/scan"].sensor.codec == "solus.scan"
    assert by_device["/points"].sensor.codec == "solus.points"
    assert {row.kind for row in outcome.sensors} == {"lidar"}
    assert by_device["/scan"].sensor.width is None and by_device["/scan"].sensor.frame_count == 3
    for row, payload, encoding in (
        (by_device["/scan"], scan, ss.SCAN_MESSAGE_ENCODING),
        (by_device["/points"], points, ss.POINTS_MESSAGE_ENCODING),
    ):
        messages = _tss_messages(tmp_path / "out" / row.segment.file)
        assert [(m[1], m[3]) for m in messages] == [(encoding, payload)] * 3


def test_an_h264_segment_reads_back_through_the_video_reader(tmp_path: Path) -> None:
    writer, _ = _tss_writer(tmp_path)
    units = [_TSS_KEY, _TSS_SLICE, _TSS_SLICE, _TSS_PPS + _TSS_IDR, _TSS_SLICE]
    for i, unit in enumerate(units):
        assert writer.put_video("/camera/h264", _TSS_T0 + i * 33_000, unit)

    outcome = writer.close()

    (row,) = outcome.sensors
    assert row.sensor.codec == "avc1.42e01f" and row.kind == "camera"
    assert row.sensor.width is None and row.sensor.frame_count == 5
    data = (tmp_path / "out" / row.segment.file).read_bytes()
    read = list(vf.iter_video_units(data, device_id="/camera/h264"))
    assert [u.payload for u in read] == units
    assert [u.key for u in read] == [True, False, False, True, False]
    assert [u.capture_us for u in read] == [_TSS_T0 + i * 33_000 for i in range(5)]
    messages = _tss_messages(tmp_path / "out" / row.segment.file)
    assert messages[0][3][0] == MEDIA_FLAG_KEY and messages[1][3][0] == 0


# ── cutting ─────────────────────────────────────────────────────────────────────────────────


def test_segments_are_cut_at_60_seconds_of_recorded_time(tmp_path: Path) -> None:
    writer, _ = _tss_writer(tmp_path)
    assert all(_tss_pictures(writer, "/camera", 125, _TSS_SECOND))

    outcome = writer.close()

    assert [row.segment.message_count for row in outcome.sensors] == [60, 60, 5]
    assert [row.segment.index for row in outcome.sensors] == [0, 1, 2]
    for row in outcome.sensors:
        span = row.segment.to_at - row.segment.from_at
        assert span.total_seconds() < rt.SEGMENT_MAX_SECONDS


def test_segments_are_cut_at_16_mib(tmp_path: Path) -> None:
    writer, _ = _tss_writer(tmp_path)
    """The size is the file's as written (`tell()`, live's rule): the open chunk is not in it."""
    assert all(_tss_pictures(writer, "/camera", 24, 10_000, size=900 * 1024))

    outcome = writer.close()

    sizes = [row.segment.bytes for row in outcome.sensors]
    assert len(sizes) == 2 and sizes[0] >= rt.SEGMENT_MAX_BYTES
    assert sizes[0] <= rt.SEGMENT_MAX_BYTES + 2 * _TSS_MIB
    assert sum(row.segment.message_count for row in outcome.sensors) == 24


def test_a_long_group_of_pictures_is_cut_hard_under_the_file_limit(tmp_path: Path) -> None:
    writer, _ = _tss_writer(tmp_path)
    delta = _TSS_START + b"\x41" + b"\xaa" * (900 * 1024)
    kept = [writer.put_video("/cam", _TSS_T0, _TSS_KEY)]
    kept += [writer.put_video("/cam", _TSS_T0 + i * 10_000, delta) for i in range(1, 31)]
    kept += [writer.put_video("/cam", _TSS_T0 + 400_000, _TSS_KEY)]

    outcome = writer.close()

    first, second = outcome.sensors
    assert rt.SEGMENT_MAX_BYTES < first.segment.bytes <= it.CHILD_FILE_BYTES
    assert second.segment.message_count == 1 and kept[-1]
    assert not all(kept[1:-1])  # deltas after the hard cut wait for a key unit
    (totals,) = _tss_devices(outcome)
    assert totals.dropped == kept.count(False) == outcome.dropped
    for path in _tss_out(tmp_path):
        assert path.stat().st_size <= it.CHILD_FILE_BYTES


def test_a_codec_or_size_change_starts_a_segment(tmp_path: Path) -> None:
    writer, _ = _tss_writer(tmp_path)
    pictures = [
        _tss_picture(),
        _tss_picture(codec=cm.CODEC_PNG),
        _tss_picture(codec=cm.CODEC_PNG),
        _tss_picture(codec=cm.CODEC_PNG, width=32, height=18),
    ]
    for i, picture in enumerate(pictures):
        writer.put_picture("/camera", _TSS_T0 + i * 100_000, picture)

    outcome = writer.close()

    assert [(r.sensor.codec, r.sensor.width, r.segment.message_count) for r in outcome.sensors] == [
        ("image/jpeg", 64, 1),
        ("image/png", 64, 2),
        ("image/png", 32, 1),
    ]


# ── the shared bounds ───────────────────────────────────────────────────────────────────────


def test_the_shared_budget_stops_every_device_at_the_cap(tmp_path: Path) -> None:
    budget = RecordingBudget(3 * _TSS_MIB)
    writer, _ = _tss_writer(tmp_path, budget=budget)
    picture = _tss_picture(300 * 1024)
    kept = [
        writer.put_picture(device, _TSS_T0 + i * 50_000, picture)
        for i in range(20)
        for device in ("/camera/a", "/camera/b")
    ]

    outcome = writer.close()

    assert kept.index(False) > 0 and not any(kept[kept.index(False) :])
    assert outcome.stop_reason == "session_cap" and outcome.stopped_at is not None
    assert outcome.dropped == kept.count(False)
    assert budget.used == outcome.bytes >= 3 * _TSS_MIB - 2 * 300 * 1024
    assert {d.stop_reason for d in _tss_devices(outcome)} == {"session_cap"}
    assert sum(d.dropped for d in _tss_devices(outcome)) == outcome.dropped


def test_a_budget_the_telemetry_filled_refuses_the_first_segment(tmp_path: Path) -> None:
    budget = RecordingBudget(_TSS_MIB)
    budget.add(_TSS_MIB)
    writer, _ = _tss_writer(tmp_path, budget=budget)

    assert not writer.put_scan("/scan", _TSS_T0, cm.pack_scan(0.0, 0.1, [1.0]))

    outcome = writer.close()
    assert outcome.sensors == () and outcome.stop_reason == "session_cap"
    assert _tss_out(tmp_path) == []


def test_the_1025th_sensor_segment_of_a_run_is_refused(tmp_path: Path) -> None:
    writer, _ = _tss_writer(tmp_path)
    picture = _tss_picture(64)
    step = (rt.SEGMENT_MAX_SECONDS + 1) * _TSS_SECOND
    kept = [writer.put_picture("/camera", _TSS_T0 + i * step, picture) for i in range(1025)]
    kept.append(writer.put_scan("/scan", _TSS_T0 + 1025 * step, cm.pack_scan(0.0, 0.1, [1.0])))

    outcome = writer.close()

    assert kept[:1024] == [True] * 1024 and kept[1024:] == [False, False]
    assert len(outcome.sensors) == rt.MAX_VIDEO_SEGMENTS == len(_tss_out(tmp_path))
    assert max(row.segment.index for row in outcome.sensors) == 1023
    stops = {d.device_id: (d.stop_reason, d.dropped) for d in _tss_devices(outcome)}
    assert stops == {"/camera": ("segment_limit", 1), "/scan": ("segment_limit", 1)}
    assert outcome.stop_reason == "segment_limit"


def test_the_device_totals_sum_to_the_bytes_written(tmp_path: Path) -> None:
    writer, _ = _tss_writer(tmp_path)
    _tss_pictures(writer, "/camera", 70, _TSS_SECOND)
    for i in range(5):
        writer.put_scan("/scan", _TSS_T0 + i * 200_000, cm.pack_scan(0.0, 0.1, [1.0] * 360))
    writer.put_video("/h264", _TSS_T0, _TSS_KEY)

    outcome = writer.close()

    on_disk = sum(path.stat().st_size for path in _tss_out(tmp_path))
    devices = _tss_devices(outcome)
    assert [d.device_id for d in devices] == ["/camera", "/scan", "/h264"]
    assert on_disk == outcome.bytes == sum(d.bytes for d in devices)
    for device in devices:
        rows = [row for row in outcome.sensors if row.device_id == device.device_id]
        assert device.bytes == sum(row.segment.bytes for row in rows)
    assert {row.segment.file[37:41] for row in outcome.sensors} == {"s000", "s001", "s002"}


def test_33_camera_and_lidar_devices_drop_the_ledger_and_keep_every_segment(
    tmp_path: Path,
) -> None:
    writer, _ = _tss_writer(tmp_path)
    for n in range(17):
        assert writer.put_picture(f"/camera/{n}", _TSS_T0, _tss_picture())
    for n in range(16):
        assert writer.put_scan(f"/scan/{n}", _TSS_T0, cm.pack_scan(0.0, 0.1, [1.0]))

    outcome = writer.close()

    assert outcome.devices is None
    assert len({row.device_id for row in outcome.sensors}) == 33 == len(_tss_out(tmp_path))
    assert outcome.bytes == sum(row.segment.bytes for row in outcome.sensors)


def test_32_devices_keep_the_ledger(tmp_path: Path) -> None:
    writer, _ = _tss_writer(tmp_path)
    for n in range(rt.MAX_VIDEO_DEVICES):
        writer.put_picture(f"/camera/{n}", _TSS_T0, _tss_picture())
    assert len(_tss_devices(writer.close())) == rt.MAX_VIDEO_DEVICES


# ── H.264 codecs and key units ──────────────────────────────────────────────────────────────


def test_the_codec_is_read_from_the_first_sps(tmp_path: Path) -> None:
    writer, _ = _tss_writer(tmp_path)
    high = _TSS_START + b"\x67\x64\x00\x28\xac" + _TSS_PPS + _TSS_IDR
    writer.put_video("/a", _TSS_T0, _TSS_SPS)  # an SPS alone: a delta unit, dropped
    writer.put_video("/a", _TSS_T0 + 1, _TSS_PPS + _TSS_IDR)
    writer.put_video("/b", _TSS_T0, high)
    writer.put_video("/b", _TSS_T0 + 1, _TSS_KEY)

    outcome = writer.close()

    assert {row.device_id: row.sensor.codec for row in outcome.sensors} == {
        "/a": "avc1.42e01f",
        "/b": "avc1.640028",
    }


def test_a_channel_with_no_sps_before_its_first_key_unit_stays_raw(tmp_path: Path) -> None:
    writer, _ = _tss_writer(tmp_path)
    assert not writer.put_video("/raw", _TSS_T0, _TSS_SLICE)
    assert not writer.put_video("/raw", _TSS_T0 + 1, _TSS_PPS + _TSS_IDR)
    assert not writer.put_video("/raw", _TSS_T0 + 2, _TSS_KEY)
    assert not writer.put_video("/never", _TSS_T0, _TSS_SLICE)
    assert writer.put_video("/ok", _TSS_T0, _TSS_KEY)

    outcome = writer.close()

    assert outcome.no_key_unit == frozenset({"/raw", "/never"})
    assert [row.device_id for row in outcome.sensors] == ["/ok"]
    assert [d.device_id for d in _tss_devices(outcome)] == ["/ok"]
    assert outcome.dropped == 0


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\x00\x00\x01",
        b"no start code here",
        _TSS_START + b"\x80\x01\x02\x03",  # the forbidden bit
        _TSS_KEY + b"\xaa" * it.VIDEO_UNIT_MAX_BYTES,
    ],
)
def test_a_unit_that_is_no_access_unit_is_dropped_and_counted(tmp_path: Path, data: bytes) -> None:
    writer, _ = _tss_writer(tmp_path)
    assert writer.put_video("/cam", _TSS_T0, _TSS_KEY)
    assert not writer.put_video("/cam", _TSS_T0 + 1, data)
    assert writer.put_video("/cam", _TSS_T0 + 2, _TSS_KEY)
    assert not writer.put_video("/cam", _TSS_T0 + 3, _TSS_SLICE + b"\x00\x00\x01")  # empty NAL

    outcome = writer.close()
    assert outcome.dropped == 2 and outcome.sensors[0].segment.message_count == 2


# ── drops, gaps and refusals ────────────────────────────────────────────────────────────────


def test_the_childs_own_drops_are_counted_in_gaps(tmp_path: Path) -> None:
    writer, _ = _tss_writer(tmp_path)
    """Drops with no write between them are one run (one gap); written pictures part them."""
    for i in range(40):
        at = _TSS_T0 + i * 3 * _TSS_SECOND
        writer.drop("/camera", "camera", at)
        assert writer.put_picture("/camera", at + _TSS_SECOND, _tss_picture())

    outcome = writer.close()

    (device,) = _tss_devices(outcome)
    assert device.dropped == 40 == outcome.dropped == sum(g.count for g in device.gaps)
    assert len(device.gaps) == rt.MAX_DEVICE_GAPS
    assert sum(g.count for g in outcome.gaps) == 40 and len(outcome.gaps) <= rt.MAX_RUN_GAPS


def test_close_drops_joined_into_one_gap(tmp_path: Path) -> None:
    writer, _ = _tss_writer(tmp_path)
    for i in range(3):
        writer.drop("/camera", "camera", _TSS_T0 + i * 100_000)
    writer.put_picture("/camera", _TSS_T0 + 400_000, _tss_picture())
    writer.drop("/camera", "camera", _TSS_T0 + 600_000, count=2)

    (device,) = _tss_devices(writer.close())

    assert [g.count for g in device.gaps] == [5]


def test_a_capture_time_out_of_range_is_dropped(tmp_path: Path) -> None:
    writer, _ = _tss_writer(tmp_path)
    assert not writer.put_picture("/camera", -1, _tss_picture())
    assert not writer.put_picture("/camera", 2**53, _tss_picture())
    assert writer.put_picture("/camera", _TSS_T0, _tss_picture())
    assert writer.close().dropped == 2


@pytest.mark.parametrize("device", ["", "a b", "/x\n", "<img src=x>", "/" + "a" * 512])
def test_a_device_id_outside_the_grammar_is_refused(tmp_path: Path, device: str) -> None:
    writer, _ = _tss_writer(tmp_path)
    with pytest.raises(ValueError):
        writer.put_picture(device, _TSS_T0, _tss_picture())


def test_one_device_keeps_one_kind(tmp_path: Path) -> None:
    writer, _ = _tss_writer(tmp_path)
    writer.put_picture("/sensor", _TSS_T0, _tss_picture())
    with pytest.raises(ValueError):
        writer.put_scan("/sensor", _TSS_T0 + 1, cm.pack_scan(0.0, 0.1, [1.0]))


def test_a_closed_writer_takes_nothing_and_closes_once(tmp_path: Path) -> None:
    writer, _ = _tss_writer(tmp_path)
    writer.put_picture("/camera", _TSS_T0, _tss_picture())
    first = writer.close()
    assert not writer.put_picture("/camera", _TSS_T0 + 1, _tss_picture())
    assert writer.close().sensors == first.sensors
    assert [p.name for p in _tss_out(tmp_path)] == [first.sensors[0].segment.file]


def test_the_output_directory_holds_only_segment_files(tmp_path: Path) -> None:
    writer, _ = _tss_writer(tmp_path)
    _tss_pictures(writer, "/camera", 130, _TSS_SECOND)
    writer.put_video("/h264", _TSS_T0, _TSS_KEY)
    outcome = writer.close()

    names = [path.name for path in _tss_out(tmp_path)]
    assert names and all(_TSS_FILE.match(name) for name in names)
    assert sorted(names) == sorted(row.segment.file for row in outcome.sensors)
