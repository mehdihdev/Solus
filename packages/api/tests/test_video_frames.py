"""SOLUSDEV-330 P5-06: a recorded video segment read back, and the frames body (P5 spec 1.5).

Segments are written here with the MCAP writer directly, as the video writer lays them out
(1.6 V1): no compression, one channel a stream, topic = the device id, the message encoding
`solus.h264-annexb`, schema id 0, data = one flags byte + the Annex-B unit, `log_time` =
`publish_time` = the capture time in ns. No database, no artifact store.
"""

from __future__ import annotations

import io
import logging
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
import zstandard
from mcap.data_stream import RecordBuilder
from mcap.reader import SeekingReader
from mcap.records import Channel, Chunk, ChunkIndex, DataEnd, Footer, Header
from mcap.records import Message as McapMessage
from mcap.summary import Summary
from mcap.writer import CompressionType, IndexType, Writer
from solus_api.livebench.media_units import AccessUnit, pack_unit, parse_unit
from solus_api.livebench.runs.recording_types import SEGMENT_CHUNK_BYTES
from solus_api.livebench.runs.video_frames import (
    FRAMES_MAGIC,
    FRAMES_MAX_BYTES,
    FRAMES_MAX_SPAN_MS,
    VIDEO_MESSAGE_ENCODING,
    frames_body,
    iter_video_units,
    read_frames_body,
    units_from,
)

_TVF_CAMERA = "usb:BENCH-FIXTURE-CAMERA-0001"
_TVF_OTHER = "usb:BENCH-FIXTURE-CAMERA-0002"
_TVF_T0 = 1_763_715_600_000_000
_TVF_STEP = 66_667
_TVF_KEY = (
    b"\x00\x00\x00\x01\x67\x42\xe0\x1f" + b"\x00\x00\x00\x01\x68\xce" + b"\x00\x00\x01\x65\x88"
)
_TVF_DELTA = b"\x00\x00\x00\x01\x41\x9a\x24"

Message = tuple[str, str, bytes, int]


def _tvf_unit(index: int, *, key_every: int = 5, pad: int = 0) -> AccessUnit:
    key = index % key_every == 0
    payload = (_TVF_KEY if key else _TVF_DELTA) + b"\x11" * pad
    return parse_unit(
        pack_unit(
            AccessUnit(
                key=key, capture_us=_TVF_T0 + index * _TVF_STEP, payload=payload, nal_types=()
            )
        )
    )


def _tvf_data(unit: AccessUnit) -> bytes:
    return pack_unit(unit)[1:2] + unit.payload


def _tvf_video(unit: AccessUnit, device: str = _TVF_CAMERA) -> Message:
    return (device, VIDEO_MESSAGE_ENCODING, _tvf_data(unit), unit.capture_us * 1000)


def _tvf_segment(messages: list[Message], **options: Any) -> bytes:
    """`messages` as the video writer lays them out; `options` override the writer's own."""
    out = io.BytesIO()
    laid_out = {"chunk_size": SEGMENT_CHUNK_BYTES, "compression": CompressionType.NONE}
    writer = Writer(out, **{**laid_out, **options})
    writer.start(profile="", library="solus")
    json_schema = writer.register_schema(
        name="solus.TelemetryPacket", encoding="jsonschema", data=b"{}"
    )
    channels: dict[tuple[str, str], int] = {}
    for topic, encoding, data, log_time in messages:
        if (topic, encoding) not in channels:
            is_video = encoding == VIDEO_MESSAGE_ENCODING
            channels[(topic, encoding)] = writer.register_channel(
                topic=topic,
                message_encoding=encoding,
                schema_id=0 if is_video else json_schema,
                metadata={"codec": "avc1.42E01F", "width": "640", "height": "360"}
                if is_video
                else {},
            )
        writer.add_message(
            channel_id=channels[(topic, encoding)],
            log_time=log_time,
            data=data,
            publish_time=log_time,
        )
    writer.finish()
    return out.getvalue()


