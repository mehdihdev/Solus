"""SOLUSDEV-330 P3-06: the session clock estimator (P3 spec section 1.5, rules R1 to R15).

Pure: every arrival is an `Arrival` value built from a synthetic producer clock plus a latency
the test chooses, on an axis that starts at `HOST_US` (wall µs) and `MONO0_NS` (monotonic ns);
no wall clock is read. The cases are the design note's 4.1 as the spec's card P3-06 freezes them.
"""

from __future__ import annotations

import inspect
import logging
import statistics
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta, timezone

import pytest
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.runs.run_clock_types import RunClock
from solus_api.livebench.session_clock import SessionClocks
from solus_api.livebench.session_clock_types import (
    ARRIVAL_METHOD,
    DELAY_SAMPLES,
    MAX_CLOCK_DEVICES,
    SESSION_HELD_MAX,
    Arrival,
    ArrivalClock,
    ClockedPacket,
)

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
ONE_US = timedelta(microseconds=1)
HOST_US = 1_795_046_400_000_000  # 2026-11-19T00:00:00Z: the session's axis starts here
MONO0_NS = 7_000_000_000_000  # the monotonic clock at the session's start: a whole second
DEV = "usb:BOARD-0001/imu"
SRC = "usb:BOARD-0001"
RECORDED_US = (datetime(2026, 10, 25, 10, 0, tzinfo=UTC) - EPOCH) // ONE_US

Sample = tuple[int, int, int | None]  # (arrival µs since the session start, producer µs, seq)


def _tsc_clocks(*, moves: bool = True, stamps: dict[str, str] | None = None) -> SessionClocks:
    fixed = ArrivalClock(wall_ns=lambda: HOST_US * 1000, mono_ns=lambda: MONO0_NS)
    return SessionClocks(fixed, moves=moves, stamps=stamps)


def _tsc_arrival(t_us: int) -> Arrival:
    return Arrival(wall_us=HOST_US + t_us, mono_ns=MONO0_NS + t_us * 1000)


def _tsc_packet(device: str, producer_us: int, seq: int | None = None) -> TelemetryPacket:
    stamp = EPOCH + timedelta(microseconds=producer_us)
    return TelemetryPacket(device_id=device, timestamp=stamp, values={"v": 1.0}, seq=seq)


def _tsc_latency(i: int) -> int:
    """1 to 3 ms, deterministic and spread."""
    return 1000 + (i * 7919) % 2001


def _tsc_samples(
    n: int,
    *,
    period_us: int = 10_000,
    producer0_us: int = 5_000_000,
    t0_us: int = 0,
    rate: float = 1.0,
    seq0: int | None = 0,
    latency: Callable[[int], int] = _tsc_latency,
    modulus: int | None = None,
) -> list[Sample]:
    """A producer that makes a packet every `period_us` of host time from `t0_us`; its clock
    reads `producer0_us` then, runs at `rate` and wraps at `modulus`."""
    out: list[Sample] = []
    for i in range(n):
        producer = producer0_us + round(i * period_us * rate)
        producer = producer % modulus if modulus else producer
        seq = None if seq0 is None else seq0 + i
        out.append((t0_us + i * period_us + latency(i), producer, seq))
    return out


def _tsc_feed(
    clocks: SessionClocks, samples: Iterable[Sample], device: str = DEV, source: str = SRC
) -> list[list[ClockedPacket]]:
    return [
        clocks.place(_tsc_packet(device, producer, seq), _tsc_arrival(t), source=source)
        for t, producer, seq in samples
    ]


def _tsc_flat(returns: Iterable[list[ClockedPacket]]) -> list[ClockedPacket]:
    return [item for batch in returns for item in batch]


def _tsc_placed_us(item: ClockedPacket) -> int:
    offset = item.offset if item.offset is not None else timedelta(0)
    return (item.packet.timestamp + offset - EPOCH) // ONE_US


