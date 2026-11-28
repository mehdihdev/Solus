"""SOLUSDEV-330 P3 review fixes S4.1 and S4.2: two edges of a host step (rule R17).

S4.1: a moved device that sends no `seq` and restarts as the host steps is a reset, as the same
restart is without a step: its producer time falls more than `JUMP_US` below the latest and no
counter wrap explains the fall. S6.1: a wrap over either gap since the device's last arrival
explains it, the monotonic gap (a manual or NTP step distorts the axis gap) or the axis gap (a
suspend, which the monotonic clock does not count), with R7's tolerance and moduli; the check
moves nothing.

S4.2: the packet a `wall` source is carried across a step on may carry a time the driver stamped
before the step, so it is bookkept but takes no delay or envelope sample; later packets sample
as usual. S6.2: only an `as_sent` source tells S4.2 from S5.7, which drops the same stale sample
in state `host`.

S5.7: in state `host` the axis and the host's wall agree within `AXIS_STEP_US`, so any packet
further off its arrival, either way, carries a stale stamp (several may be queued across a step)
and takes no delay or envelope sample; it is still bookkept and stored as sent. Other states
sample as before.

The host is `test_session_clock_steps._TcsHost`: a pair of clocks the test moves apart.
"""

from __future__ import annotations

import pytest
from solus_api.livebench.session_clock import SessionClocks
from test_session_clock import (
    DEV,
    EPOCH,
    HOST_US,
    ONE_US,
    Sample,
    _tsc_flat,
    _tsc_placed_us,
    _tsc_row,
    _tsc_samples,
)
from test_session_clock_steps import HOST_DEV, HOUR_US, _tcs_feed, _tcs_session, _TcsHost

_TSE_WRAP_US = 2**32
_TSE_STEPS = pytest.mark.parametrize(
    "step_us", [HOUR_US, -30_000_000], ids=["ahead-1h", "back-30s"]
)


def _tse_board_before(clocks: SessionClocks, host: _TcsHost, producer0_us: int) -> None:
    """A seq-less since-boot board at 100 Hz for 3 s, aligned before the step."""
    _tcs_feed(clocks, host, _tsc_samples(300, producer0_us=producer0_us, seq0=None))
    assert _tsc_row(clocks).offset_us is not None


def _tse_resets(clocks: SessionClocks) -> tuple[int, int]:
    facts = clocks.facts([DEV])
    assert facts is not None
    return facts.resets, _tsc_row(clocks).resets


# --- S4.1 a board with no seq that restarts at a host step is a reset --------------------------


@_TSE_STEPS
def test_a_seqless_board_that_restarts_across_a_step_is_a_reset(step_us: int) -> None:
    host, clocks = _tcs_session()
    _tse_board_before(clocks, host, 5_000_000)  # 5 s to 8 s since boot
    restart = _tsc_samples(300, t0_us=3_000_000, producer0_us=200_000, seq0=None)
    returns = _tcs_feed(clocks, host, restart, stepped_us=step_us)  # 0.2 s since boot
    assert returns[0] == []  # it holds again
    items = _tsc_flat(returns)
    assert len(items) == 300
    assert [item.restart for item in items] == [True] + [False] * 299
    lags = [item.arrival.wall_us - _tsc_placed_us(item) for item in items]
    assert -1 <= min(lags) and max(lags) <= 5_000  # its placed times track its arrivals
    assert _tse_resets(clocks) == (1, 1)


@_TSE_STEPS
def test_a_seqless_board_whose_time_continues_across_a_step_is_no_reset(step_us: int) -> None:
    host, clocks = _tcs_session()
    _tse_board_before(clocks, host, 5_000_000)
    after = _tsc_samples(200, t0_us=3_000_000, producer0_us=8_000_000, seq0=None)
    items = _tsc_flat(_tcs_feed(clocks, host, after, stepped_us=step_us))
    assert len(items) == 200 and not any(item.restart for item in items)
    assert _tse_resets(clocks) == (0, 0)


