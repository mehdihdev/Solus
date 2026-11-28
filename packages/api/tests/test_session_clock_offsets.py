"""SOLUSDEV-330 P10-12: a robot link's packets on the session's time axis (P10 spec 1.8 and 1.10;
docs/contracts/telemetry-packet.md, "A robot link (SOLUSDEV-330 P10)").

A packet of a robot link is placed with the link's measured offset (laptop time minus robot
time), read live from the link per source ref: placed = producer time + offset, never after its
arrival, never before its device's previous placed time, never held. It keeps its basis word
(`wall` within 5 s of its arrival, else `recorded`), reads stamped by the device, and its clock
method is `ssh-rtt8` until the link's echoes move the offset, then `udp-echo`. Every other
device is placed exactly as before (P3's suites pass untouched).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from fixtures.session_clocks import FrameArrivalClock
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.session_clock import LINK_ECHO_METHOD, LINK_OPEN_METHOD, SessionClocks
from solus_api.livebench.session_clock_types import MAX_CLOCK_DEVICES, ClockedPacket

_TCO_REF = "ssh:" + "k" * 43
_TCO_T = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)
_TCO_MS = timedelta(milliseconds=1)
_TCO_HOUR_US = 3_600_000_000


class _TcoLink:
    """The link's offset view: the test moves the offset as the link's echoes would."""

    def __init__(self, offset_us: int) -> None:
        self.offset_us = offset_us
        self.reads = 0

    def __call__(self) -> Mapping[str, int]:
        self.reads += 1
        return {_TCO_REF: self.offset_us}


def _tco_bench(
    offset_us: int, laptop_at: datetime
) -> tuple[SessionClocks, FrameArrivalClock, _TcoLink]:
    frames, link = FrameArrivalClock(laptop_at), _TcoLink(offset_us)
    clocks = SessionClocks(frames.clock, moves=True)
    clocks.follow_links(link)
    return clocks, frames, link


def _tco_packet(device: str, robot_at: datetime, seq: int | None = None) -> TelemetryPacket:
    return TelemetryPacket(device_id=device, timestamp=robot_at, values={"v": 1.0}, seq=seq)


def _tco_placed(item: ClockedPacket) -> datetime:
    assert item.offset is not None, "a link packet is always placed"
    return item.packet.timestamp + item.offset


def test_a_robot_300_ms_ahead_is_placed_300_ms_back() -> None:
    """The robot stamps `t`; the laptop reads `t - 300 ms + 2 ms` as it arrives."""
    clocks, _, _ = _tco_bench(-300_000, _TCO_T - 300 * _TCO_MS + 2 * _TCO_MS)

    (item,) = clocks.place(_tco_packet("/odom", _TCO_T), clocks.arrival(), source=_TCO_REF)

    assert _tco_placed(item) == _TCO_T - 300 * _TCO_MS
    assert _tco_placed(item) <= item.arrival.wall and item.restart is False


def test_a_robot_two_hours_behind_is_placed_two_hours_on() -> None:
    clocks, _, _ = _tco_bench(2 * _TCO_HOUR_US, _TCO_T + timedelta(hours=2) + 2 * _TCO_MS)

    (item,) = clocks.place(_tco_packet("/odom", _TCO_T), clocks.arrival(), source=_TCO_REF)

    assert _tco_placed(item) == _TCO_T + timedelta(hours=2)
    clock = clocks.facts(["/odom"])
    assert clock is not None and clock.clock is not None
    assert (clock.clock.basis, clock.clock.state) == ("recorded", "aligned")


def test_a_link_packet_is_never_held_and_reads_stamped_by_the_device() -> None:
    clocks, frames, _ = _tco_bench(2 * _TCO_HOUR_US, _TCO_T + timedelta(hours=2))

    placed = []
    for index in range(3):
        frames.move_to(index * 0.01)
        robot_at = _TCO_T + timedelta(seconds=index * 0.01)
        placed += clocks.place(
            _tco_packet("/odom", robot_at, index), clocks.arrival(), source=_TCO_REF
        )

    assert len(placed) == 3 and clocks.held() == 0
    facts = clocks.facts(["/odom"])
    assert facts is not None and facts.clock is not None
    assert (facts.clock.stamped_by, facts.clock.method) == ("device", LINK_OPEN_METHOD)
    assert facts.clock.offset_ms == 2 * _TCO_HOUR_US / 1000


def test_a_placed_time_is_never_after_its_arrival() -> None:
    """An offset that would place a packet after its arrival is capped at the arrival."""
    clocks, _, _ = _tco_bench(1_000_000, _TCO_T)

    (item,) = clocks.place(_tco_packet("/odom", _TCO_T), clocks.arrival(), source=_TCO_REF)

    assert _tco_placed(item) == item.arrival.wall == _TCO_T


def test_a_placed_time_is_never_before_the_devices_previous_one() -> None:
    clocks, frames, link = _tco_bench(-300_000, _TCO_T)
    first = clocks.place(_tco_packet("/odom", _TCO_T), clocks.arrival(), source=_TCO_REF)

    frames.move_to(0.001)
    link.offset_us = -310_000  # the echoes moved the offset back by 10 ms
    later = clocks.place(
        _tco_packet("/odom", _TCO_T + 5 * _TCO_MS), clocks.arrival(), source=_TCO_REF
    )

    assert _tco_placed(later[0]) == _tco_placed(first[0]) + timedelta(microseconds=1)


def test_the_method_reads_ssh_rtt8_then_udp_echo_and_a_moving_offset_moves_the_placement() -> None:
    clocks, frames, link = _tco_bench(-300_000, _TCO_T)
    clocks.place(_tco_packet("/odom", _TCO_T), clocks.arrival(), source=_TCO_REF)
    opened = clocks.facts(["/odom"])

    frames.move_to(1.0)
    link.offset_us = -295_000
    (moved,) = clocks.place(
        _tco_packet("/odom", _TCO_T + timedelta(seconds=1)), clocks.arrival(), source=_TCO_REF
    )
    echoed = clocks.facts(["/odom"])

    assert opened is not None and opened.clock is not None
    assert echoed is not None and echoed.clock is not None
    assert (opened.clock.method, echoed.clock.method) == (LINK_OPEN_METHOD, LINK_ECHO_METHOD)
    assert (LINK_OPEN_METHOD, LINK_ECHO_METHOD) == ("ssh-rtt8", "udp-echo")
    assert _tco_placed(moved) == _TCO_T + timedelta(seconds=1) - timedelta(microseconds=295_000)
    assert echoed.clock.offset_ms == -295.0
    assert echoed.clock.measured_at == _TCO_T + timedelta(seconds=1)
    assert link.reads >= 2


def test_a_robot_within_5_s_keeps_the_wall_basis_and_is_still_placed_with_the_offset() -> None:
    clocks, _, _ = _tco_bench(-300_000, _TCO_T)

    (item,) = clocks.place(_tco_packet("/odom", _TCO_T), clocks.arrival(), source=_TCO_REF)

    facts = clocks.facts(["/odom"])
    assert facts is not None and facts.clock is not None
    assert (facts.clock.basis, facts.clock.state) == ("wall", "aligned")
    assert _tco_placed(item) == _TCO_T - 300 * _TCO_MS


def test_the_run_row_of_a_link_device_names_its_method_and_offset() -> None:
    clocks, _, _ = _tco_bench(-300_000, _TCO_T)
    clocks.place(_tco_packet("/odom", _TCO_T, 1), clocks.arrival(), source=_TCO_REF)

    (row,) = clocks.run_rows()

    assert (row.source, row.device_id, row.stamped_by) == (_TCO_REF, "/odom", "device")
    assert (row.method, row.offset_us) == (LINK_OPEN_METHOD, -300_000)
    assert [segment.offset_us for segment in row.segments] == [-300_000]


def test_a_device_of_another_source_is_placed_exactly_as_before() -> None:
    """A source the offsets view does not name takes P3's path: a recorded clock is held."""
    clocks, _, _ = _tco_bench(-300_000, _TCO_T)
    plain = SessionClocks(FrameArrivalClock(_TCO_T).clock, moves=True)
    robot_at = _TCO_T - timedelta(hours=2)

    linked_other = clocks.place(
        _tco_packet("usb:B/1", robot_at, 0), clocks.arrival(), source="usb:B"
    )
    as_before = plain.place(_tco_packet("usb:B/1", robot_at, 0), plain.arrival(), source="usb:B")

    assert linked_other == as_before == [] and clocks.held() == plain.held() == 1


