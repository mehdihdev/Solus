"""The robot link's datagram codec and SSH record framing (P10-02, spec 1.3).

The golden vectors (`fixtures/robot_link/wire_vectors.json`) were generated once by an
independent implementation (struct, hmac, hashlib and the cipher only) and are the contract
with the robot's own Python 3.8 implementation. Every byte the parsers read is untrusted:
they never raise anything but `LinkRefusalError`.
"""

from __future__ import annotations

import asyncio
import json
import random
import struct
import time
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from solus_api.livebench.robot_link.link_keys import (
    LinkDirection,
    LinkKeys,
    ReplayWindow,
    SendCounter,
    derive_link_keys,
)
from solus_api.livebench.robot_link.link_types import (
    CONTROL_LINE_MAX,
    COUNTER_MAX,
    DATAGRAM_MAX,
    FRAG_MAX,
    PAYLOAD_MAX,
    UNIT_MAX_BYTES,
    LinkRefusalError,
)
from solus_api.livebench.robot_link.link_wire import (
    CONTROL_CHANNEL,
    Datagram,
    DatagramSender,
    DatagramType,
    InnerHeader,
    OuterHeader,
    RecordKind,
    fragment_unit,
    open_datagram,
    open_plain,
    pack_echo,
    pack_echo_reply,
    pack_hello,
    pack_record,
    plain_datagram,
    read_record,
    record_header,
    seal_datagram,
    unpack_echo,
    unpack_echo_reply,
    unpack_hello,
    unpack_record,
)

VECTORS = Path(__file__).parent / "fixtures" / "robot_link" / "wire_vectors.json"
R2L = LinkDirection.R2L
L2R = LinkDirection.L2R
_TLW_DIRECTIONS = {"r2l": R2L, "l2r": L2R}
_TLW_INNER = struct.Struct(">HIqHHBB")
_TLW_OUTER = struct.Struct(">2sBB8sQ")


def _tlw_vectors() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(VECTORS.read_text(encoding="utf-8"))
    return data


_TLW_V = _tlw_vectors()
_TLW_CASES = {c["name"]: c for c in _TLW_V["cases"]}
_TLW_PLAIN = {c["name"]: c for c in _TLW_V["plain_cases"]}
_TLW_REFUSALS = {c["name"]: c for c in _TLW_V["refusals"]}
_TLW_RECORDS = {c["name"]: c for c in _TLW_V["records"]}
_TLW_RECORD_REFUSALS = {c["name"]: c for c in _TLW_V["record_refusals"]}


def _tlw_keys(case: dict[str, Any]) -> LinkKeys:
    return derive_link_keys(
        bytes.fromhex(case["session_key"]),
        bytes.fromhex(case["link_id"]),
        bytes.fromhex(case["laptop_salt"]),
    )


def _tlw_derived() -> dict[str, bytes]:
    return {k: bytes.fromhex(v) for k, v in _TLW_V["derivation"].items()}


def _tlw_inner(case: dict[str, Any]) -> InnerHeader:
    return InnerHeader(**case["inner"])


def _tlw_open(
    data: bytes,
    *,
    direction: LinkDirection = R2L,
    link_id: bytes | None = None,
    window: ReplayWindow | None = None,
) -> Datagram:
    d = _tlw_derived()
    keys = derive_link_keys(d["session_key"], d["link_id"], d["laptop_salt"])
    return open_datagram(keys, direction, link_id or d["link_id"], window or ReplayWindow(), data)


def _tlw_reason(call: Any) -> str:
    with pytest.raises(LinkRefusalError) as caught:
        call()
    return caught.value.reason


def _tlw_raw(
    dtype: int,
    inner: tuple[int, ...],
    payload: bytes,
    *,
    counter: int = 9,
    direction: LinkDirection = R2L,
    version: int = 1,
    magic: bytes = b"SL",
) -> bytes:
    """A datagram sealed by hand, so a field the codec would never send can be tried."""
    d = _tlw_derived()
    key = d["k_r2l"] if direction is R2L else d["k_l2r"]
    outer = _TLW_OUTER.pack(magic, version, dtype, d["link_id"], counter)
    nonce = struct.pack(">B3xQ", direction, counter)
    return outer + ChaCha20Poly1305(key).encrypt(nonce, _TLW_INNER.pack(*inner) + payload, outer)


# --- the golden vectors -------------------------------------------------------------------