def _tsc_axis(items: Sequence[ClockedPacket]) -> list[int]:
    """Asserts the axis rules (strictly increasing, never after arrival) and returns the lags
    (arrival − placed, µs)."""
    placed = [_tsc_placed_us(item) for item in items]
    assert all(b > a for a, b in zip(placed, placed[1:], strict=False))
    lags = [item.arrival.wall_us - p for item, p in zip(items, placed, strict=True)]
    assert min(lags) >= -1
    return lags


def _tsc_settle_index(samples: Sequence[Sample]) -> int:
    first = samples[0][0]
    return next(i for i, (t, _, _) in enumerate(samples) if i + 1 >= 8 and t - first >= 500_000)


def _tsc_row(clocks: SessionClocks, device: str = DEV) -> RunClock:
    return next(row for row in clocks.run_rows() if row.device_id == device)


# --- the clock itself (its arrival across host steps: test_session_clock_steps.py) -----------


def test_there_is_no_seed_input() -> None:
    params = list(inspect.signature(SessionClocks).parameters)
    assert params == ["clock", "moves", "stamps"]


# --- 1, 2: hold and settle ------------------------------------------------------------------


def test_since_boot_source_is_held_then_placed_within_5ms() -> None:
    clocks = _tsc_clocks()
    samples = _tsc_samples(200)
    returns = _tsc_feed(clocks, samples)
    settle = _tsc_settle_index(samples)
    assert settle > 8
    assert all(batch == [] for batch in returns[:settle])
    assert [item.packet.seq for item in returns[settle]] == list(range(settle + 1))
    assert all(len(batch) == 1 for batch in returns[settle + 1 :])
    lags = _tsc_axis(_tsc_flat(returns))
    assert max(lags) <= 5_000
    row = _tsc_row(clocks)
    assert (row.basis, row.stamped_by, row.method) == ("since_boot", "device", ARRIVAL_METHOD)


def test_burst_at_open_settles_on_the_freshest_line() -> None:
    clocks = _tsc_clocks()
    burst = [(391_000 + 50 * i, 5_000_000 + 10_000 * i, i) for i in range(40)]
    fresh = _tsc_samples(
        200, t0_us=400_000, producer0_us=5_400_000, seq0=40, latency=lambda i: 3000 + i % 2000
    )
    returns = _tsc_feed(clocks, burst + fresh)
    settled = next(batch for batch in returns if batch)
    expected_offset = HOST_US + 391_000 + 50 * 39 - (5_000_000 + 10_000 * 39)
    assert _tsc_row(clocks).segments[0].offset_us == expected_offset
    placed = [_tsc_placed_us(item) - HOST_US for item in settled[:40]]
    assert placed == [2_950 + 10_000 * i for i in range(40)]  # their production times
    assert all(
        p < item.arrival.wall_us - HOST_US
        for p, item in zip(placed[:39], settled[:39], strict=True)
    )
    _tsc_axis(_tsc_flat(returns))


# --- 3: drift ----------------------------------------------------------------------------------


@pytest.mark.parametrize(("rate", "bound_us"), [(1.005, 20_000), (0.995, 60_000)])
def test_drift_for_20_minutes_stays_near_arrival(rate: float, bound_us: int) -> None:
    clocks = _tsc_clocks()
    samples = _tsc_samples(120_000, rate=rate)
    items = _tsc_flat(_tsc_feed(clocks, samples))
    assert len(items) == len(samples)
    lags = _tsc_axis(items)
    assert max(lags) <= bound_us
    minute_two, last_minute = lags[6_000:12_000], lags[-6_000:]
    assert max(last_minute) <= max(minute_two) + 1_000  # the lag does not grow
    assert _tsc_row(clocks).resets == 0


# --- 4, 5, 6: wraps ---------------------------------------------------------------------------


