"""SOLUSDEV-330 P6-05: the bounded MCAP reader (P6 spec 1.8).

Files are built here, in `tmp_path`, with the MCAP writer for the well-formed cases and record by
record (`_tbm_file`) for the hostile ones, plus the committed bags of `fixtures/recordings/` when
they are present. Every refusal is a `McapRefused` with fixed words; no other exception leaves the
reader. No database is touched by these tests.
"""

from __future__ import annotations

import io
import json
import logging
import random
import tracemalloc
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import lz4.frame  # type: ignore[import-untyped]
import mcap.stream_reader
import pytest
import zstandard
from mcap.data_stream import RecordBuilder
from mcap.records import (
    Channel,
    Chunk,
    ChunkIndex,
    DataEnd,
    Footer,
    Header,
    McapRecord,
    Message,
    Schema,
)
from mcap.writer import CompressionType, Writer
from solus_api.core.logging import _ConsoleFormatter
from solus_api.livebench.recordings import bounded_mcap
from solus_api.livebench.recordings.bounded_mcap import (
    BoundedMcap,
    McapMessage,
    McapRefused,
)
from solus_api.livebench.recordings.import_types import (
    MAX_CHANNELS,
    MAX_CHUNK_UNCOMPRESSED_BYTES,
    MAX_CHUNKS,
    MAX_MESSAGE_BYTES,
    MAX_METADATA_BYTES,
    MAX_SCHEMA_TEXT_BYTES,
    MAX_SCHEMAS,
    MCAP_MAGIC,
)

_TBM_FIXTURES = Path(__file__).parent / "fixtures" / "recordings"
_TBM_SCHEMA = Schema(id=1, name="pkg/Thing", encoding="text", data=b"float64 x\n")
_TBM_CHANNEL = Channel(
    id=1, topic="/thing", message_encoding="bin", schema_id=1, metadata={"k": "v"}
)
_TBM_GIB4 = 4 * 1024**3
_TBM_PEAK = 64 * 1024 * 1024
#: fixtures/recordings/README.md, "Messages per topic" (the MCAP files)
_TBM_COUNTS = {
    "/battery/voltage": 120,
    "/camera/image/compressed": 60,
    "/camera/image_raw": 60,
    "/cmd_vel": 120,
    "/diagnostics": 12,
    "/imu/data": 1200,
    "/joint_states": 600,
    "/scan": 120,
}


# ── builders ─────────────────────────────────────────────────────────────────────────────────
def _tbm_rec(*records: McapRecord) -> bytes:
    builder = RecordBuilder()
    for record in records:
        record.write(builder)
    out: bytes = builder.end()
    return out


def _tbm_message(t: int = 0, data: bytes = b"\x01\x02", channel_id: int = 1) -> Message:
    return Message(channel_id=channel_id, log_time=t, data=data, publish_time=t + 1, sequence=0)


def _tbm_inner(*messages: Message) -> bytes:
    return _tbm_rec(_TBM_SCHEMA, _TBM_CHANNEL, *(messages or (_tbm_message(),)))


@dataclass(frozen=True)
class _TbmChunk:
    inner: bytes
    compression: str = ""
    stored: bytes | None = None  # the stored data, when it is not the inner records compressed
    declared: int | None = None  # the chunk record's uncompressed size, when it lies
    index_declared: int | None = None  # the chunk index's uncompressed size, when it lies
    index_compression: str | None = None


def _tbm_store(chunk: _TbmChunk) -> bytes:
    if chunk.stored is not None:
        return chunk.stored
    if chunk.compression == "zstd":
        out: bytes = zstandard.ZstdCompressor().compress(chunk.inner)
        return out
    if chunk.compression == "lz4":
        packed: bytes = lz4.frame.compress(chunk.inner)
        return packed
    return chunk.inner


def _tbm_chunk_records(chunk: _TbmChunk, at: int) -> tuple[bytes, ChunkIndex]:
    stored = _tbm_store(chunk)
    size = len(chunk.inner)
    record = Chunk(
        compression=chunk.compression,
        data=stored,
        message_start_time=0,
        message_end_time=0,
        uncompressed_crc=0,
        uncompressed_size=size if chunk.declared is None else chunk.declared,
    )
    body = _tbm_rec(record)
    index = ChunkIndex(
        message_start_time=0,
        message_end_time=0,
        chunk_start_offset=at,
        chunk_length=len(body),
        message_index_offsets={},
        message_index_length=0,
        compression=chunk.compression
        if chunk.index_compression is None
        else chunk.index_compression,
        compressed_size=len(stored),
        uncompressed_size=size if chunk.index_declared is None else chunk.index_declared,
    )
    return body, index


