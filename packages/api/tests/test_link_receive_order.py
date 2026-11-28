"""The receive pipeline's order and reassembly per channel (P10-08, spec 1.8).

In order is released at once; after a gap followers wait `REORDER_WAIT_MS` or `REORDER_MAX`
packets; a late packet is dropped and counted; an incomplete unit is held within its count,
age and byte bounds; after a lost video unit every delta unit waits for the next key unit.
Time is a fake clock (plain floats in seconds).
"""

from __future__ import annotations

import random

import pytest
from solus_api.livebench.robot_link import link_receive
from solus_api.livebench.robot_link.link_keys import LinkDirection, SendCounter, derive_link_keys
from solus_api.livebench.robot_link.link_receive import LinkReceiver, ReceiveChannel
from solus_api.livebench.robot_link.link_types import PAYLOAD_MAX, REORDER_MAX
from solus_api.livebench.robot_link.link_wire import (
    FLAG_KEY_UNIT,
    DatagramSender,
    DatagramType,
    InnerHeader,
)

LINK_ID = bytes.fromhex("0a0b0c0d0e0f1011")
NUMBERS = 1
VIDEO = 2
OTHER = 3
T0 = 50.0


def _tlo_receiver() -> LinkReceiver:
    keys = derive_link_keys(bytes(32), LINK_ID, bytes(range(32)))
    channels = {
        NUMBERS: ReceiveChannel("ros", datagrams_per_s=5000),
        VIDEO: ReceiveChannel("video", datagrams_per_s=5000),
        OTHER: ReceiveChannel("ros", datagrams_per_s=5000),
    }
    return LinkReceiver(LINK_ID, keys, channels, T0 - 1.0)


class _TloRobot:
    """The robot's side: one sender, every datagram sealed with the next counter."""

    def __init__(self) -> None:
        keys = derive_link_keys(bytes(32), LINK_ID, bytes(range(32)))
        self.sender = DatagramSender(LinkDirection.R2L, LINK_ID, keys, SendCounter())

    def unit(
        self, seq: int, payload: bytes = b"u", channel: int = NUMBERS, flags: int = 0
    ) -> bytes:
        inner = InnerHeader(channel, seq, flags=flags)
        return self.sender.datagram(DatagramType.DATA, inner, payload)

    def frag(self, seq: int, index: int, count: int, channel: int = NUMBERS) -> bytes:
        inner = InnerHeader(channel, seq, frag_index=index, frag_count=count)
        return self.sender.datagram(DatagramType.DATA, inner, bytes([index]) * PAYLOAD_MAX)


def _tlo_seqs(units: list[link_receive.ReleasedUnit]) -> list[int]:
    return [u.seq for u in units]


def test_in_order_units_are_released_at_once() -> None:
    receiver, robot = _tlo_receiver(), _TloRobot()
    for seq in range(3):
        assert _tlo_seqs(receiver.feed(robot.unit(seq), "udp", T0)) == [seq]
    assert receiver.counters.released == 3


def test_a_gap_waits_the_reorder_time_then_counts_a_drop() -> None:
    receiver, robot = _tlo_receiver(), _TloRobot()
    assert _tlo_seqs(receiver.feed(robot.unit(0), "udp", T0)) == [0]
    assert receiver.feed(robot.unit(2), "udp", T0) == []
    assert receiver.feed(robot.unit(3), "udp", T0 + 0.01) == []
    assert receiver.flush(T0 + 0.049) == []
    assert _tlo_seqs(receiver.flush(T0 + 0.050)) == [2, 3]
    assert receiver.counters.dropped == 1
    assert _tlo_seqs(receiver.feed(robot.unit(4), "udp", T0 + 0.06)) == [4]


def test_a_feed_after_the_wait_releases_the_waiting_units_first() -> None:
    receiver, robot = _tlo_receiver(), _TloRobot()
    receiver.feed(robot.unit(0), "udp", T0)
    receiver.feed(robot.unit(2), "udp", T0)
    assert _tlo_seqs(receiver.feed(robot.unit(3), "udp", T0 + 0.05)) == [2, 3]


def test_a_gap_waits_at_most_reorder_max_packets() -> None:
    receiver, robot = _tlo_receiver(), _TloRobot()
    receiver.feed(robot.unit(0), "udp", T0)
    for seq in range(2, REORDER_MAX + 1):
        assert receiver.feed(robot.unit(seq), "udp", T0) == []
    out = receiver.feed(robot.unit(REORDER_MAX + 1), "udp", T0)
    assert _tlo_seqs(out) == list(range(2, REORDER_MAX + 2))
    assert receiver.counters.dropped == 1


