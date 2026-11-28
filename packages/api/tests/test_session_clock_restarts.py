"""SOLUSDEV-330 P3 review fix S1.2: a seq that falls back with a producer time far back.

R6 as amended: a moved device's packet is out of order only when its `seq` is at or below the
last one AND its producer time is no more than `JUMP_US` (1 s) below the latest producer time.
A lower `seq` whose producer time is further back takes R7's path, where the seq cannot fit (it
went back), so it is an R8 reset: the hold opens again, `resets` counts it, `restart` is True.
Pure, on the axis of `test_session_clock`.
"""

from __future__ import annotations

import pytest
from solus_api.livebench.session_clock_types import JUMP_US
from test_session_clock import (
    _tsc_axis,
    _tsc_clocks,
    _tsc_feed,
    _tsc_flat,
    _tsc_placed_us,
    _tsc_row,
    _tsc_samples,
)


def test_a_restart_first_seen_at_seq_30_is_a_reset_and_the_trace_tracks_its_arrivals() -> None:
    clocks = _tsc_clocks()
    old = _tsc_flat(_tsc_feed(clocks, _tsc_samples(6_000)))  # seq 0..5999 at 100 Hz, 60 s
    restart = _tsc_samples(200, t0_us=60_300_000, producer0_us=300_000, seq0=30)
    new = _tsc_feed(clocks, restart)
    assert new[0] == []  # it holds again
    items = _tsc_flat(new)
    assert len(items) == 200
    assert [item.packet.seq for item in items if item.restart] == [30]
    lags = _tsc_axis(old + items)[len(old) :]  # strictly increasing, never after arrival
    assert max(lags) <= 5_000
    row = _tsc_row(clocks)
    assert (row.resets, row.wraps) == (1, 0)


def test_a_garbled_seq_then_a_wrap_is_a_reset_at_the_wrap_and_the_trace_tracks_arrival() -> None:
    clocks = _tsc_clocks()
    modulus, period, before = 2**32, 1_200, 400
    producer0 = modulus - 1_000 - period * (before - 1)
    samples = _tsc_samples(
        before + 600, period_us=period, producer0_us=producer0, modulus=modulus, seq0=0
    )
    t, producer, _ = samples[200]
    samples[200] = (t, producer, 10**12)  # one garbled seq
    items = _tsc_flat(_tsc_feed(clocks, samples))
    assert len(items) == len(samples)
    after = items[before:]
    assert all(item.packet.seq is not None and item.packet.seq >= before for item in after)
    assert max(_tsc_axis(after)) <= 5_000  # not pinned at the wrap's instant
    row = _tsc_row(clocks)
    assert (row.resets, row.wraps) == (1, 0)
    assert [item.packet.seq for item in items if item.restart] == [before]


@pytest.mark.parametrize(("below_us", "resets"), [(JUMP_US, 0), (JUMP_US + 1, 1)])
def test_a_lower_seq_is_out_of_order_only_within_1s_of_the_latest_producer_time(
    below_us: int, resets: int
) -> None:
    clocks = _tsc_clocks()
    samples = _tsc_samples(300)
    t_last, p_last, _ = samples[-1]
    items = _tsc_flat(_tsc_feed(clocks, samples))
    late = _tsc_feed(clocks, [(t_last + 2_000, p_last - below_us, 298)])
    row = _tsc_row(clocks)
    assert (row.resets, row.wraps) == (resets, 0)
    if resets:
        assert late == [[]]  # a reset: the new segment holds it
        return
    (item,) = late[0]
    assert not item.restart
    assert _tsc_placed_us(item) == _tsc_placed_us(items[-1]) + 1