def _tbm_file(
    chunks: Sequence[_TbmChunk] = (),
    *,
    summary: Sequence[McapRecord] = (_TBM_SCHEMA, _TBM_CHANNEL),
    tail: bytes = b"",
    edit: Callable[[list[ChunkIndex]], list[ChunkIndex]] | None = None,
    summary_start: int | None = None,
) -> bytes:
    """An MCAP file record by record: the header, the chunks, the data end, the summary
    (`summary`, then the chunk indexes as `edit` leaves them, then `tail`), the footer."""
    out = bytearray(MCAP_MAGIC + _tbm_rec(Header(profile="test", library="tbm")))
    indexes: list[ChunkIndex] = []
    for chunk in chunks:
        body, index = _tbm_chunk_records(chunk, len(out))
        out += body
        indexes.append(index)
    out += _tbm_rec(DataEnd(data_section_crc=0))
    start = len(out)
    listed = edit(indexes) if edit else indexes
    out += _tbm_rec(*summary, *listed) + tail
    footer = Footer(
        summary_start=start if summary_start is None else summary_start,
        summary_offset_start=0,
        summary_crc=0,
    )
    return bytes(out + _tbm_rec(footer) + MCAP_MAGIC)


def _tbm_written(compression: CompressionType, *, chunk_size: int = 256, **kwargs: Any) -> bytes:
    """A file the MCAP writer makes: two channels, out-of-order times, small chunks."""
    stream = io.BytesIO()
    writer = Writer(stream, chunk_size=chunk_size, compression=compression, **kwargs)
    writer.start(profile="test", library="tbm")
    schema = writer.register_schema("pkg/Thing", "text", b"float64 x\n")
    first = writer.register_channel("/a", "bin", schema, {"k": "v"})
    second = writer.register_channel("/b", "bin", 0)
    for i in range(40):
        writer.add_message(first if i % 3 else second, (40 - i) * 1000, bytes([i]) * 17, i)
    writer.finish()
    return stream.getvalue()


def _tbm_path(tmp_path: Path, data: bytes, name: str = "x.mcap") -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _tbm_read(path: Path) -> list[McapMessage]:
    return list(BoundedMcap(path).messages())


def _tbm_refused(path: Path) -> McapRefused:
    with pytest.raises(McapRefused) as info:
        _tbm_read(path)
    return info.value


def _tbm_fail(calls: list[str], name: str) -> Callable[..., Any]:
    def failing(*_args: Any, **_kwargs: Any) -> Any:
        calls.append(name)
        raise AssertionError(f"{name} was called")

    return failing


# ── well-formed files ───────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("compression", [CompressionType.NONE, CompressionType.ZSTD])
def test_a_written_file_reads_every_message_back_in_file_order(
    tmp_path: Path, compression: CompressionType
) -> None:
    path = _tbm_path(tmp_path, _tbm_written(compression))
    reader = BoundedMcap(path)
    got = [(m.channel_id, m.log_time, m.publish_time, m.data) for m in reader.messages()]
    expected = [(2 if i % 3 == 0 else 1, (40 - i) * 1000, i, bytes([i]) * 17) for i in range(40)]
    assert got == expected
    assert (reader.profile, reader.library) == ("test", "tbm")
    assert {i: (c.topic, c.message_encoding, c.schema_id) for i, c in reader.channels.items()} == {
        1: ("/a", "bin", 1),
        2: ("/b", "bin", 0),
    }
    assert reader.channels[1].metadata_keys == ("k",)
    assert reader.schemas[1].name == "pkg/Thing"
    assert reader.schemas[1].data == b"float64 x\n"


def test_top_level_messages_of_a_file_without_chunks_read_back(tmp_path: Path) -> None:
    data = _tbm_written(CompressionType.NONE, use_chunking=False)
    assert [m.log_time for m in _tbm_read(_tbm_path(tmp_path, data))] == [
        (40 - i) * 1000 for i in range(40)
    ]


def test_a_channel_only_the_summary_holds_is_listed(tmp_path: Path) -> None:
    lonely = Channel(id=7, topic="/lonely", message_encoding="bin", schema_id=0, metadata={})
    data = _tbm_file([_TbmChunk(_tbm_inner())], summary=(_TBM_SCHEMA, _TBM_CHANNEL, lonely))
    reader = BoundedMcap(_tbm_path(tmp_path, data))
    assert reader.channels[7].topic == "/lonely"
    assert [m.channel_id for m in reader.messages()] == [1]