@_TSE_STEPS
def test_a_seqless_32_bit_wrap_across_a_step_is_no_reset(step_us: int) -> None:
    """The monotonic gap (about 10 ms) fits 2^32 µs; the wall gap, moved by the step, does not."""
    host, clocks = _tcs_session()
    _tse_board_before(clocks, host, _TSE_WRAP_US - 1_000 - 10_000 * 299)
    after = _tsc_samples(200, t0_us=3_000_000, producer0_us=9_000, seq0=None)
    items = _tsc_flat(_tcs_feed(clocks, host, after, stepped_us=step_us))
    assert len(items) == 200 and not any(item.restart for item in items)
    assert _tse_resets(clocks) == (0, 0)


def test_a_seqless_32_bit_wrap_inside_a_suspend_is_no_reset() -> None:
    """S6.1: the board stays powered through a 600 s suspend (the wall and the board advance
    600 s, the monotonic clock about 10 ms) and its counter wraps inside it. The monotonic gap
    explains no wrap; the axis gap (the axis re-anchors to the wall reading) does."""
    host, clocks = _tcs_session()
    producer0 = _TSE_WRAP_US - 3_000_000 - 10_000 * 299  # 3 s short of the wrap at its last
    _tse_board_before(clocks, host, producer0)
    suspend_us = 600_000_000
    resumed = producer0 + 10_000 * 300 + suspend_us  # wrapped: about 597 s since boot
    after = _tsc_samples(300, t0_us=3_000_000, producer0_us=resumed, seq0=None, modulus=2**32)

    returns = _tcs_feed(clocks, host, after, stepped_us=suspend_us)

    items = _tsc_flat(returns)
    assert returns[0] == []  # a new segment: it holds again
    assert len(items) == 300 and not any(item.restart for item in items)
    assert _tse_resets(clocks) == (0, 0)
    assert len(_tsc_row(clocks).segments) == 2


# --- S4.2 the packet a wall source is carried across a step on takes no delay sample -------------


def _tse_host_packet(t_us: int, stamped_us: int) -> Sample:
    """A host-stamped packet read `t_us` after the start, dated 1 ms earlier by a wall
    `stamped_us` off the session's start."""
    return (t_us, HOST_US + stamped_us + t_us - 1_000, None)


@_TSE_STEPS
def test_the_stale_packet_a_wall_source_crosses_a_step_on_takes_no_delay_sample(
    step_us: int,
) -> None:
    host, clocks = _tcs_session(stamps={HOST_DEV: "host"})
    before = [_tse_host_packet(i * 1_000_000, 0) for i in range(10)]  # 1 packet a second
    _tcs_feed(clocks, host, before, device=HOST_DEV, source=HOST_DEV)
    stale = _tse_host_packet(10_000_000, 0)  # stamped before the step, read after it
    fresh = [_tse_host_packet(t, step_us) for t in (11_000_000, 12_000_000)]
    feed = [stale, *fresh]
    returns = _tcs_feed(clocks, host, feed, stepped_us=step_us, device=HOST_DEV, source=HOST_DEV)
    items = _tsc_flat(returns)
    assert [item.packet.timestamp for item in items] == [EPOCH + p * ONE_US for _, p, _ in feed]
    assert all(item.offset is None for item in items)  # as sent
    facts = clocks.facts([HOST_DEV])
    assert facts is not None and facts.clock is not None
    assert (facts.clock.basis, facts.clock.state) == ("wall", "host")
    assert facts.delay_ms == 1.0
    assert facts.clock.jitter_ms == 0.0
    assert _tsc_row(clocks, HOST_DEV).jitter_us == 0


@_TSE_STEPS
def test_after_the_stale_packet_the_next_one_reads_the_real_delay(step_us: int) -> None:
    host, clocks = _tcs_session(stamps={HOST_DEV: "host"})
    before = [_tse_host_packet(i * 1_000_000, 0) for i in range(10)]
    _tcs_feed(clocks, host, before, device=HOST_DEV, source=HOST_DEV)
    stale, fresh = _tse_host_packet(10_000_000, 0), _tse_host_packet(11_000_000, step_us)
    for sample, delay_ms in ((stale, None), (fresh, 1.0)):
        _tcs_feed(clocks, host, [sample], stepped_us=step_us, device=HOST_DEV, source=HOST_DEV)
        facts = clocks.facts([HOST_DEV])
        assert facts is not None and facts.delay_ms == delay_ms  # None: no new-axis sample yet
    facts = clocks.facts([HOST_DEV])
    assert facts is not None and facts.delay_ms == 1.0


