"""SOLUSDEV-330 P6: a bounded MCAP reader (P6 spec 1.8).

An untrusted file, opened read-only and checked from both ends inward (magic, footer, header,
summary, chunk indexes); then every message is read chunk by chunk in file order under the bounds
of `import_types` 1.2. Channels, schemas, metadata and message bytes are handed on as stored.
A refusal is a `McapRefused` of fixed words, never a byte of the file; any other failure on
hostile bytes is `unreadable`. The frames guard's structure checks (`video_frames._vf_spans`,
`_vf_closing_footer`) are re-stated. Each record is read whole under a length bound, through a
buffer whose short read raises; a compression name is read from the chunk's own bytes (the
library takes an unknown one as none); a declared size is checked before any allocation; zstd is
inflated by a stream reader capped at the declared size plus one. Every `StreamReader` here has
`emit_chunks=True` (the default inflates any chunk whole at its declared size); the library's
own message iterator is never used.
"""

from __future__ import annotations

import io
import logging
import os
import struct
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Final

import zstandard
from mcap.opcode import Opcode
from mcap.records import (
    Channel,
    ChunkIndex,
    Footer,
    Header,
    Message,
    Metadata,
    MetadataIndex,
    Schema,
    Statistics,
)
from mcap.stream_reader import StreamReader

from solus_api.livebench.recordings import import_types

logger = logging.getLogger(__name__)

_BM_MAGIC: Final = import_types.MCAP_MAGIC
_BM_HEAD_BYTES: Final = 9  # a record's opcode (1) and length (8)
_BM_FOOTER_LENGTH: Final = 20  # summary start (8), summary offset start (8), CRC (4)
_BM_FOOTER_BYTES: Final = _BM_HEAD_BYTES + _BM_FOOTER_LENGTH + len(_BM_MAGIC)
_BM_SUMMARY_LIMIT: Final = import_types.MAX_SCHEMA_TEXT_BYTES + 4096
_BM_INNER_LIMIT: Final = import_types.MAX_MESSAGE_BYTES + 64
#: a chunk record's fields before its compression name: message start and end times (16), the
#: uncompressed size (8), the uncompressed CRC (4), the name's length (4)
_BM_CHUNK_FIXED: Final = 32
_BM_CHUNK_MIN: Final = _BM_HEAD_BYTES + _BM_CHUNK_FIXED + 8  # an empty name, then the data length
_BM_COMPRESSIONS: Final = frozenset({"", "zstd"})
_BM_WINDOW_BYTES: Final = import_types.MAX_CHUNK_UNCOMPRESSED_BYTES  # a zstd frame's window
_BM_METADATA_INDEXES: Final = 1024
_BM_KNOWN: Final = frozenset(int(opcode) for opcode in Opcode)
#: a chunk in the summary would be opened by the library; a footer there means the summary does
#: not end at the file's own last footer
_BM_NOT_IN_SUMMARY: Final = frozenset({Opcode.CHUNK, Opcode.MESSAGE, Opcode.FOOTER})


class McapRefused(Exception):  # noqa: N818 — name fixed by the P6 spec 1.8 (a refusal, not a bug)
    """A file refused. Its words are fixed: a reason, and the bound for `limit_exceeded`."""

    def __init__(
        self, reason: import_types.ImportReason, limit: import_types.ImportLimit | None = None
    ) -> None:
        super().__init__(reason if limit is None else f"{reason}:{limit}")
        self.reason: import_types.ImportReason = reason
        self.limit: import_types.ImportLimit | None = limit


@dataclass(frozen=True)
class McapChannel:
    id: int
    topic: str
    message_encoding: str
    schema_id: int
    metadata_keys: tuple[str, ...]


@dataclass(frozen=True)
class McapSchema:
    id: int
    name: str
    encoding: str
    data: bytes


@dataclass(frozen=True)
class McapMessage:
    channel_id: int
    log_time: int
    publish_time: int
    data: bytes


@dataclass(frozen=True)
class _BmLayout:
    """Where the checked parts of a file lie: what `messages` and `metadata` read again."""

    data_start: int
    summary_start: int
    chunks: tuple[ChunkIndex, ...]
    metadata: tuple[MetadataIndex, ...]


class _BmExact(io.BytesIO):
    """A buffer whose every read answers exactly the bytes it asks for, or raises."""

    def read(self, size: int | None = -1, /) -> bytes:
        data = super().read(size)
        if size is not None and size >= 0 and len(data) != size:
            raise EOFError("short read")
        return data


def _bm_need(ok: bool, limit: import_types.ImportLimit | None = None) -> None:
    """`McapRefused` unless `ok`: `limit_exceeded` when a `limit` is named, else `unreadable`."""
    if not ok:
        raise McapRefused("unreadable") if limit is None else McapRefused("limit_exceeded", limit)