def test_a_late_packet_is_dropped_before_release_and_counted() -> None:
    receiver, robot = _tlo_receiver(), _TloRobot()
    receiver.feed(robot.unit(0), "udp", T0)
    receiver.feed(robot.unit(1), "udp", T0)
    receiver.feed(robot.unit(3), "udp", T0)
    assert receiver.feed(robot.unit(1), "udp", T0) == []  # at the last released
    assert receiver.feed(robot.unit(3), "udp", T0) == []  # already waiting
    assert _tlo_seqs(receiver.flush(T0 + 0.05)) == [3]
    assert receiver.feed(robot.unit(2), "udp", T0 + 0.06) == []  # its gap was given up
    assert (receiver.counters.late, receiver.counters.dropped) == (3, 1)


def test_a_fragmented_unit_is_joined_in_index_order() -> None:
    receiver, robot = _tlo_receiver(), _TloRobot()
    assert receiver.feed(robot.frag(0, 2, 3), "udp", T0) == []
    assert receiver.feed(robot.frag(0, 0, 3), "udp", T0) == []
    out = receiver.feed(robot.frag(0, 1, 3), "udp", T0)
    assert [u.payload for u in out] == [
        bytes([0]) * PAYLOAD_MAX + bytes([1]) * PAYLOAD_MAX + bytes([2]) * PAYLOAD_MAX
    ]
    assert receiver.counters.reassembly_bytes == 0


def test_a_unit_whose_last_fragment_never_comes_is_dropped_after_its_age() -> None:
    receiver, robot = _tlo_receiver(), _TloRobot()
    receiver.feed(robot.frag(0, 0, 3), "udp", T0)
    receiver.feed(robot.frag(0, 1, 3), "udp", T0 + 0.1)
    assert receiver.flush(T0 + 0.249) == []
    assert receiver.counters.reassembly_bytes > 0
    assert receiver.flush(T0 + 0.25) == []
    assert (receiver.counters.dropped, receiver.counters.reassembly_bytes) == (1, 0)
    assert _tlo_seqs(receiver.feed(robot.unit(1), "udp", T0 + 0.26)) == [1]  # no wait for 0
    assert receiver.feed(robot.frag(0, 2, 3), "udp", T0 + 0.27) == []
    assert receiver.counters.late == 1


def test_a_third_incomplete_unit_drops_the_oldest() -> None:
    receiver, robot = _tlo_receiver(), _TloRobot()
    for seq in range(3):
        receiver.feed(robot.frag(seq, 0, 2), "udp", T0)
    assert receiver.counters.dropped == 1
    assert _tlo_seqs(receiver.feed(robot.frag(1, 1, 2), "udp", T0)) == [1]
    assert _tlo_seqs(receiver.feed(robot.frag(2, 1, 2), "udp", T0)) == [2]
    assert receiver.feed(robot.frag(0, 1, 2), "udp", T0) == []
    assert receiver.counters.late == 1


def test_incomplete_units_of_a_link_stay_within_their_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(link_receive, "REASSEMBLY_BYTES", 6000)
    receiver, robot = _tlo_receiver(), _TloRobot()
    feeds = [
        robot.frag(0, 0, 4, NUMBERS),
        robot.frag(0, 1, 4, NUMBERS),
        robot.frag(0, 0, 4, OTHER),
        robot.frag(0, 1, 4, OTHER),
        robot.frag(0, 2, 4, OTHER),  # past the bound: the oldest unit of the link goes
    ]
    for datagram in feeds:
        assert receiver.feed(datagram, "udp", T0) == []
        assert receiver.counters.reassembly_bytes <= 6000
    assert receiver.counters.dropped == 1
    out = receiver.feed(robot.frag(0, 3, 4, OTHER), "udp", T0)
    assert [(u.channel, u.seq) for u in out] == [(OTHER, 0)]
    assert receiver.feed(robot.frag(0, 2, 4, NUMBERS), "udp", T0) == []
    assert receiver.counters.late == 1


def test_waiting_units_stay_within_their_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(link_receive, "ORDER_HELD_BYTES", 3 * PAYLOAD_MAX)
    receiver, robot = _tlo_receiver(), _TloRobot()
    receiver.feed(robot.unit(0, bytes(PAYLOAD_MAX)), "udp", T0)
    assert receiver.feed(robot.unit(2, bytes(PAYLOAD_MAX)), "udp", T0) == []
    assert receiver.feed(robot.unit(3, bytes(PAYLOAD_MAX)), "udp", T0) == []
    out = receiver.feed(robot.unit(4, bytes(PAYLOAD_MAX)), "udp", T0)  # past the bound: no wait
    assert _tlo_seqs(out) == [2, 3, 4]
    assert receiver.counters.order_bytes == 0


