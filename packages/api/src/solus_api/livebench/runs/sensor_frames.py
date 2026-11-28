"""SOLUSDEV-330 P6: a recording's pictures and scans read back, and the scans body (P6 spec 1.11,
1.15; docs/api/bench-runs.md, "The frames route" and "The scans route").

Pure: no database, no artifact store, no asyncio. A converted recording's camera and lidar
segments are laid out as a video segment is (one channel a device, uncompressed chunks, a summary
and a chunk index), so they are read through the one guard the frames route reads video through
(`video_frames.guarded_messages`): nothing here decompresses, and a file the guard refuses is one
`ValueError` naming the refusal only.

Every message is untrusted bytes. A picture (`solus.image`: one codec byte, then the picture) is
answered only when its codec byte is the row's, it starts as its codec's pictures start and it
holds at most `IMAGE_MAX_BYTES`; it is never decoded here (the child re-encoded it). A scan is
answered only when its own count is its length and at most `SCAN_MAX_POINTS`, its angles finite
and no value infinite (NaN is a polar scan's "no return"). Anything else is skipped and counted
(one `sensor_frames.skipped` debug line a read), never raised.

An image unit rides the frames body (`video_frames.frames_body`) with its codec in the first
reserved byte; `read_image_frames_body` reads such a body back (tests only). The scans body:

    SSC1: b"SSC1", flags u8 (bit 0 truncated), kind u8 (1 polar, 2 points), 2 zero bytes; then
          per scan: length u32be (the bytes after it), capture_us i64be, the stored message
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator
from typing import Final, NamedTuple

import numpy as np

from solus_api.livebench.media_units import MEDIA_FLAG_KEY, AccessUnit
from solus_api.livebench.recordings.import_types import IMAGE_MAX_BYTES, SCAN_MAX_POINTS
from solus_api.livebench.recordings.sensor_segments import (
    IMAGE_CODECS,
    IMAGE_MESSAGE_ENCODING,
    POINTS_MESSAGE_ENCODING,
    SCAN_MESSAGE_ENCODING,
)
from solus_api.livebench.runs.video_frames import FRAMES_MAGIC, guarded_messages

logger = logging.getLogger(__name__)

#: a camera row's codec -> the frames body's codec byte (0 is H.264, P5's bodies)
IMAGE_CODEC_BYTES: Final = {codec: byte for byte, codec in IMAGE_CODECS.items()}
#: a lidar row's codec -> the scans body's kind byte
SCAN_KINDS: Final = {SCAN_MESSAGE_ENCODING: 1, POINTS_MESSAGE_ENCODING: 2}
SCANS_MAGIC: Final = b"SSC1"
SCANS_MAX_BYTES: Final = 4 * 1024 * 1024
SCANS_MAX_COUNT: Final = 512
SCANS_MAX_SPAN_MS: Final = 30_000

_SF_STARTS: Final = {1: b"\xff\xd8\xff", 2: b"\x89PNG\r\n\x1a\n"}  # how each codec's pictures start
_SF_ENCODINGS: Final = {kind: encoding for encoding, kind in SCAN_KINDS.items()}
_SF_HEADS: Final = {1: 12, 2: 4}  # bytes before a message's floats; its count ends them
_SF_PER_POINT: Final = {1: 1, 2: 3}  # floats a point
_SF_FLOAT_BYTES: Final = 4
_SF_COUNT_BYTES: Final = 4
_SF_HEADER_BYTES: Final = 8
_SF_LENGTH_BYTES: Final = 4
_SF_CAPTURE_BYTES: Final = 8
_SF_UNIT_HEAD_BYTES: Final = 1 + _SF_CAPTURE_BYTES  # a frames record's flags and capture time
_SF_TRUNCATED: Final = 0x01
_SF_ZEROS: Final = b"\x00\x00"
_SF_NOT_FRAMES: Final = "not an image frames body"
_SF_NOT_SCANS: Final = "not a scans body"
_SF_CUT: Final = "body cut"


class ScanRecord(NamedTuple):
    """One stored scan: its capture time in µs since the epoch and its message (1.11)."""

    capture_us: int
    message: bytes


def _sf_read[T](
    data: bytes,
    device_id: str,
    encoding: str,
    span: tuple[int | None, int | None],
    parse: Callable[[bytes, int], T | None],
) -> Iterator[T]:
    """Each guarded message of the device's `encoding` channel in capture-time order, through
    `parse` (None: skipped and counted); `span` bounds the capture time in µs, both inclusive."""
    start_us, end_us = span
    start_ns = None if start_us is None else max(0, start_us * 1000)
    end_ns = None if end_us is None else max(0, end_us * 1000 + 1)
    read = skipped = 0
    try:
        for message in guarded_messages(data, device_id, encoding, start_ns, end_ns):
            read += 1
            item = parse(message.data, message.log_time // 1000)
            if item is None:
                skipped += 1
                continue
            yield item
    finally:
        if skipped:
            logger.debug("sensor_frames.skipped: device_messages=%d skipped=%d", read, skipped)


# ── pictures ─────────────────────────────────────────────────────────────────────────────────


def _sf_picture(codec: int) -> Callable[[bytes, int], AccessUnit | None]:
    def parse(data: bytes, capture_us: int) -> AccessUnit | None:
        picture = data[1:]
        if data[:1] != bytes([codec]) or len(picture) > IMAGE_MAX_BYTES:
            return None
        if not picture.startswith(_SF_STARTS[codec]):
            return None
        return AccessUnit(key=True, capture_us=capture_us, payload=picture, nal_types=())

    return parse


def iter_image_units(
    data: bytes,
    *,
    device_id: str,
    codec: int,
    start_us: int | None = None,
    end_us: int | None = None,
) -> Iterator[AccessUnit]:
    """The pictures of `device_id`'s camera in one segment as key units (`nal_types` empty), in
    capture-time order; `codec` is the row's codec byte (1 JPEG, 2 PNG). Raises `ValueError` on
    bytes the guard refuses."""
    if codec not in IMAGE_CODECS:
        raise ValueError("not an image codec")
    span = (start_us, end_us)
    return _sf_read(data, device_id, IMAGE_MESSAGE_ENCODING, span, _sf_picture(codec))


def _sf_frames_header(body: bytes) -> tuple[int, bool]:
    header = body[:_SF_HEADER_BYTES]
    if len(header) < _SF_HEADER_BYTES or not header.startswith(FRAMES_MAGIC):
        raise ValueError(_SF_NOT_FRAMES)
    flags, codec = header[4], header[5]
    if flags & ~_SF_TRUNCATED or codec not in IMAGE_CODECS or header[6:] != _SF_ZEROS:
        raise ValueError(_SF_NOT_FRAMES)
    return codec, bool(flags & _SF_TRUNCATED)


def _sf_image_record(body: bytes, at: int) -> tuple[AccessUnit, int]:
    start = at + _SF_LENGTH_BYTES
    length = int.from_bytes(body[at:start], "big")
    end = start + length
    if start > len(body) or length < _SF_UNIT_HEAD_BYTES or end > len(body):
        raise ValueError(_SF_CUT)
    if body[start] != MEDIA_FLAG_KEY or length - _SF_UNIT_HEAD_BYTES > IMAGE_MAX_BYTES:
        raise ValueError(_SF_NOT_FRAMES)
    capture_us = int.from_bytes(body[start + 1 : start + _SF_UNIT_HEAD_BYTES], "big", signed=True)
    payload = body[start + _SF_UNIT_HEAD_BYTES : end]
    return AccessUnit(key=True, capture_us=capture_us, payload=payload, nal_types=()), end


def read_image_frames_body(body: bytes) -> tuple[int, bool, tuple[AccessUnit, ...]]:
    """An image frames body read back: its codec (1 or 2), whether it was truncated, its units.
    `ValueError` for anything else (an H.264 body included). Used by tests, never by a route."""
    codec, truncated = _sf_frames_header(body)
    units: list[AccessUnit] = []
    at = _SF_HEADER_BYTES
    while at < len(body):
        unit, at = _sf_image_record(body, at)
        units.append(unit)
    return codec, truncated, tuple(units)


# ── scans ────────────────────────────────────────────────────────────────────────────────────


def _sf_points(kind: int, message: bytes) -> int | None:
    """The point count a well-formed stored message of `kind` states; None for any other."""
    head = _SF_HEADS[kind]
    if len(message) < head:
        return None
    count = int.from_bytes(message[head - _SF_COUNT_BYTES : head], "little")
    floats = count * _SF_PER_POINT[kind]
    if count > SCAN_MAX_POINTS or len(message) != head + floats * _SF_FLOAT_BYTES:
        return None
    values = np.frombuffer(message, "<f4", count=floats, offset=head)
    if kind == 1:
        angles = np.frombuffer(message, "<f4", count=2)
        ok = bool(np.isfinite(angles).all() and not np.isinf(values).any())
    else:
        ok = bool(np.isfinite(values).all())
    return count if ok else None


def _sf_scan(kind: int) -> Callable[[bytes, int], ScanRecord | None]:
    def parse(data: bytes, capture_us: int) -> ScanRecord | None:
        return ScanRecord(capture_us, data) if _sf_points(kind, data) is not None else None

    return parse


def iter_scans(
    data: bytes,
    *,
    device_id: str,
    kind: int,
    start_us: int | None = None,
    end_us: int | None = None,
) -> Iterator[ScanRecord]:
    """The well-formed scans of `kind` (1 polar, 2 points) of `device_id`'s lidar in one
    segment, in capture-time order. Raises `ValueError` on bytes the guard refuses."""
    if kind not in _SF_ENCODINGS:
        raise ValueError("not a scan kind")
    return _sf_read(data, device_id, _SF_ENCODINGS[kind], (start_us, end_us), _sf_scan(kind))


def scans_at(
    scans: Iterable[ScanRecord], *, from_us: int, to_us: int | None
) -> Iterator[ScanRecord]:
    """`to_us` None: the last scan at or before `from_us` (one, or none). Else every scan from
    `from_us` through `to_us`, both inclusive (none when `to_us` is before it), yielded as read.
    `scans` come in capture-time order; reading stops past the span."""
    end_us = from_us if to_us is None else to_us
    last: ScanRecord | None = None
    for scan in scans:
        if scan.capture_us > end_us:
            break
        if to_us is None:
            last = scan
        elif scan.capture_us >= from_us:
            yield scan
    if last is not None:
        yield last


def _sf_scan_record(scan: ScanRecord) -> bytes:
    body = scan.capture_us.to_bytes(_SF_CAPTURE_BYTES, "big", signed=True) + scan.message
    return len(body).to_bytes(_SF_LENGTH_BYTES, "big") + body


def scans_body(
    scans: Iterable[ScanRecord],
    *,
    kind: int,
    max_bytes: int = SCANS_MAX_BYTES,
    max_scans: int = SCANS_MAX_COUNT,
) -> bytes:
    """The SSC1 body of `scans`. Stops before the scan that would pass `max_bytes` or
    `max_scans` and sets the truncated bit; the first scan is always written. Reads `scans` no
    further than that."""
    records: list[bytes] = []
    size = _SF_HEADER_BYTES
    truncated = False
    for scan in scans:
        record = _sf_scan_record(scan)
        if len(records) >= max_scans or (records and size + len(record) > max_bytes):
            truncated = True
            break
        records.append(record)
        size += len(record)
    flags = _SF_TRUNCATED if truncated else 0
    return b"".join([SCANS_MAGIC, bytes([flags, kind]), _SF_ZEROS, *records])


def _sf_scans_header(body: bytes) -> tuple[int, bool]:
    header = body[:_SF_HEADER_BYTES]
    if len(header) < _SF_HEADER_BYTES or not header.startswith(SCANS_MAGIC):
        raise ValueError(_SF_NOT_SCANS)
    flags, kind = header[4], header[5]
    if flags & ~_SF_TRUNCATED or kind not in _SF_ENCODINGS or header[6:] != _SF_ZEROS:
        raise ValueError(_SF_NOT_SCANS)
    return kind, bool(flags & _SF_TRUNCATED)


def _sf_read_scan(body: bytes, at: int, kind: int) -> tuple[ScanRecord, int]:
    start = at + _SF_LENGTH_BYTES
    length = int.from_bytes(body[at:start], "big")
    end = start + length
    if start > len(body) or length < _SF_CAPTURE_BYTES or end > len(body):
        raise ValueError(_SF_CUT)
    capture_us = int.from_bytes(body[start : start + _SF_CAPTURE_BYTES], "big", signed=True)
    message = body[start + _SF_CAPTURE_BYTES : end]
    if _sf_points(kind, message) is None:
        raise ValueError(_SF_NOT_SCANS)
    return ScanRecord(capture_us, message), end


def read_scans_body(body: bytes) -> tuple[int, bool, tuple[ScanRecord, ...]]:
    """The inverse of `scans_body`: its kind, whether it was truncated, its scans. `ValueError`
    on anything else. Used by tests, never by a route."""
    kind, truncated = _sf_scans_header(body)
    scans: list[ScanRecord] = []
    at = _SF_HEADER_BYTES
    while at < len(body):
        scan, at = _sf_read_scan(body, at, kind)
        scans.append(scan)
    return kind, truncated, tuple(scans)
