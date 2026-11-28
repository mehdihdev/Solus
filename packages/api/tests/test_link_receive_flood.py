"""The receive pipeline under a flood (P10-08, spec 1.8).

A spoofed flood costs at most one bucket's worth of AEAD opens a second, and verified traffic
mixed into it still flows; a peer that authenticates and then floods fragments that never
complete, and units that never close their gap, cannot grow the memory the receiver holds past
`REASSEMBLY_BYTES` plus the order buffers' bound. Time is a fake clock.
"""

from __future__ import annotations

import tracemalloc
from collections.abc import Iterator

import pytest
from solus_api.livebench.robot_link import link_offer, link_receive
from solus_api.livebench.robot_link.link_keys import (
    LinkDirection,
    LinkKeys,
    SendCounter,
    derive_link_keys,
)
from solus_api.livebench.robot_link.link_receive import (
    ORDER_HELD_BYTES,
    LinkReceiver,
    ReceiveChannel,
)
from solus_api.livebench.robot_link.link_types import (
    BUDGET_SLACK,
    EXCESS_END_S,
    LINK_DATAGRAMS_PER_S,
    PAYLOAD_MAX,
    REASSEMBLY_BYTES,
)
from solus_api.livebench.robot_link.link_wire import (
    FLAG_KEY_UNIT,
    DatagramSender,
    DatagramType,
    InnerHeader,
)

LINK_ID = bytes.fromhex("f0e1d2c3b4a59687")
NUMBERS = 0
T0 = 1000.0
SPOOFED = 50_000
EVERY = 50  # one verified datagram among this many


def _tlf_sender(seed: int, first: int = 1, link_id: bytes = LINK_ID) -> DatagramSender:
    keys = derive_link_keys(bytes([seed]) * 32, LINK_ID, bytes(32))
    return DatagramSender(LinkDirection.R2L, link_id, keys, SendCounter(first))


