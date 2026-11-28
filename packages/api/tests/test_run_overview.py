"""SOLUSDEV-330 P4-07: a run's overview and its sample (P4 spec 1.6). The overview keeps every
(device, signal) on one doubling grid within `OVERVIEW_BYTES`; the sample keeps whole packets,
thinned by cell, within its byte budget and `MAX_PACKETS`.
"""

from __future__ import annotations

import math
import random
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from pydantic import TypeAdapter
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.runs.capture import Capture, _cost
from solus_api.livebench.runs.models import MAX_PACKETS, RecordedPacket, RunManifest, RunSummary
from solus_api.livebench.runs.recording_types import (
    MAX_SAMPLE_CELL_MS,
    OVERVIEW_BUCKETS_MAX,
    OVERVIEW_BUCKETS_MIN,
    OVERVIEW_BYTES,
    OVERVIEW_FIRST_BUCKET_MS,
    SAMPLE_FIRST_CELL_MS,
    OverviewRow,
)
from solus_api.livebench.runs.run_overview import (
    OVERVIEW_AHEAD_SLACK,
    OverviewBuilder,
    SampleGrid,
)

_TRO_START = datetime(2026, 11, 19, 10, 0, tzinfo=UTC)
_TRO_ROWS = TypeAdapter(list[OverviewRow])
#: the `_SAMPLE_BUDGET` formula of P4 spec 1.7, as a number (capture.py gains it in W4)
_TRO_SAMPLE_BUDGET = 6_306_816
_TRO_SERVO_SIGNALS = {
    "position": "rad",
    "velocity": "rad/s",
    "current": "A",
    "voltage": "V",
    "temperature": "degC",
    "load": "%",
}


def _tro_packet(
    device_id: str, at_ms: float, values: dict[str, float], units: dict[str, str] | None = None
) -> RecordedPacket:
    """A recorded packet at `at_ms` after the start, built with no validation (as the capture
    builds its own: the plumbing's packet was validated)."""
    return RecordedPacket.model_construct(
        device_id=device_id,
        timestamp=_TRO_START + timedelta(milliseconds=at_ms),
        values=values,
        units=units or {},
        schema_version=1,
        seq=None,
        producer_at=None,
    )


def _tro_row(rows: list[OverviewRow], device_id: str, signal: str) -> OverviewRow:
    return next(row for row in rows if row.device_id == device_id and row.signal == signal)


def _tro_six(value: float) -> float:
    return float(f"{value:.6g}")


def _tro_encoded(rows: list[OverviewRow]) -> int:
    return len(_TRO_ROWS.dump_json(rows))


# ------------------------------------------------------------------------------- overview


def test_overview_starts_empty() -> None:
    builder = OverviewBuilder(_TRO_START)

    assert builder.rows() == []
    assert builder.bucket_ms == 0
    assert builder.left_out == 0


def test_overview_counts_and_extremes_equal_the_full_data() -> None:
    rng = random.Random(7)
    builder = OverviewBuilder(_TRO_START)
    seen: dict[tuple[str, str], list[tuple[datetime, float]]] = {}
    for step in range(20_000):
        device = f"servo-{step % 3:02d}"
        packet = _tro_packet(
            device,
            step * 7.5,
            {"current": rng.uniform(-5.0, 5.0), "position": rng.gauss(0.0, 2.0)},
            {"current": "A", "position": "rad"},
        )
        builder.add(packet)
        for name, value in packet.values.items():
            seen.setdefault((device, name), []).append((packet.timestamp, value))

    rows = builder.rows()

    assert [(row.device_id, row.signal) for row in rows] == sorted(seen)
    for row in rows:
        data = seen[(row.device_id, row.signal)]
        values = [value for _, value in data]
        assert row.count == len(data)
        assert row.first_at == min(at for at, _ in data)
        assert row.last_at == max(at for at, _ in data)
        assert row.min == min(values)
        assert row.max == max(values)
        assert row.unit == {"current": "A", "position": "rad"}[row.signal]


