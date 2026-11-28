"""SOLUSDEV-330 P3 review fixes S1.3 and S3.3: a hold also settles on any packet of its brain.

R9 as amended: before a packet is placed, every OTHER device of the same `source` (one brain)
whose hold's first packet arrived `SETTLE_MAX_US` (2 s) or more before this packet's arrival, on
the monotonic clock, is settled, and its
placed packets come first in what `place` returns (devices in the order of their first held
arrival). No timer, no task: a source that stops while held, alone in its session, keeps its
held packets until its next packet or the session's end. Pure, on the axis of
`test_session_clock`.
"""

from __future__ import annotations

from datetime import UTC, datetime

from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.session_clock_types import SETTLE_MAX_US
from test_session_clock import (
    SRC,
    _tsc_arrival,
    _tsc_axis,
    _tsc_clocks,
    _tsc_feed,
    _tsc_flat,
    _tsc_packet,
    _tsc_samples,
)

A, B, C = "usb:BOARD-0001/a", "usb:BOARD-0001/b", "usb:BOARD-0001/c"


def test_a_stopped_hold_settles_at_another_devices_packet_2s_after_its_first() -> None:
    clocks = _tsc_clocks()
    a = _tsc_samples(2, latency=lambda i: 1_000)  # A sends two packets and stops
    assert _tsc_feed(clocks, a, device=A) == [[], []]
    b = _tsc_samples(300, t0_us=100_000, producer0_us=9_000_000, latency=lambda i: 1_000)
    returns = _tsc_feed(clocks, b, device=B)
    due = next(i for i, (t, _, _) in enumerate(b) if t - a[0][0] >= SETTLE_MAX_US)
    assert all(item.packet.device_id == B for batch in returns[:due] for item in batch)
    first = returns[due]
    assert [(item.packet.device_id, item.packet.seq) for item in first[:2]] == [(A, 0), (A, 1)]
    assert [item.packet.device_id for item in first[2:]] == [B]
    assert max(_tsc_axis(first[:2])) <= 1_000  # placed at their own arrivals
    assert all(item.packet.device_id == B for batch in returns[due + 1 :] for item in batch)
    assert clocks.held() == 0
    facts = clocks.facts([A])
    assert facts is not None and facts.clock is not None and facts.clock.state == "aligned"


def test_overdue_holds_settle_in_the_order_of_their_first_held_arrival() -> None:
    clocks = _tsc_clocks()
    _tsc_feed(clocks, [(0, 5_000_000, 0), (10_000, 5_010_000, 1)], device=A)
    _tsc_feed(clocks, [(100_000, 7_000_000, 0)], device=C)
    not_yet = _tsc_feed(clocks, [(SETTLE_MAX_US - 1, 9_000_000, 0)], device=B)
    assert not_yet == [[]]  # A's first is 1 µs short of 2 s: nothing settles
    (released,) = _tsc_feed(clocks, [(SETTLE_MAX_US + 100_000, 9_010_000, 1)], device=B)
    assert [(item.packet.device_id, item.packet.seq) for item in released] == [
        (A, 0),
        (A, 1),
        (C, 0),
    ]
    assert clocks.held() == 2  # B's own hold stays open


def test_a_packet_kept_as_sent_also_settles_an_overdue_hold() -> None:
    clocks = _tsc_clocks()
    _tsc_feed(clocks, [(0, 5_000_000, 0)], device=A)
    odd = TelemetryPacket(
        device_id=B, timestamp=datetime(1960, 1, 1, tzinfo=UTC), values={"v": 1.0}
    )
    out = clocks.place(odd, _tsc_arrival(SETTLE_MAX_US), source=SRC)
    assert [(item.packet.device_id, item.offset is None) for item in out] == [(A, False), (B, True)]
    assert clocks.held() == 0


def test_another_brains_packets_never_settle_a_hold() -> None:
    """S3.3: X holds on brain `usb:X`; brain `usb:Y` streams for 3 s. Y's pump never releases
    X's packets (they would go to Y's windows, ingested by Y's concurrent tap); X's own later
    packet settles its hold."""
    clocks = _tsc_clocks()
    x = "usb:X/imu"
    assert _tsc_feed(clocks, [(0, 5_000_000, 0)], device=x, source="usb:X") == [[]]
    y = _tsc_samples(300, t0_us=10_000, producer0_us=9_000_000, latency=lambda i: 1_000)
    returns = _tsc_feed(clocks, y, device="usb:Y/imu", source="usb:Y")
    assert all(item.packet.device_id != x for batch in returns for item in batch)
    (own,) = _tsc_feed(clocks, [(3_100_000, 8_100_000, 1)], device=x, source="usb:X")
    assert [(item.packet.device_id, item.packet.seq) for item in own] == [(x, 0), (x, 1)]
    assert clocks.held() == 0


def test_a_lone_slow_device_settles_at_its_second_packet() -> None:
    clocks = _tsc_clocks()
    returns = _tsc_feed(clocks, [(0, 5_000_000, 0), (5_000_000, 10_000_000, 1)])
    assert returns[0] == []
    items = _tsc_flat(returns)
    assert [item.packet.seq for item in items] == [0, 1]
    _tsc_axis(items)
    assert clocks.held() == 0


def test_dropped_holds_are_not_settled_by_a_later_packet() -> None:
    clocks = _tsc_clocks()
    _tsc_feed(clocks, [(0, 5_000_000, 0)], device=A)
    assert clocks.drop_held() == 1
    out = clocks.place(_tsc_packet(B, 9_000_000, 0), _tsc_arrival(3_000_000), source=SRC)
    assert out == []  # B holds; A had nothing left to settle
    assert clocks.held() == 1


def test_a_sim_session_has_no_hold_to_settle() -> None:
    clocks = _tsc_clocks(moves=False)
    _tsc_feed(clocks, [(0, 5_000_000, 0)], device=A)
    out = _tsc_feed(clocks, [(3_000_000, 9_000_000, 0)], device=B)
    assert [[item.packet.device_id for item in batch] for batch in out] == [[B]]
