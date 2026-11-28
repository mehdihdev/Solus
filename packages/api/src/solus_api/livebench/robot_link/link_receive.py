"""The laptop's receive pipeline of a robot link (P10-08; spec 1.8, 1.3, 1.4).

`LinkReceiver.feed(datagram, carrier, now)` checks a UDP read or an SSH `D`/`P` record's body
in 1.8's order (length; clear header; the link's bucket BEFORE any cryptography; replay check;
AEAD open; replay commit; inner header; channel budget; reassembly; order) and returns what it
releases. Nothing raises or is logged with its bytes; every holding is bounded in count, bytes
and age. Pure (no I/O, no asyncio, `now` in monotonic seconds): the transport (P10-09) calls
`flush(now)` on its timer so units waiting behind a gap leave on time.
"""

from __future__ import annotations

import logging
import zlib
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Final, Literal, get_args

from solus_api.livebench.robot_link import link_wire as lw
from solus_api.livebench.robot_link.link_keys import (
    LINK_ID_BYTES,
    LinkDirection,
    LinkKeys,
    ReplayWindow,
)
from solus_api.livebench.robot_link.link_types import (
    BUDGET_SLACK,
    CHANNEL_INDEX_MAX,
    DATAGRAM_MAX,
    EXCESS_END_S,
    LINK_BYTES_PER_S,
    LINK_DATAGRAMS_PER_S,
    OPEN_CHANNELS_MAX,
    REASSEMBLY_BYTES,
    REASSEMBLY_MS,
    REASSEMBLY_UNITS,
    REORDER_MAX,
    REORDER_WAIT_MS,
    UNIT_MAX_BYTES,
    LinkRefusalError,
)
from solus_api.livebench.robot_link.link_wire import (
    Datagram,
    DatagramType,
    open_datagram,
    open_plain,
)

logger = logging.getLogger(__name__)

DatagramCarrier = Literal["udp", "ssh"]
ChannelPayload = Literal["ros", "line", "video", "still", "can"]
ReceiveEnd = Literal["over_budget"]

ORDER_HELD_BYTES: Final = 8 * 1024 * 1024  # units behind gaps, all channels; past it, no wait
HELD_COST: Final = 256  # bookkeeping charged per held fragment or unit on top of its bytes
RATE_MAX: Final = 8 * 1024 * 1024  # the most a channel's agreed datagrams or bytes a second say
_LR_ROBOT_TYPES: Final = frozenset(DatagramType) - {DatagramType.HELLO, DatagramType.ECHO}


@dataclass(frozen=True, slots=True)
class ReceiveChannel:
    """A channel agreed at `open`: its payload kind and budget a second (the caller turns the
    agreed message rate into datagrams); `bytes_per_s` None leaves bytes to the link bucket;
    `units_per_s` (the agreed messages a second) None leaves units to the datagram budget;
    `packed_max` the most one zlib-packed unit inflates to (scans, clouds), None: never packed."""

    kind: ChannelPayload
    datagrams_per_s: int
    bytes_per_s: int | None = None
    units_per_s: int | None = None
    packed_max: int | None = None

    def __post_init__(self) -> None:
        given = (self.datagrams_per_s, self.bytes_per_s, self.units_per_s)
        rates = [r for r in given if r is not None]
        packed = self.packed_max is None or 1 <= self.packed_max <= UNIT_MAX_BYTES
        bounded = packed and all(1 <= r <= RATE_MAX for r in rates)
        if self.kind not in get_args(ChannelPayload) or not bounded:
            raise ValueError("a receive channel out of its bounds")


@dataclass(frozen=True, slots=True)
class ReleasedUnit:
    """A unit released in order (`DATA`), or a robot control datagram (ack, echo reply, bye) on
    `CONTROL_CHANNEL`. `seq` is the unit's `channel_seq`; the payload is never shown."""

    dtype: DatagramType
    carrier: DatagramCarrier
    channel: int
    seq: int
    producer_us: int
    key: bool
    payload: bytes = field(repr=False)


@dataclass(slots=True)
class _LrCounts:
    verified: int = 0
    rejected: int = 0
    dropped: int = 0
    late: int = 0
    released: int = 0


@dataclass(frozen=True, slots=True)
class ReceiveCounters:
    verified: int
    rejected: int
    dropped: int
    late: int
    released: int
    reassembly_bytes: int
    order_bytes: int