def _tvf_units(count: int, *, key_every: int = 5) -> list[AccessUnit]:
    return [_tvf_unit(index, key_every=key_every) for index in range(count)]


def test_the_constants_are_the_frozen_shapes() -> None:
    assert VIDEO_MESSAGE_ENCODING == "solus.h264-annexb"
    assert FRAMES_MAX_BYTES == 4 * 1024 * 1024
    assert FRAMES_MAGIC == b"SVU1"
    assert FRAMES_MAX_SPAN_MS == 120_000


def test_iter_video_units_yields_the_device_video_in_time_order() -> None:
    units = _tvf_units(12)
    written = [_tvf_video(unit) for unit in reversed(units)]
    read = list(iter_video_units(_tvf_segment(written), device_id=_TVF_CAMERA))
    assert read == units
    assert [unit.key for unit in read[:6]] == [True, False, False, False, False, True]


def test_iter_video_units_bounds_start_and_end_inclusively() -> None:
    units = _tvf_units(12)
    data = _tvf_segment([_tvf_video(unit) for unit in units])
    read = list(
        iter_video_units(
            data, device_id=_TVF_CAMERA, start_us=units[3].capture_us, end_us=units[7].capture_us
        )
    )
    assert read == units[3:8]
    assert (
        list(iter_video_units(data, device_id=_TVF_CAMERA, start_us=units[11].capture_us + 1)) == []
    )


def test_another_device_and_a_telemetry_channel_are_skipped() -> None:
    units = _tvf_units(4)
    telemetry = (_TVF_CAMERA, "json", b'{"device_id": "x"}', units[1].capture_us * 1000 + 1)
    others = [_tvf_video(unit, _TVF_OTHER) for unit in _tvf_units(3)]
    data = _tvf_segment([telemetry, *others, *(_tvf_video(unit) for unit in units)])
    assert list(iter_video_units(data, device_id=_TVF_CAMERA)) == units
    assert list(iter_video_units(data, device_id="usb:nobody")) == []


def test_a_bad_message_is_skipped_counted_and_never_raised(
    caplog: pytest.LogCaptureFixture,
) -> None:
    units = _tvf_units(3)
    bad: list[Message] = [
        (_TVF_CAMERA, VIDEO_MESSAGE_ENCODING, b"", units[0].capture_us * 1000 + 1),
        (_TVF_CAMERA, VIDEO_MESSAGE_ENCODING, b"\x02" + _TVF_DELTA, units[0].capture_us * 1000 + 2),
        (_TVF_CAMERA, VIDEO_MESSAGE_ENCODING, b"\x00" + _TVF_KEY, units[1].capture_us * 1000 + 1),
        (
            _TVF_CAMERA,
            VIDEO_MESSAGE_ENCODING,
            b"\x00\x41\x9a\x24\x6c\x42",
            units[2].capture_us * 1000 + 1,
        ),
    ]
    data = _tvf_segment([*(_tvf_video(unit) for unit in units), *bad])
    with caplog.at_level(logging.DEBUG, logger="solus_api.livebench.runs.video_frames"):
        assert list(iter_video_units(data, device_id=_TVF_CAMERA)) == units
    lines = [
        record.getMessage()
        for record in caplog.records
        if "video_frames.skipped" in record.getMessage()
    ]
    assert lines == ["video_frames.skipped: device_messages=7 skipped=4"]


def test_a_clean_read_logs_no_skip(caplog: pytest.LogCaptureFixture) -> None:
    data = _tvf_segment([_tvf_video(unit) for unit in _tvf_units(3)])
    with caplog.at_level(logging.DEBUG, logger="solus_api.livebench.runs.video_frames"):
        assert len(list(iter_video_units(data, device_id=_TVF_CAMERA))) == 3
    assert not [
        record for record in caplog.records if "video_frames.skipped" in record.getMessage()
    ]


