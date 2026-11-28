"""SOLUSDEV-330 P6-16: a recording's pictures and scans read back, and their bodies (P6 spec
1.11, 1.15).

Segments are written with the MCAP writer as the child lays them out (uncompressed chunks, one
channel a device, a summary and a chunk index): `test_video_frames._tvf_segment`. A picture is
one codec byte then its bytes (`solus.image`); a scan is 1.11's little-endian layout. Every
message is untrusted: a malformed one is skipped and counted, never raised. No database.
"""

from __future__ import annotations

import logging
import math
import struct
from collections.abc import Iterator

import pytest
from mcap.writer import CompressionType
from solus_api.livebench.media_units import AccessUnit
from solus_api.livebench.recordings.import_types import IMAGE_MAX_BYTES, SCAN_MAX_POINTS
from solus_api.livebench.recordings.sensor_segments import (
    IMAGE_MESSAGE_ENCODING,
    POINTS_MESSAGE_ENCODING,
    SCAN_MESSAGE_ENCODING,
)
from solus_api.livebench.runs.sensor_frames import (
    IMAGE_CODEC_BYTES,
    SCAN_KINDS,
    SCANS_MAGIC,
    SCANS_MAX_BYTES,
    SCANS_MAX_COUNT,
    SCANS_MAX_SPAN_MS,
    ScanRecord,
    iter_image_units,
    iter_scans,
    read_image_frames_body,
    read_scans_body,
    scans_at,
    scans_body,
)
from solus_api.livebench.runs.video_frames import frames_body, read_frames_body
from test_video_frames import Message, _tvf_segment, _tvf_unit
from test_video_frames import decompressed as decompressed

_TSF_CAMERA = "/camera/image_raw"
_TSF_LIDAR = "/scan"
_TSF_T0_US = 1_763_715_600_000_000
_TSF_STEP_US = 100_000
_TSF_JPEG = b"\xff\xd8\xff\xe0"
_TSF_PNG = b"\x89PNG\r\n\x1a\n"
#: `frames_body([_tvf_unit(0), _tvf_unit(1)])` as HEAD (d8e0597a) wrote it, before the codec byte
_TSF_H264_BODY = bytes.fromhex(
    "53565531000000000000001c010006441709d2a400000000016742e01f0000000168ce000001658800000010"
    "000006441709d3a86b00000001419a24"
)


def _tsf_at(index: int) -> int:
    return _TSF_T0_US + index * _TSF_STEP_US


def _tsf_picture(index: int, *, codec: int = 1, size: int = 16) -> bytes:
    magic = _TSF_JPEG if codec == 1 else _TSF_PNG
    return magic + bytes([index % 256]) * max(0, size - len(magic))


def _tsf_image(data: bytes, index: int, device: str = _TSF_CAMERA) -> Message:
    return (device, IMAGE_MESSAGE_ENCODING, data, _tsf_at(index) * 1000)


def _tsf_unit(index: int, *, codec: int = 1, size: int = 16) -> AccessUnit:
    picture = _tsf_picture(index, codec=codec, size=size)
    return AccessUnit(key=True, capture_us=_tsf_at(index), payload=picture, nal_types=())


def _tsf_polar(count: int = 4, *, angle: float = -1.5, declared: int | None = None) -> bytes:
    stated = count if declared is None else declared
    ranges = struct.pack(f"<{count}f", *([2.0] * count))
    return struct.pack("<ffI", angle, 0.01, stated) + ranges


def _tsf_points(count: int = 2, *, declared: int | None = None) -> bytes:
    stated = count if declared is None else declared
    return struct.pack("<I", stated) + struct.pack(f"<{3 * count}f", *([0.5] * 3 * count))


def _tsf_scan(data: bytes, index: int, encoding: str = SCAN_MESSAGE_ENCODING) -> Message:
    return (_TSF_LIDAR, encoding, data, _tsf_at(index) * 1000)


def _tsf_records(*messages: bytes) -> tuple[ScanRecord, ...]:
    return tuple(ScanRecord(_tsf_at(n), message) for n, message in enumerate(messages))


def test_the_constants_are_the_frozen_shapes() -> None:
    assert IMAGE_CODEC_BYTES == {"image/jpeg": 1, "image/png": 2}
    assert SCAN_KINDS == {"solus.scan": 1, "solus.points": 2}
    assert SCANS_MAGIC == b"SSC1"
    assert (SCANS_MAX_BYTES, SCANS_MAX_COUNT, SCANS_MAX_SPAN_MS) == (4 * 1024 * 1024, 512, 30_000)