def test_the_vectors_are_complete() -> None:
    kinds = {c["type"] for c in _TLW_V["cases"]}
    assert kinds == {int(t) for t in DatagramType}
    assert len(_TLW_V["cases"]) >= 12
    sizes = {len(bytes.fromhex(c["datagram_hex"])) for c in _TLW_V["cases"]}
    assert {56, DATAGRAM_MAX} <= sizes
    reasons = {c["reason"] for c in _TLW_V["refusals"]}
    assert reasons >= {
        "size",
        "magic",
        "version",
        "type",
        "counter",
        "link",
        "replay",
        "tag",
        "channel",
        "frag",
        "flags",
        "reserved",
        "payload",
    }
    assert {c["reason"] for c in _TLW_V["record_refusals"]} == {"kind", "length", "short"}
    assert {c["kind"] for c in _TLW_V["records"]} == {"J", "D", "P"}


def test_the_derivation_vector_matches_this_module() -> None:
    d = _tlw_derived()
    keys = derive_link_keys(d["session_key"], d["link_id"], d["laptop_salt"])
    reference = LinkKeys(bytearray(d["k_r2l"]), bytearray(d["k_l2r"]))
    for direction in (R2L, L2R):
        assert keys.seal(direction, 1, b"h", b"p") == reference.seal(direction, 1, b"h", b"p")


@pytest.mark.parametrize("name", sorted(_TLW_CASES))
def test_every_vector_packs_to_its_hex_and_unpacks_to_its_fields(name: str) -> None:
    case = _TLW_CASES[name]
    direction = _TLW_DIRECTIONS[case["direction"]]
    outer = OuterHeader(DatagramType(case["type"]), bytes.fromhex(case["link_id"]), case["counter"])
    payload = bytes.fromhex(case["payload"])
    keys = _tlw_keys(case)
    packed = seal_datagram(keys, direction, outer, _tlw_inner(case), payload)
    assert packed.hex() == case["datagram_hex"]
    opened = open_datagram(keys, direction, outer.link_id, ReplayWindow(), packed)
    assert opened == Datagram(outer, _tlw_inner(case), payload)


@pytest.mark.parametrize("name", sorted(_TLW_PLAIN))
def test_every_plain_vector_packs_and_unpacks(name: str) -> None:
    case = _TLW_PLAIN[name]
    direction = _TLW_DIRECTIONS[case["direction"]]
    outer = OuterHeader(DatagramType(case["type"]), bytes.fromhex(case["link_id"]), case["counter"])
    payload = bytes.fromhex(case["payload"])
    packed = plain_datagram(direction, outer, _tlw_inner(case), payload)
    assert packed.hex() == case["plain_hex"]
    opened = open_plain(direction, outer.link_id, ReplayWindow(), packed)
    assert opened == Datagram(outer, _tlw_inner(case), payload)


@pytest.mark.parametrize("name", sorted(_TLW_REFUSALS))
def test_every_refusal_vector_is_refused_with_its_reason(name: str) -> None:
    case = _TLW_REFUSALS[name]
    direction = _TLW_DIRECTIONS[case["direction"]]
    keys = _tlw_keys(_TLW_V["derivation"])  # a refusal is opened with the derivation's keys
    link_id = bytes.fromhex(_TLW_V["derivation"]["link_id"])
    window = ReplayWindow()
    for before in case.get("opened_before", []):
        open_datagram(
            keys, direction, link_id, window, bytes.fromhex(_TLW_CASES[before]["datagram_hex"])
        )
    data = bytes.fromhex(case["datagram_hex"])
    assert (
        _tlw_reason(lambda: open_datagram(keys, direction, link_id, window, data))
        == (case["reason"])
    )


@pytest.mark.parametrize("name", sorted(_TLW_RECORDS))
def test_every_record_vector_round_trips(name: str) -> None:
    case = _TLW_RECORDS[name]
    kind = RecordKind(ord(case["kind"]))
    body = bytes.fromhex(case["body_hex"])
    assert pack_record(kind, body).hex() == case["record_hex"]
    assert unpack_record(bytes.fromhex(case["record_hex"])) == (kind, body)


@pytest.mark.parametrize("name", sorted(_TLW_RECORD_REFUSALS))
def test_every_record_refusal_vector_is_refused(name: str) -> None:
    case = _TLW_RECORD_REFUSALS[name]
    data = bytes.fromhex(case["record_hex"])
    assert _tlw_reason(lambda: unpack_record(data)) == case["reason"]