def _tsc_wrap_case(modulus: int, seq0: int | None) -> None:
    clocks = _tsc_clocks()
    period, before = 1_200, 400
    producer0 = modulus - 1_000 - period * (before - 1)
    samples = _tsc_samples(
        before + 200, period_us=period, producer0_us=producer0, modulus=modulus, seq0=seq0
    )
    assert (samples[before - 1][1], samples[before][1]) == (modulus - 1_000, 200)
    head = _tsc_feed(clocks, samples[:before])
    offset_before = _tsc_row(clocks).offset_us
    tail = _tsc_feed(clocks, samples[before:])
    row = _tsc_row(clocks)
    assert (row.wraps, row.resets, row.modulus_us) == (1, 0, modulus)
    assert row.offset_us == offset_before
    items = _tsc_flat(head + tail)
    assert len(items) == len(samples)
    _tsc_axis(items)
    placed = [_tsc_placed_us(item) for item in items]
    assert max(b - a for a, b in zip(placed, placed[1:], strict=False)) <= 2_000


def test_a_32_bit_wrap_with_seq_is_unwrapped() -> None:
    _tsc_wrap_case(2**32, seq0=0)


def test_a_wrap_without_seq_is_found_by_arrival_continuity() -> None:
    _tsc_wrap_case(2**32, seq0=None)


def test_a_30_bit_wrap_is_found_too() -> None:
    _tsc_wrap_case(2**30, seq0=0)


# --- 7, 8: restart and jump ------------------------------------------------------------------


def test_a_restart_resets_and_holds_again() -> None:
    clocks = _tsc_clocks()
    old = _tsc_feed(clocks, _tsc_samples(300))
    last_placed = _tsc_placed_us(_tsc_flat(old)[-1])
    restart = _tsc_samples(
        120, t0_us=3_000_000, producer0_us=3_000_000, latency=lambda i: 9_000 if i == 0 else 1_500
    )
    new = _tsc_feed(clocks, restart)
    assert new[0] == []  # the device holds again
    items = _tsc_flat(new)
    assert items[0].packet.seq == 0 and items[0].restart
    assert not any(item.restart for item in items[1:])
    assert _tsc_placed_us(items[0]) >= last_placed + 1
    row = _tsc_row(clocks)
    assert (row.resets, row.wraps) == (1, 0)
    _tsc_axis(_tsc_flat(old) + items)


def test_a_jump_is_a_reset_and_a_new_hold() -> None:
    clocks = _tsc_clocks()
    old = _tsc_feed(clocks, _tsc_samples(300))
    jump = _tsc_samples(200, t0_us=3_000_000, producer0_us=5_000_000 + 3_000_000 + 30_000_000)
    jump = [(t, p, seq + 300 if seq is not None else None) for t, p, seq in jump]
    new = _tsc_feed(clocks, jump)
    assert new[0] == []
    assert _tsc_row(clocks).resets == 1
    after = _tsc_flat(new)
    assert len(after) == 200
    assert max(_tsc_axis(_tsc_flat(old) + after)[-200:]) <= 5_000


def test_a_refine_that_lowers_the_envelope_drops_nothing() -> None:
    clocks = _tsc_clocks()

    def latency(i: int) -> int:
        return 20_000 if i < 3_000 else max(1_000, 20_000 - (i - 3_000) * 100)

    samples = _tsc_samples(10_000, period_us=1_000, latency=latency)
    items = _tsc_flat(_tsc_feed(clocks, samples))
    assert len(items) == 10_000
    lags = _tsc_axis(items)
    assert lags[-1] <= 2_000  # the offset followed the envelope down


# --- 10, 11, 12: what is moved -------------------------------------------------------------------


def test_a_host_clocked_source_is_returned_as_sent() -> None:
    clocks = _tsc_clocks(stamps={"usb:H": "host"})
    for i in range(20):
        packet = _tsc_packet("usb:H", HOST_US + i * 10_000 - 1_000, seq=i)
        arrival = _tsc_arrival(i * 10_000)
        assert clocks.place(packet, arrival, source="usb:H") == [
            ClockedPacket(packet, arrival, None)
        ]
    other_zone = TelemetryPacket(
        device_id="usb:H",
        timestamp=(EPOCH + timedelta(microseconds=HOST_US + 199_000)).astimezone(
            timezone(timedelta(hours=2))
        ),
        values={"v": 1.0},
        seq=20,
    )
    assert clocks.place(other_zone, _tsc_arrival(200_000), source="usb:H")[0].offset is None
    assert clocks.held() == 0
    facts = clocks.facts(["usb:H"])
    assert facts is not None and facts.clock is not None
    assert (facts.clock.state, facts.clock.basis, facts.clock.stamped_by) == (
        "host",
        "wall",
        "host",
    )
    assert facts.clock.offset_ms == 0.0 and facts.clock.method is None
    assert facts.delay_ms == 1.0


