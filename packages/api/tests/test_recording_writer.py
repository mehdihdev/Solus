"""SOLUSDEV-330 P4-05: the segment writer (P4 spec 1.4). A run's packets go to MCAP segments on a
writer thread: one json channel a device, cuts at a size and an age, the session cap, the segment
limit, a refused pre-1970 packet, a failed thread and the spool sweep. Pure: no database."""

import logging
import os
import stat
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from mcap.reader import make_reader
from solus_api.graph import codec
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.runs import recording_writer
from solus_api.livebench.runs.recording_reader import recording_uncovered
from solus_api.livebench.runs.recording_types import (
    SEGMENT_MAX_BYTES,
    SEGMENT_MAX_SECONDS,
    RunRecording,
)
from solus_api.livebench.runs.recording_writer import (
    SegmentClosed,
    SegmentWriter,
    WriterTotals,
    sweep_spool,
)
from solus_api.livebench.runs.run_overview import OVERVIEW_AHEAD_SLACK

_TRW_BASE = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)
_TRW_LOGGER = "solus_api.livebench.runs.recording_writer"


@dataclass
class _TrwSeen:
    """What the writer handed on: closed segments and dropped messages."""

    closed: list[SegmentClosed] = field(default_factory=list)
    dropped: list[tuple[datetime, int]] = field(default_factory=list)

    def on_closed(self, segment: SegmentClosed) -> None:
        self.closed.append(segment)

    def on_dropped(self, at: datetime, count: int) -> None:
        self.dropped.append((at, count))


def _trw_packet(device: str, i: int, *, base: datetime = _TRW_BASE) -> TelemetryPacket:
    return TelemetryPacket(
        device_id=device,
        timestamp=base + timedelta(milliseconds=i),
        values={"position": float(i)},
        seq=i,
    )


def _trw_ns(moment: datetime) -> int:
    return (moment - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1) * 1_000


def _trw_writer(spool: Path, seen: _TrwSeen, **kwargs: Any) -> tuple[SegmentWriter, UUID]:
    run_id = uuid4()
    writer = SegmentWriter(
        spool, run_id, on_closed=seen.on_closed, on_dropped=seen.on_dropped, **kwargs
    )
    return writer, run_id