def test_a_message_of_a_channel_the_summary_does_not_list_is_not_kept(tmp_path: Path) -> None:
    inner = _tbm_inner(_tbm_message(1), _tbm_message(2, channel_id=9), _tbm_message(3))
    path = _tbm_path(tmp_path, _tbm_file([_TbmChunk(inner, "zstd")]))
    assert [m.log_time for m in _tbm_read(path)] == [1, 3]


def test_metadata_answers_the_last_record_of_its_name(tmp_path: Path) -> None:
    stream = io.BytesIO()
    writer = Writer(stream, compression=CompressionType.NONE)
    writer.start(profile="test", library="tbm")
    writer.add_metadata("recorder", {"state": "first"})
    channel = writer.register_channel("/a", "bin", 0)
    writer.add_message(channel, 1, b"x", 1)
    writer.add_metadata("other", {"state": "other"})
    writer.add_metadata("recorder", {"state": "last"})
    writer.finish()
    reader = BoundedMcap(_tbm_path(tmp_path, stream.getvalue()))
    assert reader.metadata("recorder") == {"state": "last"}
    assert reader.metadata("other") == {"state": "other"}
    assert reader.metadata("absent") is None


def test_a_metadata_record_past_its_bound_is_refused(tmp_path: Path) -> None:
    stream = io.BytesIO()
    writer = Writer(stream, compression=CompressionType.NONE)
    writer.start(profile="test", library="tbm")
    writer.add_metadata("big", {"v": "x" * MAX_METADATA_BYTES})
    channel = writer.register_channel("/a", "bin", 0)
    writer.add_message(channel, 1, b"x", 1)
    writer.finish()
    reader = BoundedMcap(_tbm_path(tmp_path, stream.getvalue()))
    with pytest.raises(McapRefused) as info:
        reader.metadata("big")
    assert (info.value.reason, info.value.limit) == ("limit_exceeded", "metadata")


@pytest.mark.parametrize("name", ["bench_mcap_plain.mcap", "bench_mcap_zstd.mcap"])
def test_the_committed_bags_read_whole(name: str) -> None:
    path = _TBM_FIXTURES / name
    if not path.exists():
        pytest.skip("the committed fixture bags (P6-10) are not in this checkout")
    reader = BoundedMcap(path)
    topics = {i: c.topic for i, c in reader.channels.items()}
    counts = Counter(topics[m.channel_id] for m in reader.messages())
    assert dict(counts) == _TBM_COUNTS
    assert reader.profile == "ros2"
    assert all(reader.schemas[c.schema_id].name for c in reader.channels.values())
    last = reader.metadata("rosbag2")
    assert last is not None
    assert "message_count: 2292" in last["serialized_metadata"]


# ── refusals at the summary ─────────────────────────────────────────────────────────────────
def _tbm_twice(indexes: list[ChunkIndex]) -> list[ChunkIndex]:
    return [*indexes, indexes[0]]


def _tbm_overlap(indexes: list[ChunkIndex]) -> list[ChunkIndex]:
    first, second = indexes
    return [first, replace(second, chunk_start_offset=first.chunk_start_offset + 1)]


def _tbm_past(indexes: list[ChunkIndex]) -> list[ChunkIndex]:
    return [replace(indexes[0], chunk_length=indexes[0].chunk_length + 4096)]


def _tbm_huge_length(indexes: list[ChunkIndex]) -> list[ChunkIndex]:
    return [replace(indexes[0], chunk_length=_TBM_GIB4)]


_TBM_ONE = [_TbmChunk(_tbm_inner())]
_TBM_TWO = [_TbmChunk(_tbm_inner(_tbm_message(1))), _TbmChunk(_tbm_inner(_tbm_message(2)))]
_TBM_FOOTER = Footer(summary_start=1, summary_offset_start=0, summary_crc=0)
_TBM_STRAY_CHUNK = Chunk(
    compression="",
    data=_tbm_inner(),
    message_start_time=0,
    message_end_time=0,
    uncompressed_crc=0,
    uncompressed_size=len(_tbm_inner()),
)