def test_a_device_stamped_wall_source_3s_off_is_as_sent() -> None:
    clocks = _tsc_clocks(stamps={"usb:D": "device"})
    samples = _tsc_samples(50, producer0_us=HOST_US - 3_000_000, latency=lambda i: 0)
    items = _tsc_flat(_tsc_feed(clocks, samples, device="usb:D", source="usb:D"))
    assert len(items) == 50 and all(item.offset is None for item in items)
    facts = clocks.facts(["usb:D"])
    assert facts is not None and facts.clock is not None
    assert (facts.clock.state, facts.clock.basis, facts.clock.stamped_by) == (
        "as_sent",
        "wall",
        "device",
    )
    assert facts.delay_ms == 3_000.0


def test_a_device_stamped_source_6s_off_is_recorded_and_placed() -> None:
    clocks = _tsc_clocks(stamps={"usb:D": "device"})
    samples = _tsc_samples(100, producer0_us=HOST_US - 6_000_000)
    returns = _tsc_feed(clocks, samples, device="usb:D", source="usb:D")
    assert returns[0] == []
    assert max(_tsc_axis(_tsc_flat(returns))) <= 5_000
    facts = clocks.facts(["usb:D"])
    assert facts is not None and facts.clock is not None
    assert (facts.clock.state, facts.clock.basis) == ("aligned", "recorded")


def test_a_recorded_source_is_placed_at_its_arrivals() -> None:
    clocks = _tsc_clocks()
    samples = _tsc_samples(200, producer0_us=RECORDED_US)
    items = _tsc_flat(_tsc_feed(clocks, samples))
    assert max(_tsc_axis(items)) <= 5_000
    for item, (_, producer, _) in zip(items, samples, strict=True):
        assert item.offset is not None
        assert item.packet.timestamp == EPOCH + timedelta(microseconds=producer)
        assert item.packet.timestamp + item.offset == EPOCH + _tsc_placed_us(item) * ONE_US
    assert _tsc_row(clocks).basis == "recorded"


def test_a_sim_session_never_holds_or_places() -> None:
    clocks = _tsc_clocks(moves=False)
    for t, producer, seq in _tsc_samples(100):
        packet, arrival = _tsc_packet(DEV, producer, seq), _tsc_arrival(t)
        assert clocks.place(packet, arrival, source=SRC) == [ClockedPacket(packet, arrival, None)]
    assert clocks.held() == 0
    facts = clocks.facts([DEV])
    assert facts is not None and facts.clock is not None
    assert (facts.clock.state, facts.clock.basis) == ("as_sent", "since_boot")
    assert facts.clock.offset_ms is None and facts.clock.method is None
    assert facts.delay_ms is None
    assert {row.method for row in clocks.run_rows()} == {None}


# --- 14: who stamps (R4) ------------------------------------------------------------------------


def _tsc_stamped_by(stamps: dict[str, str], device: str, producer: int) -> str:
    clocks = _tsc_clocks(stamps=stamps)
    clocks.place(_tsc_packet(device, producer), _tsc_arrival(0), source=device)
    facts = clocks.facts([device])
    assert facts is not None and facts.clock is not None
    return facts.clock.stamped_by