@contextmanager
def _bm_guarded() -> Iterator[None]:
    """Any failure but a refusal becomes `unreadable`, logged by its type only."""
    try:
        yield
    except McapRefused:
        raise
    except Exception as exc:  # the library raises many unrelated types on hostile bytes
        logger.info("recording file unreadable: error=%s", type(exc).__name__)
        raise McapRefused("unreadable") from None


def _bm_read_at(f: IO[bytes], at: int, size: int) -> bytes:
    f.seek(at)
    data = f.read(size)
    _bm_need(len(data) == size)
    return data


def _bm_parse(head: bytes, body: bytes) -> Any:
    """One record of a known opcode, parsed by the library from its own bytes only."""
    stream = _BmExact(head + body)
    reader = StreamReader(stream, skip_magic=True, emit_chunks=True, record_size_limit=len(body))
    return next(iter(reader.records))


def _bm_record_at(f: IO[bytes], at: int, length: int) -> Any:
    return _bm_parse(
        _bm_read_at(f, at, _BM_HEAD_BYTES), _bm_read_at(f, at + _BM_HEAD_BYTES, length)
    )


def _bm_heads(f: IO[bytes], start: int, end: int) -> Iterator[tuple[int, int, int]]:
    """(offset, opcode, length) of each record from `start` to exactly `end`; only heads read."""
    at = start
    while at < end:
        _bm_need(at + _BM_HEAD_BYTES <= end)
        opcode, length = struct.unpack("<BQ", _bm_read_at(f, at, _BM_HEAD_BYTES))
        stop = at + _BM_HEAD_BYTES + length
        _bm_need(stop <= end)
        yield at, opcode, length
        at = stop


def _bm_footer(f: IO[bytes], size: int) -> Footer:
    """The footer before the closing magic, after both magics are checked."""
    _bm_need(size >= len(_BM_MAGIC) + _BM_FOOTER_BYTES)
    _bm_need(_bm_read_at(f, 0, len(_BM_MAGIC)) == _BM_MAGIC)
    _bm_need(_bm_read_at(f, size - len(_BM_MAGIC), len(_BM_MAGIC)) == _BM_MAGIC)
    at = size - _BM_FOOTER_BYTES
    opcode, length = struct.unpack("<BQ", _bm_read_at(f, at, _BM_HEAD_BYTES))
    _bm_need(opcode == Opcode.FOOTER and length == _BM_FOOTER_LENGTH)
    footer = _bm_record_at(f, at, _BM_FOOTER_LENGTH)
    _bm_need(isinstance(footer, Footer) and footer.summary_start != 0)
    return footer


def _bm_header(f: IO[bytes]) -> tuple[Header, int]:
    """The header record right after the opening magic, and where the data section starts."""
    at = len(_BM_MAGIC)
    opcode, length = struct.unpack("<BQ", _bm_read_at(f, at, _BM_HEAD_BYTES))
    _bm_need(opcode == Opcode.HEADER and length <= _BM_SUMMARY_LIMIT)
    header = _bm_record_at(f, at, length)
    _bm_need(isinstance(header, Header))
    return header, at + _BM_HEAD_BYTES + length


class _BmSummaryParts:
    """What a summary lists, gathered record by record under the bounds of 1.2."""

    def __init__(self) -> None:
        self.channels: dict[int, McapChannel] = {}
        self.schemas: dict[int, McapSchema] = {}
        self.chunks: list[ChunkIndex] = []
        self.metadata: list[MetadataIndex] = []
        self.messages = 0

    def add(self, record: Any) -> None:
        if isinstance(record, Schema):
            self._schema(record)
        elif isinstance(record, Channel):
            self._channel(record)
        elif isinstance(record, ChunkIndex):
            _bm_need(len(self.chunks) < import_types.MAX_CHUNKS, "chunks")
            self.chunks.append(record)
        elif isinstance(record, MetadataIndex):
            _bm_need(len(self.metadata) < _BM_METADATA_INDEXES, "metadata")
            self.metadata.append(record)
        elif isinstance(record, Statistics):
            self.messages = record.message_count

    def _schema(self, record: Schema) -> None:
        _bm_need(len(record.data) <= import_types.MAX_SCHEMA_TEXT_BYTES, "schema_text")
        _bm_need(record.id != 0 and record.id not in self.schemas)
        _bm_need(len(self.schemas) < import_types.MAX_SCHEMAS, "schemas")
        data = bytes(record.data)
        self.schemas[record.id] = McapSchema(record.id, record.name, record.encoding, data)

    def _channel(self, record: Channel) -> None:
        _bm_need(record.id not in self.channels)
        _bm_need(len(self.channels) < import_types.MAX_CHANNELS, "channels")
        keys = tuple(record.metadata)
        self.channels[record.id] = McapChannel(
            record.id, record.topic, record.message_encoding, record.schema_id, keys
        )

    def check(self) -> None:
        """Every channel's schema is listed (0: none); the file holds chunks or messages."""
        listed = all(not c.schema_id or c.schema_id in self.schemas for c in self.channels.values())
        _bm_need(listed and (bool(self.chunks) or self.messages > 0))


