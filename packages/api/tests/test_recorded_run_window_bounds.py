"""SOLUSDEV-330 P4 review round 1 (S3.4 to S3.7): the bounds of a window read from a run's
full-rate recording (docs/api/bench-runs.md, "Reading a run's signals").

- S3.4: a window folds each packet into its buckets as the segment is decoded; it never holds a
  list of decoded packets, keeps at most 64 channels, and draws what the sample path draws.
- S3.5: a window the recorded segments do not wholly cover (past a session cap's or a writer
  failure's stop, over a gap, past the last segment of a run that lost messages) is truncated.
- S3.6: a huge `from_ms` or `to_ms` never raises an OverflowError.
- S3.7: `windows` reads the recording once for every width it is asked.
No database: the reader is handed a fake fetch.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import timedelta
from typing import Any, ClassVar

import pytest
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.runs import run_signal_reader
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.recording_reader import iter_segment
from solus_api.livebench.runs.recording_types import RunRecording, SegmentGap
from solus_api.livebench.runs.run_signal_reader import RecordedRunReader, manifest_window
from solus_api.models import GraphEntity
from test_recorded_run_reader import (
    _TRD_ELBOW,
    _TRD_SERVO_A,
    _TRD_START,
    _trd_manifest,
    _trd_overview_row,
    _trd_packet,
    _trd_ramp,
    _trd_record,
    _trd_window,
    _TrdFetch,
)


def _rwb_wide(ms: int, signals: int) -> TelemetryPacket:
    """Servo A at `ms` with `signals` channels `s000`.. each valued `ms / 100 + i`."""
    return TelemetryPacket(
        device_id=_TRD_SERVO_A,
        timestamp=_TRD_START + timedelta(milliseconds=ms),
        values={f"s{i:03d}": ms / 100 + i for i in range(signals)},
        units={f"s{i:03d}": "deg" for i in range(signals)},
    )


def _rwb_with_recording(record: GraphEntity, recording: RunRecording) -> GraphEntity:
    record.attrs = {**record.attrs, run_store.RECORDING: recording.model_dump(mode="json")}
    return record


class _RwbTracked:
    """A decoded packet as the fold reads it, counting how many are alive at once."""

    __slots__ = ("__weakref__", "device_id", "timestamp", "units", "values")
    alive: ClassVar[int] = 0
    most: ClassVar[int] = 0

    def __init__(self, packet: Any) -> None:
        self.device_id, self.timestamp = packet.device_id, packet.timestamp
        self.values, self.units = packet.values, packet.units
        type(self).alive += 1
        type(self).most = max(type(self).most, type(self).alive)

    def __del__(self) -> None:
        type(self).alive -= 1


# ------------------------------------------------------------------------------ S3.4


async def test_a_window_holds_no_list_of_decoded_packets(monkeypatch: pytest.MonkeyPatch) -> None:
    real = iter_segment

    def tracked(data: bytes, **kwargs: Any) -> Iterator[Any]:
        return (_RwbTracked(packet) for packet in real(data, **kwargs))

    monkeypatch.setattr(run_signal_reader, "iter_segment", tracked)
    _RwbTracked.alive = _RwbTracked.most = 0
    fetch = _TrdFetch()
    manifest = _trd_manifest(segments=[fetch.hold(_trd_ramp(_TRD_SERVO_A, 0, 300_000, 10))])

    window = await _trd_window(
        RecordedRunReader(fetch), _trd_record(300_000), manifest, from_ms=0, to_ms=300_000
    )

    assert window.source == "recording" and window.series[0].hi[-1] == 2999.9
    assert _RwbTracked.most <= 2  # 30,000 packets read, never more than one or two held


async def test_a_folded_window_draws_what_the_sample_path_draws() -> None:
    fetch = _TrdFetch()
    packets = [_rwb_wide(ms, 3) for ms in range(0, 20_000, 37)]
    manifest = _trd_manifest(segments=[fetch.hold(packets[:300]), fetch.hold(packets[300:], 1)])
    sample = _trd_manifest(packets=packets)
    asks: list[dict[str, Any]] = [
        {"from_ms": 1000, "to_ms": 15_000, "points": 50},
        {"from_ms": 0, "to_ms": 19_999, "points": 7, "signals": ["s001"]},
        {"from_ms": 3000, "to_ms": 3500, "points": 2000},
    ]

    for ask in asks:
        read = await _trd_window(RecordedRunReader(fetch), _trd_record(20_000), manifest, **ask)
        drawn = manifest_window(
            sample,
            [_TRD_ELBOW],
            ask.get("signals"),
            ask["from_ms"],
            ask["to_ms"],
            ask["points"],
            origin=_TRD_START,
        )
        assert read.series == drawn.series and read.bucket_ms == drawn.bucket_ms
        assert (read.source, read.truncated) == ("recording", False)


async def test_a_window_asked_for_one_signal_folds_only_that_signal() -> None:
    fetch = _TrdFetch()
    manifest = _trd_manifest(
        segments=[fetch.hold([_rwb_wide(ms, 256) for ms in range(0, 2000, 10)])]
    )

    window = await _trd_window(
        RecordedRunReader(fetch),
        _trd_record(2000),
        manifest,
        signals=["s007"],
        from_ms=0,
        to_ms=2000,
        points=20,
    )

    assert [series.signal for series in window.series] == ["s007"]
    assert window.series[0].lo[0] == 7.0 and window.truncated is False


async def test_a_window_keeps_the_first_64_channels_and_says_it_left_the_rest_out() -> None:
    fetch = _TrdFetch()
    packets = [_rwb_wide(ms, 100) for ms in range(0, 1000, 100)]
    manifest = _trd_manifest(segments=[fetch.hold(packets)])
    sample = _trd_manifest(packets=packets)

    window = await _trd_window(
        RecordedRunReader(fetch), _trd_record(1000), manifest, from_ms=0, to_ms=1000, points=16
    )

    drawn = manifest_window(sample, [_TRD_ELBOW], None, 0, 1000, 16, origin=_TRD_START)
    assert [series.signal for series in window.series] == [f"s{i:03d}" for i in range(64)]
    assert window.series == drawn.series and window.truncated is drawn.truncated is True


# ------------------------------------------------------------------------------ S3.5


def _rwb_capped(stopped_ms: int | None = None, **recording: Any) -> tuple[_TrdFetch, Any, Any]:
    """A 30 s run whose two segments hold its first 10 s at full rate (the sample runs on)."""
    fetch = _TrdFetch()
    segments = [fetch.hold(_trd_ramp(_TRD_SERVO_A, 5000 * n, 5000 * (n + 1)), n) for n in range(2)]
    manifest = _trd_manifest(segments=segments, packets=_trd_ramp(_TRD_SERVO_A, 0, 30_000, 1000))
    stopped = None if stopped_ms is None else _TRD_START + timedelta(milliseconds=stopped_ms)
    state = RunRecording(mode="full", segments=segments, stopped_at=stopped, **recording)
    return fetch, manifest, _rwb_with_recording(_trd_record(30_000), state)


async def test_a_window_past_the_session_caps_stop_is_truncated() -> None:
    fetch, manifest, record = _rwb_capped(10_000, stop_reason="session_cap")
    reader = RecordedRunReader(fetch)

    after = await _trd_window(reader, record, manifest, from_ms=15_000, to_ms=25_000, points=10)
    across = await _trd_window(reader, record, manifest, from_ms=5000, to_ms=25_000, points=10)
    before = await _trd_window(reader, record, manifest, from_ms=2000, to_ms=8000, points=10)
    to_the_end = await _trd_window(reader, record, manifest, from_ms=2000, points=10)

    assert (after.truncated, after.series) == (True, [])
    assert across.truncated is True and across.series[0].lo[0] == 50.0
    assert before.truncated is False and before.series
    assert to_the_end.truncated is True


async def test_a_window_after_a_writer_failure_is_truncated() -> None:
    fetch, manifest, record = _rwb_capped(10_000, stop_reason="writer_failed")

    window = await _trd_window(
        RecordedRunReader(fetch), record, manifest, from_ms=12_000, to_ms=20_000, points=10
    )

    assert window.truncated is True


async def test_a_window_over_a_gap_is_truncated_and_one_beside_it_is_not() -> None:
    gap = SegmentGap(
        from_at=_TRD_START + timedelta(seconds=6),
        to_at=_TRD_START + timedelta(seconds=7),
        count=40,
    )
    fetch, manifest, record = _rwb_capped(gaps=[gap], dropped=40)
    reader = RecordedRunReader(fetch)

    over = await _trd_window(reader, record, manifest, from_ms=5500, to_ms=6500, points=10)
    beside = await _trd_window(reader, record, manifest, from_ms=1000, to_ms=4000, points=10)

    assert (over.truncated, beside.truncated) == (True, False)


async def test_a_window_past_the_last_segment_of_a_run_that_lost_messages_is_truncated() -> None:
    fetch, manifest, record = _rwb_capped(dropped=12)
    reader = RecordedRunReader(fetch)

    past = await _trd_window(reader, record, manifest, from_ms=8000, to_ms=20_000, points=10)
    within = await _trd_window(reader, record, manifest, from_ms=1000, to_ms=4000, points=10)

    assert (past.truncated, within.truncated) == (True, False)


async def test_a_wholly_recorded_run_reads_untruncated_to_its_end() -> None:
    fetch, manifest, record = _rwb_capped()

    window = await _trd_window(RecordedRunReader(fetch), record, manifest, from_ms=1000, points=10)

    assert window.truncated is False and window.to_ms == 9900


# ------------------------------------------------------------------------------ round 2


def _rwb_spanned(**recording: Any) -> tuple[_TrdFetch, Any, Any]:
    """`_rwb_capped` whose run dropped 5 messages at 1 to 2 s, every one of them in its gap."""
    gap = SegmentGap(
        from_at=_TRD_START + timedelta(seconds=1),
        to_at=_TRD_START + timedelta(seconds=2),
        count=5,
    )
    return _rwb_capped(gaps=[gap], dropped=5, **recording)


async def test_an_open_window_after_a_spanned_drop_is_not_truncated() -> None:
    """T2.4: a drop marks only a window its gap overlaps; one after it reads whole."""
    fetch, manifest, record = _rwb_spanned()
    reader = RecordedRunReader(fetch)

    after = await _trd_window(reader, record, manifest, from_ms=3000, points=10)
    over = await _trd_window(reader, record, manifest, from_ms=500, points=10)
    past = await _trd_window(reader, record, manifest, from_ms=3000, to_ms=20_000, points=10)

    assert (after.truncated, after.to_ms) == (False, 9900)
    assert over.truncated is True
    assert past.truncated is False  # every drop is in its gap, before the window


async def test_a_drop_with_no_span_marks_only_windows_reaching_the_runs_end() -> None:
    """T2.4: messages counted dropped that no gap spans (`dropped` past the gaps' counts) may
    lie anywhere after the last segment: a window reaching the run's end is truncated."""
    fetch, manifest, record = _rwb_capped(dropped=12)
    reader = RecordedRunReader(fetch)

    to_the_end = await _trd_window(reader, record, manifest, from_ms=3000, points=10)
    within = await _trd_window(reader, record, manifest, from_ms=1000, to_ms=4000, points=10)

    assert (to_the_end.truncated, within.truncated) == (True, False)


async def test_one_far_future_time_in_a_segment_never_widens_an_open_window() -> None:
    """T2.1: a segment of a recording whose last message is stamped 70 years ahead (a board's
    clock glitch, recorded before the writer bounded the span). With no `to_ms` the window ends
    at the run's end, never at that time, so its buckets keep their width."""
    fetch = _TrdFetch()
    glitch = _trd_packet(_TRD_SERVO_A, 70 * 365 * 86_400_000)
    segment = fetch.hold([*_trd_ramp(_TRD_SERVO_A, 0, 10_000), glitch])
    manifest = _trd_manifest(segments=[segment])

    window = await _trd_window(
        RecordedRunReader(fetch), _trd_record(10_000), manifest, from_ms=1000, points=10
    )

    assert (window.to_ms, window.bucket_ms) == (10_000, 901)
    (series,) = window.series
    assert series.t_ms[-1] == 1000 + 9 * 901 and series.hi[-1] == 99.0


async def test_one_far_future_sample_packet_never_flattens_a_segmentless_runs_open_window() -> None:
    """U2.1: an overview-only run (no segments: its windows read the sample) whose sample keeps
    one packet stamped 70 years ahead. An open window of the ended run ends at the earlier of its
    last sample packet and its `ended_at`, as the segmented path does, so its 300 real samples
    fall in 300 buckets, not all in bucket 0."""
    glitch = _trd_packet(_TRD_SERVO_A, 70 * 365 * 86_400_000)
    manifest = _trd_manifest(
        packets=[*_trd_ramp(_TRD_SERVO_A, 0, 300_000, 1000), glitch],
        overview=[_trd_overview_row(_TRD_SERVO_A, 300, 1000)],
        bucket_ms=1000,
    )
    fetch = _TrdFetch()

    window = await _trd_window(RecordedRunReader(fetch), _trd_record(300_000), manifest, from_ms=0)

    assert (window.source, window.to_ms, window.bucket_ms) == ("manifest", 300_000, 501)
    (series,) = window.series
    assert len(series.t_ms) == 300 and series.hi[-1] == 2990.0
    assert fetch.fetched == []


async def test_a_segmentless_run_with_no_end_yet_keeps_its_last_sample_as_its_end() -> None:
    manifest = _trd_manifest(packets=_trd_ramp(_TRD_SERVO_A, 0, 10_000, 1000))
    early = _trd_manifest(packets=_trd_ramp(_TRD_SERVO_A, 0, 4000, 1000))
    reader = RecordedRunReader(_TrdFetch())

    running = await _trd_window(reader, _trd_record(), manifest, from_ms=0, points=10)
    short = await _trd_window(reader, _trd_record(10_000), early, from_ms=0, points=10)

    assert running.to_ms == 9000  # no `ended_at`: the last sample packet
    assert short.to_ms == 3000  # the last sample before `ended_at`: never padded to it


# ------------------------------------------------------------------------------ S3.6


@pytest.mark.parametrize(
    "asked",
    [
        {"from_ms": 2**53 - 1},
        {"from_ms": 3 * 10**14, "to_ms": 2**53 - 1},
        {"from_ms": 1000, "to_ms": 2**53 - 1},
    ],
    ids=["huge-from", "huge-both", "huge-to"],
)
async def test_a_huge_offset_reads_an_empty_or_clamped_window_never_an_overflow(
    asked: dict[str, int],
) -> None:
    fetch = _TrdFetch()
    manifest = _trd_manifest(segments=[fetch.hold(_trd_ramp(_TRD_SERVO_A, 0, 10_000))])

    window = await _trd_window(
        RecordedRunReader(fetch), _trd_record(10_000), manifest, points=10, **asked
    )

    assert window.source == "recording"
    assert bool(window.series) is (asked["from_ms"] == 1000)


# ------------------------------------------------------------------------------ S3.7


async def test_windows_at_many_widths_read_the_recording_once() -> None:
    fetch = _TrdFetch()
    segments = [
        fetch.hold(_trd_ramp(_TRD_SERVO_A, 5000 * n, 5000 * (n + 1), 10), n) for n in range(2)
    ]
    manifest = _trd_manifest(segments=segments)
    record = _trd_record(10_000)
    widths: Sequence[int] = (400, 200, 100)

    read = await RecordedRunReader(fetch).windows(
        record, manifest, ([_TRD_ELBOW], None, 1000, None), widths
    )

    assert fetch.fetched == [segment.artifact_id for segment in segments]
    for points, window in zip(widths, read, strict=True):
        alone = await _trd_window(
            RecordedRunReader(fetch), record, manifest, from_ms=1000, points=points
        )
        assert window == alone and window.source == "recording"


async def test_windows_the_overview_answers_fetch_nothing() -> None:
    fetch = _TrdFetch()
    segment = fetch.hold(_trd_ramp(_TRD_SERVO_A, 0, 300_000, 1000))
    manifest = _trd_manifest(
        segments=[segment], overview=[_trd_overview_row(_TRD_SERVO_A, 300, 1000)], bucket_ms=1000
    )

    read = await RecordedRunReader(fetch).windows(
        _trd_record(700_000), manifest, ([_TRD_ELBOW], None, None, None), (600, 2000)
    )

    assert [window.source for window in read] == ["overview", "recording"]
    assert fetch.fetched == [segment.artifact_id]  # the finer one only, once