def test_overview_buckets_merge_in_pairs_without_losing_a_min_or_a_max() -> None:
    rng = random.Random(11)
    builder = OverviewBuilder(_TRO_START)
    raw: list[tuple[float, float]] = []
    for step in range(30_000):
        at_ms = step * 20.0
        value = math.sin(step / 50.0) * 10 + rng.uniform(-0.5, 0.5)
        raw.append((at_ms, value))
        builder.add(_tro_packet("servo-01", at_ms, {"position": value}))

    row = builder.rows()[0]
    width = builder.bucket_ms

    assert width > OVERVIEW_FIRST_BUCKET_MS
    assert width % OVERVIEW_FIRST_BUCKET_MS == 0
    assert math.log2(width // OVERVIEW_FIRST_BUCKET_MS).is_integer()
    assert len(row.lo) == len(row.hi) <= OVERVIEW_BUCKETS_MAX
    for index, (lo, hi) in enumerate(zip(row.lo, row.hi, strict=True)):
        inside = [v for at, v in raw if index * width <= at < (index + 1) * width]
        assert lo == _tro_six(min(inside))
        assert hi == _tro_six(max(inside))
    assert min(v for v in row.lo if v is not None) == _tro_six(row.min)
    assert max(v for v in row.hi if v is not None) == _tro_six(row.max)


def test_an_empty_bucket_stays_none_and_a_pair_of_none_merges_to_none() -> None:
    builder = OverviewBuilder(_TRO_START)
    builder.add(_tro_packet("servo-01", 50, {"position": 1.0}))
    builder.add(_tro_packet("servo-01", 950, {"position": 2.0}))
    builder.add(_tro_packet("servo-01", 60_000, {"position": 3.0}))

    row = builder.rows()[0]
    width = builder.bucket_ms

    assert width == 200
    assert row.lo[0] == row.hi[0] == 1.0
    assert row.lo[1] is None and row.hi[1] is None
    assert row.lo[4] == row.hi[4] == 2.0
    assert row.lo[-1] == row.hi[-1] == 3.0
    assert len(row.lo) == 60_000 // 200 + 1


def test_the_grid_stays_within_its_cap_for_ten_minutes_at_100_hz_on_84_channels() -> None:
    builder = OverviewBuilder(_TRO_START)
    for tick in range(60_000):
        for servo in range(14):
            values = {
                name: math.sin(tick / 100 + servo + offset) * (offset + 1)
                for offset, name in enumerate(_TRO_SERVO_SIGNALS)
            }
            builder.add(
                _tro_packet(f"servo-{servo + 1:02d}", tick * 10.0, values, _TRO_SERVO_SIGNALS)
            )

    rows = builder.rows()

    assert len(rows) == 84
    assert builder.left_out == 0
    assert {len(row.lo) for row in rows} == {599_990 // 1600 + 1}
    assert builder.bucket_ms == 1600
    assert all(len(row.lo) <= OVERVIEW_BUCKETS_MAX for row in rows)
    assert _tro_encoded(rows) <= OVERVIEW_BYTES


def test_4096_channels_keep_at_least_16_buckets_each_and_leave_the_rest_out_counted() -> None:
    builder = OverviewBuilder(_TRO_START)
    signals = {f"sig-{index:02d}": "V" for index in range(64)}
    for tick in range(160):
        for device in range(64):
            values = {name: tick * 0.25 + device + rank for rank, name in enumerate(signals)}
            builder.add(_tro_packet(f"dev-{device:04d}", tick * 5000.0, values, signals))

    rows = builder.rows()

    assert len(rows) + builder.left_out == 4096
    assert builder.left_out > 0
    assert all(len(row.lo) >= OVERVIEW_BUCKETS_MIN for row in rows)
    assert len({len(row.lo) for row in rows}) == 1
    assert _tro_encoded(rows) <= OVERVIEW_BYTES


def test_a_left_out_row_is_counted_once_however_many_packets_it_sends() -> None:
    builder = OverviewBuilder(_TRO_START)
    signals = {f"sig-{index:03d}": "V" for index in range(256)}
    for device in range(20):
        builder.add(_tro_packet(f"dev-{device:04d}", 0, dict.fromkeys(signals, 1.0), signals))
    left = builder.left_out
    for _ in range(5):
        builder.add(_tro_packet("dev-0019", 10, dict.fromkeys(signals, 2.0), signals))

    assert left > 0
    assert builder.left_out == left
    assert len(builder.rows()) + left == 20 * 256


def test_values_keep_six_significant_digits_and_the_extremes_stay_exact() -> None:
    builder = OverviewBuilder(_TRO_START)
    builder.add(_tro_packet("servo-01", 10, {"position": 3.14159265358979}))
    builder.add(_tro_packet("servo-01", 20, {"position": -0.000123456789}))

    row = builder.rows()[0]

    assert row.lo == [-0.000123457]
    assert row.hi == [3.14159]
    assert row.min == -0.000123456789
    assert row.max == 3.14159265358979


def test_a_sample_before_the_start_lands_in_bucket_zero() -> None:
    builder = OverviewBuilder(_TRO_START)
    builder.add(_tro_packet("servo-01", -2500, {"position": -4.0}))
    builder.add(_tro_packet("servo-01", 250, {"position": 6.0}))

    row = builder.rows()[0]

    assert row.lo[0] == row.hi[0] == -4.0
    assert row.lo[2] == row.hi[2] == 6.0
    assert row.first_at == _TRO_START - timedelta(milliseconds=2500)
    assert builder.bucket_ms == OVERVIEW_FIRST_BUCKET_MS


def test_a_packet_far_past_the_newest_arrival_is_left_out_counted_and_the_grid_holds() -> None:
    """A wall-basis board's clock glitches to 2100: that packet is outside the run's span, so
    it is left out of the buckets and the times; the run's own 10 s keep their 100 ms buckets.
    From P4 review round 2 (T2.6) it is counted in its row's `count`, so the stored overview
    keeps it; from round 3 (U2.3) `min` and `max` are the drawn packets' only."""
    arrival = _TRO_START + timedelta(seconds=10)
    builder = OverviewBuilder(_TRO_START, now=lambda: arrival)
    for step in range(100):
        builder.add(_tro_packet("servo-01", step * 100.0, {"position": float(step)}))
    glitch = datetime(2100, 1, 1, tzinfo=UTC)
    builder.add(
        RecordedPacket.model_construct(
            device_id="servo-01", timestamp=glitch, values={"position": -1.0}, units={}
        )
    )

    (row,) = builder.rows()

    assert builder.bucket_ms == OVERVIEW_FIRST_BUCKET_MS
    assert builder.beyond_span == 1
    assert (row.count, row.min, row.max) == (101, 0.0, 99.0)
    assert row.last_at == _TRO_START + timedelta(milliseconds=9900)
    assert row.lo == [float(step) for step in range(100)]
    assert builder.left_out == 0


def test_a_clock_a_little_ahead_of_the_arrival_is_still_drawn() -> None:
    arrival = _TRO_START + timedelta(seconds=1)
    builder = OverviewBuilder(_TRO_START, now=lambda: arrival)
    builder.add(_tro_packet("servo-01", 30_000, {"position": 2.0}))

    assert [row.count for row in builder.rows()] == [1]
    assert builder.beyond_span == 0


def test_a_captures_overview_leaves_a_packet_ten_years_ahead_of_the_wall_clock_out() -> None:
    started_at = datetime.now(UTC)
    robot = uuid4()
    info = RunSummary(
        id=uuid4(),
        robot_id=robot,
        name="a run",
        origin="live",
        status="running",
        started_at=started_at,
    )
    manifest = RunManifest(robot_id=robot, started_at=started_at)
    capture = Capture(uuid4(), uuid4(), info, manifest, 0)
    ahead = started_at + timedelta(days=3653)
    for at in (started_at, ahead, started_at + timedelta(milliseconds=100)):
        capture.overview.add(
            RecordedPacket.model_construct(
                device_id="board", timestamp=at, values={"position": 1.0}, units={}
            )
        )

    assert capture.overview.bucket_ms == OVERVIEW_FIRST_BUCKET_MS
    assert capture.overview.beyond_span == 1
    (row,) = capture.overview.rows()
    assert row.count == 3 and row.last_at == started_at + timedelta(milliseconds=100)
    assert sum(value is not None for value in row.lo) == 2  # the two in the run's span drawn


def test_a_device_whose_packets_all_lie_beyond_the_span_keeps_its_row_with_its_count() -> None:
    """T2.6: a board whose clock runs far ahead for the whole run still has its overview row,
    so the run's timeline shows the part (its full-rate segments hold the packets): its count
    and extremes, no bucket drawn, its times at the span's edge, never in 2100."""
    arrival = _TRO_START + timedelta(seconds=10)
    builder = OverviewBuilder(_TRO_START, now=lambda: arrival)
    for step in range(20):
        builder.add(_tro_packet("servo-01", step * 100.0, {"position": float(step)}))
    for value in (3.0, -2.0, 7.5):
        builder.add(
            RecordedPacket.model_construct(
                device_id="board",
                timestamp=datetime(2100, 1, 1, tzinfo=UTC),
                values={"position": value},
                units={},
            )
        )

    board, servo = builder.rows()

    edge = arrival + OVERVIEW_AHEAD_SLACK
    assert (board.device_id, board.count, board.min, board.max) == ("board", 3, -2.0, 7.5)
    assert (board.first_at, board.last_at) == (edge, edge)
    assert board.lo == [None] * len(servo.lo) and board.hi == board.lo
    assert (servo.count, builder.bucket_ms, builder.beyond_span) == (20, 100, 3)


def test_a_row_made_by_a_beyond_span_packet_takes_its_times_from_its_in_span_packets() -> None:
    """P4 review round 2 repair (17): a board whose unset clock stamps its first packet 2100,
    then sends normal ones, has a row whose times are its in-span packets' own, never the
    span's edge (which would end the row up to 60 s after its real last data)."""
    arrival = _TRO_START + timedelta(seconds=10)
    builder = OverviewBuilder(_TRO_START, now=lambda: arrival)
    builder.add(
        RecordedPacket.model_construct(
            device_id="board",
            timestamp=datetime(2100, 1, 1, tzinfo=UTC),
            values={"position": 9.0},
            units={},
        )
    )
    for second in range(2, 7):
        builder.add(_tro_packet("board", second * 1000.0, {"position": float(second)}))

    (row,) = builder.rows()

    assert (row.count, row.min, row.max, builder.beyond_span) == (6, 2.0, 6.0, 1)
    assert row.first_at == _TRO_START + timedelta(seconds=2)
    assert row.last_at == _TRO_START + timedelta(seconds=6)


def test_a_beyond_span_glitch_counts_but_never_stretches_its_rows_extremes() -> None:
    """P4 review round 3 (U2.3): a 0..5 V session and one packet stamped 2100 reading 65535.
    The row counts it, but its `min` and `max` are the drawn buckets' own, so the collapsed
    trace keeps its 0..5 range; a later in-span value still moves them."""
    arrival = _TRO_START + timedelta(seconds=10)
    builder = OverviewBuilder(_TRO_START, now=lambda: arrival)
    for step in range(6):
        builder.add(_tro_packet("board", step * 1000.0, {"volts": float(step)}))
    for value in (65535.0, -65535.0):
        builder.add(
            RecordedPacket.model_construct(
                device_id="board",
                timestamp=datetime(2100, 1, 1, tzinfo=UTC),
                values={"volts": value},
                units={},
            )
        )

    (row,) = builder.rows()

    drawn = [value for value in [*row.lo, *row.hi] if value is not None]
    assert (row.count, row.min, row.max, builder.beyond_span) == (8, 0.0, 5.0, 2)
    assert (row.min, row.max) == (min(drawn), max(drawn))
    builder.add(_tro_packet("board", 7000.0, {"volts": 6.5}))
    assert builder.rows()[0].max == 6.5


def test_a_non_finite_value_is_skipped_and_counted_nowhere() -> None:
    builder = OverviewBuilder(_TRO_START)
    builder.add(_tro_packet("servo-01", 10, {"position": math.nan, "current": 1.0}))
    builder.add(_tro_packet("servo-01", 20, {"position": math.inf, "current": 2.0}))

    rows = builder.rows()

    assert [(row.signal, row.count) for row in rows] == [("current", 2)]
    assert builder.left_out == 0


def test_rows_are_a_copy() -> None:
    builder = OverviewBuilder(_TRO_START)
    builder.add(_tro_packet("servo-01", 10, {"position": 1.0}))
    before = builder.rows()
    builder.add(_tro_packet("servo-01", 20, {"position": 5.0}))

    assert before[0].count == 1
    assert builder.rows()[0].count == 2


def test_the_overview_takes_a_validated_telemetry_packet() -> None:
    builder = OverviewBuilder(_TRO_START)
    builder.add(
        TelemetryPacket(
            device_id="servo-01",
            timestamp=_TRO_START + timedelta(seconds=1),
            values={"position": 0.5},
            units={"position": "rad"},
        )
    )

    assert builder.rows()[0].unit == "rad"


# --------------------------------------------------------------------------------- sample


def _tro_thin(packets: list[RecordedPacket], width: int) -> list[RecordedPacket]:
    """Thinning by rule S2 at one width from the start (0: every packet)."""
    if width == 0:
        return list(packets)
    last: dict[str, int] = {}
    kept: list[RecordedPacket] = []
    for packet in packets:
        cell = ((packet.timestamp - _TRO_START) // timedelta(microseconds=1)) // (width * 1000)
        if last.get(packet.device_id) != cell:
            last[packet.device_id] = cell
            kept.append(packet)
    return kept


def _tro_three(count: int, period_ms: float) -> list[RecordedPacket]:
    """Two devices' packets of three values each, interleaved, `period_ms` apart."""
    return [
        _tro_packet(
            f"servo-{step % 2:02d}",
            step * period_ms,
            {"position": step * 1.0, "current": -step * 1.0, "command": step * 2.0},
        )
        for step in range(count)
    ]


def _tro_previous_step(cell_ms: int) -> int:
    return 0 if cell_ms == SAMPLE_FIRST_CELL_MS else cell_ms // 2


def test_under_the_budget_every_packet_is_kept_with_cell_zero() -> None:
    packets = _tro_three(500, 1.0)
    grid = SampleGrid(_TRO_START, budget=1_000_000)
    for packet in packets:
        grid.add(packet, 100)

    assert grid.cell_ms == 0
    assert grid.packets() == packets
    assert grid.byte_count == 500 * 100


def test_over_the_budget_the_sample_equals_thinning_at_the_final_width() -> None:
    packets = _tro_three(20_000, 3.0)
    grid = SampleGrid(_TRO_START, budget=300 * 1000)
    for packet in packets:
        grid.add(packet, 300)

    kept = grid.packets()

    assert grid.cell_ms > 0
    assert kept == _tro_thin(packets, grid.cell_ms)
    assert len(_tro_thin(packets, _tro_previous_step(grid.cell_ms))) * 300 > 300 * 1000
    assert grid.byte_count == len(kept) * 300 <= 300 * 1000


def test_the_kept_instants_are_deterministic() -> None:
    first = SampleGrid(_TRO_START, budget=50_000)
    second = SampleGrid(_TRO_START, budget=50_000)
    for packet in _tro_three(8_000, 2.5):
        first.add(packet, 120)
    for packet in _tro_three(8_000, 2.5):
        second.add(packet, 120)

    def instants(grid: SampleGrid) -> list[tuple[str, datetime]]:
        return [(p.device_id, p.timestamp) for p in grid.packets()]

    assert instants(first) == instants(second)
    assert first.cell_ms == second.cell_ms


def test_whole_packets_are_kept() -> None:
    grid = SampleGrid(_TRO_START, budget=10_000)
    for packet in _tro_three(5_000, 4.0):
        grid.add(packet, 100)

    assert grid.packets()
    for packet in grid.packets():
        step = round(packet.values["position"])
        assert packet.values == {"position": step, "current": -step, "command": step * 2.0}


def test_max_packets_holds_when_the_bytes_would_allow_more() -> None:
    grid = SampleGrid(_TRO_START, budget=10**12)
    packets = _tro_three(30_000, 1.0)
    for packet in packets:
        grid.add(packet, 1)

    assert len(grid.packets()) <= MAX_PACKETS
    assert grid.packets() == _tro_thin(packets, grid.cell_ms)
    assert len(_tro_thin(packets, _tro_previous_step(grid.cell_ms))) > MAX_PACKETS


def test_a_cell_is_counted_from_the_start_and_may_be_negative() -> None:
    grid = SampleGrid(_TRO_START, budget=250)
    early = [_tro_packet("servo-01", at, {"position": at}) for at in (-25.0, -15.0, -5.0, 5.0)]
    for packet in early:
        grid.add(packet, 100)

    # 20 ms: cells -2, -1, -1 (floor), the fourth (cell 0) does not fit; 40 ms: -25 and -15 share
    # cell -1, so -15 goes and 5 (cell 0) fits
    assert grid.cell_ms == 40
    assert [p.timestamp for p in grid.packets()] == [early[0].timestamp, early[3].timestamp]


def test_at_the_widest_cell_a_packet_that_does_not_fit_is_not_kept() -> None:
    grid = SampleGrid(_TRO_START, budget=300)
    packets = [_tro_packet(f"servo-{index:02d}", 0, {"position": 1.0}) for index in range(5)]
    for packet in packets:
        grid.add(packet, 100)

    assert grid.cell_ms == MAX_SAMPLE_CELL_MS
    assert grid.packets() == packets[:3]
    assert grid.byte_count == 300


def test_packets_are_a_copy() -> None:
    grid = SampleGrid(_TRO_START, budget=10_000)
    grid.add(_tro_packet("servo-01", 0, {"position": 1.0}), 10)
    before = grid.packets()
    grid.add(_tro_packet("servo-01", 10, {"position": 2.0}), 10)

    assert len(before) == 1
    assert len(grid.packets()) == 2


def _tro_servo_run() -> Iterator[tuple[RecordedPacket, int]]:
    """14 servos at 100 Hz for 600 s, six signals with units, each packet's cost from the
    capture's own estimate (one per device: the cost reads names and units only)."""
    values = dict.fromkeys(_TRO_SERVO_SIGNALS, 0.5)
    devices = [f"servo-{index:02d}" for index in range(1, 15)]
    costs = {
        device: _cost(_tro_packet(device, 0, values, _TRO_SERVO_SIGNALS)) for device in devices
    }
    for tick in range(60_000):
        at = _TRO_START + timedelta(milliseconds=tick * 10)
        for device in devices:
            packet = RecordedPacket.model_construct(
                device_id=device, timestamp=at, values=values, units=_TRO_SERVO_SIGNALS
            )
            yield packet, costs[device]


def _tro_thin_tally(width: int) -> tuple[int, int]:
    """The packet count and the cost of thinning the servo run at `width` from the start."""
    count = cost = 0
    last: dict[str, int] = {}
    for packet, packet_cost in _tro_servo_run():
        offset = (packet.timestamp - _TRO_START) // timedelta(microseconds=1)
        cell = offset // (width * 1000) if width else offset
        if width == 0 or last.get(packet.device_id) != cell:
            last[packet.device_id] = cell
            count += 1
            cost += packet_cost
    return count, cost


def test_840000_packets_hold_the_bounds_deterministically_at_the_smallest_fitting_step() -> None:
    runs: list[tuple[list[tuple[str, datetime]], int, int]] = []
    for _ in range(2):
        grid = SampleGrid(_TRO_START, budget=_TRO_SAMPLE_BUDGET)
        began = time.perf_counter()
        for packet, cost in _tro_servo_run():
            grid.add(packet, cost)
        elapsed = time.perf_counter() - began
        assert elapsed < 20.0
        kept = grid.packets()
        assert len(kept) <= MAX_PACKETS
        assert grid.byte_count <= _TRO_SAMPLE_BUDGET
        runs.append(([(p.device_id, p.timestamp) for p in kept], grid.cell_ms, grid.byte_count))

    assert runs[0] == runs[1]
    cell_ms = runs[0][1]
    count, cost = _tro_thin_tally(_tro_previous_step(cell_ms))
    assert count > MAX_PACKETS or cost > _TRO_SAMPLE_BUDGET
    print(f"840,000-packet sample: cell_ms={cell_ms} kept={len(runs[0][0])}")