@pytest.mark.parametrize(
    ("stamps", "device", "producer", "expected"),
    [
        ({"usb:P": "per_packet"}, "usb:P", HOST_US - 10_000, "host"),
        ({"usb:P": "per_packet"}, "usb:P", HOST_US - 50_000, "host"),
        ({"usb:P": "per_packet"}, "usb:P", HOST_US - 300_000, "device"),
        ({"usb:P": "per_packet"}, "usb:P", HOST_US + 1_000, "device"),
        ({}, "usb:N", 5_000_000, "device"),
        ({}, "usb:N", HOST_US - 1_000, "unknown"),
        ({"usb:A": "host", "usb:A/1": "device"}, "usb:A/1", HOST_US, "device"),
        ({"usb:A": "host", "usb:A/1": "device"}, "usb:A/1/x", HOST_US, "device"),
        ({"usb:A": "host", "usb:A/1": "device"}, "usb:A/2", HOST_US, "host"),
        ({"usb:A": "host", "usb:A/1": "device"}, "usb:AB", HOST_US, "unknown"),
        ({"usb:A": "sometimes"}, "usb:A", HOST_US, "unknown"),
    ],
)
def test_who_stamps(stamps: dict[str, str], device: str, producer: int, expected: str) -> None:
    assert _tsc_stamped_by(stamps, device, producer) == expected


# --- 15: out of order (R6) ------------------------------------------------------------------


def test_out_of_order_is_placed_after_the_last_with_no_wrap_or_reset() -> None:
    clocks = _tsc_clocks()
    samples = _tsc_samples(300)
    t_last, p_last, _ = samples[-1]
    items = _tsc_flat(_tsc_feed(clocks, samples))
    late = _tsc_feed(clocks, [(t_last + 2_000, p_last - 5_000, 298)])
    assert len(late[0]) == 1 and not late[0][0].restart
    assert _tsc_placed_us(late[0][0]) == _tsc_placed_us(items[-1]) + 1
    nxt = _tsc_feed(clocks, [(t_last + 10_000, p_last + 10_000, 300)])
    assert _tsc_placed_us(nxt[0][0]) > _tsc_placed_us(late[0][0])
    row = _tsc_row(clocks)
    assert (row.wraps, row.resets) == (0, 0)


# --- 16: bounds ---------------------------------------------------------------------------------


def test_the_device_bound(caplog: pytest.LogCaptureFixture) -> None:
    clocks = _tsc_clocks()
    with caplog.at_level(logging.WARNING, logger="solus_api.livebench.session_clock"):
        returns = [
            clocks.place(_tsc_packet(f"usb:B/{i:05d}", 5_000_000), _tsc_arrival(i), source="usb:B")
            for i in range(10_000)
        ]
    assert clocks.devices_kept == MAX_CLOCK_DEVICES
    assert all(batch == [] for batch in returns[:MAX_CLOCK_DEVICES])
    assert all(len(b) == 1 and b[0].offset is None for b in returns[MAX_CLOCK_DEVICES:])
    assert len([r for r in caplog.records if "session clock" in r.getMessage()]) == 1


def test_the_session_hold_bound_settles_the_device_that_reaches_it() -> None:
    clocks = _tsc_clocks()
    t, peak, settled = 0, 0, set()
    for round_ in range(6):
        for d in range(300):
            device = f"usb:H/{d:03d}"
            before = clocks.held()
            out = clocks.place(
                _tsc_packet(device, 5_000_000 + round_ * 10_000), _tsc_arrival(t), source="usb:H"
            )
            t += 10
            peak = max(peak, clocks.held())
            if d < MAX_CLOCK_DEVICES and device not in settled and before + 1 == SESSION_HELD_MAX:
                assert len(out) == round_ + 1  # everything it held, at once
                assert {item.packet.device_id for item in out} == {device}
                settled.add(device)
    assert len(settled) >= 2  # the bound was reached, and reached again
    assert peak <= SESSION_HELD_MAX


def test_producer_times_outside_1970_to_2255_are_returned_as_sent() -> None:
    clocks = _tsc_clocks()
    for stamp in (datetime(1969, 12, 31, 23, 59, tzinfo=UTC), datetime(2300, 1, 1, tzinfo=UTC)):
        packet = TelemetryPacket(device_id=DEV, timestamp=stamp, values={"v": 1.0}, seq=0)
        arrival = _tsc_arrival(0)
        assert clocks.place(packet, arrival, source=SRC) == [ClockedPacket(packet, arrival, None)]
    assert clocks.devices_kept == 0
    assert clocks.facts([DEV]) is None


