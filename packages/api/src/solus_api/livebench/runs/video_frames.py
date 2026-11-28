"""SOLUSDEV-330 P5: a recorded video segment read back, and the frames body (P5 spec 1.5).

Pure: no database, no artifact store, no asyncio. A video segment is one MCAP file as the video
writer lays it out (1.6 V1): one channel a stream, its topic the camera's device id, its message
encoding `VIDEO_MESSAGE_ENCODING`, each message one flags byte and then one Annex-B access unit,
its `log_time` the capture time in ns.

A segment is untrusted bytes: records are bounded (`record_size_limit`), a message that is no
access unit (`media_units.parse_unit`) is skipped and counted, and a file the MCAP reader cannot
walk (a cut footer, garbage) raises one `ValueError` naming only the failure's type. The reader
never decompresses: the video writer stores its chunks uncompressed, so a file with no summary,
no chunk index or any compressed chunk is refused, the same `ValueError`, before a chunk is read
(review A1: a chunk's declared size is the file's word, not a bound). So is a summary whose first
footer is not the file's last, or a reader whose own summary lists other chunk indexes than the
ones checked (review round 2, R13: the reader takes no path the check did not see).

The frames body is what the frames route answers (1.9): `FRAMES_MAGIC`, one flags byte (bit 0:
truncated), three zero bytes; then per unit a 4-byte big-endian length L, one flags byte, the
8-byte big-endian capture time in µs and the payload (L = 9 + the payload's length).
"""

from __future__ import annotations

import io
import logging
from collections.abc import Iterable, Iterator
from typing import Any, Final

from mcap.reader import SeekingReader
from mcap.records import Chunk, ChunkIndex, Footer
from mcap.stream_reader import StreamReader

from solus_api.livebench.media_units import (
    MEDIA_UNIT_VERSION,
    AccessUnit,
    UnitError,
    pack_unit,
    parse_unit,
)
from solus_api.livebench.runs.recording_types import SEGMENT_CHUNK_BYTES

logger = logging.getLogger(__name__)

VIDEO_MESSAGE_ENCODING: Final = "solus.h264-annexb"  # one flags byte, then the Annex-B access unit
FRAMES_MAX_BYTES: Final = 4 * 1024 * 1024
FRAMES_MAGIC: Final = b"SVU1"
FRAMES_MAX_SPAN_MS: Final = 120_000

_VF_RECORD_LIMIT: Final = 4 * SEGMENT_CHUNK_BYTES
_VF_UNREADABLE: Final = "video segment unreadable"
_VF_NOT_A_BODY: Final = "not a frames body"
_VF_CUT: Final = "frames body cut"
_VF_TRUNCATED: Final = 0x01
_VF_RESERVED: Final = b"\x00\x00\x00"
_VF_HEADER_BYTES: Final = len(FRAMES_MAGIC) + 1 + len(_VF_RESERVED)
_VF_LENGTH_BYTES: Final = 4
_VF_UNIT_HEAD_BYTES: Final = 9  # flags (1), capture time (8)
_VF_MAGIC_BYTES: Final = 8
_VF_FOOTER_BYTES: Final = 29 + _VF_MAGIC_BYTES  # the footer record, then the closing magic
_VF_CHUNK_OPCODE: Final = b"\x06"
#: where a chunk record's compression name (a 4-byte length, then the name) starts: after its
#: opcode (1), its length (8), its message start and end times (16), its uncompressed size (8)
#: and its CRC (4)
_VF_COMPRESSION_AT: Final = 37
_VF_NO_COMPRESSION: Final = b"\x00\x00\x00\x00"  # the empty name: stored as it is
#: a plain chunk record's fixed fields: up to its compression name (empty), then the 8-byte
#: length of its records; the records follow
_VF_RECORDS_AT: Final = _VF_COMPRESSION_AT + len(_VF_NO_COMPRESSION) + 8


class _VfRefusedError(Exception):
    """A segment refused before any chunk is opened; its message is the reason."""


def _vf_records(stream: io.BytesIO, at: int) -> Iterator[Any]:
    """The records from `at` as they are stored: a chunk is never opened (`emit_chunks`)."""
    stream.seek(at)
    reader = StreamReader(
        stream, skip_magic=True, emit_chunks=True, record_size_limit=_VF_RECORD_LIMIT
    )
    records: Iterator[Any] = reader.records
    return records


def _vf_closing_footer(footer: Footer, end: int, size: int) -> None:
    """`_VfRefusedError` unless the summary's first footer (`footer`, its record ending at `end`)
    is the file's own last footer: the MCAP reader ends its summary at the first footer it meets,
    and reads no summary at all (a linear read, every chunk opened) when that footer's
    `summary_start` is 0 (review round 2, R13)."""
    if footer.summary_start == 0:
        raise _VfRefusedError("no summary")
    if end != size - _VF_MAGIC_BYTES:
        raise _VfRefusedError("a record after the summary's footer")


