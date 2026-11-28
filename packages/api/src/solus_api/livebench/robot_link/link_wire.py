"""The robot link's datagram codec and SSH record framing (P10-02; spec 1.3).

A datagram is `outer ‖ seal(inner ‖ payload)`: a 20-byte outer header in the clear (the
cipher's associated data), a 20-byte inner header and the payload sealed under the
direction's key, then the 16-byte tag. A plain datagram (`P` records, only inside the SSH
channel of a link whose robot has no cipher) is the same without sealing or tag. Every parser
here reads untrusted bytes: sizes are checked before anything is read, the checks run in the
fixed order of the golden vectors (size, magic, version, type, counter, link, replay, tag,
inner header, payload), and the only exception raised is `LinkRefusalError`.
"""

from __future__ import annotations

import asyncio
import struct
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Final

from solus_api.livebench.robot_link.link_keys import (
    LinkDirection,
    LinkKeys,
    ReplayWindow,
    SendCounter,
)
from solus_api.livebench.robot_link.link_types import (
    CHANNEL_INDEX_MAX,
    CONTROL_LINE_MAX,
    COUNTER_MAX,
    DATAGRAM_MAX,
    FRAG_MAX,
    INNER_BYTES,
    OUTER_BYTES,
    PAYLOAD_MAX,
    TAG_BYTES,
    UNIT_MAX_BYTES,
    LinkRefusalError,
)

MAGIC: Final = b"SL"
WIRE_VERSION: Final = 1
CONTROL_CHANNEL: Final = 0xFFFF
FLAG_KEY_UNIT: Final = 0x01
FLAG_ZLIB: Final = 0x02
SEALED_MIN: Final = OUTER_BYTES + INNER_BYTES + TAG_BYTES  # 56
PLAIN_MIN: Final = OUTER_BYTES + INNER_BYTES  # 40
PLAIN_MAX: Final = DATAGRAM_MAX - TAG_BYTES  # 1184
RECORD_HEADER_BYTES: Final = 5
_LW_OUTER: Final = struct.Struct(">2sBB8sQ")
_LW_INNER: Final = struct.Struct(">HIqHHBB")
_LW_RECORD: Final = struct.Struct(">BI")
_LW_HELLO: Final = struct.Struct(">qH")
_LW_ECHO: Final = struct.Struct(">q16x")
_LW_ECHO_REPLY: Final = struct.Struct(">qqq")
_LW_FLAGS: Final = FLAG_KEY_UNIT | FLAG_ZLIB


class DatagramType(IntEnum):
    DATA = 1
    HELLO = 2  # laptop to robot
    ACK = 3  # robot
    ECHO = 4  # laptop
    ECHO_REPLY = 5  # robot
    BYE = 6  # either


class RecordKind(IntEnum):
    JSON = 0x4A  # `J`: one control line, no newline
    DATAGRAM = 0x44  # `D`: one sealed datagram, as UDP carries it
    PLAIN = 0x50  # `P`: one plain datagram (a link whose hello said `"cipher": "none"`)


_LW_SENDS: Final = {
    LinkDirection.R2L: frozenset({1, 3, 5, 6}),
    LinkDirection.L2R: frozenset({2, 4, 6}),
}
_LW_CONTROL_PAYLOAD: Final = {2: _LW_HELLO.size, 3: 0, 4: _LW_ECHO.size, 5: 24, 6: 0}
_LW_RECORD_BOUNDS: Final = {
    RecordKind.JSON: (1, CONTROL_LINE_MAX),
    RecordKind.DATAGRAM: (SEALED_MIN, DATAGRAM_MAX),
    RecordKind.PLAIN: (PLAIN_MIN, PLAIN_MAX),
}


@dataclass(frozen=True, slots=True)
class OuterHeader:
    type: DatagramType
    link_id: bytes
    counter: int


@dataclass(frozen=True, slots=True)
class InnerHeader:
    channel: int
    channel_seq: int = 0
    producer_us: int = 0
    frag_index: int = 0
    frag_count: int = 1
    flags: int = 0


@dataclass(frozen=True, slots=True)
class Datagram:
    outer: OuterHeader
    inner: InnerHeader
    payload: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class HelloPayload:
    laptop_mono_ns: int
    laptop_port: int


def _lw_outer(data: bytes) -> OuterHeader:
    magic, version, dtype, link_id, counter = _LW_OUTER.unpack_from(data)
    if magic != MAGIC:
        raise LinkRefusalError("magic")
    if version != WIRE_VERSION:
        raise LinkRefusalError("version")
    if dtype not in _LW_CONTROL_PAYLOAD and dtype != DatagramType.DATA:
        raise LinkRefusalError("type")
    if not 1 <= counter < COUNTER_MAX:
        raise LinkRefusalError("counter")
    return OuterHeader(DatagramType(dtype), link_id, counter)