def _trw_wait(predicate: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("the writer thread did not get there in time")
        time.sleep(0.002)


def _trw_messages(path: Path) -> Iterator[tuple[str, int, int, bytes]]:
    with path.open("rb") as stream:
        for _schema, channel, message in make_reader(stream).iter_messages():
            yield channel.topic, message.log_time, message.publish_time, message.data


def _trw_balanced(totals: WriterTotals) -> bool:
    return totals.queued == totals.written + totals.dropped


def test_one_segment_holds_every_message_on_three_topics(tmp_path: Path) -> None:
    seen = _TrwSeen()
    writer, run_id = _trw_writer(tmp_path / "spool", seen)
    packets = [_trw_packet(f"servo-{i % 3}", i) for i in range(1000)]
    for i, packet in enumerate(packets):
        producer_at = packet.timestamp - timedelta(seconds=5) if i % 3 == 0 else None
        assert writer.put(packet, producer_at) is True
    totals = writer.close()

    assert [s.index for s in seen.closed] == [0]
    segment = seen.closed[0]
    assert segment.path == tmp_path / "spool" / f"{run_id}-00000.mcap"
    assert segment.message_count == 1000
    assert segment.bytes == segment.path.stat().st_size
    assert (segment.from_at, segment.to_at) == (packets[0].timestamp, packets[-1].timestamp)
    rows = list(_trw_messages(segment.path))
    assert len(rows) == 1000
    assert {topic for topic, *_ in rows} == {"servo-0", "servo-1", "servo-2"}
    for i, (topic, log_time, publish_time, data) in enumerate(rows):
        assert topic == packets[i].device_id
        assert log_time == _trw_ns(packets[i].timestamp)
        lag = 5_000_000_000 if i % 3 == 0 else 0
        assert publish_time == log_time - lag
        assert codec.decode_json(data) == packets[i]
    assert totals.queued == totals.written == 1000
    assert (totals.dropped, totals.stop_reason, totals.stopped_at) == (0, None, None)
    assert totals.closed_bytes == segment.bytes
    assert seen.dropped == []


def test_channels_are_json_with_the_packet_schema(tmp_path: Path) -> None:
    seen = _TrwSeen()
    writer, _ = _trw_writer(tmp_path, seen)
    writer.put(_trw_packet("servo-a", 0), None)
    writer.put(_trw_packet("servo-b", 1), None)
    writer.close()
    with seen.closed[0].path.open("rb") as stream:
        summary = make_reader(stream).get_summary()
    assert summary is not None
    assert sorted(c.topic for c in summary.channels.values()) == ["servo-a", "servo-b"]
    assert {c.message_encoding for c in summary.channels.values()} == {"json"}
    schemas = list(summary.schemas.values())
    assert [(s.name, s.encoding, s.data) for s in schemas] == [
        ("solus.TelemetryPacket", "jsonschema", b"{}")
    ]


def test_a_publish_time_before_1970_is_the_log_time(tmp_path: Path) -> None:
    seen = _TrwSeen()
    writer, _ = _trw_writer(tmp_path, seen)
    writer.put(_trw_packet("servo-a", 0), datetime(1969, 6, 1, tzinfo=UTC))
    writer.close()
    [(_, log_time, publish_time, _)] = list(_trw_messages(seen.closed[0].path))
    assert publish_time == log_time


def test_a_segment_closes_at_max_bytes_and_files_are_private(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    seen = _TrwSeen()
    writer, run_id = _trw_writer(spool, seen, max_bytes=1)
    for i in range(3):
        assert writer.put(_trw_packet("servo-a", i), None)
    totals = writer.close()

    assert stat.S_IMODE(spool.stat().st_mode) == 0o700
    assert [s.index for s in seen.closed] == [0, 1, 2]
    assert [s.message_count for s in seen.closed] == [1, 1, 1]
    names = sorted(p.name for p in spool.iterdir())
    assert names == [f"{run_id}-{i:05d}.mcap" for i in range(3)]
    for segment in seen.closed:
        assert stat.S_IMODE(segment.path.stat().st_mode) == 0o600
    assert totals.closed_bytes == sum(s.bytes for s in seen.closed)
    assert totals.written == 3


def test_a_segment_closes_at_max_seconds_while_the_queue_is_idle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recording_writer, "_RW_IDLE_SECONDS", 0.01)
    clock = [100.0]
    seen = _TrwSeen()
    writer, run_id = _trw_writer(tmp_path, seen, max_seconds=60, monotonic=lambda: clock[0])
    writer.put(_trw_packet("servo-a", 0), None)
    _trw_wait(lambda: writer.totals.written == 1)
    time.sleep(0.05)
    assert seen.closed == []
    clock[0] = 160.0
    _trw_wait(lambda: len(seen.closed) == 1)
    writer.put(_trw_packet("servo-a", 1), None)
    writer.close()

    assert [(s.index, s.message_count) for s in seen.closed] == [(0, 1), (1, 1)]
    assert seen.closed[1].path.name == f"{run_id}-00001.mcap"


def test_a_segment_closes_at_max_seconds_before_a_message(tmp_path: Path) -> None:
    clock = [0.0]
    seen = _TrwSeen()
    writer, _ = _trw_writer(tmp_path, seen, max_seconds=60, monotonic=lambda: clock[0])
    writer.put(_trw_packet("servo-a", 0), None)
    _trw_wait(lambda: writer.totals.written == 1)
    clock[0] = 60.0
    writer.put(_trw_packet("servo-a", 1), None)
    writer.close()
    assert [(s.index, s.message_count) for s in seen.closed] == [(0, 1), (1, 1)]


def test_a_full_queue_refuses_a_put_without_blocking(tmp_path: Path) -> None:
    entered, release = threading.Event(), threading.Event()
    seen = _TrwSeen()

    def blocking(segment: SegmentClosed) -> None:
        entered.set()
        release.wait(10)
        seen.on_closed(segment)

    writer = SegmentWriter(
        tmp_path,
        uuid4(),
        on_closed=blocking,
        on_dropped=seen.on_dropped,
        max_bytes=1,
        queue_max=4,
    )
    writer.put(_trw_packet("servo-a", 0), None)
    writer.put(_trw_packet("servo-a", 1), None)
    assert entered.wait(5)
    timings: list[float] = []
    answers: list[bool] = []
    for i in range(2, 8):
        started = time.perf_counter()
        answers.append(writer.put(_trw_packet("servo-a", i), None))
        timings.append(time.perf_counter() - started)
    release.set()
    totals = writer.close()

    assert answers == [True, True, True, True, False, False]
    assert max(timings) < 0.001
    assert totals.queued == 6
    assert totals.written == 6
    assert _trw_balanced(totals)


def test_the_session_cap_closes_the_segment_and_stops(tmp_path: Path) -> None:
    seen = _TrwSeen()
    writer, _ = _trw_writer(tmp_path, seen, stop_bytes=1)
    first = _trw_packet("servo-a", 0)
    for i in range(3):
        writer.put(_trw_packet("servo-a", i), None)
    _trw_wait(lambda: writer.totals.stop_reason is not None)
    assert writer.put(_trw_packet("servo-a", 9), None) is False
    totals = writer.close()

    assert totals.stop_reason == "session_cap"
    assert totals.stopped_at == first.timestamp
    assert totals.written == 1
    assert [s.message_count for s in seen.closed] == [1]
    assert _trw_balanced(totals)
    assert sum(count for _, count in seen.dropped) == totals.dropped


def test_the_segment_limit_stops_the_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recording_writer, "MAX_SEGMENTS", 2)
    seen = _TrwSeen()
    writer, _ = _trw_writer(tmp_path, seen, max_bytes=1)
    packets = [_trw_packet("servo-a", i) for i in range(3)]
    for packet in packets:
        writer.put(packet, None)
    _trw_wait(lambda: writer.totals.stop_reason is not None)
    assert writer.put(_trw_packet("servo-a", 9), None) is False
    totals = writer.close()

    assert totals.stop_reason == "segment_limit"
    assert totals.stopped_at == packets[2].timestamp
    assert [s.index for s in seen.closed] == [0, 1]
    assert seen.dropped == [(packets[2].timestamp, 1)]
    assert len(list(tmp_path.iterdir())) == 2
    assert _trw_balanced(totals)