@pytest.mark.parametrize("cut", [0.5, 0.9])
def test_a_truncated_file_raises_value_error(cut: float) -> None:
    data = _tvf_segment([_tvf_video(unit) for unit in _tvf_units(20)])
    with pytest.raises(ValueError) as caught:
        list(iter_video_units(data[: int(len(data) * cut)], device_id=_TVF_CAMERA))
    assert caught.value.args[0].startswith("video segment unreadable: ")
    assert "\\x" not in str(caught.value)


def test_garbage_raises_value_error() -> None:
    with pytest.raises(ValueError):
        list(iter_video_units(b"\x89MCAP0\r\n" + b"\x00" * 64, device_id=_TVF_CAMERA))


# ── the reader never decompresses (review A1: entries 2, 3, 4) ──────────────────────────────

_TVF_MAGIC = b"\x89MCAP0\r\n"


@pytest.fixture
def decompressed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each call of a decompressor the MCAP reader would use, by name (each call refused)."""
    calls: list[str] = []

    def spy(name: str) -> Any:
        def refuse(*args: Any, **kwargs: Any) -> bytes:
            calls.append(name)
            raise AssertionError(f"{name} was called")

        return refuse

    monkeypatch.setattr("zstandard.decompress", spy("zstandard"))
    monkeypatch.setattr("lz4.frame.decompress", spy("lz4"))
    return calls


def _tvf_unreadable(data: bytes) -> str:
    with pytest.raises(ValueError) as caught:
        list(iter_video_units(data, device_id=_TVF_CAMERA))
    message = str(caught.value)
    assert message.startswith("video segment unreadable: ") and "\\x" not in message
    return message


@pytest.mark.parametrize("compression", [CompressionType.ZSTD, CompressionType.LZ4])
def test_a_compressed_segment_is_unreadable_and_never_decompressed(
    compression: CompressionType, decompressed: list[str]
) -> None:
    data = _tvf_segment([_tvf_video(_tvf_unit(0))], compression=compression)

    _tvf_unreadable(data)

    assert decompressed == []


@pytest.mark.parametrize(
    "options",
    [
        {  # no summary section at all: the footer's summary_start is 0
            "index_types": IndexType.NONE,
            "repeat_channels": False,
            "repeat_schemas": False,
            "use_statistics": False,
            "use_summary_offsets": False,
        },
        {"index_types": IndexType.NONE},  # a summary with no chunk index
        {"use_chunking": False},  # messages outside any chunk
    ],
)
def test_a_segment_with_no_summary_or_no_chunk_index_is_unreadable(
    options: dict[str, Any], decompressed: list[str]
) -> None:
    """The reader would walk such a file linearly, opening every chunk it meets."""
    _tvf_unreadable(_tvf_segment([_tvf_video(_tvf_unit(0))], **options))

    assert decompressed == []


def _tvf_crafted(*, summary_at_chunk: bool) -> bytes:
    """A hand-built MCAP whose one chunk is zstd while its chunk index says uncompressed; with
    `summary_at_chunk` the footer's summary starts at that chunk, so reading the summary would
    open it."""
    unit = _tvf_unit(0)
    _, _, payload, log_time = _tvf_video(unit)
    channel = Channel(
        id=1, topic=_TVF_CAMERA, message_encoding=VIDEO_MESSAGE_ENCODING, metadata={}, schema_id=0
    )
    inner = RecordBuilder()
    channel.write(inner)
    message = McapMessage(
        channel_id=1, sequence=0, log_time=log_time, publish_time=log_time, data=payload
    )
    message.write(inner)
    records = inner.end()
    out = RecordBuilder()
    Header(profile="", library="solus").write(out)
    channel.write(out)
    chunk_at = len(_TVF_MAGIC) + out.count
    Chunk(
        compression="zstd", data=zstandard.compress(records), message_end_time=log_time,
        message_start_time=log_time, uncompressed_crc=0, uncompressed_size=len(records),
    ).write(out)  # fmt: skip
    chunk_length = len(_TVF_MAGIC) + out.count - chunk_at
    DataEnd(data_section_crc=0).write(out)
    summary_at = chunk_at if summary_at_chunk else len(_TVF_MAGIC) + out.count
    channel.write(out)
    ChunkIndex(
        chunk_length=chunk_length, chunk_start_offset=chunk_at, compression="",
        compressed_size=chunk_length, message_end_time=log_time, message_index_length=0,
        message_index_offsets={}, message_start_time=log_time, uncompressed_size=len(records),
    ).write(out)  # fmt: skip
    Footer(summary_start=summary_at, summary_offset_start=0, summary_crc=0).write(out)
    return _TVF_MAGIC + bytes(out.end()) + _TVF_MAGIC


@pytest.mark.parametrize("summary_at_chunk", [False, True])
def test_a_chunk_its_index_calls_uncompressed_is_still_never_decompressed(
    summary_at_chunk: bool, decompressed: list[str]
) -> None:
    """The chunk record itself decides what the reader would do, not the index naming it."""
    _tvf_unreadable(_tvf_crafted(summary_at_chunk=summary_at_chunk))

    assert decompressed == []


def _tvf_inner_footer(*, inner_summary_start: int) -> bytes:
    """Review round 2, R13: a plain indexed chunk, an unindexed zstd chunk, and a summary whose
    one plain chunk index is followed by a planted footer (`inner_summary_start`), then the
    file's real footer. The MCAP reader stops its summary at the planted footer."""
    unit = _tvf_unit(0)
    _, _, payload, log_time = _tvf_video(unit)
    channel = Channel(
        id=1, topic=_TVF_CAMERA, message_encoding=VIDEO_MESSAGE_ENCODING, metadata={}, schema_id=0
    )
    inner = RecordBuilder()
    channel.write(inner)
    McapMessage(
        channel_id=1, sequence=0, log_time=log_time, publish_time=log_time, data=payload
    ).write(inner)
    records = inner.end()
    out = RecordBuilder()
    Header(profile="", library="solus").write(out)
    channel.write(out)
    chunk_at = len(_TVF_MAGIC) + out.count
    Chunk(
        compression="", data=records, message_end_time=log_time, message_start_time=log_time,
        uncompressed_crc=0, uncompressed_size=len(records),
    ).write(out)  # fmt: skip
    chunk_length = len(_TVF_MAGIC) + out.count - chunk_at
    bomb = b"\x00" * (8 * 1024 * 1024)
    Chunk(
        compression="zstd", data=zstandard.compress(bomb), message_end_time=log_time,
        message_start_time=log_time, uncompressed_crc=0, uncompressed_size=len(bomb),
    ).write(out)  # fmt: skip
    DataEnd(data_section_crc=0).write(out)
    summary_at = len(_TVF_MAGIC) + out.count
    channel.write(out)
    ChunkIndex(
        chunk_length=chunk_length, chunk_start_offset=chunk_at, compression="",
        compressed_size=len(records), message_end_time=log_time, message_index_length=0,
        message_index_offsets={}, message_start_time=log_time, uncompressed_size=len(records),
    ).write(out)  # fmt: skip
    planted = summary_at if inner_summary_start < 0 else inner_summary_start
    Footer(summary_start=planted, summary_offset_start=0, summary_crc=0).write(out)
    Footer(summary_start=summary_at, summary_offset_start=0, summary_crc=0).write(out)
    return _TVF_MAGIC + bytes(out.end()) + _TVF_MAGIC