def _lw_check_payload(dtype: int, payload: bytes) -> None:
    size = _LW_CONTROL_PAYLOAD.get(dtype)
    if size is not None and len(payload) != size:
        raise LinkRefusalError("payload")
    if dtype == DatagramType.DATA and len(payload) > PAYLOAD_MAX:
        raise LinkRefusalError("size")
    if dtype == DatagramType.HELLO:
        unpack_hello(payload)
    elif dtype == DatagramType.ECHO:
        unpack_echo(payload)


def _lw_check_inner(dtype: int, inner: InnerHeader, payload: bytes, reserved: int = 0) -> None:
    control = dtype != DatagramType.DATA
    if inner.channel != CONTROL_CHANNEL if control else not 0 <= inner.channel <= CHANNEL_INDEX_MAX:
        raise LinkRefusalError("channel")
    if not 1 <= inner.frag_count <= (1 if control else FRAG_MAX):
        raise LinkRefusalError("frag")
    if not 0 <= inner.frag_index < inner.frag_count:
        raise LinkRefusalError("frag")
    if inner.flags & ~_LW_FLAGS or (control and inner.flags):
        raise LinkRefusalError("flags")
    if reserved:
        raise LinkRefusalError("reserved")
    _lw_check_payload(dtype, payload)


def _lw_body(dtype: int, inner: InnerHeader, payload: bytes) -> bytes:
    _lw_check_inner(dtype, inner, payload)
    try:
        head = _LW_INNER.pack(
            inner.channel, inner.channel_seq, inner.producer_us, inner.frag_index,
            inner.frag_count, inner.flags, 0,
        )  # fmt: skip
    except struct.error:  # a sequence or time that does not fit its field
        raise LinkRefusalError("size") from None
    return head + payload


def _lw_header(direction: LinkDirection, outer: OuterHeader) -> bytes:
    if outer.type not in _LW_SENDS[direction]:
        raise LinkRefusalError("type")
    if len(outer.link_id) != 8 or not 1 <= outer.counter < COUNTER_MAX:
        raise LinkRefusalError("counter")
    return _LW_OUTER.pack(MAGIC, WIRE_VERSION, outer.type, outer.link_id, outer.counter)


def seal_datagram(
    keys: LinkKeys, direction: LinkDirection, outer: OuterHeader, inner: InnerHeader,
    payload: bytes,
) -> bytes:  # fmt: skip
    """One sealed datagram; refuses any header or size it would refuse to read."""
    header = _lw_header(direction, outer)
    return header + keys.seal(
        direction, outer.counter, header, _lw_body(outer.type, inner, payload)
    )


def plain_datagram(
    direction: LinkDirection, outer: OuterHeader, inner: InnerHeader, payload: bytes
) -> bytes:
    """One plain datagram (no tag), for a `P` record inside the SSH channel only."""
    return _lw_header(direction, outer) + _lw_body(outer.type, inner, payload)


def _lw_open_inner(outer: OuterHeader, body: bytes) -> Datagram:
    channel, seq, producer_us, index, count, flags, reserved = _LW_INNER.unpack_from(body)
    inner = InnerHeader(channel, seq, producer_us, index, count, flags)
    payload = body[INNER_BYTES:]
    _lw_check_inner(outer.type, inner, payload, reserved)
    return Datagram(outer, inner, payload)


def _lw_screen(
    data: bytes, sizes: tuple[int, int], direction: LinkDirection, link_id: bytes,
    window: ReplayWindow,
) -> OuterHeader:  # fmt: skip
    if not sizes[0] <= len(data) <= sizes[1]:
        raise LinkRefusalError("size")
    outer = _lw_outer(data)
    if outer.type not in _LW_SENDS[direction]:
        raise LinkRefusalError("type")
    if outer.link_id != link_id:
        raise LinkRefusalError("link")
    if not window.fresh(outer.counter):
        raise LinkRefusalError("replay")
    return outer


def open_datagram(
    keys: LinkKeys, direction: LinkDirection, link_id: bytes, window: ReplayWindow, data: bytes
) -> Datagram:
    """Check, open and parse one sealed datagram travelling `direction`.

    The window is checked before the tag and committed only after it verifies, so a forgery
    moves nothing; an authenticated datagram with a bad inner header still spends its counter.
    """
    outer = _lw_screen(data, (SEALED_MIN, DATAGRAM_MAX), direction, link_id, window)
    header = data[:OUTER_BYTES]
    body = keys.unseal(direction, outer.counter, header, data[OUTER_BYTES:])
    window.commit(outer.counter)
    return _lw_open_inner(outer, body)