def test_a_packet_stamped_before_1970_is_refused_and_the_writer_goes_on(tmp_path: Path) -> None:
    seen = _TrwSeen()
    writer, _ = _trw_writer(tmp_path, seen)
    odd = TelemetryPacket.model_construct(
        device_id="servo-a",
        timestamp=datetime(1969, 12, 31, 23, 59, tzinfo=UTC),
        values={"position": 1.0},
        schema_version=1,
        seq=None,
        units={},
    )
    assert writer.put(odd, None) is False
    assert writer.put(_trw_packet("servo-a", 0), None) is True
    totals = writer.close()

    assert (totals.queued, totals.written, totals.stop_reason) == (1, 1, None)
    assert [s.message_count for s in seen.closed] == [1]


def test_a_packet_past_the_safe_range_is_refused(tmp_path: Path) -> None:
    seen = _TrwSeen()
    writer, _ = _trw_writer(tmp_path, seen)
    far = _trw_packet("servo-a", 0, base=datetime(9000, 1, 1, tzinfo=UTC))
    assert writer.put(far, None) is False
    assert writer.put(_trw_packet("servo-a", 0), datetime(9000, 1, 1, tzinfo=UTC)) is True
    totals = writer.close()
    assert (totals.written, totals.stop_reason) == (1, None)
    [(_, log_time, publish_time, _)] = list(_trw_messages(seen.closed[0].path))
    assert publish_time == log_time