def _tlf_flood(link_id: bytes) -> Iterator[tuple[bool, bytes]]:
    """50,000 spoofed datagrams with one verified datagram after every 49 of them."""
    real = _tlf_sender(1)
    spoof = _tlf_sender(2, 10**9, link_id)
    seq = 0
    for index in range(SPOOFED + SPOOFED // (EVERY - 1)):
        if index % EVERY == EVERY - 1:
            yield True, real.datagram(DatagramType.DATA, InnerHeader(NUMBERS, seq), b"real")
            seq += 1
        else:
            yield False, spoof.datagram(DatagramType.DATA, InnerHeader(NUMBERS, index), b"fake")


@pytest.fixture
def tlf_opens(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    original = LinkKeys.unseal

    def spy(
        self: LinkKeys, direction: LinkDirection, counter: int, header: bytes, sealed: bytes
    ) -> bytes:
        calls.append(counter)
        return original(self, direction, counter, header, sealed)

    monkeypatch.setattr(LinkKeys, "unseal", spy)
    return calls


def _tlf_receiver(channels: int = 1, rate: int = 10_000, built: float = T0) -> LinkReceiver:
    keys = derive_link_keys(bytes([1]) * 32, LINK_ID, bytes(32))
    agreed = {c: ReceiveChannel("ros", datagrams_per_s=rate) for c in range(channels)}
    return LinkReceiver(LINK_ID, keys, agreed, built)


def _tlf_run(receiver: LinkReceiver, link_id: bytes) -> tuple[int, int]:
    """Feed the flood over one simulated second; (verified sent, payloads released)."""
    flood = list(_tlf_flood(link_id))
    released: list[bytes] = []
    for index, (_, datagram) in enumerate(flood):
        released += [u.payload for u in receiver.feed(datagram, "udp", T0 + index / len(flood))]
    released += [u.payload for u in receiver.flush(T0 + 2.0)]
    assert set(released) <= {b"real"}
    return sum(1 for real, _ in flood if real), len(released)


def test_a_spoofed_flood_costs_at_most_a_bucket_of_opens_and_real_traffic_flows(
    tlf_opens: list[int],
) -> None:
    receiver = _tlf_receiver()
    sent, released = _tlf_run(receiver, LINK_ID)
    assert len(tlf_opens) <= LINK_DATAGRAMS_PER_S
    assert released > sent // 10
    assert receiver.ended is None
    after = _tlf_sender(1, 10**8)
    flowing = 0
    for seq in range(10):  # once the flood stops, every verified datagram flows
        inner = InnerHeader(NUMBERS, 10_000 + seq)
        datagram = after.datagram(DatagramType.DATA, inner, b"real")
        flowing += len(receiver.feed(datagram, "udp", T0 + 3.0 + seq / 100))
    assert flowing + len(receiver.flush(T0 + 4.0)) == 10


def test_a_flood_under_another_link_id_costs_no_open(tlf_opens: list[int]) -> None:
    receiver = _tlf_receiver()
    sent, released = _tlf_run(receiver, bytes(8))
    assert tlf_opens and len(tlf_opens) == sent
    assert released == sent


def _tlf_hostile(robot: DatagramSender, count: int) -> Iterator[bytes]:
    """Fragments of units that never complete (channels 0-19), units that never close their
    gap (channels 20-39): what an authenticated peer can send to make the receiver hold bytes."""
    payload = bytes(PAYLOAD_MAX)
    for index in range(count):
        channel, step = index % 40, index // 40
        if channel < 20:
            inner = InnerHeader(channel, step // 900, frag_index=step % 900, frag_count=917)
        else:
            inner = InnerHeader(channel, 1 + step + step // 64)  # seq 0 never comes
        yield robot.datagram(DatagramType.DATA, inner, payload)


def test_an_authenticated_flood_holds_no_more_than_its_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(link_receive, "LINK_DATAGRAMS_PER_S", 1_000_000)
    monkeypatch.setattr(link_receive, "LINK_BYTES_PER_S", 2**31)
    receiver = _tlf_receiver(channels=40, rate=100_000, built=T0 - 1.0)
    robot = _tlf_sender(1)
    bound = REASSEMBLY_BYTES + ORDER_HELD_BYTES
    tracemalloc.start()
    try:
        base = tracemalloc.get_traced_memory()[0]
        held = 0
        for index, datagram in enumerate(_tlf_hostile(robot, 40_000)):
            receiver.feed(datagram, "udp", T0 + index / 160_000)
            if index % 250 == 0:
                held = max(held, tracemalloc.get_traced_memory()[0] - base)
                counters = receiver.counters
                assert counters.reassembly_bytes <= REASSEMBLY_BYTES
                assert counters.order_bytes <= ORDER_HELD_BYTES
    finally:
        tracemalloc.stop()
    assert receiver.counters.dropped > 0
    assert held <= bound
    assert receiver.counters.reassembly_bytes > REASSEMBLY_BYTES // 2  # the bound was reached


_TLF_HZ, _TLF_UNIT_BYTES = 20, 8192  # a numbers topic as the offer agrees it


def _tlf_topic_receiver() -> LinkReceiver:
    keys = derive_link_keys(bytes([1]) * 32, LINK_ID, bytes(32))
    topic = ReceiveChannel("ros", _TLF_HZ * 64, _TLF_HZ * _TLF_UNIT_BYTES, units_per_s=_TLF_HZ)
    return LinkReceiver(LINK_ID, keys, {NUMBERS: topic}, T0 - 1.0)


def _tlf_stream(receiver: LinkReceiver, per_s: int, seconds: int, payload: bytes) -> int:
    """One-fragment messages at `per_s` a second for `seconds`: how many were released."""
    robot, released = _tlf_sender(1), 0
    for seq in range(per_s * seconds):
        datagram = robot.datagram(DatagramType.DATA, InnerHeader(NUMBERS, seq), payload)
        released += len(receiver.feed(datagram, "udp", T0 + seq / per_s))
    return released + len(receiver.flush(T0 + seconds + 1.0))


def test_a_topic_past_its_agreed_message_rate_is_dropped_and_counted() -> None:
    receiver = _tlf_topic_receiver()
    released = _tlf_stream(receiver, 5 * _TLF_HZ, 3, b"m")  # five times the agreed rate

    slack = BUDGET_SLACK
    assert released <= _TLF_HZ * slack * (1 + 3) + 1  # a second of burst, then the rate
    assert receiver.counters.dropped >= 5 * _TLF_HZ * 3 - released
    assert receiver.ended is None


def test_a_topic_at_its_agreed_rate_and_bytes_is_released_whole() -> None:
    receiver = _tlf_topic_receiver()
    message = bytes(_TLF_UNIT_BYTES // 8)  # one fragment
    assert _tlf_stream(receiver, _TLF_HZ, 3, message) == _TLF_HZ * 3
    assert receiver.counters.dropped == 0


def test_a_topic_past_its_agreed_bytes_is_dropped_and_counted() -> None:
    """20 units a second, in rate, each of 16 full fragments: over twice the agreed bytes."""
    receiver, robot, released, frags = _tlf_topic_receiver(), _tlf_sender(1), 0, 16
    for seq in range(3 * _TLF_HZ):
        at = T0 + seq / _TLF_HZ
        for index in range(frags):
            inner = InnerHeader(NUMBERS, seq, frag_index=index, frag_count=frags)
            datagram = robot.datagram(DatagramType.DATA, inner, bytes(PAYLOAD_MAX))
            released += len(receiver.feed(datagram, "udp", at))
    released += len(receiver.flush(T0 + 5.0))

    budget = _TLF_HZ * _TLF_UNIT_BYTES * BUDGET_SLACK
    assert 0 < released * frags * PAYLOAD_MAX <= budget * (1 + 3)
    assert receiver.counters.dropped >= 3 * _TLF_HZ - released
    assert receiver.ended is None


def test_a_unit_refused_by_the_unit_budget_holds_nothing_and_its_fragments_are_late() -> None:
    keys = derive_link_keys(bytes([1]) * 32, LINK_ID, bytes(32))
    topic = ReceiveChannel("ros", 1000, 10**6, units_per_s=1)
    receiver = LinkReceiver(LINK_ID, keys, {NUMBERS: topic}, T0 - 1.0)
    robot = _tlf_sender(1)

    def frag(seq: int, index: int) -> bytes:
        inner = InnerHeader(NUMBERS, seq, frag_index=index, frag_count=2)
        return robot.datagram(DatagramType.DATA, inner, b"f")

    assert receiver.feed(frag(0, 0), "udp", T0) == []  # the burst's one unit
    assert receiver.feed(frag(1, 0), "udp", T0) == []  # no unit left: refused, nothing held
    assert receiver.counters.reassembly_bytes == link_receive.HELD_COST + 1
    assert [u.seq for u in receiver.feed(frag(0, 1), "udp", T0)] == [0]
    assert receiver.feed(frag(1, 1), "udp", T0 + 0.5) == []  # its unit is gone: late
    assert (receiver.counters.dropped, receiver.counters.late) == (1, 1)
    assert receiver.counters.reassembly_bytes == 0


def test_a_receive_channels_unit_rate_is_bounded() -> None:
    with pytest.raises(ValueError):
        ReceiveChannel("ros", 10, units_per_s=0)
    with pytest.raises(ValueError):
        ReceiveChannel("ros", 10, units_per_s=link_receive.RATE_MAX + 1)


_TLF_VIDEO = 600
_TLF_FPS = 30


def _tlf_video(
    share: float, stall: float, seconds: float
) -> tuple[LinkReceiver, float | None, int]:
    """A video channel as the offer agrees it, fed at 30 key units a second, each `share` of
    the agreed bytes a second; what the robot sends in [T0 + 5, T0 + 5 + stall) is held by the
    carrier and lands at once when the stall ends (Finding r3-1). The end time, if it ended,
    and how many units were released after the stall."""
    spec = link_offer._lo_receive("video", *link_offer._LO_VIDEO_AGREED)
    keys = derive_link_keys(bytes([1]) * 32, LINK_ID, bytes(32))
    receiver, robot = LinkReceiver(LINK_ID, keys, {_TLF_VIDEO: spec}, T0 - 1.0), _tlf_sender(1)
    size = int(link_offer._LO_VIDEO_BYTES * share / _TLF_FPS)
    count = -(-size // PAYLOAD_MAX)
    landed: list[tuple[float, bytes]] = []
    for seq in range(int(seconds * _TLF_FPS)):
        sent = T0 + seq / _TLF_FPS
        at = T0 + 5.0 + stall if T0 + 5.0 <= sent < T0 + 5.0 + stall else sent
        for index in range(count):
            inner = InnerHeader(
                _TLF_VIDEO, seq, frag_index=index, frag_count=count, flags=FLAG_KEY_UNIT
            )
            part = bytes(min(PAYLOAD_MAX, size - index * PAYLOAD_MAX))
            landed.append((at, robot.datagram(DatagramType.DATA, inner, part)))
    after = 0
    for at, datagram in landed:  # in sending order, every arrival time non-decreasing
        out = receiver.feed(datagram, "ssh", at)
        after += len(out) if at > T0 + 5.0 + stall else 0
        if receiver.ended is not None:
            return receiver, at, after
    return receiver, None, after


@pytest.mark.parametrize("stall", [2.0, 3.0])
def test_a_robot_at_its_full_budget_delayed_by_a_carrier_stall_keeps_its_link(stall: float) -> None:
    receiver, ended_at, after = _tlf_video(1.0, stall, 14.0)
    assert ended_at is None and receiver.ended is None
    assert after >= (14.0 - 5.0 - stall - 1.0) * _TLF_FPS  # the units after the stall flow
    assert receiver.counters.dropped > 0  # the burst past the buckets is dropped, counted


def test_a_robot_held_well_over_its_budget_still_ends_its_link() -> None:
    receiver, ended_at, _ = _tlf_video(2.5, 0.0, 20.0)
    assert receiver.ended == "over_budget"
    assert ended_at is not None and ended_at <= T0 + EXCESS_END_S