@pytest.mark.parametrize(
    ("data", "limit"),
    [
        pytest.param(lambda: _tbm_file(_TBM_ONE, summary_start=0), None, id="no-summary"),
        pytest.param(lambda: _tbm_file(()), None, id="no-chunk-index"),
        pytest.param(lambda: _tbm_file(_TBM_TWO, edit=_tbm_twice), None, id="listed-twice"),
        pytest.param(lambda: _tbm_file(_TBM_TWO, edit=_tbm_overlap), None, id="overlapping"),
        pytest.param(lambda: _tbm_file(_TBM_ONE, edit=_tbm_past), None, id="past-data-section"),
        pytest.param(
            lambda: _tbm_file(_TBM_ONE, tail=_tbm_rec(_TBM_STRAY_CHUNK)),
            None,
            id="chunk-in-summary",
        ),
        pytest.param(
            lambda: _tbm_file(_TBM_ONE, tail=_tbm_rec(_TBM_FOOTER)), None, id="footer-in-summary"
        ),
        pytest.param(lambda: _tbm_file(_TBM_ONE)[:-1] + b"\x00", None, id="no-closing-magic"),
        pytest.param(lambda: b"\x00" + _tbm_file(_TBM_ONE)[1:], None, id="no-opening-magic"),
    ],
)
def test_a_file_without_a_sound_summary_is_unreadable(
    tmp_path: Path, data: Callable[[], bytes], limit: str | None
) -> None:
    refused = _tbm_refused(_tbm_path(tmp_path, data()))
    assert (refused.reason, refused.limit) == ("unreadable", limit)
    assert str(refused) == "unreadable"


@pytest.mark.parametrize("compression", ["lz4", "brotli", "ZSTD", "zstd\x00"])
def test_a_compression_other_than_none_or_zstd_is_unsupported(
    tmp_path: Path, compression: str
) -> None:
    chunk = _TbmChunk(_tbm_inner(), compression)
    refused = _tbm_refused(_tbm_path(tmp_path, _tbm_file([chunk])))
    assert (refused.reason, refused.limit) == ("unsupported", None)


def test_a_chunk_record_unlike_its_index_is_unreadable(tmp_path: Path) -> None:
    chunk = _TbmChunk(_tbm_inner(), "zstd", index_compression="")
    refused = _tbm_refused(_tbm_path(tmp_path, _tbm_file([chunk])))
    assert (refused.reason, refused.limit) == ("unreadable", None)


def test_a_chunk_claiming_past_its_bound_is_refused_before_any_allocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    chunk = _TbmChunk(_tbm_inner(), "zstd", index_declared=MAX_CHUNK_UNCOMPRESSED_BYTES + 1)
    path = _tbm_path(tmp_path, _tbm_file([chunk]))
    monkeypatch.setattr(zstandard, "ZstdDecompressor", _tbm_fail(calls, "ZstdDecompressor"))
    refused = _tbm_refused(path)
    assert (refused.reason, refused.limit) == ("limit_exceeded", "chunk_size")
    assert str(refused) == "limit_exceeded:chunk_size"
    assert calls == []


def test_a_zstd_frame_longer_than_its_declared_size_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inner = _tbm_inner()
    stored = zstandard.ZstdCompressor().compress(inner + b"\x00" * 100_000)
    path = _tbm_path(tmp_path, _tbm_file([_TbmChunk(inner, "zstd", stored=stored)]))
    real = zstandard.ZstdDecompressor
    produced: list[int] = []

    class _Counting:
        def __init__(self, reader: Any) -> None:
            self._reader = reader

        def read(self, size: int = -1) -> bytes:
            out: bytes = self._reader.read(size)
            produced.append(len(out))
            return out

        def __enter__(self) -> _Counting:
            return self

        def __exit__(self, *_exc: object) -> None:
            self._reader.close()

    class _Spy:
        def __init__(self, **kwargs: Any) -> None:
            self._real = real(**kwargs)

        def stream_reader(self, *args: Any, **kwargs: Any) -> _Counting:
            return _Counting(self._real.stream_reader(*args, **kwargs))

    monkeypatch.setattr(zstandard, "ZstdDecompressor", _Spy)
    refused = _tbm_refused(path)
    assert (refused.reason, refused.limit) == ("unreadable", None)
    assert 0 < sum(produced) <= len(inner) + 1


def test_more_channels_than_the_bound_are_refused(tmp_path: Path) -> None:
    channels = [replace(_TBM_CHANNEL, id=i) for i in range(1, MAX_CHANNELS + 2)]
    data = _tbm_file(_TBM_ONE, summary=(_TBM_SCHEMA, *channels))
    refused = _tbm_refused(_tbm_path(tmp_path, data))
    assert (refused.reason, refused.limit) == ("limit_exceeded", "channels")