class _LrBucket:
    """A token bucket of one second of burst; `full` False starts it empty at `now`."""

    __slots__ = ("_at", "_level", "_rate")

    def __init__(self, rate: float, now: float, *, full: bool) -> None:
        self._rate, self._level, self._at = rate, (rate if full else 0.0), now

    def room(self, now: float) -> float:
        if now > self._at:
            self._level = min(self._rate, self._level + (now - self._at) * self._rate)
            self._at = now
        return self._level

    def ready(self, now: float, amount: float) -> bool:
        return self.room(now) >= amount

    def spend(self, amount: float) -> None:
        self._level -= amount


def _lr_take(now: float, *wants: tuple[_LrBucket | None, float]) -> bool:
    """Spend from every bucket, or from none when one of them is short."""
    if not all(bucket is None or bucket.ready(now, amount) for bucket, amount in wants):
        return False
    for bucket, amount in wants:
        if bucket is not None:
            bucket.spend(amount)
    return True


@dataclass(slots=True)
class _LrMeter:
    """What arrives, in datagrams and in bytes, leaking at the agreed rate times `BUDGET_SLACK`:
    holding more than `EXCESS_END_S` seconds of the agreed rate is excess. A robot keeping its
    budget (one second of burst) whose carrier holds its sending up to `EXCESS_END_S` - 1
    seconds and then delivers it at once never reaches that; one sending (1 + `BUDGET_SLACK`)
    times its budget or more reaches it within `EXCESS_END_S` (K34, finding r3-1)."""

    at: float | None = None
    count: float = 0.0
    size: float = 0.0

    def excess(self, now: float, size: int, spec: ReceiveChannel) -> bool:
        gone = 0.0 if self.at is None else max(0.0, now - self.at) * BUDGET_SLACK
        self.at = now if self.at is None else max(self.at, now)
        rate, limit = spec.datagrams_per_s, spec.bytes_per_s
        self.count = max(0.0, self.count - gone * rate) + 1
        hot = self.count > rate * EXCESS_END_S
        if limit is not None:
            self.size = max(0.0, self.size - gone * limit) + size
            hot = hot or self.size > limit * EXCESS_END_S
        return hot


@dataclass(slots=True)
class _LrUnit:
    count: int
    flags: int
    producer_us: int
    born: float
    order: int
    parts: dict[int, bytes] = field(default_factory=dict)
    size: int = 0
    cost: int = 0


class _LrChannel:
    __slots__ = (
        "held", "meter", "need_key", "next_seq", "partial", "rate", "spec", "units", "volume",
    )  # fmt: skip

    def __init__(self, spec: ReceiveChannel, now: float) -> None:
        self.spec = spec
        self.rate = _LrBucket(spec.datagrams_per_s * BUDGET_SLACK, now, full=True)
        volume, units = spec.bytes_per_s, spec.units_per_s
        self.volume = None if volume is None else _LrBucket(volume * BUDGET_SLACK, now, full=True)
        self.units = None if units is None else _LrBucket(units * BUDGET_SLACK, now, full=True)
        self.meter = _LrMeter()
        self.partial: dict[int, _LrUnit] = {}  # by channel_seq, oldest first
        self.held: dict[int, tuple[float, ReleasedUnit | None, int]] = {}  # None: known lost
        self.next_seq, self.need_key = 0, False


def _lr_header_ok(data: bytes, link_id: bytes, low: int, high: int) -> bool:
    """Steps 1 and 2: length, magic, version, a type the robot sends, this link's id."""
    head_ok = low <= len(data) <= high and data[:3] == lw.MAGIC + bytes([lw.WIRE_VERSION])
    return head_ok and data[3] in _LR_ROBOT_TYPES and data[4 : 4 + LINK_ID_BYTES] == link_id


def _lr_inflate(data: bytes, limit: int) -> tuple[Literal["whole", "over", "broken"], bytes]:
    """The zlib stream inflated, never past `limit` + 1 bytes of output: `whole` (the stream
    ends within `limit`), `over` (it would pass it: inflation stopped there) or `broken`."""
    inflater = zlib.decompressobj()
    try:
        out = inflater.decompress(data, limit + 1)
    except zlib.error:
        return "broken", b""
    if len(out) > limit:
        return "over", out
    whole = inflater.eof and not (inflater.unconsumed_tail or inflater.unused_data)
    return ("whole" if whole else "broken"), out


