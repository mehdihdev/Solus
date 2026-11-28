"""The laptop's receive pipeline: its check order and its refusals (P10-08, spec 1.8, 1.3, 1.4).

Every datagram is untrusted: the length, the clear header and the link-wide token bucket come
before any cryptography, the replay window is checked before the tag and committed only after
it, and nothing that fails is ever released, raised or logged with its bytes.
"""

from __future__ import annotations

import json
import logging
import random
import zlib
from collections.abc import Iterator

import pytest
from solus_api.core.logging import _ConsoleFormatter
from solus_api.livebench.robot_link import link_receive
from solus_api.livebench.robot_link.link_keys import (
    LinkDirection,
    LinkKeys,
    SendCounter,
    derive_link_keys,
)
from solus_api.livebench.robot_link.link_receive import (
    ChannelPayload,
    DatagramCarrier,
    LinkReceiver,
    ReceiveChannel,
    ReleasedUnit,
)
from solus_api.livebench.robot_link.link_types import (
    BUDGET_SLACK,
    EXCESS_END_S,
    REPLAY_WINDOW,
    UNIT_MAX_BYTES,
)
from solus_api.livebench.robot_link.link_wire import (
    CONTROL_CHANNEL,
    FLAG_KEY_UNIT,
    FLAG_ZLIB,
    DatagramSender,
    DatagramType,
    InnerHeader,
    OuterHeader,
    pack_echo_reply,
    plain_datagram,
)

LINK_ID = bytes.fromhex("1122334455667788")
OTHER_LINK = bytes.fromhex("8877665544332211")
NUMBERS = 3
SCAN = 5
T0 = 100.0
STEP = 0.001


def _tlr_keys(seed: int = 0) -> LinkKeys:
    session = bytes((i + seed) % 256 for i in range(32))
    return derive_link_keys(session, LINK_ID, bytes(range(32, 64)))


def _tlr_sender(first: int = 1, *, link_id: bytes = LINK_ID, seed: int = 0) -> DatagramSender:
    return DatagramSender(LinkDirection.R2L, link_id, _tlr_keys(seed), SendCounter(first))


def _tlr_data(sender: DatagramSender, seq: int, payload: bytes = b"v", **inner: int) -> bytes:
    channel = inner.pop("channel", NUMBERS)
    return sender.datagram(DatagramType.DATA, InnerHeader(channel, seq, **inner), payload)


def _tlr_receiver(
    keys: LinkKeys | None = None, *, rate: int = 1000, built: float = T0 - 1.0
) -> LinkReceiver:
    channels = {
        NUMBERS: ReceiveChannel("ros", datagrams_per_s=rate),
        SCAN: ReceiveChannel("ros", datagrams_per_s=rate, packed_max=UNIT_MAX_BYTES),
    }
    return LinkReceiver(LINK_ID, _tlr_keys() if keys is None else keys, channels, built)


def _tlr_plain_receiver() -> LinkReceiver:
    channels = {NUMBERS: ReceiveChannel("ros", datagrams_per_s=1000)}
    return LinkReceiver(LINK_ID, None, channels, T0 - 1.0)