def test_more_schemas_than_the_bound_are_refused(tmp_path: Path) -> None:
    schemas = [replace(_TBM_SCHEMA, id=i) for i in range(1, MAX_SCHEMAS + 2)]
    data = _tbm_file(_TBM_ONE, summary=(*schemas, _TBM_CHANNEL))
    refused = _tbm_refused(_tbm_path(tmp_path, data))
    assert (refused.reason, refused.limit) == ("limit_exceeded", "schemas")


def test_more_chunk_indexes_than_the_bound_are_refused(tmp_path: Path) -> None:
    def many(indexes: list[ChunkIndex]) -> list[ChunkIndex]:
        return [replace(indexes[0], chunk_start_offset=8 + i) for i in range(MAX_CHUNKS + 1)]

    refused = _tbm_refused(_tbm_path(tmp_path, _tbm_file(_TBM_ONE, edit=many)))
    assert (refused.reason, refused.limit) == ("limit_exceeded", "chunks")


@pytest.mark.parametrize("size", [MAX_SCHEMA_TEXT_BYTES + 1, MAX_SCHEMA_TEXT_BYTES + 8192])
def test_a_schema_past_its_bound_is_refused(tmp_path: Path, size: int) -> None:
    schema = replace(_TBM_SCHEMA, data=b"a" * size)
    data = _tbm_file(_TBM_ONE, summary=(schema, _TBM_CHANNEL))
    refused = _tbm_refused(_tbm_path(tmp_path, data))
    assert (refused.reason, refused.limit) == ("limit_exceeded", "schema_text")


def test_a_channel_naming_a_schema_the_summary_lacks_is_unreadable(tmp_path: Path) -> None:
    data = _tbm_file(_TBM_ONE, summary=(_TBM_CHANNEL,))
    assert _tbm_refused(_tbm_path(tmp_path, data)).reason == "unreadable"


def test_a_message_past_its_bound_is_refused(tmp_path: Path) -> None:
    inner = _tbm_inner(_tbm_message(data=b"\x00" * (MAX_MESSAGE_BYTES + 1)))
    path = _tbm_path(tmp_path, _tbm_file([_TbmChunk(inner)]))
    refused = _tbm_refused(path)
    assert (refused.reason, refused.limit) == ("limit_exceeded", "message_size")


# ── hostile bytes ───────────────────────────────────────────────────────────────────────────
def _tbm_read_or_refused(path: Path) -> None:
    try:
        reader = BoundedMcap(path)
        list(reader.messages())
        reader.metadata("recorder")
    except McapRefused as exc:
        assert exc.reason in {"unreadable", "unsupported", "limit_exceeded"}


def test_every_truncation_is_a_refusal(tmp_path: Path) -> None:
    data = _tbm_written(CompressionType.ZSTD)
    for cut in range(0, len(data), 997):
        path = _tbm_path(tmp_path, data[:cut])
        with pytest.raises(McapRefused):
            _tbm_read(path)


def test_random_bytes_between_two_magics_are_refused(tmp_path: Path) -> None:
    rng = random.Random(6_05)
    for _ in range(200):
        body = rng.randbytes(rng.randint(0, 600))
        with pytest.raises(McapRefused):
            _tbm_read(_tbm_path(tmp_path, MCAP_MAGIC + body + MCAP_MAGIC))


@pytest.mark.parametrize("compression", [CompressionType.NONE, CompressionType.ZSTD])
def test_flipped_bytes_of_a_sound_file_read_or_are_refused(
    tmp_path: Path, compression: CompressionType
) -> None:
    sound = _tbm_written(compression)
    rng = random.Random(605)
    for _ in range(200):
        data = bytearray(sound)
        for _flip in range(rng.randint(1, 8)):
            data[rng.randrange(8, len(data) - 8)] = rng.randrange(256)
        _tbm_read_or_refused(_tbm_path(tmp_path, bytes(data)))


def _tbm_nested(compression: str) -> bytes:
    claim = Chunk(
        compression=compression,
        data=_tbm_store(_TbmChunk(b"x" * 64, compression)),
        message_start_time=0,
        message_end_time=0,
        uncompressed_crc=0,
        uncompressed_size=_TBM_GIB4,
    )
    return _tbm_rec(_TBM_SCHEMA, _TBM_CHANNEL, claim, _tbm_message())