def _bm_summary(f: IO[bytes], start: int, end: int) -> _BmSummaryParts:
    parts = _BmSummaryParts()
    for at, opcode, length in _bm_heads(f, start, end):
        _bm_need(opcode not in _BM_NOT_IN_SUMMARY)
        if length > _BM_SUMMARY_LIMIT:
            _bm_need(opcode != Opcode.SCHEMA, "schema_text")
            _bm_need(False)
        if opcode in _BM_KNOWN:
            parts.add(_bm_record_at(f, at, length))
    parts.check()
    return parts


def _bm_chunks_sound(chunks: list[ChunkIndex], data_start: int, summary_start: int) -> None:
    """Inside the data section, one index a chunk, no overlap; then none or zstd, then sizes."""
    previous, end = -1, data_start
    for index in sorted(chunks, key=lambda i: (i.chunk_start_offset, i.chunk_length)):
        at = index.chunk_start_offset
        _bm_need(data_start <= at and at + index.chunk_length <= summary_start)
        _bm_need(at >= end and at != previous and index.chunk_length >= _BM_CHUNK_MIN)
        previous, end = at, at + index.chunk_length
    if any(index.compression not in _BM_COMPRESSIONS for index in chunks):
        raise McapRefused("unsupported")
    for index in chunks:
        small = index.uncompressed_size <= import_types.MAX_CHUNK_UNCOMPRESSED_BYTES
        _bm_need(small and index.chunk_length <= import_types.MAX_TOP_RECORD_BYTES, "chunk_size")


def _bm_open(f: IO[bytes]) -> tuple[Header, _BmLayout, _BmSummaryParts]:
    size = os.fstat(f.fileno()).st_size
    footer = _bm_footer(f, size)
    header, data_start = _bm_header(f)
    summary_end = size - _BM_FOOTER_BYTES
    _bm_need(data_start <= footer.summary_start <= summary_end)
    parts = _bm_summary(f, footer.summary_start, summary_end)
    _bm_chunks_sound(parts.chunks, data_start, footer.summary_start)
    chunks, metadata = tuple(parts.chunks), tuple(parts.metadata)
    return header, _BmLayout(data_start, footer.summary_start, chunks, metadata), parts


# ── chunks ──────────────────────────────────────────────────────────────────────────────────
def _bm_chunk_head(body: bytes, index: ChunkIndex) -> tuple[int, int, int]:
    """(declared size, CRC, where the data starts) of a stored chunk record. Its compression name
    is read from its bytes and held to its index's; nothing is allocated past the record."""
    _bm_need(len(body) >= _BM_CHUNK_MIN - _BM_HEAD_BYTES)
    size, crc, name_length = struct.unpack_from("<QII", body, 16)
    name_end = _BM_CHUNK_FIXED + name_length
    _bm_need(name_end + 8 <= len(body))
    name = body[_BM_CHUNK_FIXED:name_end]
    if name not in {n.encode() for n in _BM_COMPRESSIONS}:
        raise McapRefused("unsupported")
    _bm_need(name == index.compression.encode() and size == index.uncompressed_size)
    _bm_need(size <= import_types.MAX_CHUNK_UNCOMPRESSED_BYTES, "chunk_size")
    _bm_need(name_end + 8 + struct.unpack_from("<Q", body, name_end)[0] == len(body))
    return size, crc, name_end + 8


def _bm_inflate(data: memoryview, size: int) -> bytes:
    """A zstd frame inflated by a stream reader, at most `size + 1` bytes read: one more means
    the frame lied about its chunk's size."""
    decompressor = zstandard.ZstdDecompressor(max_window_size=_BM_WINDOW_BYTES)
    parts: list[bytes] = []
    got, want = 0, size + 1
    with decompressor.stream_reader(data, read_across_frames=False) as reader:
        while got < want and (part := reader.read(want - got)):
            parts.append(part)
            got += len(part)
    return b"".join(parts)


def _bm_chunk_bytes(body: bytes, index: ChunkIndex) -> bytes:
    size, crc, data_at = _bm_chunk_head(body, index)
    data = memoryview(body)[data_at:]
    raw = _bm_inflate(data, size) if index.compression else bytes(data)
    _bm_need(len(raw) == size and not (crc and zlib.crc32(raw) != crc))
    return raw