@pytest.fixture
def tlr_opens(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Every AEAD open, by its counter, in the order the receiver asks for it."""
    calls: list[int] = []
    original = LinkKeys.unseal

    def spy(
        self: LinkKeys, direction: LinkDirection, counter: int, header: bytes, sealed: bytes
    ) -> bytes:
        calls.append(counter)
        return original(self, direction, counter, header, sealed)

    monkeypatch.setattr(LinkKeys, "unseal", spy)
    return calls


def _tlr_flip(datagram: bytes, bit: int) -> bytes:
    out = bytearray(datagram)
    out[bit // 8] ^= 1 << (bit % 8)
    return bytes(out)


def test_a_datagram_in_order_is_released_with_its_header() -> None:
    receiver = _tlr_receiver()
    out = receiver.feed(_tlr_data(_tlr_sender(), 0, b"abc", producer_us=-5), "udp", T0)
    assert out == [ReleasedUnit(DatagramType.DATA, "udp", NUMBERS, 0, -5, False, b"abc")]
    counters = receiver.counters
    assert (counters.verified, counters.released, counters.rejected) == (1, 1, 0)
    assert receiver.last_verified("udp") == T0
    assert receiver.last_verified("ssh") is None


def test_size_and_clear_header_are_refused_before_any_open(tlr_opens: list[int]) -> None:
    receiver = _tlr_receiver()
    good = _tlr_data(_tlr_sender(), 0)
    bad_type = bytearray(good)
    bad_type[3] = DatagramType.HELLO  # the laptop's own type, never the robot's
    refused = [
        good[:55],
        bytes(1201),
        _tlr_flip(good, 0),  # magic
        _tlr_flip(good, 16),  # version
        bytes(bad_type),
        _tlr_data(_tlr_sender(link_id=OTHER_LINK), 0),  # an old link id
    ]
    for datagram in refused:
        assert receiver.feed(datagram, "udp", T0) == []
    assert tlr_opens == []
    assert receiver.counters.rejected == len(refused)


def test_the_bucket_comes_before_the_open(tlr_opens: list[int]) -> None:
    receiver = _tlr_receiver(built=T0)  # a new receiver's bucket starts empty
    sender = _tlr_sender()
    assert receiver.feed(_tlr_data(sender, 0), "udp", T0) == []
    assert tlr_opens == []
    assert receiver.counters.rejected == 1
    assert len(receiver.feed(_tlr_data(sender, 0), "udp", T0 + 1.0)) == 1
    assert tlr_opens == [2]


def test_the_replay_check_comes_before_the_open(tlr_opens: list[int]) -> None:
    receiver = _tlr_receiver()
    datagram = _tlr_data(_tlr_sender(), 0)
    assert len(receiver.feed(datagram, "udp", T0)) == 1
    assert receiver.feed(datagram, "ssh", T0 + STEP) == []
    assert tlr_opens == [1]
    assert receiver.counters.rejected == 1


def test_a_counter_below_the_window_is_refused_unopened(tlr_opens: list[int]) -> None:
    receiver = _tlr_receiver()
    assert len(receiver.feed(_tlr_data(_tlr_sender(REPLAY_WINDOW + 1000), 0), "udp", T0)) == 1
    assert receiver.feed(_tlr_data(_tlr_sender(900), 1), "udp", T0 + STEP) == []
    assert tlr_opens == [REPLAY_WINDOW + 1000]
    assert receiver.counters.rejected == 1


def test_a_failed_tag_is_opened_once_and_moves_no_window(tlr_opens: list[int]) -> None:
    receiver = _tlr_receiver()
    forged_far = _tlr_data(_tlr_sender(100_000, seed=9), 0)  # another key, far ahead
    forged = _tlr_flip(_tlr_data(_tlr_sender(5), 0), 8 * 50)
    assert receiver.feed(forged_far, "udp", T0) == []
    assert receiver.feed(forged, "udp", T0 + STEP) == []
    assert tlr_opens == [100_000, 5]
    assert len(receiver.feed(_tlr_data(_tlr_sender(5), 0), "udp", T0 + 2 * STEP)) == 1
    assert receiver.counters.rejected == 2


def test_a_wrong_key_and_a_reflection_are_refused() -> None:
    receiver = _tlr_receiver()
    keys = _tlr_keys()
    outer = OuterHeader(DatagramType.BYE, LINK_ID, 7)
    bye = plain_datagram(LinkDirection.R2L, outer, InnerHeader(CONTROL_CHANNEL), b"")
    header = bye[:20]
    reflected = header + keys.seal(LinkDirection.L2R, 7, header, bye[20:])
    assert receiver.feed(_tlr_data(_tlr_sender(seed=3), 0), "udp", T0) == []
    assert receiver.feed(reflected, "udp", T0 + STEP) == []
    assert receiver.counters.rejected == 2
    assert receiver.counters.released == 0


def test_a_flipped_bit_anywhere_is_refused() -> None:
    receiver = _tlr_receiver(rate=100_000)
    sender = _tlr_sender()
    size = len(_tlr_data(_tlr_sender(), 0, b"0123456789"))
    for bit in range(size * 8):
        now = T0 + bit * STEP
        datagram = _tlr_flip(_tlr_data(sender, 0, b"0123456789"), bit)
        assert receiver.feed(datagram, "udp", now) == []
    assert receiver.counters.rejected == size * 8
    assert receiver.counters.released == 0


def test_an_unknown_channel_is_dropped_and_counted(tlr_opens: list[int]) -> None:
    receiver = _tlr_receiver()
    assert receiver.feed(_tlr_data(_tlr_sender(), 0, channel=9), "udp", T0) == []
    assert tlr_opens == [1]
    assert (receiver.counters.dropped, receiver.counters.rejected) == (1, 0)


def test_a_channel_over_its_budget_is_dropped_and_counted() -> None:
    receiver = _tlr_receiver(rate=100)
    sender = _tlr_sender()
    released = 0
    for seq in range(400):  # twice the agreed rate for two seconds
        released += len(receiver.feed(_tlr_data(sender, seq), "udp", T0 + seq / 200))
    released += len(receiver.flush(T0 + 3.0))
    assert receiver.counters.dropped > 0
    assert released == 400 - receiver.counters.dropped
    assert receiver.ended is None


def _tlr_at_rate(receiver: LinkReceiver, hz: float, until: float) -> float | None:
    sender = _tlr_sender()
    seq = 0
    while (now := T0 + seq / hz) < until:
        receiver.feed(_tlr_data(sender, seq), "udp", now)
        if receiver.ended is not None:
            return now
        seq += 1
    return None


def test_three_times_the_rate_for_the_excess_span_ends_the_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three times the rate gains 1.75 times it a second over what leaks: past `EXCESS_END_S`
    seconds of the rate held (here 0.5 s of it) in about 0.29 s."""
    monkeypatch.setattr(link_receive, "EXCESS_END_S", 0.5)
    receiver = _tlr_receiver(rate=100)
    ended_at = _tlr_at_rate(receiver, 300.0, T0 + 3.0)
    assert receiver.ended == "over_budget"
    assert ended_at is not None
    assert T0 + 0.25 <= ended_at < T0 + 0.5
    later = _tlr_data(_tlr_sender(10_000), 0)
    assert receiver.feed(later, "udp", ended_at + 1.0) == []


def test_a_channel_held_over_its_budget_times_the_slack_is_dropped_then_ends_the_link() -> None:
    """K34 (a), finding r3-1: one and a half times the agreed rate is dropped and counted; it
    gains a quarter of the rate a second, so it ends the link once `EXCESS_END_S` seconds of
    the rate are held (after about 20 s)."""
    receiver = _tlr_receiver(rate=100)
    ended_at = _tlr_at_rate(receiver, 150.0, T0 + 40.0)
    assert receiver.ended == "over_budget" and receiver.counters.dropped > 0
    assert ended_at is not None and T0 + 4 * EXCESS_END_S - 1.0 <= ended_at < T0 + 25.0


def test_a_channel_bytes_well_over_its_budget_end_the_link_within_the_excess_span() -> None:
    channels = {NUMBERS: ReceiveChannel("ros", 1000, 10_000, units_per_s=100)}
    receiver, sender = LinkReceiver(LINK_ID, _tlr_keys(), channels, T0 - 1.0), _tlr_sender()
    seq = 0
    while receiver.ended is None and (now := T0 + seq / 100) < T0 + 20.0:  # 100 a second, in rate
        receiver.feed(_tlr_data(sender, seq, bytes(250)), "udp", now)  # 25,000 bytes a second
        seq += 1
    assert receiver.ended == "over_budget" and T0 + 3.0 <= now <= T0 + EXCESS_END_S


def test_a_robot_keeping_its_budget_with_a_full_burst_never_ends_the_link() -> None:
    """The most a robot keeping its agreed rate (one second of burst) sends: never an end."""
    receiver, sender = _tlr_receiver(rate=100), _tlr_sender()
    times = [T0] * 100 + [T0 + 0.01 * (i + 1) for i in range(2_000)]  # a burst, then the rate
    for seq, now in enumerate(times):
        receiver.feed(_tlr_data(sender, seq), "udp", now)
    assert receiver.ended is None and receiver.counters.dropped == 0


def test_robot_control_datagrams_are_released_on_the_control_channel() -> None:
    receiver = _tlr_receiver()
    sender = _tlr_sender()
    control = InnerHeader(CONTROL_CHANNEL)
    reply = sender.datagram(DatagramType.ECHO_REPLY, control, pack_echo_reply(1, 2, 3))
    out = receiver.feed(sender.datagram(DatagramType.ACK, control, b""), "udp", T0)
    out += receiver.feed(reply, "udp", T0)
    out += receiver.feed(sender.datagram(DatagramType.BYE, control, b""), "ssh", T0)
    assert [(u.dtype, u.carrier, u.channel) for u in out] == [
        (DatagramType.ACK, "udp", CONTROL_CHANNEL),
        (DatagramType.ECHO_REPLY, "udp", CONTROL_CHANNEL),
        (DatagramType.BYE, "ssh", CONTROL_CHANNEL),
    ]
    assert out[1].payload == pack_echo_reply(1, 2, 3)


def _tlr_plain(counter: int, seq: int) -> bytes:
    outer = OuterHeader(DatagramType.DATA, LINK_ID, counter)
    return plain_datagram(LinkDirection.R2L, outer, InnerHeader(NUMBERS, seq), b"p")


def test_a_plain_record_is_accepted_only_over_ssh_on_a_link_with_no_cipher() -> None:
    plain_link = _tlr_plain_receiver()
    assert plain_link.feed(_tlr_plain(1, 0), "udp", T0, plain=True) == []
    sealed = _tlr_data(_tlr_sender(2), 0)
    assert plain_link.feed(sealed, "ssh", T0) == []  # a sealed one: no keys to open it
    assert len(plain_link.feed(_tlr_plain(3, 0), "ssh", T0, plain=True)) == 1
    assert plain_link.feed(_tlr_plain(3, 1), "ssh", T0, plain=True) == []  # its counter again
    assert plain_link.counters.rejected == 3


def test_a_plain_record_on_a_ciphered_link_is_refused(tlr_opens: list[int]) -> None:
    receiver = _tlr_receiver()
    assert receiver.feed(_tlr_plain(1, 0), "ssh", T0, plain=True) == []
    assert tlr_opens == []
    assert receiver.counters.rejected == 1


def test_a_compressed_unit_is_inflated() -> None:
    receiver = _tlr_receiver()
    body = bytes(range(256)) * 64
    packed = _tlr_data(_tlr_sender(), 0, zlib.compress(body), channel=SCAN, flags=FLAG_ZLIB)
    assert [u.payload for u in receiver.feed(packed, "udp", T0)] == [body]


@pytest.mark.parametrize(
    ("payload", "counted"),
    [
        (zlib.compress(bytes(UNIT_MAX_BYTES + 1), 9), (0, 1)),  # past the bound: dropped
        (zlib.compress(b"x" * 4000)[:-6], (1, 0)),  # truncated
        (zlib.compress(b"x" * 40) + b"tail", (1, 0)),  # bytes after the stream
        (b"not a zlib stream", (1, 0)),
    ],
    ids=["bomb", "truncated", "trailing", "garbage"],
)
def test_a_compressed_unit_that_does_not_inflate_within_its_bound_is_refused(
    payload: bytes, counted: tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    def unbounded(*_args: object, **_kwargs: object) -> bytes:
        raise AssertionError("zlib.decompress has no output bound")

    monkeypatch.setattr(zlib, "decompress", unbounded)
    receiver = _tlr_receiver()
    packed = _tlr_data(_tlr_sender(), 0, payload, channel=SCAN, flags=FLAG_ZLIB)
    assert receiver.feed(packed, "udp", T0) == []
    assert (receiver.counters.rejected, receiver.counters.dropped) == counted


class _TlrInflates:
    """A spy on every inflater the receiver makes: the output bound each `decompress` asked."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.bounds: list[int] = []
        original = zlib.decompressobj

        def make(wbits: int = zlib.MAX_WBITS) -> _TlrInflater:
            return _TlrInflater(original(wbits), self.bounds)

        monkeypatch.setattr(zlib, "decompressobj", make)


class _TlrInflater:
    def __init__(self, inner: zlib._Decompress, bounds: list[int]) -> None:
        self._inner, self._bounds = inner, bounds

    def decompress(self, data: bytes, max_length: int = 0) -> bytes:
        self._bounds.append(max_length)
        return self._inner.decompress(data, max_length)

    def __getattr__(self, name: str) -> object:
        return getattr(self._inner, name)


_TLR_ZEROS = zlib.compress(bytes(UNIT_MAX_BYTES), 9)  # 1 MiB of zeros in about a kilobyte


@pytest.mark.parametrize("kind", ["ros", "video", "line", "can", "still"])
def test_a_compressed_flag_on_a_channel_not_agreed_compressed_is_refused_uninflated(
    kind: ChannelPayload, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A numbers topic, a video, the library line, CAN: the flag is never inflated there."""
    spy = _TlrInflates(monkeypatch)
    channels = {NUMBERS: ReceiveChannel(kind, datagrams_per_s=1000)}
    receiver = LinkReceiver(LINK_ID, _tlr_keys(), channels, T0 - 1.0)
    packed = _tlr_data(_tlr_sender(), 0, _TLR_ZEROS, flags=FLAG_ZLIB)
    assert receiver.feed(packed, "udp", T0) == []
    assert spy.bounds == []
    assert (receiver.counters.rejected, receiver.counters.released) == (1, 0)
    after = _tlr_data(_tlr_sender(2), 1, flags=FLAG_KEY_UNIT)  # a key unit: a video goes on too
    assert len(receiver.feed(after, "udp", T0)) == 1  # the order moves on


def test_a_packed_unit_past_its_kinds_bound_is_dropped_never_inflated_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy = _TlrInflates(monkeypatch)
    scan = ReceiveChannel("ros", 1000, units_per_s=100, packed_max=64 * 1024)
    receiver = LinkReceiver(LINK_ID, _tlr_keys(), {SCAN: scan}, T0 - 1.0)
    packed = _tlr_data(_tlr_sender(), 0, _TLR_ZEROS, channel=SCAN, flags=FLAG_ZLIB)
    assert receiver.feed(packed, "udp", T0) == []
    assert spy.bounds and max(spy.bounds) <= 64 * 1024 + 1
    assert (receiver.counters.dropped, receiver.counters.released) == (1, 0)
    fits = zlib.compress(bytes(64 * 1024))
    out = receiver.feed(
        _tlr_data(_tlr_sender(2), 1, fits, channel=SCAN, flags=FLAG_ZLIB), "udp", T0
    )
    assert [len(u.payload) for u in out] == [64 * 1024]  # at the bound: released


def test_inflated_bytes_count_against_the_channels_byte_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Units tiny on the wire but 8,000 bytes inflated, 10 a second on a 10,000-byte budget:
    what is released, and all that is ever inflated, stays within the byte bucket."""
    spy = _TlrInflates(monkeypatch)
    scan = ReceiveChannel("ros", 1000, 10_000, units_per_s=100, packed_max=8192)
    receiver, sender = LinkReceiver(LINK_ID, _tlr_keys(), {SCAN: scan}, T0 - 1.0), _tlr_sender()
    unit, released, seconds = zlib.compress(bytes(8000), 9), 0, 4
    for seq in range(10 * seconds):
        datagram = _tlr_data(sender, seq, unit, channel=SCAN, flags=FLAG_ZLIB)
        released += len(receiver.feed(datagram, "udp", T0 + seq / 10))
    released += len(receiver.flush(T0 + seconds + 1.0))
    budget = 10_000 * BUDGET_SLACK * (1 + seconds)  # a second of burst, then the rate
    assert 0 < released * 8000 <= budget
    assert receiver.counters.dropped == 10 * seconds - released
    assert sum(min(b, 8001) for b in spy.bounds) <= budget + 8001 * 10 * seconds // 8
    assert receiver.ended is None


def test_feed_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: object) -> None:
        raise RuntimeError("a defect")

    monkeypatch.setattr(link_receive, "open_datagram", broken)
    receiver = _tlr_receiver()
    assert receiver.feed(_tlr_data(_tlr_sender(), 0), "udp", T0) == []
    assert receiver.counters.rejected == 1


def _tlr_mutations(rng: random.Random, sender: DatagramSender, count: int) -> Iterator[bytes]:
    for seq in range(count):
        body = rng.randbytes(rng.randrange(0, 200))
        good = _tlr_data(sender, seq, body, flags=rng.choice((0, FLAG_ZLIB)))
        choice = rng.randrange(4)
        if choice == 0:
            yield good[: rng.randrange(len(good))]
        elif choice == 1:
            yield good + rng.randbytes(rng.randrange(1, 40))
        elif choice == 2:
            yield _tlr_flip(good, rng.randrange(len(good) * 8))
        else:
            spot = rng.randrange(len(good))
            yield good[:spot] + bytes([good[spot] ^ rng.randrange(1, 256)]) + good[spot + 1 :]


def test_ten_thousand_mutated_datagrams_never_raise_and_never_release() -> None:
    rng = random.Random(8008)
    receiver = _tlr_receiver(rate=100_000)
    for index, datagram in enumerate(_tlr_mutations(rng, _tlr_sender(), 10_000)):
        carrier: DatagramCarrier = "udp" if index % 2 else "ssh"
        assert receiver.feed(datagram, carrier, T0 + index * STEP) == []
    assert receiver.flush(T0 + 20.0) == []
    assert receiver.counters.released == 0
    assert receiver.counters.rejected == 10_000


def test_a_defect_is_named_by_its_error_type_never_its_text_through_the_sink(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=link_receive.__name__)
    receiver = _tlr_receiver()

    def broken_sweep(_: float) -> None:
        raise RuntimeError("a defect's secret-text")

    monkeypatch.setattr(receiver, "_sweep", broken_sweep)
    assert receiver.flush(T0) == []
    sink = _ConsoleFormatter()
    said = [json.loads(sink.format(r))["message"] for r in caplog.records]
    assert said == ["robot_link.receive_defect: error=RuntimeError"]
    assert "secret-text" not in caplog.text