class LinkReceiver:
    """One link's receive side: the robot-to-laptop key, the replay window, the link's buckets,
    and per agreed channel its budget, its incomplete units and its order buffer."""

    def __init__(
        self, link_id: bytes, keys: LinkKeys | None, channels: Mapping[int, ReceiveChannel],
        now: float,
    ) -> None:  # fmt: skip
        bad = len(link_id) != LINK_ID_BYTES or len(channels) > OPEN_CHANNELS_MAX
        if bad or any(not 0 <= index <= CHANNEL_INDEX_MAX for index in channels):
            raise ValueError("a receiver out of its bounds")
        self._link_id = bytes(link_id)
        self._keys = keys  # None: the robot has no cipher; plain records over SSH only
        self._window = ReplayWindow()
        self._channels = {index: _LrChannel(spec, now) for index, spec in channels.items()}
        self._datagrams = _LrBucket(LINK_DATAGRAMS_PER_S, now, full=False)
        self._bytes = _LrBucket(LINK_BYTES_PER_S, now, full=False)
        self._counts = _LrCounts()
        self._last: dict[DatagramCarrier, float] = {}
        self._out: list[ReleasedUnit] = []
        self._deadline = float("inf")
        self._born = self._partial_bytes = self._held_bytes = 0
        self._ended: ReceiveEnd | None = None

    @property
    def ended(self) -> ReceiveEnd | None:
        return self._ended

    @property
    def counters(self) -> ReceiveCounters:
        return ReceiveCounters(**asdict(self._counts), reassembly_bytes=self._partial_bytes,
                               order_bytes=self._held_bytes)  # fmt: skip

    def last_verified(self, carrier: DatagramCarrier) -> float | None:
        """When a datagram last verified on `carrier` (the transport's fallback rule reads it)."""
        return self._last.get(carrier)

    def feed(
        self, datagram: bytes, carrier: DatagramCarrier, now: float, *, plain: bool = False
    ) -> list[ReleasedUnit]:
        """One datagram in (`plain` for a `P` record's body); the units it releases out."""
        return self._guarded(lambda: self._feed(datagram, carrier, now, plain), 1)

    def flush(self, now: float) -> list[ReleasedUnit]:
        """Release what waited long enough behind a gap; drop incomplete units past their age."""
        return self._guarded(lambda: self._sweep(now), 0)

    def _guarded(self, step: Callable[[], None], refused: int) -> list[ReleasedUnit]:
        self._out = []
        try:
            step()
        except Exception as exc:  # a defect must never reach the transport's reader
            self._counts.rejected += refused
            logger.error("robot_link.receive_defect: error=%s", type(exc).__name__)
        return self._out

    def _feed(self, data: bytes, carrier: DatagramCarrier, now: float, plain: bool) -> None:
        if now >= self._deadline:
            self._sweep(now)
        if self._ended is not None:
            self._counts.dropped += 1
            return
        datagram = self._admit(data, carrier, now, plain)
        if datagram is None:
            return
        if datagram.outer.type is DatagramType.DATA:
            self._data(datagram, carrier, now)
            return
        dtype, payload = datagram.outer.type, datagram.payload
        self._emit(None, ReleasedUnit(dtype, carrier, lw.CONTROL_CHANNEL, 0, 0, False, payload))

    def _admit(
        self, data: bytes, carrier: DatagramCarrier, now: float, plain: bool
    ) -> Datagram | None:
        """Steps 1 to 7: a verified datagram, or None counted in `rejected`."""
        low, high = (lw.PLAIN_MIN, lw.PLAIN_MAX) if plain else (lw.SEALED_MIN, DATAGRAM_MAX)
        try:
            if not _lr_header_ok(data, self._link_id, low, high) or not _lr_take(
                now, (self._datagrams, 1.0), (self._bytes, float(len(data)))
            ):
                raise LinkRefusalError("size")
            datagram = self._open(data, carrier, plain)
        except LinkRefusalError:
            self._counts.rejected += 1
            return None
        self._counts.verified += 1
        self._last[carrier] = now
        return datagram

    def _open(self, data: bytes, carrier: DatagramCarrier, plain: bool) -> Datagram:
        if plain:
            if self._keys is not None or carrier != "ssh":
                raise LinkRefusalError("kind")
            return open_plain(LinkDirection.R2L, self._link_id, self._window, data)
        if self._keys is None:
            raise LinkRefusalError("key")
        return open_datagram(self._keys, LinkDirection.R2L, self._link_id, self._window, data)

    def _data(self, datagram: Datagram, carrier: DatagramCarrier, now: float) -> None:
        """Steps 8 to 10 for one verified data datagram."""
        inner = datagram.inner
        channel = self._channels.get(inner.channel)
        if channel is None:
            self._counts.dropped += 1
            return
        seq = inner.channel_seq
        late = seq < channel.next_seq or seq in channel.held
        late = late or (inner.frag_count == 1 and seq in channel.partial)  # its number is taken
        starts = not late and seq not in channel.partial  # a new unit: one of the unit budget
        if not self._within_budget(channel, len(datagram.payload), now, starts):
            if not late and self._ended is None:  # counted: its other fragments are late
                self._drop_unit(channel, seq, now, counted=True)
            return
        if late:
            self._counts.late += 1
            return
        whole = self._assemble(channel, datagram, now)
        if whole is None:
            return
        payload = self._unpack(channel, whole[0], now) if inner.flags & lw.FLAG_ZLIB else whole[0]
        if payload is None:
            self._lost(channel, seq, now)
            return
        key = bool(inner.flags & lw.FLAG_KEY_UNIT)
        unit = ReleasedUnit(DatagramType.DATA, carrier, inner.channel, seq, whole[1], key, payload)
        self._order(channel, unit, now)

    def _within_budget(self, channel: _LrChannel, size: int, now: float, starts: bool) -> bool:
        """Step 8: datagrams, bytes and (for a datagram that starts a unit) units a second; over
        any, the datagram is dropped and counted, and nothing is held for its unit."""
        if channel.meter.excess(now, size, channel.spec):
            self._end()
            return False
        wants = ((channel.rate, 1.0), (channel.volume, float(size)), (channel.units, float(starts)))
        if _lr_take(now, *wants):
            return True
        self._counts.dropped += 1
        return False

    def _unpack(self, channel: _LrChannel, data: bytes, now: float) -> bytes | None:
        """A packed unit inflated, or None counted: refused on a channel whose kind is never
        packed (nothing inflated); dropped past the kind's bound or the channel's bytes left,
        inflation stopping there. What is inflated is charged to the byte bucket, so the
        inflation a channel costs a second is at most its byte budget times `BUDGET_SLACK`."""
        limit, volume = channel.spec.packed_max, channel.volume
        if limit is None:
            self._counts.rejected += 1
            return None
        if volume is not None:
            limit = min(limit, len(data) + int(volume.room(now)))
        state, out = _lr_inflate(data, limit)
        if volume is not None:
            volume.spend(float(max(0, min(len(out), limit) - len(data))))
        if state == "whole":
            return out
        self._counts.dropped += state == "over"
        self._counts.rejected += state == "broken"
        return None

    def _end(self) -> None:
        self._ended = "over_budget"
        self._counts.dropped += 1
        self._channels = {}  # everything held goes; `feed` drops all from now on
        self._partial_bytes = self._held_bytes = 0

    def _assemble(
        self, channel: _LrChannel, datagram: Datagram, now: float
    ) -> tuple[bytes, int] | None:
        """Step 9: the whole unit and its first fragment's producer time, once complete."""
        inner = datagram.inner
        if inner.frag_count == 1:
            return datagram.payload, inner.producer_us
        seq = inner.channel_seq
        unit = channel.partial.get(seq)
        if unit is None:
            unit = self._start_unit(channel, datagram, now)
        elif (unit.count, unit.flags) != (inner.frag_count, inner.flags):
            self._drop_unit(channel, seq, now)
            return None
        if inner.frag_index in unit.parts:
            self._counts.dropped += 1
            return None
        cost = len(datagram.payload) + HELD_COST
        self._make_room(cost, now)
        if channel.partial.get(seq) is not unit:
            return None  # the room was made by dropping this very unit
        unit.parts[inner.frag_index] = datagram.payload
        unit.size, unit.cost = unit.size + len(datagram.payload), unit.cost + cost
        self._partial_bytes += cost
        if unit.size > UNIT_MAX_BYTES:
            self._drop_unit(channel, seq, now)
            return None
        if len(unit.parts) < unit.count:
            return None
        del channel.partial[seq]
        self._partial_bytes -= unit.cost
        return b"".join(unit.parts[index] for index in range(unit.count)), unit.producer_us

    def _start_unit(self, channel: _LrChannel, datagram: Datagram, now: float) -> _LrUnit:
        if len(channel.partial) >= REASSEMBLY_UNITS:
            self._drop_unit(channel, next(iter(channel.partial)), now)
        inner = datagram.inner
        unit = _LrUnit(inner.frag_count, inner.flags, inner.producer_us, now, self._born)
        self._born += 1
        channel.partial[inner.channel_seq] = unit
        self._deadline = min(self._deadline, now + REASSEMBLY_MS / 1000)
        return unit

    def _make_room(self, cost: int, now: float) -> None:
        """Drop the link's oldest incomplete units until `cost` more fits `REASSEMBLY_BYTES`."""
        while self._partial_bytes + cost > REASSEMBLY_BYTES and self._partial_bytes > 0:
            oldest = min(
                ((c, next(iter(c.partial.items()))) for c in self._channels.values() if c.partial),
                key=lambda pair: pair[1][1].order,
            )
            self._drop_unit(oldest[0], oldest[1][0], now)

    def _drop_unit(
        self, channel: _LrChannel, seq: int, now: float, *, counted: bool = False
    ) -> None:
        """A unit lost whole (`counted`: its drop is already in `dropped`)."""
        unit = channel.partial.pop(seq, None)
        self._partial_bytes -= 0 if unit is None else unit.cost
        self._counts.dropped += 0 if counted else 1
        self._lost(channel, seq, now)

    def _lost(self, channel: _LrChannel, seq: int, now: float) -> None:
        """A unit known lost (already counted): the order stage does not wait for it."""
        if seq == channel.next_seq:
            channel.next_seq += 1
            channel.need_key = True
            self._drain(channel)
        elif seq > channel.next_seq:
            self._hold(channel, seq, None, HELD_COST, now)

    def _order(self, channel: _LrChannel, unit: ReleasedUnit, now: float) -> None:
        """Step 10: in order at once; after a gap, wait (`_hold`)."""
        if unit.seq != channel.next_seq:
            self._hold(channel, unit.seq, unit, len(unit.payload) + HELD_COST, now)
            return
        channel.next_seq += 1
        self._emit(channel, unit)
        self._drain(channel)

    def _hold(
        self, channel: _LrChannel, seq: int, unit: ReleasedUnit | None, cost: int, now: float
    ) -> None:
        if seq in channel.held:  # what is held is never replaced: a newcomer unit is late
            self._counts.late += unit is not None
            return
        channel.held[seq] = (now, unit, cost)
        self._held_bytes += cost
        self._deadline = min(self._deadline, now + REORDER_WAIT_MS / 1000)
        if len(channel.held) >= REORDER_MAX or self._held_bytes > ORDER_HELD_BYTES:
            self._give_up(channel)

    def _give_up(self, channel: _LrChannel) -> None:
        """The gap before the lowest waiting unit is a drop; release in order from there."""
        lowest = min(channel.held)
        self._counts.dropped += lowest - channel.next_seq
        channel.need_key = channel.need_key or lowest > channel.next_seq
        channel.next_seq = lowest
        for seq in [s for s in channel.partial if s < lowest]:  # counted in the gap above
            self._partial_bytes -= channel.partial.pop(seq).cost
        self._drain(channel)

    def _drain(self, channel: _LrChannel) -> None:
        while channel.next_seq in channel.held:
            _, unit, cost = channel.held.pop(channel.next_seq)
            self._held_bytes -= cost
            channel.next_seq += 1
            channel.need_key = channel.need_key or unit is None
            if unit is not None:
                self._emit(channel, unit)

    def _emit(self, channel: _LrChannel | None, unit: ReleasedUnit) -> None:
        """Release one unit; on video, a delta unit after a lost one waits for a key unit."""
        if channel is not None and channel.spec.kind == "video":
            if channel.need_key and not unit.key:
                self._counts.dropped += 1
                return
            channel.need_key = False
        self._out.append(unit)
        self._counts.released += 1

    def _sweep(self, now: float) -> None:
        self._deadline = float("inf")
        age, wait = REASSEMBLY_MS / 1000, REORDER_WAIT_MS / 1000
        for channel in self._channels.values():
            for seq, unit in list(channel.partial.items()):
                if seq not in channel.partial:  # given up by an earlier drop of this sweep
                    continue
                if now >= unit.born + age:
                    self._drop_unit(channel, seq, now)
                else:
                    self._deadline = min(self._deadline, unit.born + age)
            while channel.held:
                arrived = channel.held[min(channel.held)][0]
                if now < arrived + wait:
                    self._deadline = min(self._deadline, arrived + wait)
                    break
                self._give_up(channel)