# ── pictures ─────────────────────────────────────────────────────────────────────────────────


def test_image_units_read_back_with_their_codec_key_true_and_no_nal_types() -> None:
    written = [_tsf_image(b"\x01" + _tsf_picture(n), n) for n in reversed(range(3))]
    units = list(iter_image_units(_tvf_segment(written), device_id=_TSF_CAMERA, codec=1))
    assert units == [_tsf_unit(n) for n in range(3)]
    assert all(unit.key and unit.nal_types == () for unit in units)


def test_image_units_are_bounded_by_capture_time_inclusively() -> None:
    data = _tvf_segment([_tsf_image(b"\x02" + _tsf_picture(n, codec=2), n) for n in range(6)])
    units = iter_image_units(
        data, device_id=_TSF_CAMERA, codec=2, start_us=_tsf_at(1), end_us=_tsf_at(3)
    )
    assert [unit.capture_us for unit in units] == [_tsf_at(1), _tsf_at(2), _tsf_at(3)]


def test_a_message_that_is_no_picture_of_the_row_s_codec_is_skipped_and_counted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bad = [
        b"\x02" + _tsf_picture(1, codec=2),  # another codec than the row's
        b"\x01",  # no picture
        b"\x01" + b"GIF89a" + b"\x00" * 10,  # no JPEG
        b"\x01" + _tsf_picture(4, size=IMAGE_MAX_BYTES + 1),  # past the bound
    ]
    good = [b"\x01" + _tsf_picture(0), b"\x01" + _tsf_picture(5)]
    messages = [_tsf_image(good[0], 0)] + [_tsf_image(data, n + 1) for n, data in enumerate(bad)]
    data = _tvf_segment([*messages, _tsf_image(good[1], 5)])
    with caplog.at_level(logging.DEBUG, logger="solus_api.livebench.runs.sensor_frames"):
        units = list(iter_image_units(data, device_id=_TSF_CAMERA, codec=1))
    assert [unit.capture_us for unit in units] == [_tsf_at(0), _tsf_at(5)]
    assert any("skipped=4" in record.getMessage() for record in caplog.records)


def test_another_device_s_pictures_and_video_channels_are_left_out() -> None:
    mine = _tsf_image(b"\x01" + _tsf_picture(0), 0)
    other = _tsf_image(b"\x01" + _tsf_picture(1), 1, device="/camera/other")
    video = (_TSF_CAMERA, "solus.h264-annexb", b"\x01" + _tsf_picture(2), _tsf_at(2) * 1000)
    data = _tvf_segment([mine, other, video])
    assert list(iter_image_units(data, device_id=_TSF_CAMERA, codec=1)) == [_tsf_unit(0)]


def test_an_image_segment_with_a_compressed_chunk_is_refused_by_the_shared_guard(
    decompressed: list[str],
) -> None:
    messages = [_tsf_image(b"\x01" + _tsf_picture(n), n) for n in range(3)]
    data = _tvf_segment(messages, compression=CompressionType.ZSTD)
    with pytest.raises(ValueError, match="a compressed chunk"):
        list(iter_image_units(data, device_id=_TSF_CAMERA, codec=1))
    assert decompressed == []


def test_garbage_is_one_value_error_naming_no_byte() -> None:
    with pytest.raises(ValueError) as refused:
        list(iter_image_units(b"\x89MCAP0\r\n" + b"\x41" * 64, device_id=_TSF_CAMERA, codec=1))
    assert "AAAA" not in str(refused.value)


# ── the frames body's codec byte ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("codec", [1, 2])
def test_an_image_frames_body_round_trips_with_its_codec(codec: int) -> None:
    units = tuple(_tsf_unit(n, codec=codec) for n in range(4))
    body = frames_body(units, codec=codec)
    assert body[4:8] == bytes([0, codec, 0, 0])
    assert read_image_frames_body(body) == (codec, False, units)


def test_an_image_frames_body_cut_at_its_bound_says_truncated() -> None:
    units = tuple(_tsf_unit(n, size=1000) for n in range(10))
    codec, truncated, read = read_image_frames_body(frames_body(units, max_bytes=3200, codec=1))
    assert (codec, truncated, read) == (1, True, units[:3])


