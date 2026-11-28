"""SOLUSDEV-330 P5-08: the video segment writer (P5 spec 1.6, V1 to V5). One stream's access
units go to MCAP segments on a writer thread: a segment starts at a key unit, cuts happen before
a key unit only, a full byte queue refuses without blocking and drops to the next key, the shared
budget and the run's segment counter stop it, a failed thread stops it, and far-future times are
bounded. Pure: no database, no asyncio."""

import logging
import os
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from mcap.reader import make_reader
from mcap.writer import Writer
from solus_api.livebench.media_units import AccessUnit
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import video_segment_writer
from solus_api.livebench.runs.recording_budget import RecordingBudget
from solus_api.livebench.runs.recording_writer import SpoolRefusedError, read_segment
from solus_api.livebench.runs.run_overview import OVERVIEW_AHEAD_SLACK
from solus_api.livebench.runs.video_frames import VIDEO_MESSAGE_ENCODING, iter_video_units
from solus_api.livebench.runs.video_segment_writer import (
    VIDEO_HARD_CUT_BYTES,
    VideoSegmentClosed,
    VideoSegmentWriter,
    VideoTotals,
)
from solus_api.livebench.session_stream_types import (
    MEDIA_CODEC,
    MEDIA_PRODUCER,
    MEDIA_UNIT_MAX_BYTES,
    SessionStreamOut,
    StreamClockOut,
)

_TVW_BASE = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
_TVW_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_TVW_LOGGER = "solus_api.livebench.runs.video_segment_writer"
_TVW_DEVICE = "bench_cam"
_TVW_FRAME_US = 33_333


@dataclass
class _TvwSeen:
    """What the writer handed on: closed segments and dropped units."""

    closed: list[VideoSegmentClosed] = field(default_factory=list)
    dropped: list[tuple[datetime, int]] = field(default_factory=list)

    def on_closed(self, segment: VideoSegmentClosed) -> None:
        self.closed.append(segment)

    def on_dropped(self, at: datetime, count: int) -> None:
        self.dropped.append((at, count))


class _TvwIndex:
    """The run's shared counter of video segments: None once `limit` were handed out."""

    def __init__(self, limit: int = 1024) -> None:
        self.limit = limit
        self.given = 0

    def __call__(self) -> int | None:
        if self.given >= self.limit:
            return None
        self.given += 1
        return self.given - 1


class _TvwGate(_TvwIndex):
    """A counter whose first call holds the writer thread until `release` is set, so a test
    queues every unit before the thread takes the first key unit's segment."""

    def __init__(self, limit: int = 1024) -> None:
        super().__init__(limit)
        self.entered, self.release = threading.Event(), threading.Event()

    def __call__(self) -> int | None:
        if not self.entered.is_set():
            self.entered.set()
            self.release.wait(10)
        return super().__call__()


def _tvw_us(moment: datetime) -> int:
    return (moment - _TVW_EPOCH) // timedelta(microseconds=1)


def _tvw_at(unit: AccessUnit) -> datetime:
    return _TVW_EPOCH + timedelta(microseconds=unit.capture_us)


def _tvw_unit(
    i: int, *, key_every: int = 15, pad: int = 0, base: datetime = _TVW_BASE
) -> AccessUnit:
    """Unit `i` of a synthetic stream: an IDR every `key_every`, else a non-IDR slice."""
    key = i % key_every == 0
    header = b"\x65" if key else b"\x41"
    payload = b"\x00\x00\x00\x01" + header + str(i).encode() + b"\x11" * pad
    capture_us = _tvw_us(base) + i * _TVW_FRAME_US
    return AccessUnit(key=key, capture_us=capture_us, payload=payload, nal_types=(5 if key else 1,))


def _tvw_stream() -> SessionStreamOut:
    return SessionStreamOut(
        stream_id=uuid4(),
        part_id=uuid4(),
        device_id=_TVW_DEVICE,
        kind="video",
        codec=MEDIA_CODEC,
        width=640,
        height=360,
        fps=30.0,
        clock=StreamClockOut(basis="wall", stamped_by="host"),
        producer=MEDIA_PRODUCER,
        status="live",
        started_at=_TVW_BASE,
    )


@dataclass
class _TvwRig:
    writer: VideoSegmentWriter
    seen: _TvwSeen
    run_id: UUID
    stream: SessionStreamOut
    budget: RecordingBudget