def test_drop_held_empties_every_hold() -> None:
    clocks = _tsc_clocks()
    for d in range(3):
        _tsc_feed(clocks, _tsc_samples(5, period_us=100), device=f"usb:X/{d}", source="usb:X")
    assert clocks.held() == 15
    assert clocks.drop_held() == 15
    assert clocks.held() == 0
    assert clocks.drop_held() == 0


# --- 17: facts (R14) ------------------------------------------------------------------------------


def test_facts_come_from_the_busiest_device() -> None:
    clocks = _tsc_clocks(stamps={"usb:F/a": "host"})
    host = _tsc_samples(30, producer0_us=HOST_US, latency=lambda i: 1_000)
    _tsc_feed(clocks, host, device="usb:F/a", source="usb:F")
    _tsc_feed(clocks, _tsc_samples(10), device="usb:F/b", source="usb:F")
    busiest = clocks.facts(["usb:F/b", "usb:F/a", "usb:F/zz"])
    assert busiest is not None and busiest.clock is not None
    assert busiest.clock.state == "host" and busiest.delay_ms == 1.0
    held = clocks.facts(["usb:F/b"])
    assert held is not None and held.clock is not None
    assert held.clock.state == "estimating" and held.delay_ms is None
    assert held.clock.offset_ms is None and held.clock.measured_at is None
    assert clocks.facts(["usb:F/zz"]) is None
    assert clocks.facts([]) is None


def test_facts_delay_is_none_while_a_restart_is_held() -> None:
    clocks = _tsc_clocks()
    _tsc_feed(clocks, _tsc_samples(300))
    aligned = clocks.facts([DEV])
    assert aligned is not None and aligned.delay_ms is not None
    restart = _tsc_samples(3, t0_us=3_000_000, producer0_us=3_000_000)
    assert _tsc_feed(clocks, restart) == [[], [], []]  # the new segment is still held
    held = clocks.facts([DEV])
    assert held is not None and held.clock is not None
    assert held.clock.state == "estimating" and held.delay_ms is None
    assert (held.clock.offset_ms, held.clock.method, held.clock.measured_at) == (None, None, None)
    assert held.resets == 1


def test_facts_delay_is_none_for_an_unmoved_device_after_it_restarts_on_a_since_boot_clock() -> (
    None
):
    """R14: a not-moved device whose basis is not wall has no delay; the samples of an earlier
    wall segment of the same device do not carry over the restart."""
    clocks = _tsc_clocks(moves=False)
    _tsc_feed(clocks, _tsc_samples(100, producer0_us=HOST_US))  # wall clock: delay samples
    wall = clocks.facts([DEV])
    assert wall is not None and wall.delay_ms is not None
    restart = _tsc_samples(5, t0_us=2_000_000, producer0_us=3_000_000, seq0=0)
    _tsc_feed(clocks, restart)  # seq restarts on a since-boot clock
    after = clocks.facts([DEV])
    assert after is not None and after.clock is not None
    assert after.clock.basis == "since_boot" and after.delay_ms is None


def test_facts_ties_go_to_the_smaller_device_id() -> None:
    clocks = _tsc_clocks(stamps={"usb:T/b": "host", "usb:T/a": "device"})
    for device in ("usb:T/b", "usb:T/a"):
        _tsc_feed(clocks, _tsc_samples(5, producer0_us=HOST_US), device=device, source="usb:T")
    facts = clocks.facts(["usb:T/b", "usb:T/a"])
    assert facts is not None and facts.clock is not None
    assert facts.clock.stamped_by == "device"


def test_facts_sum_resets_and_wraps() -> None:
    clocks = _tsc_clocks()
    _tsc_feed(clocks, _tsc_samples(100), device="usb:S/x", source="usb:S")
    _tsc_feed(clocks, _tsc_samples(100, t0_us=1_000_000, seq0=3), device="usb:S/x", source="usb:S")
    period, before = 1_200, 300
    wrap = _tsc_samples(
        before + 20,
        period_us=period,
        producer0_us=2**32 - 1_000 - period * (before - 1),
        modulus=2**32,
    )
    _tsc_feed(clocks, wrap, device="usb:S/y", source="usb:S")
    restart = _tsc_samples(20, t0_us=1_000_000, producer0_us=1_000)
    _tsc_feed(clocks, restart, device="usb:S/y", source="usb:S")
    facts = clocks.facts(["usb:S/x", "usb:S/y", "usb:S/x"])
    assert facts is not None
    assert (facts.resets, facts.wraps) == (2, 1)