def test_an_exception_in_the_thread_stops_the_writer_and_logs_the_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls = [0]
    real = codec.encode_json

    def flaky(packet: TelemetryPacket) -> str:
        calls[0] += 1
        if calls[0] == 2:
            raise RuntimeError("secret payload detail")
        return real(packet)

    monkeypatch.setattr(recording_writer, "encode_json", flaky)
    seen = _TrwSeen()
    writer, run_id = _trw_writer(tmp_path, seen)
    broken = _trw_packet("servo-a", 1)
    with caplog.at_level(logging.ERROR, logger=_TRW_LOGGER):
        writer.put(_trw_packet("servo-a", 0), None)
        writer.put(broken, None)
        _trw_wait(lambda: writer.totals.stop_reason is not None)
        assert writer.put(_trw_packet("servo-a", 2), None) is False
        totals = writer.close()

    assert totals.stop_reason == "writer_failed"
    assert totals.stopped_at == broken.timestamp
    assert [s.message_count for s in seen.closed] == [1]
    assert list(_trw_messages(seen.closed[0].path))[0][0] == "servo-a"
    assert seen.dropped == [(broken.timestamp, 1)]
    assert _trw_balanced(totals)
    failures = [r.getMessage() for r in caplog.records if r.name == _TRW_LOGGER]
    assert len(failures) == 1
    assert str(run_id) in failures[0]
    assert "RuntimeError" in failures[0]
    assert "secret" not in caplog.text


def test_close_with_nothing_written_leaves_no_file(tmp_path: Path) -> None:
    seen = _TrwSeen()
    writer, _ = _trw_writer(tmp_path / "spool", seen)
    totals = writer.close()
    assert list((tmp_path / "spool").iterdir()) == []
    assert seen.closed == []
    assert totals == WriterTotals(
        queued=0, written=0, dropped=0, closed_bytes=0, stopped_at=None, stop_reason=None
    )
    assert writer.put(_trw_packet("servo-a", 0), None) is False


def _trw_aged(path: Path) -> None:
    """`path` last written longer ago than a segment stays open: a crash's leftover."""
    then = time.time() - SEGMENT_MAX_SECONDS - 5
    os.utime(path, (then, then))


def test_sweep_spool_deletes_only_other_runs_files(tmp_path: Path) -> None:
    kept, other = uuid4(), uuid4()
    names = [f"{kept}-00000.mcap", f"{other}-00000.mcap", f"{other}-00001.mcap"]
    for name in [*names, "notes.txt", "garbage-00001.mcap"]:
        (tmp_path / name).write_bytes(b"x")
        _trw_aged(tmp_path / name)

    assert sweep_spool(tmp_path, keep={kept}) == 2
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(
        [f"{kept}-00000.mcap", "garbage-00001.mcap", "notes.txt"]
    )
    assert sweep_spool(tmp_path / "absent", keep=set()) == 0


def test_sweep_spool_never_deletes_a_file_younger_than_a_segment(tmp_path: Path) -> None:
    young, old = uuid4(), uuid4()
    for run_id in (young, old):
        (tmp_path / f"{run_id}-00000.mcap").write_bytes(b"x")
    _trw_aged(tmp_path / f"{old}-00000.mcap")

    assert sweep_spool(tmp_path, keep=set()) == 1
    assert [p.name for p in tmp_path.iterdir()] == [f"{young}-00000.mcap"]


def test_a_segment_whose_file_vanished_is_handed_on_and_the_writer_goes_on(
    tmp_path: Path,
) -> None:
    seen = _TrwSeen()
    clock = [0.0]
    writer, run_id = _trw_writer(tmp_path, seen, monotonic=lambda: clock[0])
    for i in range(3):
        assert writer.put(_trw_packet("servo-a", i), None)
    _trw_wait(lambda: writer.totals.written == 3)
    (first,) = tmp_path.glob(f"{run_id}-*.mcap")
    first.unlink()  # another process's sweep, a temp cleaner
    clock[0] = SEGMENT_MAX_SECONDS + 1  # the next packet seals the vanished segment
    for i in range(3, 5):
        assert writer.put(_trw_packet("servo-a", i), None)
    totals = writer.close()

    assert totals.stop_reason is None  # never `writer_failed`
    assert [(c.index, c.message_count) for c in seen.closed] == [(0, 3), (1, 2)]
    assert seen.closed[0].path == first and seen.closed[0].bytes > 0
    with pytest.raises(FileNotFoundError):  # the upload's read-back fails: a counted gap
        recording_writer.read_segment(first)
    assert seen.closed[1].bytes == seen.closed[1].path.stat().st_size
    assert totals.queued == totals.written + totals.dropped == 5