def test_a_planted_footer_with_no_summary_is_unreadable_and_never_decompressed(
    decompressed: list[str],
) -> None:
    """Review round 2, R13: the reader would find no summary and walk the file linearly."""
    message = _tvf_unreadable(_tvf_inner_footer(inner_summary_start=0))

    assert message == "video segment unreadable: no summary"
    assert decompressed == []


def test_a_record_after_the_summary_first_footer_is_unreadable(
    decompressed: list[str],
) -> None:
    """Review round 2, R13: the summary's first footer must be the file's own last footer."""
    message = _tvf_unreadable(_tvf_inner_footer(inner_summary_start=-1))

    assert message == "video segment unreadable: a record after the summary's footer"
    assert decompressed == []


@pytest.mark.parametrize("reader_summary", ["none", "an extra index", "a compressed index"])
def test_a_reader_summary_other_than_the_guarded_one_is_unreadable(
    reader_summary: str, decompressed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review round 2, R13: the reader reads only the chunks the guard validated; its own
    summary missing or listing other chunk indexes refuses the file before a message is read."""
    data = _tvf_segment([_tvf_video(u) for u in _tvf_units(3)])
    real = SeekingReader(io.BytesIO(data)).get_summary()
    assert real is not None
    first = real.chunk_indexes[0]
    other = {
        "none": None,
        "an extra index": [first, replace(first, chunk_start_offset=first.chunk_start_offset + 1)],
        "a compressed index": [replace(first, compression="zstd")],
    }[reader_summary]
    summary = None if other is None else Summary()
    if summary is not None and other is not None:
        summary.schemas, summary.channels = dict(real.schemas), dict(real.channels)
        summary.chunk_indexes = other
    monkeypatch.setattr(SeekingReader, "get_summary", lambda self: summary)

    message = _tvf_unreadable(data)

    assert message == "video segment unreadable: the reader's summary is not the guarded one"
    assert decompressed == []


# ── the chunk indexes are bounded before a chunk is read (review round 3, T10) ──────────────

_TVF_FOOTER = 29 + len(_TVF_MAGIC)
_TVF_CHUNK_MIN = 49  # a plain chunk record with no records: its fixed fields only


@pytest.fixture
def chunk_reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Each chunk the MCAP reader opens, by its records' length."""
    reads: list[int] = []
    real = Chunk.read

    def counting(stream: Any) -> Chunk:
        chunk = real(stream)
        reads.append(len(chunk.data))
        return chunk

    monkeypatch.setattr(Chunk, "read", staticmethod(counting))
    return reads


def _tvf_summary_start(data: bytes) -> int:
    at = len(data) - _TVF_FOOTER + 1 + 8
    return int.from_bytes(data[at : at + 8], "little")


def _tvf_resummarized(data: bytes, indexes: list[ChunkIndex]) -> bytes:
    """`data` up to its summary, then a summary of its channels and `indexes`, a footer and
    the magic."""
    real = SeekingReader(io.BytesIO(data)).get_summary()
    assert real is not None
    body = data[: _tvf_summary_start(data)]
    out = RecordBuilder()
    for channel in real.channels.values():
        channel.write(out)
    for index in indexes:
        index.write(out)
    Footer(summary_start=len(body), summary_offset_start=0, summary_crc=0).write(out)
    return body + bytes(out.end()) + _TVF_MAGIC


def _tvf_one_chunk() -> tuple[bytes, ChunkIndex]:
    """A recorder-like segment of one chunk, 50 units of about 2 KB (the reviewer's probe)."""
    data = _tvf_segment([_tvf_video(_tvf_unit(index, pad=2000)) for index in range(50)])
    real = SeekingReader(io.BytesIO(data)).get_summary()
    assert real is not None and len(real.chunk_indexes) == 1
    return data, real.chunk_indexes[0]


def test_a_chunk_listed_many_times_is_unreadable_and_never_read(chunk_reads: list[int]) -> None:
    """The reviewer's file: one plain chunk listed 200 times, each before every message; the
    reader would open that chunk 200 times and hold every copy before its first unit."""
    data, first = _tvf_one_chunk()
    early = replace(first, message_start_time=0, message_end_time=2**62)

    message = _tvf_unreadable(_tvf_resummarized(data, [early] * 200))

    assert message == "video segment unreadable: a chunk listed twice"
    assert chunk_reads == []


def test_more_chunk_indexes_than_the_data_section_holds_are_unreadable(
    chunk_reads: list[int],
) -> None:
    data, first = _tvf_one_chunk()
    holds = (_tvf_summary_start(data) - len(_TVF_MAGIC)) // _TVF_CHUNK_MIN

    message = _tvf_unreadable(_tvf_resummarized(data, [first] * (holds + 1)))

    assert message == "video segment unreadable: too many chunk indexes"
    assert chunk_reads == []


def test_two_overlapping_chunk_indexes_are_unreadable(chunk_reads: list[int]) -> None:
    data, first = _tvf_one_chunk()
    inside = replace(first, chunk_start_offset=first.chunk_start_offset + _TVF_CHUNK_MIN)

    message = _tvf_unreadable(_tvf_resummarized(data, [inside, first]))

    assert message == "video segment unreadable: chunks that overlap"
    assert chunk_reads == []


@pytest.mark.parametrize("where", ["at the magic", "past the summary", "past the file"])
def test_a_chunk_index_outside_the_data_section_is_unreadable(
    where: str, chunk_reads: list[int]
) -> None:
    data, first = _tvf_one_chunk()
    summary_start = _tvf_summary_start(data)
    outside = {
        "at the magic": replace(first, chunk_start_offset=0),
        "past the summary": replace(
            first, chunk_length=summary_start - first.chunk_start_offset + 1
        ),
        "past the file": replace(first, chunk_start_offset=len(data)),
    }[where]

    message = _tvf_unreadable(_tvf_resummarized(data, [outside]))

    assert message == "video segment unreadable: a chunk outside the data section"
    assert chunk_reads == []


@pytest.mark.parametrize("change", [-1, 1])
def test_a_chunk_whose_records_are_not_its_index_span_is_unreadable(
    change: int, chunk_reads: list[int]
) -> None:
    """The reader reads a chunk by its own records' length, not its index's span: the two
    must agree, or the spans checked bound nothing."""
    data, first = _tvf_one_chunk()
    other = replace(first, chunk_length=first.chunk_length + change)

    message = _tvf_unreadable(_tvf_resummarized(data, [other]))

    assert message == "video segment unreadable: a chunk unlike its index"
    assert chunk_reads == []


def test_a_recorder_segment_of_several_chunks_still_reads_each_chunk_once(
    chunk_reads: list[int],
) -> None:
    units = [_tvf_unit(index, pad=300) for index in range(30)]
    data = _tvf_segment([_tvf_video(unit) for unit in units], chunk_size=1024)
    summary = SeekingReader(io.BytesIO(data)).get_summary()
    assert summary is not None and len(summary.chunk_indexes) >= 3

    assert list(iter_video_units(data, device_id=_TVF_CAMERA)) == units
    assert len(chunk_reads) == len(summary.chunk_indexes)


def test_an_uncompressed_segment_still_reads_with_no_decompressor(
    decompressed: list[str],
) -> None:
    units = _tvf_units(3)

    assert (
        list(iter_video_units(_tvf_segment([_tvf_video(u) for u in units]), device_id=_TVF_CAMERA))
        == units
    )
    assert decompressed == []


def test_units_from_without_to_us_answers_the_key_at_or_before() -> None:
    units = _tvf_units(12)
    assert units_from(units, from_us=units[7].capture_us, to_us=None) == [units[5]]
    assert units_from(units, from_us=units[5].capture_us, to_us=None) == [units[5]]
    assert units_from(units, from_us=units[4].capture_us, to_us=None) == [units[0]]
    assert units_from(units, from_us=units[0].capture_us - 1, to_us=None) == []
    assert units_from([], from_us=_TVF_T0, to_us=None) == []


def test_units_from_with_to_us_answers_from_that_key_through_to_us() -> None:
    units = _tvf_units(12)
    assert units_from(units, from_us=units[7].capture_us, to_us=units[9].capture_us) == units[5:10]
    assert units_from(units, from_us=units[2].capture_us, to_us=units[11].capture_us + 5) == units
    assert units_from(units, from_us=units[6].capture_us, to_us=units[6].capture_us) == units[5:7]
    assert units_from(units, from_us=units[7].capture_us, to_us=units[6].capture_us) == []


def test_a_window_before_the_first_key_starts_at_the_first_key_inside_it() -> None:
    """Review A1, entry 38: a run's first segment starts a little after the run, so a window
    from its start holds no key at or before `from_us`; it answers from the first key inside
    it through `to_us`. `from_us` alone, and a window with no key at all, answer none."""
    late = 300_000  # the first key unit 300 ms after the window's start
    units = _tvf_units(40)  # 2.6 s, a key unit every fifth
    start = units[0].capture_us - late

    from_start = units_from(units, from_us=start, to_us=start + 2_000_000)
    before_first = units_from(units, from_us=start, to_us=units[3].capture_us)
    deltas_then_key = units_from(units, from_us=units[1].capture_us - 1, to_us=units[7].capture_us)

    assert from_start == units[: (2_000_000 - late) // _TVF_STEP + 1]
    assert before_first == units[:4]
    assert deltas_then_key == units[:8]  # the key at or before it (units[0]) still leads
    assert units_from(units, from_us=start, to_us=None) == []
    assert units_from(units, from_us=start, to_us=units[0].capture_us - 1) == []
    deltas = [unit for unit in units if not unit.key]
    assert units_from(deltas, from_us=start, to_us=units[-1].capture_us) == []


def test_frames_body_writes_the_magic_the_flags_and_each_unit() -> None:
    units = _tvf_units(3)
    body = frames_body(units)
    assert body[:4] == FRAMES_MAGIC
    assert body[4:8] == b"\x00\x00\x00\x00"
    at = 8
    for unit in units:
        length = int.from_bytes(body[at : at + 4], "big")
        assert length == 9 + len(unit.payload)
        assert body[at + 4] == (1 if unit.key else 0)
        assert body[at + 5 : at + 13] == unit.capture_us.to_bytes(8, "big")
        assert body[at + 13 : at + 4 + length] == unit.payload
        at += 4 + length
    assert at == len(body)
    assert read_frames_body(body) == (False, tuple(units))


def test_frames_body_of_nothing_is_the_header_only() -> None:
    assert frames_body([]) == FRAMES_MAGIC + b"\x00\x00\x00\x00"
    assert read_frames_body(frames_body([])) == (False, ())


def test_frames_body_stops_at_max_bytes_with_truncated_set() -> None:
    units = [_tvf_unit(index, pad=1000) for index in range(10)]
    whole = len(frames_body(units))
    sizes = [4 + 9 + len(unit.payload) for unit in units]
    assert whole == 8 + sum(sizes)
    three = 8 + sum(sizes[:3])
    body = frames_body(units, max_bytes=three + sizes[3] - 1)
    assert body[4] == 1
    assert len(body) == three
    assert read_frames_body(body) == (True, tuple(units[:3]))
    assert frames_body(units, max_bytes=three + sizes[3])[4] == 1
    assert len(frames_body(units, max_bytes=three + sizes[3])) == three + sizes[3]
    exact = frames_body(units, max_bytes=whole)
    assert exact[4] == 0
    assert len(exact) == whole


def test_frames_body_always_writes_a_first_unit() -> None:
    units = [_tvf_unit(0, pad=500), _tvf_unit(1)]
    body = frames_body(units, max_bytes=16)
    assert body[4] == 1
    assert read_frames_body(body) == (True, (units[0],))


def test_frames_body_streams_a_generator_and_stops_reading_it() -> None:
    taken: list[int] = []

    def _tvf_lazy() -> Iterator[AccessUnit]:
        for index in range(100):
            taken.append(index)
            yield _tvf_unit(index, pad=1000)

    frames_body(_tvf_lazy(), max_bytes=5000)
    assert len(taken) < 10


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"SVU2\x00\x00\x00\x00",
        b"SVU1\x02\x00\x00\x00",
        b"SVU1\x00\x00\x00",
        frames_body([_tvf_unit(0)])[:-1],
        b"SVU1\x00\x00\x00\x00\x00\x00\x00\x02\x00\x00",
        b"SVU1\x00\x00\x00\x00\x00\x00\x00\x0c\x00" + b"\x00" * 8 + b"\x41\x9a\x24",
    ],
)
def test_read_frames_body_refuses_a_body_that_is_not_one(body: bytes) -> None:
    with pytest.raises(ValueError):
        read_frames_body(body)