def _bm_inner_head(raw: bytes, at: int) -> tuple[int, int]:
    _bm_need(at + _BM_HEAD_BYTES <= len(raw))
    opcode, length = struct.unpack_from("<BQ", raw, at)
    if length > _BM_INNER_LIMIT:
        _bm_need(opcode != Opcode.MESSAGE, "message_size")
        _bm_need(False)
    _bm_need(at + _BM_HEAD_BYTES + length <= len(raw))
    return opcode, length


def _bm_kept(record: Message, channels: dict[int, McapChannel]) -> McapMessage | None:
    _bm_need(len(record.data) <= import_types.MAX_MESSAGE_BYTES, "message_size")
    if record.channel_id not in channels:
        return None
    return McapMessage(record.channel_id, record.log_time, record.publish_time, bytes(record.data))


def _bm_inner(raw: bytes, channels: dict[int, McapChannel]) -> Iterator[McapMessage]:
    """One chunk's messages in order; a chunk or footer in it is `unreadable`, unknowns skipped."""
    stream = _BmExact(raw)
    reader = StreamReader(
        stream, skip_magic=True, emit_chunks=True, record_size_limit=_BM_INNER_LIMIT
    )
    records = reader.records
    while (at := stream.tell()) < len(raw):
        opcode, length = _bm_inner_head(raw, at)
        stop = at + _BM_HEAD_BYTES + length
        if opcode not in _BM_KNOWN:
            stream.seek(stop)
            continue
        _bm_need(opcode not in (Opcode.CHUNK, Opcode.FOOTER))
        record = next(records)
        _bm_need(stream.tell() == stop)
        kept = _bm_kept(record, channels) if isinstance(record, Message) else None
        if kept is not None:
            yield kept


def _bm_data(
    f: IO[bytes], layout: _BmLayout, channels: dict[int, McapChannel]
) -> Iterator[McapMessage]:
    """The data section's messages in file order (each indexed chunk, the top-level messages);
    a chunk the summary does not index, or an index that names no chunk, is `unreadable`."""
    indexes = {index.chunk_start_offset: index for index in layout.chunks}
    met = 0
    for at, opcode, length in _bm_heads(f, layout.data_start, layout.summary_start):
        if opcode == Opcode.DATA_END:
            break
        if opcode == Opcode.CHUNK:
            index = indexes.get(at)
            if index is None or index.chunk_length != _BM_HEAD_BYTES + length:
                raise McapRefused("unreadable")
            met += 1
            body = _bm_read_at(f, at + _BM_HEAD_BYTES, length)
            yield from _bm_inner(_bm_chunk_bytes(body, index), channels)
        elif opcode == Opcode.MESSAGE:
            _bm_need(length <= _BM_INNER_LIMIT, "message_size")
            kept = _bm_kept(_bm_record_at(f, at, length), channels)
            if kept is not None:
                yield kept
    _bm_need(met == len(indexes))


def _bm_metadata(f: IO[bytes], index: MetadataIndex, layout: _BmLayout) -> dict[str, str]:
    at = index.offset
    _bm_need(layout.data_start <= at and at + index.length <= layout.summary_start)
    opcode, length = struct.unpack("<BQ", _bm_read_at(f, at, _BM_HEAD_BYTES))
    _bm_need(opcode == Opcode.METADATA)
    _bm_need(length <= import_types.MAX_METADATA_BYTES, "metadata")
    _bm_need(_BM_HEAD_BYTES + length == index.length)
    record = _bm_record_at(f, at, length)
    _bm_need(isinstance(record, Metadata) and record.name == index.name)
    return dict(record.metadata)


class BoundedMcap:
    """One MCAP file, checked at its ends and its summary when opened; messages read on demand."""

    def __init__(self, path: Path) -> None:
        self._path = path
        with _bm_guarded(), path.open("rb") as f:
            header, layout, parts = _bm_open(f)
        self._layout = layout
        self.profile: str = header.profile
        self.library: str = header.library
        self.channels: dict[int, McapChannel] = dict(parts.channels)
        self.schemas: dict[int, McapSchema] = dict(parts.schemas)

    def metadata(self, name: str) -> dict[str, str] | None:
        """The last Metadata record of that name in the file (a recorder may write one when it
        starts and one when it ends); None when the summary indexes none."""
        named = [index for index in self._layout.metadata if index.name == name]
        if not named:
            return None
        last = max(named, key=lambda index: index.offset)
        with _bm_guarded(), self._path.open("rb") as f:
            return _bm_metadata(f, last, self._layout)

    def messages(self) -> Iterator[McapMessage]:
        """Every message of a listed channel, chunk by chunk in file order."""
        with _bm_guarded(), self._path.open("rb") as f:
            yield from _bm_data(f, self._layout, self.channels)