# --- every field's bound ------------------------------------------------------------------

_TLW_DATA = (3, 7, 1_700_000_000_000_000, 0, 1, 0, 0)


@pytest.mark.parametrize(
    ("label", "inner", "reason"),
    [
        ("frag_index_equals_count", (3, 7, 0, 2, 2, 0, 0), "frag"),
        ("frag_count_zero", (3, 7, 0, 0, 0, 0, 0), "frag"),
        ("frag_count_918", (3, 7, 0, 0, FRAG_MAX + 1, 0, 0), "frag"),
        ("reserved_non_zero", (3, 7, 0, 0, 1, 0, 1), "reserved"),
        ("flags_bit_2", (3, 7, 0, 0, 1, 4, 0), "flags"),
        ("flags_bit_7", (3, 7, 0, 0, 1, 0x80, 0), "flags"),
        ("data_channel_1024", (1024, 7, 0, 0, 1, 0, 0), "channel"),
        ("data_on_the_control_channel", (CONTROL_CHANNEL, 7, 0, 0, 1, 0, 0), "channel"),
    ],
)
def test_each_inner_field_bound_is_refused(label: str, inner: tuple[int, ...], reason: str) -> None:
    raw = _tlw_raw(1, inner, b"x")
    assert _tlw_reason(lambda: _tlw_open(raw)) == reason
    d = _tlw_derived()
    keys = LinkKeys(bytearray(d["k_r2l"]), bytearray(d["k_l2r"]))
    outer = OuterHeader(DatagramType.DATA, d["link_id"], 9)
    if label == "reserved_non_zero":
        return  # a sender has no reserved field to set: it always writes 0
    # the sending side refuses the same header: the codec never emits it
    sent = InnerHeader(*inner[:6])
    assert _tlw_reason(lambda: seal_datagram(keys, R2L, outer, sent, b"x")) == reason


@pytest.mark.parametrize(
    ("label", "version", "dtype", "reason"),
    [
        ("version_2", 2, 1, "version"),
        ("version_0", 0, 1, "version"),
        ("type_0", 1, 0, "type"),
        ("type_7", 1, 7, "type"),
        ("type_255", 1, 255, "type"),
    ],
)
def test_each_outer_field_bound_is_refused(
    label: str, version: int, dtype: int, reason: str
) -> None:
    raw = _tlw_raw(dtype, _TLW_DATA, b"x", version=version)
    assert _tlw_reason(lambda: _tlw_open(raw)) == reason


def test_the_magic_and_the_counter_bounds_are_refused() -> None:
    assert _tlw_reason(lambda: _tlw_open(_tlw_raw(1, _TLW_DATA, b"x", magic=b"SM"))) == "magic"
    assert _tlw_reason(lambda: _tlw_open(_tlw_raw(1, _TLW_DATA, b"x", counter=0))) == "counter"
    big = _TLW_OUTER.pack(b"SL", 1, 1, _tlw_derived()["link_id"], COUNTER_MAX) + bytes(40)
    assert _tlw_reason(lambda: _tlw_open(big)) == "counter"


@pytest.mark.parametrize(
    ("dtype", "direction"),
    [(1, L2R), (2, R2L), (3, L2R), (4, R2L), (5, L2R)],
)
def test_a_type_from_the_wrong_side_is_refused(dtype: int, direction: LinkDirection) -> None:
    raw = _tlw_raw(dtype, (CONTROL_CHANNEL, 0, 0, 0, 1, 0, 0), b"", direction=direction)
    assert _tlw_reason(lambda: _tlw_open(raw, direction=direction)) == "type"


@pytest.mark.parametrize(
    ("dtype", "direction", "inner", "payload"),
    [
        (3, R2L, (0, 0, 0, 0, 1, 0, 0), b""),  # an ack off the control channel
        (3, R2L, (CONTROL_CHANNEL, 0, 0, 1, 2, 0, 0), b""),  # a fragmented ack
        (6, R2L, (CONTROL_CHANNEL, 0, 0, 0, 1, 1, 0), b""),  # a bye with a flag
    ],
)
def test_control_types_must_sit_on_the_control_channel_whole(
    dtype: int, direction: LinkDirection, inner: tuple[int, ...], payload: bytes
) -> None:
    raw = _tlw_raw(dtype, inner, payload, direction=direction)
    assert _tlw_reason(lambda: _tlw_open(raw, direction=direction)) in {"channel", "frag", "flags"}