def open_plain(
    direction: LinkDirection, link_id: bytes, window: ReplayWindow, data: bytes
) -> Datagram:
    """Check and parse one plain datagram (a `P` record's body)."""
    outer = _lw_screen(data, (PLAIN_MIN, PLAIN_MAX), direction, link_id, window)
    window.commit(outer.counter)
    return _lw_open_inner(outer, data[OUTER_BYTES:])


class DatagramSender:
    """One direction's sender: every datagram takes the next counter, on any carrier.

    With keys it seals; without (a robot with no cipher) it writes plain datagrams.
    """

    __slots__ = ("_counter", "_direction", "_keys", "_link_id")

    def __init__(
        self, direction: LinkDirection, link_id: bytes, keys: LinkKeys | None,
        counter: SendCounter | None = None,
    ) -> None:  # fmt: skip
        self._direction = direction
        self._link_id = link_id
        self._keys = keys
        self._counter = counter or SendCounter()

    def datagram(self, dtype: DatagramType, inner: InnerHeader, payload: bytes) -> bytes:
        outer = OuterHeader(dtype, self._link_id, self._counter.take())
        if self._keys is None:
            return plain_datagram(self._direction, outer, inner, payload)
        return seal_datagram(self._keys, self._direction, outer, inner, payload)


def fragment_unit(unit: bytes) -> list[bytes]:
    """A unit cut into payloads of at most `PAYLOAD_MAX` (an empty unit is one empty payload)."""
    if len(unit) > UNIT_MAX_BYTES:
        raise LinkRefusalError("unit")
    view = memoryview(unit)
    return [bytes(view[i : i + PAYLOAD_MAX]) for i in range(0, len(unit), PAYLOAD_MAX)] or [b""]


def pack_hello(laptop_mono_ns: int, laptop_port: int) -> bytes:
    if not 1 <= laptop_port <= 65_535:
        raise LinkRefusalError("payload")
    return _LW_HELLO.pack(laptop_mono_ns, laptop_port)


def unpack_hello(payload: bytes) -> HelloPayload:
    if len(payload) != _LW_HELLO.size:
        raise LinkRefusalError("payload")
    mono_ns, port = _LW_HELLO.unpack(payload)
    if port == 0:
        raise LinkRefusalError("payload")
    return HelloPayload(mono_ns, port)


def pack_echo(t1_ns: int) -> bytes:
    return _LW_ECHO.pack(t1_ns)


def unpack_echo(payload: bytes) -> int:
    if len(payload) != _LW_ECHO.size or any(payload[8:]):
        raise LinkRefusalError("payload")
    t1_ns: int = _LW_ECHO.unpack(payload)[0]
    return t1_ns


def pack_echo_reply(t1_ns: int, t2_ns: int, t3_ns: int) -> bytes:
    return _LW_ECHO_REPLY.pack(t1_ns, t2_ns, t3_ns)


def unpack_echo_reply(payload: bytes) -> tuple[int, int, int]:
    if len(payload) != _LW_ECHO_REPLY.size:
        raise LinkRefusalError("payload")
    t1, t2, t3 = _LW_ECHO_REPLY.unpack(payload)
    return (t1, t2, t3)


def record_header(head: bytes) -> tuple[RecordKind, int]:
    """The kind and length of one SSH record, both checked before its body is read."""
    if len(head) < RECORD_HEADER_BYTES:
        raise LinkRefusalError("short")
    kind, length = _LW_RECORD.unpack_from(head)
    bounds = _LW_RECORD_BOUNDS.get(kind)
    if bounds is None:
        raise LinkRefusalError("kind")
    if not bounds[0] <= length <= bounds[1]:
        raise LinkRefusalError("length")
    return RecordKind(kind), length


def pack_record(kind: RecordKind, body: bytes) -> bytes:
    low, high = _LW_RECORD_BOUNDS[kind]
    if not low <= len(body) <= high:
        raise LinkRefusalError("length")
    return _LW_RECORD.pack(kind, len(body)) + body


def unpack_record(data: bytes) -> tuple[RecordKind, bytes]:
    """Exactly one whole record: a short one is `short`, trailing bytes are `length`."""
    kind, length = record_header(data)
    end = RECORD_HEADER_BYTES + length
    if len(data) < end:
        raise LinkRefusalError("short")
    if len(data) > end:
        raise LinkRefusalError("length")
    return kind, data[RECORD_HEADER_BYTES:end]


async def read_record(reader: asyncio.StreamReader) -> tuple[RecordKind, bytes]:
    """The next record from a stream; a stream that ends inside one is `short`."""
    try:
        kind, length = record_header(await reader.readexactly(RECORD_HEADER_BYTES))
        return kind, await reader.readexactly(length)
    except asyncio.IncompleteReadError:
        raise LinkRefusalError("short") from None