def _vf_agreed(reader: SeekingReader, indexes: list[Any]) -> None:
    """`_VfRefusedError` unless the reader's own summary lists exactly the chunk indexes the
    guard validated (the same offsets, no compression), so the reader takes no path the guard
    did not check (review round 2, R13)."""
    summary = reader.get_summary()
    guarded = [(index.chunk_start_offset, "") for index in indexes]
    listed = None if summary is None else summary.chunk_indexes
    if listed is None or [(i.chunk_start_offset, i.compression) for i in listed] != guarded:
        raise _VfRefusedError("the reader's summary is not the guarded one")


def _vf_spans(indexes: list[Any], summary_start: int) -> None:
    """`_VfRefusedError` unless the chunks `indexes` name lie inside the data section (after the
    magic, ending at or before `summary_start`), one index a chunk and no two overlapping: the
    reader opens a chunk once per index and holds what it read before its first unit (review
    round 3, T10)."""
    previous, end = -1, _VF_MAGIC_BYTES
    for index in sorted(indexes, key=lambda i: (i.chunk_start_offset, i.chunk_length)):
        at = index.chunk_start_offset
        if at < _VF_MAGIC_BYTES or at + index.chunk_length > summary_start:
            raise _VfRefusedError("a chunk outside the data section")
        if at < end:
            raise _VfRefusedError(
                "a chunk listed twice" if at == previous else "chunks that overlap"
            )
        previous, end = at, at + index.chunk_length


def _vf_chunk_indexes(data: bytes) -> list[Any]:
    """The summary's chunk indexes, read as the MCAP reader reads its summary (from the
    footer's `summary_start` to the next footer) but with no chunk opened. `_VfRefusedError` for no
    summary, a chunk inside the summary or no chunk index: the reader would open such chunks;
    and for more indexes than the data section holds chunks, or chunks out of it (`_vf_spans`)."""
    stream = io.BytesIO(data)
    footer = next(_vf_records(stream, len(data) - _VF_FOOTER_BYTES))
    if not isinstance(footer, Footer) or footer.summary_start == 0:
        raise _VfRefusedError("no summary")
    holds = max(0, footer.summary_start - _VF_MAGIC_BYTES) // _VF_RECORDS_AT
    indexes: list[Any] = []
    for record in _vf_records(stream, footer.summary_start):
        if isinstance(record, Chunk):
            raise _VfRefusedError("a chunk in the summary")
        if isinstance(record, Footer):
            _vf_closing_footer(record, stream.tell(), len(data))
            break
        if isinstance(record, ChunkIndex):
            indexes.append(record)
        if len(indexes) > holds:
            raise _VfRefusedError("too many chunk indexes")
    if not indexes:
        raise _VfRefusedError("no chunk index")
    _vf_spans(indexes, footer.summary_start)
    return indexes


def _vf_plain(data: bytes, index: Any) -> None:
    """`_VfRefusedError` unless the chunk `index` names is stored uncompressed, by the index and by
    the chunk record itself (what the reader decompresses by), and its records end where the
    index's span ends (the reader reads a chunk by its records' own length, review round 3)."""
    at = index.chunk_start_offset
    head = data[at : at + _VF_RECORDS_AT]
    plain = head[:1] == _VF_CHUNK_OPCODE
    plain = plain and head[_VF_COMPRESSION_AT : _VF_RECORDS_AT - 8] == _VF_NO_COMPRESSION
    if index.compression or not plain:
        raise _VfRefusedError("a compressed chunk")
    if int.from_bytes(head[_VF_RECORDS_AT - 8 :], "little") != index.chunk_length - _VF_RECORDS_AT:
        raise _VfRefusedError("a chunk unlike its index")


def _vf_messages(
    data: bytes, device_id: str, start_ns: int | None, end_ns: int | None
) -> Iterator[Any]:
    """The video messages of `device_id`'s channel in log-time order (`guarded_messages`)."""
    return guarded_messages(data, device_id, VIDEO_MESSAGE_ENCODING, start_ns, end_ns)


def guarded_messages(
    data: bytes, device_id: str, encoding: str, start_ns: int | None, end_ns: int | None
) -> Iterator[Any]:
    """The messages of `device_id`'s channel of `encoding` in log-time order (P6: a recording's
    pictures and scans share the guard). A file with no chunk
    index, or whose indexed chunks (the only ones the reader reads) are not all stored
    uncompressed, is refused before any chunk is read (review A1: a chunk's declared size is
    not trusted). Any failure becomes one
    `ValueError` that names the refusal, or the reader failure's type, only."""
    try:
        indexes = _vf_chunk_indexes(data)
        for index in indexes:
            _vf_plain(data, index)
        reader = SeekingReader(io.BytesIO(data), record_size_limit=_VF_RECORD_LIMIT)
        _vf_agreed(reader, indexes)
        messages = reader.iter_messages(
            topics=[device_id], start_time=start_ns, end_time=end_ns, log_time_order=True
        )
        for _schema, channel, message in messages:
            if channel.topic == device_id and channel.message_encoding == encoding:
                yield message
    except _VfRefusedError as exc:
        raise ValueError(f"{_VF_UNREADABLE}: {exc}") from None
    except Exception as exc:  # the MCAP reader raises many unrelated types on hostile bytes
        raise ValueError(f"{_VF_UNREADABLE}: {type(exc).__name__}") from None