def test_an_empty_view_leaves_a_device_on_p3s_path() -> None:
    """A link that gives no offset for its ref yet (an empty view) is not placed by it."""
    frames = FrameArrivalClock(_TCO_T)
    clocks = SessionClocks(frames.clock, moves=True)
    clocks.follow_links(dict)

    (item,) = clocks.place(_tco_packet("/odom", _TCO_T), clocks.arrival(), source=_TCO_REF)

    assert item.offset is None  # a wall clock within 5 s, stored as sent


def test_a_link_device_past_the_device_bound_is_still_placed_on_the_offset() -> None:
    """More device ids than the clock keeps state for: the rest still land on the axis."""
    clocks, _, _ = _tco_bench(2 * _TCO_HOUR_US, _TCO_T + timedelta(hours=2) + 2 * _TCO_MS)
    for index in range(MAX_CLOCK_DEVICES):
        clocks.place(_tco_packet(f"/topic/{index}", _TCO_T), clocks.arrival(), source=_TCO_REF)

    (item,) = clocks.place(_tco_packet("/topic/extra", _TCO_T), clocks.arrival(), source=_TCO_REF)

    assert clocks.devices_kept == MAX_CLOCK_DEVICES
    assert _tco_placed(item) == _TCO_T + timedelta(hours=2)