def test_facts_delay_of_an_aligned_device_is_the_median_lag() -> None:
    clocks = _tsc_clocks()
    items = _tsc_flat(_tsc_feed(clocks, _tsc_samples(300)))
    newest = items[-1].arrival.mono_ns
    kept = items[-DELAY_SAMPLES:]  # the delay samples a device keeps
    recent = [item for item in kept if item.arrival.mono_ns >= newest - 10**10]
    lags = _tsc_axis(recent)
    facts = clocks.facts([DEV])
    assert facts is not None and facts.clock is not None
    assert facts.delay_ms == round(statistics.median(lags) / 1000, 3)
    clock = facts.clock
    assert (clock.state, clock.method) == ("aligned", ARRIVAL_METHOD)
    offset_us = _tsc_row(clocks).offset_us
    assert offset_us is not None and clock.offset_ms == offset_us / 1000
    assert clock.measured_at is not None and clock.measured_at.tzinfo is not None


def test_jitter_is_the_spread_of_the_per_second_minima() -> None:
    clocks = _tsc_clocks(stamps={"usb:J": "host"})
    first = _tsc_samples(90, producer0_us=HOST_US, latency=lambda i: 1_000 + i % 300)
    _tsc_feed(clocks, first, device="usb:J", source="usb:J")
    facts = clocks.facts(["usb:J"])
    assert facts is not None and facts.clock is not None
    assert facts.clock.jitter_ms is None  # one second only
    second = _tsc_samples(
        90,
        t0_us=1_000_000,
        producer0_us=HOST_US + 1_000_000,
        seq0=90,  # a seq that fell back to 0 would be a restart, and a new segment
        latency=lambda i: 1_500 + i % 300,
    )
    _tsc_feed(clocks, second, device="usb:J", source="usb:J")
    facts = clocks.facts(["usb:J"])
    assert facts is not None and facts.clock is not None
    assert facts.clock.jitter_ms == 0.5


# --- 18: run rows (R15) ---------------------------------------------------------------------------


def test_run_rows_one_a_device_sorted_with_their_segments() -> None:
    clocks = _tsc_clocks(stamps={"usb:R/b": "host"})
    _tsc_feed(clocks, _tsc_samples(10, producer0_us=HOST_US), device="usb:R/b", source="usb:R")
    for k in range(11):  # ten restarts: eleven settles
        segment = _tsc_samples(60, t0_us=k * 1_000_000, producer0_us=(k + 1) * 1_000_000, seq0=k)
        _tsc_feed(clocks, segment, device="usb:R/a", source="usb:R")
    a, b = clocks.run_rows()
    assert (a.device_id, b.device_id) == ("usb:R/a", "usb:R/b")
    assert (a.source, a.basis, a.stamped_by, a.method) == (
        "usb:R",
        "since_boot",
        "device",
        ARRIVAL_METHOD,
    )
    assert (a.resets, a.wraps, a.modulus_us) == (10, 0, None)
    assert [s.from_seq for s in a.segments] == list(range(3, 11))
    assert a.segments[-1].offset_us == a.offset_us
    assert a.jitter_us is None  # each segment lived within one second
    assert (b.basis, b.stamped_by, b.offset_us, b.method, b.segments) == (
        "wall",
        "host",
        0,
        None,
        [],
    )


def test_a_long_source_is_cut_to_the_run_row_width() -> None:
    clocks = _tsc_clocks()
    long_id = "d" * 400  # no ref matched: the source is the raw device id
    _tsc_feed(clocks, _tsc_samples(3, producer0_us=HOST_US), device=long_id, source=long_id)
    (row,) = clocks.run_rows()
    assert (row.source, row.device_id) == (long_id[:256], long_id)