@pytest.mark.parametrize(
    ("dtype", "direction", "payload"),
    [
        (2, L2R, struct.pack(">qH", 5, 0)),  # hello naming port 0
        (2, L2R, struct.pack(">qH", 5, 40000) + b"\x00"),  # hello one byte long
        (3, R2L, b"\x00"),  # ack with a payload
        (4, L2R, struct.pack(">q", 5) + b"\x01" + bytes(15)),  # echo padding not zero
        (4, L2R, struct.pack(">q", 5) + bytes(15)),  # echo one byte short
        (5, R2L, struct.pack(">qqq", 1, 2, 3) + b"\x00"),  # echo reply larger than the echo
        (6, L2R, b"\x00"),  # bye with a payload
    ],
)
def test_control_payloads_are_exact(dtype: int, direction: LinkDirection, payload: bytes) -> None:
    raw = _tlw_raw(dtype, (CONTROL_CHANNEL, 0, 0, 0, 1, 0, 0), payload, direction=direction)
    assert _tlw_reason(lambda: _tlw_open(raw, direction=direction)) == "payload"


def test_1200_bytes_accepted_1201_refused_and_every_truncation_refused() -> None:
    largest = _tlw_raw(1, _TLW_DATA, bytes(PAYLOAD_MAX))
    assert len(largest) == DATAGRAM_MAX
    assert _tlw_open(largest).payload == bytes(PAYLOAD_MAX)
    oversize = _tlw_raw(1, _TLW_DATA, bytes(PAYLOAD_MAX + 1))
    assert _tlw_reason(lambda: _tlw_open(oversize)) == "size"
    for size in range(0, 56):
        assert _tlw_reason(partial(_tlw_open, largest[:size])) == "size"
    d = _tlw_derived()
    keys = LinkKeys(bytearray(d["k_r2l"]), bytearray(d["k_l2r"]))
    outer = OuterHeader(DatagramType.DATA, d["link_id"], 3)
    inner = InnerHeader(*_TLW_DATA[:6])
    assert _tlw_reason(lambda: seal_datagram(keys, R2L, outer, inner, bytes(PAYLOAD_MAX + 1))) == (
        "size"
    )


def test_a_replay_through_open_datagram_is_refused_and_a_forgery_moves_nothing() -> None:
    window = ReplayWindow()
    good = _tlw_raw(1, _TLW_DATA, b"v", counter=20)
    _tlw_open(good, window=window)
    assert _tlw_reason(lambda: _tlw_open(good, window=window)) == "replay"
    forged = bytearray(_tlw_raw(1, _TLW_DATA, b"v", counter=10_000))
    forged[-1] ^= 1
    assert _tlw_reason(lambda: _tlw_open(bytes(forged), window=window)) == "tag"
    assert window.fresh(19)  # the forged counter did not push 19 out of the window


def test_a_refused_inner_still_spends_its_counter() -> None:
    """The window commits after the tag: an authenticated datagram is never accepted twice."""
    window = ReplayWindow()
    raw = _tlw_raw(1, (3, 7, 0, 0, 1, 0, 1), b"x", counter=30)
    assert _tlw_reason(lambda: _tlw_open(raw, window=window)) == "reserved"
    assert not window.fresh(30)


# --- the sender ---------------------------------------------------------------------------


def test_the_sender_numbers_every_datagram_once_on_any_carrier() -> None:
    d = _tlw_derived()
    keys = derive_link_keys(d["session_key"], d["link_id"], d["laptop_salt"])
    sender = DatagramSender(R2L, d["link_id"], keys)
    window = ReplayWindow()
    inner = InnerHeader(4, 0, 0)
    counters = [
        open_datagram(
            keys, R2L, d["link_id"], window, sender.datagram(DatagramType.DATA, inner, b"n")
        ).outer.counter
        for _ in range(5)
    ]
    assert counters == [1, 2, 3, 4, 5]


def test_the_sender_stops_at_counter_max() -> None:
    d = _tlw_derived()
    keys = derive_link_keys(d["session_key"], d["link_id"], d["laptop_salt"])
    sender = DatagramSender(R2L, d["link_id"], keys, SendCounter(first=COUNTER_MAX - 1))
    sender.datagram(DatagramType.ACK, InnerHeader(CONTROL_CHANNEL), b"")
    assert (
        _tlw_reason(lambda: sender.datagram(DatagramType.ACK, InnerHeader(CONTROL_CHANNEL), b""))
        == "exhausted"
    )