def test_an_h264_frames_body_is_byte_for_byte_what_it_was() -> None:
    units = [_tvf_unit(0), _tvf_unit(1)]
    assert frames_body(units) == _TSF_H264_BODY
    assert frames_body(units, codec=0) == _TSF_H264_BODY
    assert read_frames_body(_TSF_H264_BODY) == (False, tuple(units))


def test_read_frames_body_refuses_an_image_body() -> None:
    with pytest.raises(ValueError):
        read_frames_body(frames_body([_tsf_unit(0)], codec=1))


@pytest.mark.parametrize("codec", [0, 3])
def test_read_image_frames_body_refuses_a_codec_it_does_not_read(codec: int) -> None:
    body = bytearray(frames_body([_tsf_unit(0)], codec=1))
    body[5] = codec
    with pytest.raises(ValueError):
        read_image_frames_body(bytes(body))


def test_read_image_frames_body_refuses_the_h264_body() -> None:
    with pytest.raises(ValueError):
        read_image_frames_body(_TSF_H264_BODY)


@pytest.mark.parametrize("flaw", ["no key bit", "cut", "too large", "a reserved byte"])
def test_read_image_frames_body_refuses_a_record_it_cannot_read(flaw: str) -> None:
    size = IMAGE_MAX_BYTES + 1 if flaw == "too large" else 16
    body = bytearray(frames_body([_tsf_unit(0, size=size)], max_bytes=2 * size, codec=1))
    if flaw == "no key bit":
        body[12] = 0
    elif flaw == "a reserved byte":
        body[7] = 1
    cut = bytes(body[:-1]) if flaw == "cut" else bytes(body)
    with pytest.raises(ValueError):
        read_image_frames_body(cut)


# ── scans ────────────────────────────────────────────────────────────────────────────────────


def test_scan_and_points_messages_parse_in_capture_time_order() -> None:
    polar = [_tsf_scan(_tsf_polar(n + 1), n) for n in reversed(range(3))]
    points = _tsf_scan(_tsf_points(2), 5, POINTS_MESSAGE_ENCODING)
    data = _tvf_segment([*polar, points])
    read = list(iter_scans(data, device_id=_TSF_LIDAR, kind=1))
    assert read == list(_tsf_records(_tsf_polar(1), _tsf_polar(2), _tsf_polar(3)))
    clouds = list(iter_scans(data, device_id=_TSF_LIDAR, kind=2))
    assert clouds == [ScanRecord(_tsf_at(5), _tsf_points(2))]


_TSF_MALFORMED: dict[str, tuple[int, bytes]] = {
    "a count past the bytes": (1, _tsf_polar(4, declared=5)),
    "a count short of the bytes": (1, _tsf_polar(4, declared=3)),
    "a NaN angle": (1, _tsf_polar(4, angle=math.nan)),
    "an infinite angle": (1, _tsf_polar(4, angle=math.inf)),
    "a scan of 65,537 ranges": (1, _tsf_polar(SCAN_MAX_POINTS + 1)),
    "no head": (1, b"\x00" * 11),
    "a cloud count past the bytes": (2, _tsf_points(2, declared=3)),
    "a cloud of 65,537 points": (2, _tsf_points(SCAN_MAX_POINTS + 1)),
    "a cloud with a stray byte": (2, _tsf_points(2) + b"\x00"),
}


@pytest.mark.parametrize("flaw", sorted(_TSF_MALFORMED))
def test_every_malformed_scan_is_skipped_and_counted_never_raised(
    flaw: str, caplog: pytest.LogCaptureFixture
) -> None:
    kind, bad = _TSF_MALFORMED[flaw]
    encoding = SCAN_MESSAGE_ENCODING if kind == 1 else POINTS_MESSAGE_ENCODING
    good = _tsf_polar(2) if kind == 1 else _tsf_points(2)
    data = _tvf_segment([_tsf_scan(good, 0, encoding), _tsf_scan(bad, 1, encoding)])
    with caplog.at_level(logging.DEBUG, logger="solus_api.livebench.runs.sensor_frames"):
        read = list(iter_scans(data, device_id=_TSF_LIDAR, kind=kind))
    assert read == [ScanRecord(_tsf_at(0), good)]
    assert any("skipped=1" in record.getMessage() for record in caplog.records)