def test_the_device_past_the_bound_is_dropped_and_counted(tmp_path: Path) -> None:
    seen = _TrwSeen()
    writer, _ = _trw_writer(tmp_path, seen)
    packets = [_trw_packet(f"dev-{i:04d}", i) for i in range(4097)]
    for packet in packets:
        assert writer.put(packet, None)
    totals = writer.close()

    assert (totals.written, totals.dropped) == (4096, 1)
    assert seen.dropped == [(packets[-1].timestamp, 1)]
    topics = {topic for topic, *_ in _trw_messages(seen.closed[0].path)}
    assert len(topics) == 4096
    assert "dev-4096" not in topics


def test_a_segment_spans_its_earliest_and_latest_message_out_of_order(tmp_path: Path) -> None:
    """A board at T, then a lagging simulator's packet at T - 400 ms: the segment's span is
    the earliest and the latest message, never an inverted pair."""
    seen = _TrwSeen()
    writer, _ = _trw_writer(tmp_path, seen)
    board = _trw_packet("board", 1000)
    lagging = _trw_packet("sim", 600)
    assert writer.put(board, None) and writer.put(lagging, None)
    totals = writer.close()

    (closed,) = seen.closed
    assert (closed.from_at, closed.to_at) == (lagging.timestamp, board.timestamp)
    assert closed.message_count == 2 and totals.written == 2


def test_a_far_future_packet_never_moves_a_segments_span_past_the_runs_span(
    tmp_path: Path,
) -> None:
    """P4 review round 2 (T2.1): a wall-basis board stamps one packet 70 years ahead. It is
    written (the segment still holds it), but the span the segment states ends no later than
    the newest arrival plus `OVERVIEW_AHEAD_SLACK`, the span the overview draws (O5)."""
    arrival = _TRW_BASE + timedelta(seconds=10)
    seen = _TrwSeen()
    writer, _ = _trw_writer(tmp_path, seen, now=lambda: arrival)
    board = _trw_packet("board", 1000)
    glitch = _trw_packet("board", 2000, base=_TRW_BASE + timedelta(days=70 * 365))
    assert writer.put(board, None) and writer.put(glitch, None)
    totals = writer.close()

    (closed,) = seen.closed
    assert (closed.from_at, closed.to_at) == (board.timestamp, arrival + OVERVIEW_AHEAD_SLACK)
    assert closed.message_count == 2 and totals.written == 2
    assert [log for _, log, _, _ in _trw_messages(closed.path)][-1] == _trw_ns(glitch.timestamp)


def test_a_segment_opened_by_a_far_future_packet_starts_at_the_runs_span(tmp_path: Path) -> None:
    arrival = _TRW_BASE + timedelta(seconds=10)
    seen = _TrwSeen()
    writer, _ = _trw_writer(tmp_path, seen, now=lambda: arrival)
    glitch = _trw_packet("board", 0, base=_TRW_BASE + timedelta(days=70 * 365))
    assert writer.put(glitch, None) and writer.put(_trw_packet("board", 500), None)
    writer.close()

    (closed,) = seen.closed
    edge = arrival + OVERVIEW_AHEAD_SLACK
    assert (closed.from_at, closed.to_at) == (_TRW_BASE + timedelta(milliseconds=500), edge)