def _tvw_rig(spool: Path, **kwargs: Any) -> _TvwRig:
    seen, run_id, stream = _TvwSeen(), uuid4(), _tvw_stream()
    budget = kwargs.pop("budget", None) or RecordingBudget()
    kwargs.setdefault("next_index", _TvwIndex())
    kwargs.setdefault("now", lambda: _TVW_BASE + timedelta(hours=1))
    writer = VideoSegmentWriter(
        spool,
        run_id,
        stream,
        on_closed=seen.on_closed,
        on_dropped=seen.on_dropped,
        budget=budget,
        **kwargs,
    )
    return _TvwRig(writer, seen, run_id, stream, budget)


def _tvw_wait(predicate: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("the writer thread did not get there in time")
        time.sleep(0.002)


def _tvw_read(segment: VideoSegmentClosed) -> list[AccessUnit]:
    return list(iter_video_units(read_segment(segment.path), device_id=segment.device_id))


def _tvw_put_all(writer: VideoSegmentWriter, units: list[AccessUnit]) -> None:
    for unit in units:
        assert writer.put(unit) is True


def _tvw_put_held(rig: _TvwRig, gate: _TvwGate, units: list[AccessUnit]) -> None:
    """Every unit queued while the thread is held at the first segment, then released."""
    assert rig.writer.put(units[0]) is True
    assert gate.entered.wait(5)
    _tvw_put_all(rig.writer, units[1:])
    gate.release.set()


def _tvw_balanced(totals: VideoTotals) -> bool:
    return totals.taken == totals.written + totals.dropped


def test_three_hundred_units_make_one_segment_read_back_whole(tmp_path: Path) -> None:
    rig = _tvw_rig(tmp_path / "spool")
    units = [_tvw_unit(i) for i in range(300)]
    _tvw_put_all(rig.writer, units)
    totals = rig.writer.close()

    (segment,) = rig.seen.closed
    assert _tvw_read(segment) == units
    assert (segment.index, segment.frame_count, segment.bytes) == (
        0,
        300,
        segment.path.stat().st_size,
    )
    assert (segment.stream_id, segment.device_id) == (rig.stream.stream_id, _TVW_DEVICE)
    assert (segment.codec, segment.width, segment.height) == (MEDIA_CODEC, 640, 360)
    assert (segment.from_at, segment.to_at) == (_tvw_at(units[0]), _tvw_at(units[-1]))
    assert totals == VideoTotals(300, 300, 0, segment.bytes, None, None)
    assert rig.seen.dropped == []
    assert rig.budget.used == segment.bytes


def test_a_segment_has_one_channel_of_video_with_its_size_and_no_schema(tmp_path: Path) -> None:
    rig = _tvw_rig(tmp_path)
    units = [_tvw_unit(i) for i in range(3)]
    _tvw_put_all(rig.writer, units)
    rig.writer.close()
    with rig.seen.closed[0].path.open("rb") as stream:
        reader = make_reader(stream)
        summary = reader.get_summary()
        messages = [message for _, _, message in reader.iter_messages()]
    assert summary is not None and summary.schemas == {}
    (channel,) = summary.channels.values()
    assert (channel.topic, channel.message_encoding, channel.schema_id) == (
        _TVW_DEVICE,
        VIDEO_MESSAGE_ENCODING,
        0,
    )
    assert channel.metadata == {"codec": MEDIA_CODEC, "width": "640", "height": "360"}
    for unit, message in zip(units, messages, strict=True):
        assert message.data == bytes([1 if unit.key else 0]) + unit.payload
        assert message.log_time == message.publish_time == unit.capture_us * 1000


def test_units_before_the_first_key_unit_are_dropped_as_one_group(tmp_path: Path) -> None:
    rig = _tvw_rig(tmp_path)
    units = [_tvw_unit(i) for i in range(10, 31)]  # 10..14 deltas, 15 is the first key
    _tvw_put_all(rig.writer, units)
    totals = rig.writer.close()

    (segment,) = rig.seen.closed
    read = _tvw_read(segment)
    assert read == units[5:] and read[0].key
    assert segment.from_at == _tvw_at(units[5])
    assert rig.seen.dropped == [(_tvw_at(units[0]), 5)]
    assert (totals.taken, totals.written, totals.dropped) == (21, 16, 5)


def test_a_cut_at_max_bytes_happens_before_a_key_unit_and_files_are_private(
    tmp_path: Path,
) -> None:
    spool = tmp_path / "spool"
    rig = _tvw_rig(spool, max_bytes=1)
    units = [_tvw_unit(i) for i in range(45)]
    _tvw_put_all(rig.writer, units)
    totals = rig.writer.close()

    assert stat.S_IMODE(spool.stat().st_mode) == 0o700
    assert [(s.index, s.frame_count) for s in rig.seen.closed] == [(0, 15), (1, 15), (2, 15)]
    stream8 = rig.stream.stream_id.hex[:8]
    names = sorted(p.name for p in spool.iterdir())
    assert names == [f"{rig.run_id}-v{stream8}-{i:05d}.mcap" for i in range(3)]
    for i, segment in enumerate(rig.seen.closed):
        assert stat.S_IMODE(segment.path.stat().st_mode) == 0o600
        assert _tvw_read(segment) == units[i * 15 : (i + 1) * 15]
        assert segment.bytes == segment.path.stat().st_size
    assert len({s.path for s in rig.seen.closed}) == 3
    assert totals.closed_bytes == rig.budget.used == sum(s.bytes for s in rig.seen.closed)


def test_a_cut_at_max_seconds_waits_for_the_next_key_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(video_segment_writer, "_VW_IDLE_SECONDS", 30.0)
    clock = [0.0]
    rig = _tvw_rig(tmp_path, max_seconds=60, monotonic=lambda: clock[0])
    units = [_tvw_unit(i) for i in range(45)]
    _tvw_put_all(rig.writer, units[:20])
    _tvw_wait(lambda: rig.writer.totals.written == 20)
    clock[0] = 60.0
    _tvw_put_all(rig.writer, units[20:])
    totals = rig.writer.close()

    assert [(s.index, s.frame_count) for s in rig.seen.closed] == [(0, 30), (1, 15)]
    assert _tvw_read(rig.seen.closed[1])[0] == units[30]
    assert (totals.written, totals.dropped) == (45, 0)


def test_a_segment_with_no_key_unit_is_cut_hard_at_its_byte_limit_then_drops_to_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Entry 14: a stream that sends no further key unit is still cut, at the hard limit, and
    every unit until the next key unit is dropped and counted (V2)."""
    monkeypatch.setattr(rt, "SEGMENT_CHUNK_BYTES", 1024)  # the file's size follows each unit
    hard = 8 * 1024
    rig = _tvw_rig(tmp_path, hard_bytes=hard)
    units = [_tvw_unit(i, key_every=40, pad=1000) for i in range(80)]
    _tvw_put_all(rig.writer, units)
    totals = rig.writer.close()

    first, second = rig.seen.closed
    assert _tvw_read(first) == units[: first.frame_count]
    assert _tvw_read(second) == units[40 : 40 + second.frame_count]
    assert first.frame_count < 40 and second.frame_count < 40
    bound = hard + 2 * 1024 + len(units[0].payload) + 4096  # a chunk, one unit, the summary
    assert all(segment.bytes <= bound for segment in rig.seen.closed)
    assert rig.seen.dropped == [
        (_tvw_at(units[first.frame_count]), 40 - first.frame_count),
        (_tvw_at(units[40 + second.frame_count]), 40 - second.frame_count),
    ]
    assert totals.written == first.frame_count + second.frame_count
    assert _tvw_balanced(totals) and totals.taken == 80


def test_a_segment_with_no_key_unit_is_cut_hard_at_twice_its_age_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(video_segment_writer, "_VW_IDLE_SECONDS", 30.0)
    clock = [0.0]
    rig = _tvw_rig(tmp_path, max_seconds=60, monotonic=lambda: clock[0])
    units = [_tvw_unit(i, key_every=1000) for i in range(30)]
    _tvw_put_all(rig.writer, units[:10])
    _tvw_wait(lambda: rig.writer.totals.written == 10)
    clock[0] = 119.0  # past the age limit: a delta still does not cut
    _tvw_put_all(rig.writer, units[10:15])
    _tvw_wait(lambda: rig.writer.totals.written == 15)
    clock[0] = 120.0
    _tvw_put_all(rig.writer, units[15:])
    totals = rig.writer.close()

    (segment,) = rig.seen.closed
    assert _tvw_read(segment) == units[:15]
    assert rig.seen.dropped == [(_tvw_at(units[15]), 15)]
    assert (totals.written, totals.dropped) == (15, 15) and _tvw_balanced(totals)


def test_no_filed_video_segment_can_pass_the_read_limit() -> None:
    """The hard cut is checked before each unit: the file then holds less than 24 MiB, plus the
    chunk not yet flushed (at most 1 MiB) and its message index (under 1 MiB), plus that unit (at
    most 1 MiB with its record), plus the summary and footer (under 1 MiB): under 28 MiB."""
    assert VIDEO_HARD_CUT_BYTES == rt.SEGMENT_MAX_BYTES + rt.SEGMENT_MAX_BYTES // 2
    mib = 1024 * 1024
    worst = VIDEO_HARD_CUT_BYTES + rt.SEGMENT_CHUNK_BYTES + mib + MEDIA_UNIT_MAX_BYTES + mib
    assert worst <= rt.SEGMENT_READ_MAX_BYTES


def test_an_idle_queue_closes_an_aged_segment_and_the_next_one_starts_at_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(video_segment_writer, "_VW_IDLE_SECONDS", 0.01)
    clock = [0.0]
    rig = _tvw_rig(tmp_path, max_seconds=60, monotonic=lambda: clock[0])
    units = [_tvw_unit(i) for i in range(20)]
    _tvw_put_all(rig.writer, units[:5])
    _tvw_wait(lambda: rig.writer.totals.written == 5)
    time.sleep(0.05)
    assert rig.seen.closed == []
    clock[0] = 60.0
    _tvw_wait(lambda: len(rig.seen.closed) == 1)
    _tvw_put_all(rig.writer, units[5:])
    totals = rig.writer.close()

    assert [(s.index, s.frame_count) for s in rig.seen.closed] == [(0, 5), (1, 5)]
    assert _tvw_read(rig.seen.closed[1]) == units[15:]
    assert rig.seen.dropped == [(_tvw_at(units[5]), 10)]
    assert _tvw_balanced(totals)


def test_a_full_byte_queue_refuses_without_blocking_and_drops_to_the_next_key(
    tmp_path: Path,
) -> None:
    gate = _TvwGate()
    rig = _tvw_rig(tmp_path, next_index=gate, queue_max_bytes=35_000)
    units = [_tvw_unit(i, pad=10_000) for i in range(16)]
    assert rig.writer.put(units[0])
    assert gate.entered.wait(5)
    _tvw_put_all(rig.writer, units[1:4])
    timings: list[float] = []
    answers: list[bool] = []
    for unit in units[4:6]:
        started = time.perf_counter()
        answers.append(rig.writer.put(unit))
        timings.append(time.perf_counter() - started)
    gate.release.set()
    _tvw_wait(lambda: rig.writer.totals.written == 4)
    for unit in units[6:]:  # one at a time, so the small queue never fills again
        assert rig.writer.put(unit)
        _tvw_wait(lambda: _tvw_balanced(rig.writer.totals))
    totals = rig.writer.close()

    assert answers == [False, False]
    assert max(timings) < 0.01
    (segment,) = rig.seen.closed
    assert _tvw_read(segment) == [*units[:4], units[15]]
    assert rig.seen.dropped == [(_tvw_at(units[6]), 9)]
    assert (totals.taken, totals.written, totals.dropped) == (14, 5, 9)


def test_the_budget_reached_closes_the_segment_and_stops_at_that_unit(tmp_path: Path) -> None:
    gate = _TvwGate()
    rig = _tvw_rig(tmp_path, budget=RecordingBudget(cap=1), next_index=gate)
    units = [_tvw_unit(i) for i in range(3)]
    _tvw_put_held(rig, gate, units)
    _tvw_wait(lambda: rig.writer.totals.stop_reason is not None)
    assert rig.writer.put(_tvw_unit(15)) is False
    totals = rig.writer.close()

    assert (totals.stop_reason, totals.stopped_at) == ("session_cap", _tvw_at(units[0]))
    assert [s.frame_count for s in rig.seen.closed] == [1]
    assert rig.budget.used == rig.seen.closed[0].bytes == totals.closed_bytes
    assert sum(count for _, count in rig.seen.dropped) == totals.dropped == 2
    assert _tvw_balanced(totals)


def test_a_budget_another_writer_filled_opens_no_segment(tmp_path: Path) -> None:
    budget = RecordingBudget(cap=10)
    budget.add(10)
    rig = _tvw_rig(tmp_path, budget=budget)
    unit = _tvw_unit(0)
    assert rig.writer.put(unit)
    totals = rig.writer.close()

    assert (totals.stop_reason, totals.stopped_at) == ("session_cap", _tvw_at(unit))
    assert list(tmp_path.iterdir()) == []
    assert rig.seen.closed == [] and rig.seen.dropped == [(_tvw_at(unit), 1)]


def test_no_index_left_stops_with_the_segment_limit(tmp_path: Path) -> None:
    gate = _TvwGate(limit=1)
    rig = _tvw_rig(tmp_path, max_bytes=1, next_index=gate)
    units = [_tvw_unit(i) for i in range(30)]
    _tvw_put_held(rig, gate, units)
    _tvw_wait(lambda: rig.writer.totals.stop_reason is not None)
    assert rig.writer.put(_tvw_unit(30)) is False
    totals = rig.writer.close()

    assert (totals.stop_reason, totals.stopped_at) == ("segment_limit", _tvw_at(units[15]))
    assert [(s.index, s.frame_count) for s in rig.seen.closed] == [(0, 15)]
    assert len(list(tmp_path.iterdir())) == 1
    assert sum(count for _, count in rig.seen.dropped) == totals.dropped == 15
    assert _tvw_balanced(totals)


def _tvw_writers(monkeypatch: pytest.MonkeyPatch, method: str, fake: Callable[..., None]) -> None:
    """Every MCAP writer the module makes has `method` replaced by `fake(real, **kwargs)`."""

    def making(*args: Any, **kwargs: Any) -> Writer:
        writer = Writer(*args, **kwargs)
        real = getattr(writer, method)
        monkeypatch.setattr(writer, method, lambda *args, **call: fake(real, *args, **call))
        return writer

    monkeypatch.setattr(video_segment_writer, "Writer", making)


def test_a_raise_in_the_thread_stops_the_writer_and_logs_the_ids_and_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls = [0]

    def flaky(real: Callable[..., None], *args: Any, **message: Any) -> None:
        calls[0] += 1
        if calls[0] == 2:
            raise RuntimeError("secret payload detail")
        real(*args, **message)

    _tvw_writers(monkeypatch, "add_message", flaky)
    gate = _TvwGate()
    rig = _tvw_rig(tmp_path, next_index=gate)
    units = [_tvw_unit(i) for i in range(3)]
    with caplog.at_level(logging.ERROR, logger=_TVW_LOGGER):
        _tvw_put_held(rig, gate, units)
        _tvw_wait(lambda: rig.writer.totals.stop_reason is not None)
        assert rig.writer.put(_tvw_unit(15)) is False
        odd = AccessUnit(key=True, capture_us=-1, payload=b"\x00\x00\x01\x65\x01", nal_types=(5,))
        assert rig.writer.put(odd) is False
        totals = rig.writer.close()

    assert (totals.stop_reason, totals.stopped_at) == ("writer_failed", _tvw_at(units[1]))
    assert [s.frame_count for s in rig.seen.closed] == [1]
    assert _tvw_read(rig.seen.closed[0]) == units[:1]
    assert _tvw_balanced(totals) and totals.dropped == 2
    failures = [r.getMessage() for r in caplog.records if r.name == _TVW_LOGGER]
    assert len(failures) == 1
    assert str(rig.run_id) in failures[0] and str(rig.stream.stream_id) in failures[0]
    assert "RuntimeError" in failures[0]
    assert "secret" not in caplog.text


def _tvw_no_footer(real: Callable[..., None], *args: Any, **call: Any) -> None:
    """An MCAP writer's `finish` that cannot write the footer."""
    raise OSError("disk full")


def test_a_segment_not_footered_is_deleted_and_its_units_counted_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tvw_writers(monkeypatch, "finish", _tvw_no_footer)
    rig = _tvw_rig(tmp_path)
    units = [_tvw_unit(i) for i in range(5)]
    _tvw_put_all(rig.writer, units)
    totals = rig.writer.close()

    assert list(tmp_path.iterdir()) == []
    assert rig.seen.closed == []
    assert rig.seen.dropped == [(_tvw_at(units[0]), 5)]
    assert (totals.written, totals.dropped, totals.stop_reason) == (0, 5, "writer_failed")
    assert rig.budget.used == 0


def test_close_with_nothing_written_leaves_no_file(tmp_path: Path) -> None:
    rig = _tvw_rig(tmp_path / "spool")
    totals = rig.writer.close()
    assert list((tmp_path / "spool").iterdir()) == []
    assert rig.seen.closed == [] and rig.seen.dropped == []
    assert totals == VideoTotals(0, 0, 0, 0, None, None)
    assert rig.writer.put(_tvw_unit(0)) is False
    assert rig.writer.close() == totals


def test_the_thread_is_named_for_the_run_and_the_stream(tmp_path: Path) -> None:
    rig = _tvw_rig(tmp_path)
    name = f"bench-video-{str(rig.run_id)[:8]}-{str(rig.stream.stream_id)[:8]}"
    assert name in {thread.name for thread in threading.enumerate()}
    rig.writer.close()
    assert name not in {thread.name for thread in threading.enumerate()}


def _tvw_refused(spool: Path) -> None:
    before = set(threading.enumerate())
    with pytest.raises(SpoolRefusedError):
        _tvw_rig(spool)
    assert set(threading.enumerate()) <= before  # no writer thread was started


def test_a_symlinked_spool_refuses_the_writer_and_writes_nothing(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    target.mkdir(mode=0o700)
    (tmp_path / "spool").symlink_to(target)
    _tvw_refused(tmp_path / "spool")
    assert list(target.iterdir()) == []


def test_another_users_spool_refuses_the_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spool = tmp_path / "spool"
    spool.mkdir(mode=0o700)
    uid = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: uid + 1)
    _tvw_refused(spool)
    monkeypatch.undo()
    assert list(spool.iterdir()) == []


def test_a_far_future_unit_is_written_but_the_segment_ends_at_now_plus_the_slack(
    tmp_path: Path,
) -> None:
    now = _TVW_BASE + timedelta(seconds=10)
    rig = _tvw_rig(tmp_path, now=lambda: now)
    first = _tvw_unit(0)
    far = _tvw_unit(1, base=now + timedelta(minutes=10))
    _tvw_put_all(rig.writer, [first, far])
    rig.writer.close()

    (segment,) = rig.seen.closed
    assert (segment.from_at, segment.to_at) == (_tvw_at(first), now + OVERVIEW_AHEAD_SLACK)
    assert _tvw_read(segment) == [first, far]


def test_a_far_future_unit_reaching_the_cap_stops_at_now_plus_the_slack(tmp_path: Path) -> None:
    now = _TVW_BASE + timedelta(seconds=10)
    rig = _tvw_rig(tmp_path, now=lambda: now, budget=RecordingBudget(cap=1))
    assert rig.writer.put(_tvw_unit(0, base=now + timedelta(minutes=10)))
    totals = rig.writer.close()

    assert (totals.stop_reason, totals.stopped_at) == ("session_cap", now + OVERVIEW_AHEAD_SLACK)
    (segment,) = rig.seen.closed
    assert segment.from_at == segment.to_at == now + OVERVIEW_AHEAD_SLACK


def test_an_app_gap_reaches_on_dropped_ordered_and_clamped(tmp_path: Path) -> None:
    now = _TVW_BASE + timedelta(seconds=10)
    rig = _tvw_rig(tmp_path, now=lambda: now)
    early, late = _tvw_us(_TVW_BASE), _tvw_us(_TVW_BASE + timedelta(seconds=2))
    rig.writer.gap(late, early, 4)
    far = _tvw_us(now + timedelta(minutes=10))
    rig.writer.gap(far + 1_000_000, far, 3)
    totals = rig.writer.close()

    assert rig.seen.dropped == [(_TVW_BASE, 4), (now + OVERVIEW_AHEAD_SLACK, 3)]
    assert totals == VideoTotals(0, 0, 0, 0, None, None)  # the app's drops were never taken


def test_a_gap_after_close_is_not_passed_on(tmp_path: Path) -> None:
    rig = _tvw_rig(tmp_path)
    rig.writer.close()
    rig.writer.gap(0, 10, 1)
    assert rig.seen.dropped == []


def test_a_put_racing_close_is_written_or_refused_never_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`close` runs to its end between a put's refusing check and its enqueue: the put's unit
    is still written, never left behind the stop."""
    rig = _tvw_rig(tmp_path)
    writer = rig.writer
    assert writer.put(_tvw_unit(0))
    _tvw_wait(lambda: writer.totals.written == 1)
    real = writer._queue.put_nowait
    closed, finished = threading.Event(), [VideoTotals(0, 0, 0, 0, None, None)]

    def closing() -> None:
        finished[0] = writer.close()
        closed.set()

    closer = threading.Thread(target=closing)

    def late(item: object) -> None:
        closer.start()
        closed.wait(0.5)  # unfixed: close reaches its stop before this unit is queued
        real(item)

    monkeypatch.setattr(writer._queue, "put_nowait", late)
    taken = writer.put(_tvw_unit(1))
    closer.join(5)

    totals = finished[0]
    assert _tvw_balanced(totals)
    assert totals.written == (2 if taken else 1)
    assert writer._queue.empty()