def test_the_largest_scan_and_cloud_parse() -> None:
    polar, cloud = _tsf_polar(SCAN_MAX_POINTS), _tsf_points(SCAN_MAX_POINTS)
    for kind, encoding, message in ((1, SCAN_MESSAGE_ENCODING, polar), (2, "solus.points", cloud)):
        data = _tvf_segment([_tsf_scan(message, 0, encoding)])
        assert list(iter_scans(data, device_id=_TSF_LIDAR, kind=kind)) == [
            ScanRecord(_tsf_at(0), message)
        ]


def test_a_scan_segment_with_a_compressed_chunk_is_refused(decompressed: list[str]) -> None:
    data = _tvf_segment([_tsf_scan(_tsf_polar(2), 0)], compression=CompressionType.ZSTD)
    with pytest.raises(ValueError):
        list(iter_scans(data, device_id=_TSF_LIDAR, kind=1))
    assert decompressed == []


def test_scans_at_answers_the_one_scan_at_or_before_from_or_a_span() -> None:
    records = _tsf_records(*(_tsf_polar(1) for _ in range(5)))
    at = [record.capture_us for record in records]
    assert list(scans_at(records, from_us=at[2] + 1, to_us=None)) == [records[2]]
    assert list(scans_at(records, from_us=at[0] - 1, to_us=None)) == []
    assert list(scans_at(records, from_us=at[1], to_us=at[3])) == list(records[1:4])
    assert list(scans_at(records, from_us=at[3], to_us=at[1])) == []


def test_scans_at_reads_a_span_lazily_and_stops_past_it() -> None:
    records = _tsf_records(*(_tsf_polar(1) for _ in range(5)))
    read: list[int] = []

    def fed() -> Iterator[ScanRecord]:
        for record in records:
            read.append(record.capture_us)
            yield record

    span = scans_at(fed(), from_us=records[0].capture_us, to_us=records[1].capture_us)
    assert next(span) == records[0] and read == [records[0].capture_us]
    assert list(span) == [records[1]] and len(read) == 3


# ── the SSC1 body ────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", [1, 2])
def test_an_ssc1_body_round_trips(kind: int) -> None:
    message = _tsf_polar(3) if kind == 1 else _tsf_points(3)
    records = _tsf_records(message, message)
    body = scans_body(records, kind=kind)
    assert body[:8] == SCANS_MAGIC + bytes([0, kind, 0, 0])
    length = 8 + len(message)
    assert body[8:12] == length.to_bytes(4, "big")
    assert read_scans_body(body) == (kind, False, records)


def test_an_ssc1_body_is_cut_at_512_scans_with_truncated() -> None:
    records = _tsf_records(*(_tsf_polar(1) for _ in range(SCANS_MAX_COUNT + 3)))
    kind, truncated, read = read_scans_body(scans_body(records, kind=1))
    assert (kind, truncated, read) == (1, True, records[:SCANS_MAX_COUNT])


def test_an_ssc1_body_is_cut_at_4_mib_with_truncated() -> None:
    records = _tsf_records(*(_tsf_polar(SCAN_MAX_POINTS) for _ in range(20)))
    body = scans_body(records, kind=1)
    _, truncated, read = read_scans_body(body)
    assert truncated and 0 < len(read) < 20 and len(body) <= SCANS_MAX_BYTES
    assert read == records[: len(read)]


def test_an_empty_ssc1_body_is_its_header() -> None:
    assert scans_body([], kind=2) == SCANS_MAGIC + b"\x00\x02\x00\x00"
    assert read_scans_body(SCANS_MAGIC + b"\x00\x02\x00\x00") == (2, False, ())


@pytest.mark.parametrize("flaw", ["magic", "kind", "flags", "cut", "message"])
def test_read_scans_body_refuses_a_body_it_cannot_read(flaw: str) -> None:
    body = bytearray(scans_body(_tsf_records(_tsf_polar(2)), kind=1))
    if flaw == "magic":
        body[0] = 0
    elif flaw == "kind":
        body[5] = 3
    elif flaw == "flags":
        body[4] = 2
    elif flaw == "message":
        body[28] = 9  # the scan's own count
    cut = bytes(body[:-1]) if flaw == "cut" else bytes(body)
    with pytest.raises(ValueError):
        read_scans_body(cut)