def test_a_far_future_packet_reaching_the_session_cap_stops_at_the_runs_span(
    tmp_path: Path,
) -> None:
    """P4 review round 3 (U2.2): the packet whose write reaches the session cap is stamped 70
    years ahead. `stopped_at` is the clamped time a segment's span takes, never the raw stamp,
    so a window past the real stop reads as not covered."""
    arrival = _TRW_BASE + timedelta(seconds=10)
    seen = _TrwSeen()
    writer, _ = _trw_writer(tmp_path, seen, stop_bytes=1, now=lambda: arrival)
    glitch = _trw_packet("board", 0, base=_TRW_BASE + timedelta(days=70 * 365))
    assert writer.put(glitch, None)
    totals = writer.close()

    edge = arrival + OVERVIEW_AHEAD_SLACK
    assert (totals.stop_reason, totals.stopped_at) == ("session_cap", edge)
    recording = RunRecording(mode="full", stopped_at=totals.stopped_at, stop_reason="session_cap")
    assert recording_uncovered(recording, edge + timedelta(seconds=1), edge + timedelta(hours=1))


def test_a_writer_failure_on_a_far_future_packet_stops_at_the_runs_span(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(packet: TelemetryPacket) -> str:
        raise RuntimeError("no encoder")

    monkeypatch.setattr(recording_writer, "encode_json", broken)
    arrival = _TRW_BASE + timedelta(seconds=10)
    seen = _TrwSeen()
    writer, _ = _trw_writer(tmp_path, seen, now=lambda: arrival)
    assert writer.put(_trw_packet("board", 0, base=_TRW_BASE + timedelta(days=70 * 365)), None)
    totals = writer.close()

    assert (totals.stop_reason, totals.stopped_at) == (
        "writer_failed",
        arrival + OVERVIEW_AHEAD_SLACK,
    )


def test_a_put_racing_close_is_written_or_refused_never_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`close` runs to its end between a put's refusing check and its enqueue (the K4 abort,
    the final save): the put's packet is still written, never left behind the stop."""
    seen = _TrwSeen()
    writer, _ = _trw_writer(tmp_path, seen)
    assert writer.put(_trw_packet("servo-a", 0), None)
    _trw_wait(lambda: writer.totals.written == 1)
    real = writer._queue.put_nowait
    closed, finished = threading.Event(), [WriterTotals(0, 0, 0, 0, None, None)]

    def closing() -> None:
        finished[0] = writer.close()
        closed.set()

    closer = threading.Thread(target=closing)

    def late(item: object) -> None:
        closer.start()
        closed.wait(0.5)  # unfixed: close reaches its stop before this packet is queued
        real(item)

    monkeypatch.setattr(writer._queue, "put_nowait", late)
    taken = writer.put(_trw_packet("servo-a", 1), None)
    closer.join(5)

    totals = finished[0]
    assert _trw_balanced(totals)
    assert totals.written == (2 if taken else 1)
    assert writer._queue.empty()


_TRW_MESSAGE_HEAD = 31  # an MCAP message record past its data: opcode, length, channel, seq, times


def _trw_chunked(path: Path) -> tuple[int, int, int]:
    """A segment's bytes before compression: its chunk indexes' sum, its message records' sum,
    and its largest message record."""
    with path.open("rb") as stream:
        reader = make_reader(stream)
        summary = reader.get_summary()
        records = [_TRW_MESSAGE_HEAD + len(m.data) for _s, _c, m in reader.iter_messages()]
    assert summary is not None
    return sum(i.uncompressed_size for i in summary.chunk_indexes), sum(records), max(records)


def test_a_compressible_stream_is_cut_at_the_uncompressed_bound(tmp_path: Path) -> None:
    bound = 20_000
    seen = _TrwSeen()
    writer, _ = _trw_writer(tmp_path, seen, max_uncompressed=bound)
    for i in range(1000):  # identical packets but for their time: they compress very well
        assert writer.put(_trw_packet("servo-a", i), None)
    totals = writer.close()

    assert totals.written == 1000 and len(seen.closed) > 2
    assert all(s.bytes < SEGMENT_MAX_BYTES // 100 for s in seen.closed)
    assert sum(s.message_count for s in seen.closed) == 1000
    for i, segment in enumerate(seen.closed):
        chunked, records, packet = _trw_chunked(segment.path)
        assert chunked <= bound + packet  # never more than the bound plus one packet
        assert chunked - records < 1024  # the rest is the schema and the channel
        if i < len(seen.closed) - 1:
            assert (
                chunked >= bound - 1024
            )  # cut at the bound (its headers over-counted), not before