def test_a_sender_with_no_keys_writes_plain_datagrams_and_they_carry_no_tag() -> None:
    d = _tlw_derived()
    sender = DatagramSender(R2L, d["link_id"], None)
    plain = sender.datagram(DatagramType.DATA, InnerHeader(2, 1, 5), b"abc")
    assert len(plain) == 40 + 3
    assert open_plain(R2L, d["link_id"], ReplayWindow(), plain).payload == b"abc"
    assert _tlw_reason(lambda: open_plain(R2L, d["link_id"], ReplayWindow(), plain[:39])) == "size"
    big = sender.datagram(DatagramType.DATA, InnerHeader(2, 1, 5), bytes(PAYLOAD_MAX))
    assert len(big) == DATAGRAM_MAX - 16
    assert (
        _tlw_reason(lambda: open_plain(R2L, d["link_id"], ReplayWindow(), big + b"\x00")) == "size"
    )


# --- control payloads ---------------------------------------------------------------------


def test_the_hello_payload_carries_the_laptop_port() -> None:
    payload = pack_hello(123_456_789, 50_123)
    assert len(payload) == 10
    hello = unpack_hello(payload)
    assert (hello.laptop_mono_ns, hello.laptop_port) == (123_456_789, 50_123)
    for port in (0, 65_536, -1):
        assert _tlw_reason(partial(pack_hello, 1, port)) == "payload"
    assert _tlw_reason(lambda: unpack_hello(payload[:9])) == "payload"


def test_echo_and_echo_reply_payloads() -> None:
    echo = pack_echo(-42)
    assert len(echo) == 24
    assert echo[8:] == bytes(16)
    assert unpack_echo(echo) == -42
    reply = pack_echo_reply(1, 2, 3)
    assert len(reply) == 24
    assert len(reply) <= len(echo)
    assert unpack_echo_reply(reply) == (1, 2, 3)
    assert _tlw_reason(lambda: unpack_echo(echo[:23])) == "payload"
    assert _tlw_reason(lambda: unpack_echo_reply(reply + b"\x00")) == "payload"


# --- fragmentation ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("size", "fragments"),
    [(0, 1), (1, 1), (PAYLOAD_MAX, 1), (PAYLOAD_MAX + 1, 2), (UNIT_MAX_BYTES, FRAG_MAX)],
)
def test_fragment_unit_counts_and_rebuilds(size: int, fragments: int) -> None:
    unit = bytes(i % 251 for i in range(size))
    parts = fragment_unit(unit)
    assert len(parts) == fragments
    assert all(len(p) <= PAYLOAD_MAX for p in parts)
    assert b"".join(parts) == unit


def test_a_unit_past_the_bound_is_refused() -> None:
    assert _tlw_reason(lambda: fragment_unit(bytes(UNIT_MAX_BYTES + 1))) == "unit"


# --- the SSH record framing ---------------------------------------------------------------


def test_records_of_each_kind_round_trip_at_their_bounds() -> None:
    sealed = bytes.fromhex(_TLW_CASES["data_largest"]["datagram_hex"])
    for kind, body in (
        (RecordKind.JSON, b'{"op":"hb"}'),
        (RecordKind.JSON, b"x" * CONTROL_LINE_MAX),
        (RecordKind.DATAGRAM, sealed),
        (RecordKind.PLAIN, sealed[: DATAGRAM_MAX - 16]),
    ):
        assert unpack_record(pack_record(kind, body)) == (kind, body)


@pytest.mark.parametrize(
    ("head", "reason"),
    [
        (b"A" + struct.pack(">I", 1), "kind"),
        (b"D" + struct.pack(">I", DATAGRAM_MAX + 1), "length"),
        (b"D" + struct.pack(">I", 55), "length"),
        (b"P" + struct.pack(">I", DATAGRAM_MAX - 15), "length"),
        (b"P" + struct.pack(">I", 39), "length"),
        (b"J" + struct.pack(">I", CONTROL_LINE_MAX + 1), "length"),
        (b"J" + struct.pack(">I", 0), "length"),
        (b"J" + struct.pack(">I", 2**32 - 1), "length"),
        (b"J\x00\x00", "short"),
        (b"", "short"),
    ],
)
def test_record_headers_out_of_bounds_are_refused(head: bytes, reason: str) -> None:
    assert _tlw_reason(lambda: record_header(head)) == reason