def _vf_unit(data: bytes, capture_us: int) -> AccessUnit | None:
    """One stored message (a flags byte, then the payload) as an access unit; None when it is
    none. The media socket's own checks judge it (`parse_unit`)."""
    head = bytes([MEDIA_UNIT_VERSION]) + data[:1] + capture_us.to_bytes(8, "big", signed=True)
    try:
        return parse_unit(head + data[1:])
    except UnitError:
        return None


def iter_video_units(
    data: bytes, *, device_id: str, start_us: int | None = None, end_us: int | None = None
) -> Iterator[AccessUnit]:
    """The access units of `device_id`'s video channel in one segment, in capture-time order;
    `start_us` and `end_us` bound the capture time, both inclusive. Every other channel (another
    device's, a telemetry channel of the same topic) is left out. A message that does not parse
    is skipped and counted (one `video_frames.skipped` debug line a call). Raises `ValueError`
    on bytes that are no readable MCAP."""
    start_ns = None if start_us is None else max(0, start_us * 1000)
    end_ns = None if end_us is None else max(0, end_us * 1000 + 1)
    read = skipped = 0
    try:
        for message in _vf_messages(data, device_id, start_ns, end_ns):
            read += 1
            unit = _vf_unit(message.data, message.log_time // 1000)
            if unit is None:
                skipped += 1
                continue
            yield unit
    finally:
        if skipped:
            logger.debug("video_frames.skipped: device_messages=%d skipped=%d", read, skipped)


def units_from(units: Iterable[AccessUnit], *, from_us: int, to_us: int | None) -> list[AccessUnit]:
    """`to_us` None: the last key unit at or before `from_us` (one unit, or none). Else every
    unit from the last key unit at or before `from_us` through `to_us`; when no key unit lies at
    or before `from_us`, from the first key unit after it (a run's first segment starts a little
    after the run: review A1, entry 38). None when the span holds no key unit, or when `to_us`
    is before `from_us`. `units` come in capture-time order; reading stops past the span."""
    end_us = from_us if to_us is None else to_us
    if end_us < from_us:
        return []
    picked: list[AccessUnit] = []
    for unit in units:
        if unit.capture_us > end_us:
            break
        if unit.key and (unit.capture_us <= from_us or (not picked and to_us is not None)):
            picked = [unit]
        elif picked and to_us is not None:
            picked.append(unit)
    return picked


def _vf_record(unit: AccessUnit) -> bytes:
    """One unit of the frames body: its length, then its flags, capture time and payload."""
    body = pack_unit(unit)[1:]
    return len(body).to_bytes(_VF_LENGTH_BYTES, "big") + body


def frames_body(
    units: Iterable[AccessUnit], *, max_bytes: int = FRAMES_MAX_BYTES, codec: int = 0
) -> bytes:
    """The frames body of `units`. Stops before the unit that would pass `max_bytes` and sets
    the truncated bit; the first unit is always written. Reads `units` no further than that.
    `codec` is the first reserved byte (P6: 0 H.264, 1 JPEG, 2 PNG; 0 keeps every P5 body)."""
    records: list[bytes] = []
    size = _VF_HEADER_BYTES
    truncated = False
    for unit in units:
        record = _vf_record(unit)
        if records and size + len(record) > max_bytes:
            truncated = True
            break
        records.append(record)
        size += len(record)
    flags = bytes([_VF_TRUNCATED if truncated else 0])
    reserved = bytes([codec]) + _VF_RESERVED[1:]
    return b"".join([FRAMES_MAGIC, flags, reserved, *records])


def _vf_header(body: bytes) -> bool:
    """Whether a frames body's header says truncated; `ValueError` when it is no header."""
    header = body[:_VF_HEADER_BYTES]
    if len(header) < _VF_HEADER_BYTES or not header.startswith(FRAMES_MAGIC):
        raise ValueError(_VF_NOT_A_BODY)
    flags = header[len(FRAMES_MAGIC)]
    if flags & ~_VF_TRUNCATED or not header.endswith(_VF_RESERVED):
        raise ValueError(_VF_NOT_A_BODY)
    return bool(flags & _VF_TRUNCATED)


def _vf_read_record(body: bytes, at: int) -> tuple[AccessUnit, int]:
    """The unit whose record starts at `at`, and where the next record starts."""
    start = at + _VF_LENGTH_BYTES
    length = int.from_bytes(body[at:start], "big")
    end = start + length
    if start > len(body) or length < _VF_UNIT_HEAD_BYTES or end > len(body):
        raise ValueError(_VF_CUT)
    return parse_unit(bytes([MEDIA_UNIT_VERSION]) + body[start:end]), end


def read_frames_body(body: bytes) -> tuple[bool, tuple[AccessUnit, ...]]:
    """The inverse of `frames_body`: whether it was truncated, and its units. Raises
    `ValueError` (a `UnitError` for a record that is no access unit) on anything else."""
    truncated = _vf_header(body)
    units: list[AccessUnit] = []
    at = _VF_HEADER_BYTES
    while at < len(body):
        unit, at = _vf_read_record(body, at)
        units.append(unit)
    return truncated, tuple(units)