def test_a_sim_session_never_reads_the_view() -> None:
    """A simulator session's packets are never placed (`moves` False), a link's view or not."""
    frames, link = FrameArrivalClock(_TCO_T), _TcoLink(-300_000)
    clocks = SessionClocks(frames.clock, moves=False)
    clocks.follow_links(link)

    (item,) = clocks.place(_tco_packet("/odom", _TCO_T), clocks.arrival(), source=_TCO_REF)

    assert (item.offset, link.reads) == (None, 0)


def test_a_device_seen_before_its_links_offset_releases_its_hold_then_follows_the_link() -> None:
    """A device held on P3's path when its link's offset arrives: its held packets are placed
    first (P3's settle), then its packet is placed on the link's offset."""
    frames, link = FrameArrivalClock(_TCO_T), _TcoLink(2 * _TCO_HOUR_US)
    clocks = SessionClocks(frames.clock, moves=True)
    views: list[Mapping[str, int]] = [{}]
    clocks.follow_links(lambda: views[0])
    robot_at = _TCO_T - timedelta(hours=2)
    held = clocks.place(_tco_packet("/odom", robot_at, 0), clocks.arrival(), source=_TCO_REF)

    views[0] = link()
    frames.move_to(0.01)
    items = clocks.place(
        _tco_packet("/odom", robot_at + 10 * _TCO_MS, 1), clocks.arrival(), source=_TCO_REF
    )

    assert held == [] and len(items) == 2 and clocks.held() == 0
    assert _tco_placed(items[1]) == _TCO_T + 10 * _TCO_MS
    facts = clocks.facts(["/odom"])
    assert facts is not None and facts.clock is not None
    assert facts.clock.method == LINK_OPEN_METHOD