def test_pack_record_refuses_what_it_would_refuse_to_read() -> None:
    assert (
        _tlw_reason(lambda: pack_record(RecordKind.DATAGRAM, bytes(DATAGRAM_MAX + 1))) == "length"
    )
    assert (
        _tlw_reason(lambda: pack_record(RecordKind.JSON, bytes(CONTROL_LINE_MAX + 1))) == "length"
    )


def test_a_short_or_long_record_is_refused() -> None:
    record = pack_record(RecordKind.JSON, b'{"op":"bye"}')
    assert _tlw_reason(lambda: unpack_record(record[:-1])) == "short"
    assert _tlw_reason(lambda: unpack_record(record + b"\n")) == "length"


async def test_read_record_reads_one_record_and_refuses_a_short_read() -> None:
    reader = asyncio.StreamReader()
    first = pack_record(RecordKind.JSON, b'{"op":"hb"}')
    reader.feed_data(first + first[:7])
    reader.feed_eof()
    async with asyncio.timeout(5):
        assert await read_record(reader) == (RecordKind.JSON, b'{"op":"hb"}')
        with pytest.raises(LinkRefusalError) as caught:
            await read_record(reader)
    assert caught.value.reason == "short"


async def test_read_record_refuses_a_bad_header_before_reading_the_body() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(b"J" + struct.pack(">I", CONTROL_LINE_MAX + 1))
    async with asyncio.timeout(5):
        with pytest.raises(LinkRefusalError) as caught:
            await read_record(reader)
    assert caught.value.reason == "length"
    reader.feed_eof()


# --- fuzz ---------------------------------------------------------------------------------


def _tlw_mutate(rng: random.Random, data: bytes) -> bytes:
    out = bytearray(data)
    choice = rng.randrange(5)
    if choice == 0 and out:  # bit flips
        for _ in range(rng.randint(1, 8)):
            out[rng.randrange(len(out))] ^= 1 << rng.randrange(8)
    elif choice == 1:  # truncation
        del out[rng.randrange(len(out) + 1) :]
    elif choice == 2:  # extension
        out += rng.randbytes(rng.randint(1, 1300))
    elif choice == 3 and len(out) >= 4:  # swapped fields
        size = rng.randint(1, min(8, len(out) // 2))
        a, b = rng.sample(range(len(out) - size + 1), 2)
        out[a : a + size], out[b : b + size] = out[b : b + size], out[a : a + size]
    else:  # a random field value in the headers
        index = rng.randrange(min(len(out), 40) or 1)
        if out:
            out[index] = rng.randrange(256)
    return bytes(out)


def _tlw_parse_all(keys: LinkKeys, link_id: bytes, data: bytes) -> None:
    for call in (
        lambda: open_datagram(keys, R2L, link_id, ReplayWindow(), data),
        lambda: open_datagram(keys, L2R, link_id, ReplayWindow(), data),
        lambda: open_plain(R2L, link_id, ReplayWindow(), data),
        lambda: unpack_record(data),
        lambda: record_header(data[:5]),
    ):
        try:
            call()
        except LinkRefusalError:
            pass


def test_fuzz_the_parsers_never_raise_anything_but_their_refusal() -> None:
    rng = random.Random(330_0002)
    d = _tlw_derived()
    keys = derive_link_keys(d["session_key"], d["link_id"], d["laptop_salt"])
    seeds = [bytes.fromhex(c["datagram_hex"]) for c in _TLW_V["cases"]]
    seeds += [bytes.fromhex(c["plain_hex"]) for c in _TLW_V["plain_cases"]]
    seeds += [bytes.fromhex(c["record_hex"]) for c in _TLW_V["records"]]
    durations: list[float] = []
    for _ in range(10_000):
        data = _tlw_mutate(rng, rng.choice(seeds))
        started = time.perf_counter()
        _tlw_parse_all(keys, d["link_id"], data)  # five parsers a mutation
        durations.append(time.perf_counter() - started)
    durations.sort()
    # one millisecond for each mutation's five parses; a loaded test machine may pause a
    # handful (garbage collection, scheduling), never by much
    assert durations[-21] < 0.001
    assert durations[-1] < 0.05
