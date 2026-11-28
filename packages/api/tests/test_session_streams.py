"""SOLUSDEV-330 P5-11 (P5 spec 1.4): the stream rows of one `local_media` session.

Pure: `SessionStreams` keeps at most `MAX_SESSION_STREAMS` live rows (one per part) and lists
at most `MAX_SESSION_STREAM_ROWS` rows, the oldest ended row leaving first and a live row never.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from solus_api.livebench.session_stream_types import (
    MAX_SESSION_STREAM_ROWS,
    MAX_SESSION_STREAMS,
    MEDIA_CODEC,
    MEDIA_PRODUCER,
)
from solus_api.livebench.session_streams import SessionStreams, StreamRefusedError

_TSS2_AT = datetime(2026, 11, 21, 9, tzinfo=UTC)


def _tss2_open(
    streams: SessionStreams, part: uuid.UUID | None = None, *, second: int = 0
) -> uuid.UUID:
    row = streams.open(
        part_id=part or uuid.uuid4(),
        device_id="usb:BENCH-FIXTURE-CAMERA-0001",
        kind="video",
        codec=MEDIA_CODEC,
        width=640,
        height=360,
        fps=15.0,
        at=_TSS2_AT + timedelta(seconds=second),
    )
    return row.stream_id


def test_open_add_and_end_make_one_row_that_stays_listed() -> None:
    streams = SessionStreams()
    part = uuid.uuid4()
    stream_id = _tss2_open(streams, part)

    (live,) = streams.rows()
    assert (live.status, live.part_id, live.units, live.bytes) == ("live", part, 0, 0)
    assert (live.width, live.height, live.fps, live.codec) == (640, 360, 15.0, MEDIA_CODEC)
    assert live.producer == MEDIA_PRODUCER
    assert (live.clock.basis, live.clock.stamped_by) == ("wall", "host")

    streams.add(stream_id, units=3, bytes=1200)
    streams.add(stream_id, units=2, bytes=800)
    ended = streams.end(stream_id, "closed", _TSS2_AT + timedelta(seconds=5))

    assert ended is not None
    assert (ended.status, ended.end_reason, ended.units, ended.bytes) == (
        "ended",
        "closed",
        5,
        2000,
    )
    assert ended.ended_at == _TSS2_AT + timedelta(seconds=5)
    assert streams.rows() == [ended]


def test_end_of_an_unknown_or_ended_stream_answers_none_and_changes_nothing() -> None:
    streams = SessionStreams()
    stream_id = _tss2_open(streams)
    first = streams.end(stream_id, "closed", _TSS2_AT)

    assert streams.end(stream_id, "session_ended", _TSS2_AT) is None
    assert streams.end(uuid.uuid4(), "closed", _TSS2_AT) is None
    assert streams.rows() == [first]
    streams.add(uuid.uuid4(), units=1, bytes=1)  # an unknown stream: a no-op
    assert streams.rows() == [first]


def test_end_all_ends_every_live_row_and_answers_them() -> None:
    streams = SessionStreams()
    earlier = _tss2_open(streams)
    streams.end(earlier, "closed", _TSS2_AT)
    live = [_tss2_open(streams) for _ in range(3)]

    ended = streams.end_all("session_ended", _TSS2_AT + timedelta(seconds=1))

    assert [row.stream_id for row in ended] == live
    assert {row.end_reason for row in ended} == {"session_ended"}
    assert [row.status for row in streams.rows()] == ["ended"] * 4
    assert streams.end_all("session_ended", _TSS2_AT) == []


def test_a_ninth_live_stream_and_a_second_live_stream_of_one_part_are_refused() -> None:
    streams = SessionStreams()
    part = uuid.uuid4()
    first = _tss2_open(streams, part)
    with pytest.raises(StreamRefusedError) as same:
        _tss2_open(streams, part)
    for _ in range(MAX_SESSION_STREAMS - 1):
        _tss2_open(streams)
    with pytest.raises(StreamRefusedError) as ninth:
        _tss2_open(streams)

    assert same.value.reason and ninth.value.reason and same.value.reason != ninth.value.reason
    assert len(streams.rows()) == MAX_SESSION_STREAMS

    streams.end(first, "closed", _TSS2_AT)
    reopened = _tss2_open(streams, part)  # a 9th after one ended opens, and the part again
    assert reopened in {row.stream_id for row in streams.rows() if row.status == "live"}


def test_forty_cycles_keep_thirty_two_rows_the_oldest_ended_leaving_first() -> None:
    streams = SessionStreams()
    held = [_tss2_open(streams) for _ in range(MAX_SESSION_STREAMS - 1)]
    cycled: list[uuid.UUID] = []
    for second in range(40):
        stream_id = _tss2_open(streams, second=second)
        streams.end(stream_id, "closed", _TSS2_AT + timedelta(seconds=second))
        cycled.append(stream_id)

    rows = streams.rows()
    assert len(rows) == MAX_SESSION_STREAM_ROWS
    live = [row.stream_id for row in rows if row.status == "live"]
    assert live == held  # no live row ever left, though they are the oldest
    kept = [row.stream_id for row in rows if row.status == "ended"]
    assert kept == cycled[-len(kept) :]  # the newest ended rows, in open order


def test_rows_is_a_copy() -> None:
    streams = SessionStreams()
    _tss2_open(streams)
    rows = streams.rows()
    rows.clear()
    assert len(streams.rows()) == 1