# --- S5.7 a host-stamped wall source takes no sample from a stamp over 1 s off its arrival ------


@_TSE_STEPS
def test_packets_queued_before_a_step_take_no_delay_sample(step_us: int) -> None:
    """Three packets stamped before the step, read after it (a suspend queued them), then fresh
    ones: only the fresh ones are sampled. They are still bookkept and stored as sent."""
    host, clocks = _tcs_session(stamps={HOST_DEV: "host"})
    before = [_tse_host_packet(i * 1_000_000, 0) for i in range(10)]
    _tcs_feed(clocks, host, before, device=HOST_DEV, source=HOST_DEV)
    stale = [_tse_host_packet(t, 0) for t in (10_000_000, 10_001_000, 10_002_000)]
    fresh = [_tse_host_packet(t, step_us) for t in (11_000_000, 12_000_000, 13_000_000)]
    feed = [*stale, *fresh]

    returns = _tcs_feed(clocks, host, feed, stepped_us=step_us, device=HOST_DEV, source=HOST_DEV)

    items = _tsc_flat(returns)
    assert [item.packet.timestamp for item in items] == [EPOCH + p * ONE_US for _, p, _ in feed]
    assert all(item.offset is None for item in items)
    facts = clocks.facts([HOST_DEV])
    assert facts is not None and facts.clock is not None
    assert (facts.clock.basis, facts.clock.state) == ("wall", "host")
    assert (facts.delay_ms, facts.clock.jitter_ms) == (1.0, 0.0)
    assert _tsc_row(clocks, HOST_DEV).jitter_us == 0


def test_an_as_sent_wall_source_still_samples_a_delay_over_1s() -> None:
    """The rule is state `host`'s alone: a device-stamped wall source 2 s behind its arrivals
    reads that delay."""
    host, clocks = _tcs_session(stamps={HOST_DEV: "device"})
    behind = [(i * 1_000_000, HOST_US + i * 1_000_000 - 2_000_000, i) for i in range(3)]

    _tcs_feed(clocks, host, behind, device=HOST_DEV, source=HOST_DEV)

    facts = clocks.facts([HOST_DEV])
    assert facts is not None and facts.clock is not None
    assert (facts.clock.basis, facts.clock.state) == ("wall", "as_sent")
    assert facts.delay_ms == 2000.0


# --- S6.2 S4.2 alone: an as_sent wall source, where S5.7 does not apply ----------------------


def _tse_device_packet(t_us: int, stamped_us: int) -> Sample:
    """A device-stamped packet (seq one per second) read `t_us` after the start, dated 1 ms
    earlier by a device clock `stamped_us` off the session's start."""
    return (t_us, HOST_US + stamped_us + t_us - 1_000, t_us // 1_000_000)


@_TSE_STEPS
def test_the_packet_an_as_sent_wall_source_crosses_a_step_on_takes_no_delay_sample(
    step_us: int,
) -> None:
    """The crossing packet was stamped before the step, so its delta is about the step (an
    outlier S5.7 would not drop in state `as_sent`): it enters neither the delay nor the
    envelope; later packets read the real delay."""
    host, clocks = _tcs_session(stamps={HOST_DEV: "device"})
    before = [_tse_device_packet(i * 1_000_000, 0) for i in range(10)]
    _tcs_feed(clocks, host, before, device=HOST_DEV, source=HOST_DEV)
    crossing = _tse_device_packet(10_000_000, 0)
    fresh = [_tse_device_packet(t, step_us) for t in (11_000_000, 12_000_000)]

    _tcs_feed(clocks, host, [crossing], stepped_us=step_us, device=HOST_DEV, source=HOST_DEV)
    after_crossing = clocks.facts([HOST_DEV])
    _tcs_feed(clocks, host, fresh, stepped_us=step_us, device=HOST_DEV, source=HOST_DEV)

    assert after_crossing is not None and after_crossing.delay_ms is None
    facts = clocks.facts([HOST_DEV])
    assert facts is not None and facts.clock is not None
    assert (facts.clock.basis, facts.clock.state) == ("wall", "as_sent")
    assert (facts.delay_ms, facts.clock.jitter_ms) == (1.0, 0.0)
    assert _tsc_row(clocks, HOST_DEV).jitter_us == 0