_TBM_CLAIMS = [
    pytest.param(
        lambda: _tbm_file([_TbmChunk(_tbm_inner(), "zstd", index_declared=_TBM_GIB4)]),
        id="index-claims",
    ),
    pytest.param(
        lambda: _tbm_file([_TbmChunk(_tbm_inner(), "zstd", declared=_TBM_GIB4)]),
        id="record-claims",
    ),
    pytest.param(lambda: _tbm_file(_TBM_ONE, edit=_tbm_huge_length), id="index-length"),
    pytest.param(lambda: _tbm_file([_TbmChunk(_tbm_nested("zstd"), "zstd")]), id="nested"),
]


@pytest.mark.parametrize("data", _TBM_CLAIMS)
def test_a_4_gib_claim_never_allocates(tmp_path: Path, data: Callable[[], bytes]) -> None:
    path = _tbm_path(tmp_path, data())
    tracemalloc.start()
    try:
        with pytest.raises(McapRefused):
            _tbm_read(path)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < _TBM_PEAK


@pytest.fixture
def _tbm_no_inflate(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Every whole-buffer decompression of the libraries fails the test if it is called."""
    calls: list[str] = []
    monkeypatch.setattr(zstandard, "decompress", _tbm_fail(calls, "zstandard.decompress"))
    monkeypatch.setattr(
        zstandard.ZstdDecompressor, "decompress", _tbm_fail(calls, "ZstdDecompressor.decompress")
    )
    monkeypatch.setattr(mcap.stream_reader, "breakup_chunk", _tbm_fail(calls, "breakup_chunk"))
    monkeypatch.setattr(lz4.frame, "decompress", _tbm_fail(calls, "lz4.frame.decompress"))
    yield calls


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(
            lambda: _tbm_file([_TbmChunk(_tbm_nested("zstd"), "zstd")]), id="zstd-in-zstd"
        ),
        pytest.param(lambda: _tbm_file([_TbmChunk(_tbm_nested("lz4"), "zstd")]), id="lz4-in-zstd"),
        pytest.param(lambda: _tbm_file([_TbmChunk(_tbm_nested(""))]), id="plain-in-plain"),
        pytest.param(
            lambda: _tbm_file(
                _TBM_ONE, tail=_tbm_rec(replace(_TBM_STRAY_CHUNK, compression="zstd"))
            ),
            id="chunk-in-summary",
        ),
    ],
)
def test_a_nested_or_summary_chunk_is_unreadable_and_never_inflated(
    tmp_path: Path, _tbm_no_inflate: list[str], data: Callable[[], bytes]
) -> None:
    refused = _tbm_refused(_tbm_path(tmp_path, data()))
    assert (refused.reason, refused.limit) == ("unreadable", None)
    assert _tbm_no_inflate == []


def test_a_sound_zstd_file_reads_with_no_whole_buffer_decompression(
    tmp_path: Path, _tbm_no_inflate: list[str]
) -> None:
    assert len(_tbm_read(_tbm_path(tmp_path, _tbm_written(CompressionType.ZSTD)))) == 40
    assert _tbm_no_inflate == []


def test_every_stream_reader_the_module_builds_emits_chunks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []
    real = mcap.stream_reader.StreamReader

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("emit_chunks"))
        return real(*args, **kwargs)

    monkeypatch.setattr(bounded_mcap, "StreamReader", spy)
    stream = io.BytesIO()
    writer = Writer(stream, chunk_size=256, compression=CompressionType.ZSTD)
    writer.start(profile="test", library="tbm")
    writer.add_metadata("recorder", {"state": "last"})
    channel = writer.register_channel("/a", "bin", 0)
    for i in range(20):
        writer.add_message(channel, i, bytes(30), i)
    writer.finish()
    reader = BoundedMcap(_tbm_path(tmp_path, stream.getvalue()))
    assert len(list(reader.messages())) == 20
    assert reader.metadata("recorder") == {"state": "last"}
    assert seen
    assert all(flag is True for flag in seen)


def test_the_unreadable_line_carries_the_error_type_never_its_text_through_the_sink(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=bounded_mcap.__name__)

    with pytest.raises(McapRefused) as caught, bounded_mcap._bm_guarded():
        raise ValueError("a record named secret-text")

    assert caught.value.reason == "unreadable"
    sink = _ConsoleFormatter()
    said = [json.loads(sink.format(r))["message"] for r in caplog.records]
    assert said == ["recording file unreadable: error=ValueError"]
    assert "secret-text" not in caplog.text