def test_fragments_that_disagree_on_their_count_drop_the_unit_whole() -> None:
    receiver, robot = _tlo_receiver(), _TloRobot()
    receiver.feed(robot.frag(0, 0, 3), "udp", T0)
    assert receiver.feed(robot.frag(0, 1, 4), "udp", T0) == []
    assert receiver.counters.dropped == 1
    assert receiver.counters.reassembly_bytes == 0
    assert receiver.feed(robot.frag(0, 2, 3), "udp", T0) == []
    assert receiver.counters.late == 1
    assert receiver.counters.released == 0


def test_a_duplicate_fragment_is_dropped_and_the_unit_kept() -> None:
    receiver, robot = _tlo_receiver(), _TloRobot()
    receiver.feed(robot.frag(0, 0, 2), "udp", T0)
    assert receiver.feed(robot.frag(0, 0, 2), "udp", T0) == []
    assert receiver.counters.dropped == 1
    assert _tlo_seqs(receiver.feed(robot.frag(0, 1, 2), "udp", T0)) == [0]


def test_after_a_lost_video_unit_deltas_wait_for_the_next_key_unit() -> None:
    receiver, robot = _tlo_receiver(), _TloRobot()

    def video(seq: int, key: bool) -> bytes:
        return robot.unit(seq, b"f", VIDEO, FLAG_KEY_UNIT if key else 0)

    assert [u.key for u in receiver.feed(video(0, True), "udp", T0)] == [True]
    assert _tlo_seqs(receiver.feed(video(1, False), "udp", T0)) == [1]
    receiver.feed(video(3, False), "udp", T0)  # 2 is lost
    receiver.feed(video(4, False), "udp", T0)
    assert receiver.flush(T0 + 0.05) == []
    assert receiver.counters.dropped == 3
    assert _tlo_seqs(receiver.feed(video(5, True), "udp", T0 + 0.06)) == [5]
    assert _tlo_seqs(receiver.feed(video(6, False), "udp", T0 + 0.07)) == [6]


def test_a_video_unit_lost_in_reassembly_also_waits_for_a_key_unit() -> None:
    receiver, robot = _tlo_receiver(), _TloRobot()
    receiver.feed(robot.unit(0, b"k", VIDEO, FLAG_KEY_UNIT), "udp", T0)
    receiver.feed(robot.frag(1, 0, 2, VIDEO), "udp", T0)
    assert receiver.flush(T0 + 0.25) == []
    assert receiver.feed(robot.unit(2, b"d", VIDEO), "udp", T0 + 0.26) == []
    assert _tlo_seqs(
        receiver.feed(robot.unit(3, b"k", VIDEO, FLAG_KEY_UNIT), "udp", T0 + 0.27)
    ) == [3]
    assert receiver.counters.dropped == 2


def test_a_whole_unit_on_a_sequence_number_being_reassembled_is_late_and_never_held() -> None:
    receiver, robot = _tlo_receiver(), _TloRobot()
    receiver.feed(robot.frag(2, 0, 3), "udp", T0)  # unit 2 starts, behind the gap of 0 and 1

    assert receiver.feed(robot.unit(2, bytes(PAYLOAD_MAX)), "udp", T0) == []

    assert receiver.counters.late == 1
    receiver.flush(T0 + 1.0)  # the partial unit 2 ages out
    receiver.flush(T0 + 2.0)  # the gap is given up
    assert (receiver.counters.order_bytes, receiver.counters.reassembly_bytes) == (0, 0)
    assert _tlo_seqs(receiver.feed(robot.unit(3), "udp", T0 + 2.1)) == [3]


def test_held_bytes_always_return_to_zero_whatever_the_robot_sends() -> None:
    """A seeded fuzz of whole units and fragments on few sequence numbers, at moving times: once
    every wait is over, nothing is held and no held byte is left counted."""
    rng = random.Random(330)
    for _ in range(150):
        receiver, robot, now = _tlo_receiver(), _TloRobot(), T0
        for _ in range(rng.randrange(1, 25)):
            seq, now = rng.randrange(6), now + rng.choice((0.0, 0.01, 0.1, 0.3))
            count = rng.choice((1, 1, 2, 3))
            datagram = (
                robot.unit(seq, bytes(rng.randrange(1, PAYLOAD_MAX)))
                if count == 1
                else robot.frag(seq, rng.randrange(count), count)
            )
            receiver.feed(datagram, "udp", now)
        receiver.flush(now + 1.0)
        receiver.flush(now + 2.0)
        assert (receiver.counters.order_bytes, receiver.counters.reassembly_bytes) == (0, 0)


def test_channels_are_ordered_apart() -> None:
    receiver, robot = _tlo_receiver(), _TloRobot()
    receiver.feed(robot.unit(0, channel=NUMBERS), "udp", T0)
    assert receiver.feed(robot.unit(2, channel=NUMBERS), "udp", T0) == []
    out = receiver.feed(robot.unit(0, channel=OTHER), "udp", T0)
    assert [(u.channel, u.seq) for u in out] == [(OTHER, 0)]
