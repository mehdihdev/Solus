"""SOLUSDEV-330 P3-06: the session clock, one a session (P3 spec section 1.5, rules R1 to R15).

Every packet a session admits is put on the session's time axis here. A wall-clock source keeps
its times; a since-boot or recorded source is held until its offset settles (the minimum of
arrival minus producer time over the first packets) and is then placed, the offset following
the lower envelope of the last ten seconds at no more than 1 % of the arrival time passed. A
counter wrap is unwrapped, a restart or a jump starts a new segment. A placed time is never
after its arrival (by more than one µs) and never at or before its device's previous one since
the last host step (R17: the axis re-anchors on the wall clock when they disagree by over 1 s).

Pure: no I/O, no database, no `await`, no import of the session manager. Device input is
untrusted (§7): at most `MAX_CLOCK_DEVICES` devices keep state, at most `SESSION_HELD_MAX`
packets are held in all, and nothing a packet carries raises out of `place`.
"""

from __future__ import annotations

import logging
import statistics
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final, NamedTuple

from solus_api.graph.packet import MAX_SAFE_INT, TelemetryPacket
from solus_api.hardware.config import PART_SEPARATOR
from solus_api.livebench.bench_session_index import MAX_STAMPS
from solus_api.livebench.runs.run_clock_types import MAX_CLOCK_SEGMENTS, RunClock, RunClockSegment
from solus_api.livebench.session_clock_types import (
    ARRIVAL_METHOD,
    AXIS_STEP_US,
    DELAY_SAMPLES,
    ENVELOPE_SECONDS,
    HOST_STAMP_WITHIN_US,
    JUMP_US,
    MAX_CLOCK_DEVICES,
    RESTART_SEQ_BELOW,
    SESSION_HELD_MAX,
    SETTLE_MAX_PACKETS,
    SETTLE_MAX_US,
    SETTLE_MIN_US,
    SETTLE_PACKETS,
    SINCE_BOOT_BEFORE_US,
    SLEW_DIVISOR,
    WALL_WITHIN_US,
    WRAP_MAX_BITS,
    WRAP_MIN_BITS,
    WRAP_TOLERANCE_US,
    Arrival,
    ArrivalClock,
    ClockedPacket,
    LinkClockFacts,
)
from solus_api.livebench.session_link_types import (
    ClockBasis,
    ClockState,
    SessionLinkClock,
    StampedBy,
)

logger = logging.getLogger(__name__)

_SCK_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_SCK_US: Final = timedelta(microseconds=1)
_SCK_NS_PER_S: Final = 1_000_000_000
_SCK_WINDOW_NS: Final = ENVELOPE_SECONDS * _SCK_NS_PER_S
_SCK_SLEW_NS: Final = SLEW_DIVISOR * 1000  # ns of arrival time per µs the offset may move
_SCK_SOURCE_CHARS: Final = 256  # RunClock.source, as the link row's _LKS_SOURCE_CHARS
_SCK_MODULI: Final = tuple(2**bits for bits in range(WRAP_MIN_BITS, WRAP_MAX_BITS + 1))
#: R9's spans, on the monotonic clock (a host step moves the axis, not a hold's age)
_SCK_SETTLE_MIN_NS: Final = SETTLE_MIN_US * 1000
_SCK_SETTLE_MAX_NS: Final = SETTLE_MAX_US * 1000
#: SOLUSDEV-330 P10 (telemetry-packet.md, "A robot link"): a robot link's offset as measured
#: over its SSH control channel when it opens, then as its echoes refine it
LINK_OPEN_METHOD: Final = "ssh-rtt8"
LINK_ECHO_METHOD: Final = "udp-echo"
_SCK_LINK_METHODS: Final = frozenset({LINK_OPEN_METHOD, LINK_ECHO_METHOD})


class _SckHeld(NamedTuple):
    """A packet waiting for its device's offset, or about to be placed."""

    packet: TelemetryPacket
    arrival: Arrival
    unwrapped: int
    restart: bool


def _sck_producer_us(packet: TelemetryPacket) -> int | None:
    """R1: the exact µs from 1970 to the packet's time; None outside [0, MAX_SAFE_INT]."""
    producer_us = (packet.timestamp - _SCK_EPOCH) // _SCK_US
    return producer_us if 0 <= producer_us <= MAX_SAFE_INT else None


def _sck_wall(us: int) -> datetime:
    return _SCK_EPOCH + timedelta(microseconds=us)


def _sck_basis(delta: int, producer_us: int) -> ClockBasis:
    if abs(delta) <= WALL_WITHIN_US:
        return "wall"
    return "since_boot" if producer_us < SINCE_BOOT_BEFORE_US else "recorded"


def _sck_stamps_fact(stamps: Mapping[str, str], device_id: str) -> str | None:
    """R4: the entry of the longest ref the device id equals or extends."""
    refs = [r for r in stamps if device_id == r or device_id.startswith(f"{r}{PART_SEPARATOR}")]
    return stamps[max(refs, key=len)] if refs else None


def _sck_stamped_by(fact: str | None, delta: int, basis: ClockBasis) -> StampedBy:
    if fact == "host":
        return "host"
    if fact == "device":
        return "device"
    if fact == "per_packet":
        return "host" if 0 <= delta <= HOST_STAMP_WITHIN_US else "device"
    return "device" if basis == "since_boot" else "unknown"


def _sck_modulus(d: int, tolerance: int, remembered: int | None) -> int | None:
    """R7: the power of two (the remembered one first) `d` lies within `tolerance` of."""
    tried = (remembered, *_SCK_MODULI) if remembered else _SCK_MODULI
    return next((m for m in tried if abs(d - m) <= tolerance), None)


def _sck_seq_fits(seq: int | None, last_seq: int | None, gap: int, step: int | None) -> bool:
    """R7: a wrap's seq advances by 1 to the packets the arrival gap holds, plus two."""
    if seq is None or last_seq is None:
        return True
    advance = seq - last_seq
    return advance >= 1 and (step is None or advance <= gap // max(step, 1) + 2)


def _sck_bounded(value: int | None) -> int | None:
    return value if value is not None and abs(value) <= MAX_SAFE_INT else None


@dataclass
class _SckDevice:
    """One device's clock: its segment, hold, offset, envelope and counters."""

    source: str
    basis: ClockBasis = "wall"
    stamped_by: StampedBy = "unknown"
    state: ClockState = "as_sent"
    moved: bool = False
    hold: list[_SckHeld] = field(default_factory=list)
    offset_us: int | None = None
    #: (arrival second, minimum delta µs), the newest seconds
    envelope: deque[tuple[int, int]] = field(
        default_factory=lambda: deque(maxlen=ENVELOPE_SECONDS + 1)
    )
    refine_mono_ns: int = 0
    unwrap_base: int = 0
    modulus: int | None = None
    last_seq: int | None = None
    last_producer_us: int | None = None
    last_arrival: Arrival = Arrival(0, 0)
    last_step: int | None = None
    last_placed_us: int | None = None
    wraps: int = 0
    resets: int = 0
    packets: int = 0
    #: (arrival mono ns, arrival − placed µs)
    delays: deque[tuple[int, int]] = field(default_factory=lambda: deque(maxlen=DELAY_SAMPLES))
    measured_at_us: int | None = None
    segments: deque[RunClockSegment] = field(
        default_factory=lambda: deque(maxlen=MAX_CLOCK_SEGMENTS)
    )
    #: R17: the session's epoch (its count of host steps) when this segment began
    epoch: int = 0
    #: how an aligned device's offset was set: P3's arrival minimum, or a robot link's (P10)
    method: str = ARRIVAL_METHOD

    def link_start(self, held: _SckHeld, offset_us: int, epoch: int) -> None:
        """P10: a robot link's segment starts on this packet, aligned on the link's offset at
        once (never held): its basis word from the packet's arrival, stamped by the device."""
        delta = held.arrival.wall_us - held.unwrapped
        self.basis = "wall" if abs(delta) <= WALL_WITHIN_US else "recorded"
        self.stamped_by, self.state, self.moved = "device", "aligned", True
        self.offset_us, self.method, self.epoch = offset_us, LINK_OPEN_METHOD, epoch
        self.measured_at_us, self.last_placed_us = held.arrival.wall_us, None
        self.segments.append(RunClockSegment(from_seq=held.packet.seq, offset_us=offset_us))

    def link_follow(self, arrival: Arrival, offset_us: int) -> None:
        """P10: the link's echoes moved its offset: the device follows it from this packet."""
        if offset_us != self.offset_us:
            self.offset_us, self.method, self.measured_at_us = (
                offset_us,
                LINK_ECHO_METHOD,
                arrival.wall_us,
            )

    def start(self, delta: int, producer_us: int, *, moves: bool, fact: str | None) -> None:
        """R3: a segment starts on this packet; the last placed time is kept."""
        self.basis, self.method = _sck_basis(delta, producer_us), ARRIVAL_METHOD
        self.stamped_by = _sck_stamped_by(fact, delta, self.basis)
        self.moved = moves and self.basis != "wall"
        host = self.basis == "wall" and self.stamped_by == "host"
        self.state = "estimating" if self.moved else ("host" if host else "as_sent")
        self.offset_us = self.measured_at_us = self.modulus = None
        self.last_seq = self.last_producer_us = None
        self.unwrap_base = 0
        self.envelope.clear()
        self.delays.clear()  # R14: a segment's delay samples are its own

    def restarted(self, seq: int | None) -> bool:
        """R5."""
        last = self.last_seq
        return seq is not None and last is not None and seq < last and seq < RESTART_SEQ_BELOW

    def out_of_order(self, seq: int | None, producer_us: int) -> bool:
        """R6 (for a moved device, after R5): a `seq` at or below the last one, with a producer
        time no more than `JUMP_US` below the latest one. Further back, it takes R7's path,
        where the seq that went back fits no wrap: an R8 reset (a restart the host missed)."""
        if seq is None or self.last_seq is None or seq > self.last_seq:
            return False
        last_us = self.last_producer_us
        return last_us is None or producer_us >= last_us - JUMP_US

    def restarted_at_step(self, seq: int | None, producer_us: int, arrival: Arrival) -> bool:
        """R5, or for a moved device a far-back fall (a producer time more than `JUMP_US` below
        the latest): with a lower `seq` (the amended R6), or with no `seq` when no counter wrap
        over either gap since its last arrival explains it (S6.1): the monotonic gap (a manual
        or NTP step distorts the axis gap) or the axis gap (a suspend, which the monotonic clock
        does not count; the axis re-anchors to the wall). Moves nothing: the producer restarted
        as the host stepped."""
        if self.restarted(seq):
            return True
        last_seq, last_us = self.last_seq, self.last_producer_us
        if not self.moved or last_us is None or producer_us >= last_us - JUMP_US:
            return False
        if seq is not None and last_seq is not None:
            return seq <= last_seq
        last = self.last_arrival
        gaps = ((arrival.mono_ns - last.mono_ns) // 1000, arrival.wall_us - last.wall_us)
        return all(self.wrap_modulus(producer_us, gap, last_us) is None for gap in gaps)

    def restep_wall(self, epoch: int) -> None:
        """R17 for a wall basis: basis, state and who stamps stay; the delay restarts at the
        next packet (S4.2: the one the step is first seen on takes no sample)."""
        self.epoch = epoch
        self.envelope.clear()
        self.delays.clear()

    def wrap_modulus(self, producer_us: int, gap: int, last_us: int) -> int | None:
        """R7's modulus for a fall from `last_us` to `producer_us` over `gap` µs of arrival."""
        tolerance = WRAP_TOLERANCE_US + (self.jitter_us() or 0)
        return _sck_modulus(last_us + gap - producer_us, tolerance, self.modulus)

    def wrap(self, seq: int | None, producer_us: int, arrival: Arrival, last_us: int) -> bool:
        """R7: True when a counter wrap explains a producer time below the last one."""
        gap = arrival.wall_us - self.last_arrival.wall_us
        if not _sck_seq_fits(seq, self.last_seq, gap, self.last_step):
            return False
        modulus = self.wrap_modulus(producer_us, gap, last_us)
        if modulus is None or producer_us + self.unwrap_base + modulus > MAX_SAFE_INT:
            return False
        self.unwrap_base += modulus
        self.modulus = modulus
        self.wraps += 1
        return True

    def bookkeep(self, seq: int | None, producer_us: int, arrival: Arrival, *, late: bool) -> None:
        """R13; an out-of-order packet keeps the larger seq and producer time (R6)."""
        self.packets += 1
        self.last_arrival = arrival
        last_us = self.last_producer_us
        if late and last_us is not None:
            self.last_seq = max(seq or 0, self.last_seq or 0)
            self.last_producer_us = max(producer_us, last_us)
            return
        if last_us is not None and producer_us > last_us:
            self.last_step = producer_us - last_us
        self.last_seq = seq if seq is not None else self.last_seq
        self.last_producer_us = producer_us

    def lower(self, mono_ns: int, delta: int) -> None:
        """The packet's delta lowers its second's envelope bucket."""
        second = mono_ns // _SCK_NS_PER_S
        if self.envelope and self.envelope[-1][0] >= second:
            newest, low = self.envelope[-1]
            self.envelope[-1] = (newest, min(low, delta))
        else:
            self.envelope.append((second, delta))

    def minima(self) -> list[int]:
        """The per-second minima of the last `ENVELOPE_SECONDS` seconds (the newest one's)."""
        if not self.envelope:
            return []
        since = self.envelope[-1][0] - ENVELOPE_SECONDS
        return [low for second, low in self.envelope if second >= since]

    def jitter_us(self) -> int | None:
        minima = self.minima()
        return max(minima) - min(minima) if len(minima) >= 2 else None

    def settle(self, arrival: Arrival) -> list[ClockedPacket]:
        """R9: the offset from the held packets; every held packet placed, in arrival order."""
        held, self.hold = self.hold, []
        offset_us = min(h.arrival.wall_us - h.unwrapped for h in held)
        for h in held:
            self.lower(h.arrival.mono_ns, h.arrival.wall_us - h.unwrapped)
        self.offset_us, self.state = offset_us, "aligned"
        self.measured_at_us, self.refine_mono_ns = arrival.wall_us, arrival.mono_ns
        self.segments.append(RunClockSegment(from_seq=held[0].packet.seq, offset_us=offset_us))
        return [self.place(h, offset_us) for h in held]

    def refine(self, arrival: Arrival, offset_us: int, delta: int) -> int:
        """R11: the offset moves toward the envelope's minimum by at most the slew."""
        self.lower(arrival.mono_ns, delta)
        step = (arrival.mono_ns - self.refine_mono_ns) // _SCK_SLEW_NS
        if step <= 0:  # under a µs of slew yet: the time passed keeps counting
            return offset_us
        self.refine_mono_ns = arrival.mono_ns
        move = max(-step, min(step, min(self.minima()) - offset_us))
        if move:
            self.offset_us = offset_us = offset_us + move
            self.measured_at_us = arrival.wall_us
        return offset_us

    def place(self, held: _SckHeld, offset_us: int) -> ClockedPacket:
        """R10: placed = min(unwrapped + offset, arrival), then after the last placed."""
        placed = min(held.unwrapped + offset_us, held.arrival.wall_us)
        if self.last_placed_us is not None:
            placed = max(placed, self.last_placed_us + 1)
        self.last_placed_us = placed
        self.delays.append((held.arrival.mono_ns, held.arrival.wall_us - placed))
        offset = _sck_wall(placed) - held.packet.timestamp
        return ClockedPacket(held.packet, held.arrival, offset, held.restart)

    def note_unmoved(self, arrival: Arrival, producer_us: int) -> None:
        """R12: a wall basis takes a delay sample and its envelope bucket. S5.7: in state `host`
        the axis and the host's wall agree within `AXIS_STEP_US`, so a packet further off its
        arrival, either way, carries a stale stamp (one stamped before a host step) and takes
        no sample."""
        if self.basis != "wall":
            return
        delta = arrival.wall_us - producer_us
        if self.state == "host" and abs(delta) > AXIS_STEP_US:
            return
        self.delays.append((arrival.mono_ns, delta))
        self.lower(arrival.mono_ns, delta)

    def aligned(self) -> bool:
        return self.state == "aligned" and self.offset_us is not None

    def offset_out(self) -> int | None:
        """R15: the settled offset, 0 for a wall basis, else None."""
        if self.aligned():
            return _sck_bounded(self.offset_us)
        return 0 if self.basis == "wall" else None

    def delay_ms(self) -> float | None:
        """R14: the median delay of the last `ENVELOPE_SECONDS` seconds, in ms; None while
        `estimating` (a held segment has placed nothing; the samples are an older segment's)."""
        if self.state == "estimating" or not self.delays:
            return None
        since = self.delays[-1][0] - _SCK_WINDOW_NS
        recent = [delay for mono_ns, delay in self.delays if mono_ns >= since]
        return round(statistics.median(recent) / 1000, 3)

    def clock(self) -> SessionLinkClock:
        """1.1's link clock."""
        offset_us, jitter_us = self.offset_out(), self.jitter_us()
        measured = self.measured_at_us if self.aligned() else None
        return SessionLinkClock(
            state=self.state,
            basis=self.basis,
            stamped_by=self.stamped_by,
            offset_ms=None if offset_us is None else offset_us / 1000,
            jitter_ms=None if jitter_us is None else jitter_us / 1000,
            method=self.method if self.aligned() else None,
            measured_at=None if measured is None else _sck_wall(measured),
        )

    def run_row(self, device_id: str) -> RunClock:
        """R15."""
        return RunClock(
            source=self.source,
            device_id=device_id,
            basis=self.basis,
            stamped_by=self.stamped_by,
            method=self.method if self.aligned() else None,
            offset_us=self.offset_out(),
            jitter_us=_sck_bounded(self.jitter_us()),
            modulus_us=self.modulus,
            wraps=self.wraps,
            resets=self.resets,
            segments=list(self.segments),
        )


def _sck_count_reset(device: _SckDevice, device_id: str) -> None:
    """R8's count and log line (info the first time, debug after)."""
    device.resets += 1
    log = logger.info if device.resets == 1 else logger.debug
    log("session clock reset: device=%.64r resets=%d", device_id, device.resets)


class SessionClocks:
    """A session's clock (implements `LinkClockSource`). `moves`: False for a sim session,
    whose packets are never placed; `stamps`: device ref -> who stamps that driver's data.
    A robot link's offsets are followed through `follow_links` (P10; nothing is seeded)."""

    def __init__(
        self, clock: ArrivalClock, *, moves: bool, stamps: Mapping[str, str] | None = None
    ) -> None:
        self._clock = clock
        self._offsets: Callable[[], Mapping[str, int]] | None = None
        self._wall_anchor_us = clock.wall_ns() // 1000
        self._mono_anchor_ns = clock.mono_ns()
        self._moves = moves
        self._stamps: Mapping[str, str] = dict(stamps or {})
        self._devices: dict[str, _SckDevice] = {}
        #: the devices with an open hold, in the order their holds opened (R9)
        self._holding: dict[str, _SckDevice] = {}
        self._held = 0
        self._steps = 0  # R17: the host steps seen; the current epoch
        self._bound_warned = False

    def arrival(self) -> Arrival:
        """R17: the monotonic clock, then the wall clock, at every call. A wall reading more
        than `AXIS_STEP_US` off the axis, either way, re-anchors the axis on this reading."""
        mono_ns = self._clock.mono_ns()
        wall_us = self._clock.wall_ns() // 1000
        axis_us = self._wall_anchor_us + (mono_ns - self._mono_anchor_ns) // 1000
        if abs(wall_us - axis_us) > AXIS_STEP_US:
            self._wall_anchor_us, self._mono_anchor_ns = wall_us, mono_ns
            self._steps += 1
            log = logger.info if self._steps == 1 else logger.debug
            log("session clock re-anchored: step_us=%d steps=%d", wall_us - axis_us, self._steps)
            axis_us = wall_us
        return Arrival(axis_us, mono_ns)

    def add_stamps(self, stamps: Mapping[str, str]) -> None:
        """A widened session's device refs (LM2, LM5), read as the start reads them: a ref not
        held yet is added, up to `MAX_STAMPS` in all; a held ref keeps its entry. A device whose
        segment began keeps its `stamped_by` until its next segment."""
        fresh = [(ref, word) for ref, word in stamps.items() if ref not in self._stamps]
        room = max(MAX_STAMPS - len(self._stamps), 0)
        self._stamps = {**self._stamps, **dict(fresh[:room])}

    def follow_links(self, offsets: Callable[[], Mapping[str, int]]) -> None:
        """P10: a live view of each robot link's offset by its source ref (host minus robot,
        µs), read at every packet of a real session's device of that source: such a device is
        placed with it (`_linked`), never held. Measured by the link, never seeded."""
        self._offsets = offsets

    def mono_s(self) -> float:
        return self._clock.mono_ns() / 1e9

    @property
    def devices_kept(self) -> int:
        return len(self._devices)

    def held(self) -> int:
        return self._held

    def drop_held(self) -> int:
        dropped = self._held
        for device in self._devices.values():
            device.hold = []
        self._holding.clear()
        self._held = 0
        return dropped

    def place(
        self, packet: TelemetryPacket, arrival: Arrival, *, source: str
    ) -> list[ClockedPacket]:
        """The placed items, in order: first every other device of the same `source` (one
        brain's pump) whose hold this arrival finds `SETTLE_MAX_US` old on the monotonic clock
        (R9, in the order their holds opened), then this packet's own (`[]` while its device
        holds). No timer: a source that stops while held, alone on its brain, keeps its held
        packets until its next packet or the session's end."""
        due = self._settle_due(packet.device_id, source, arrival) if self._holding else []
        return due + self._place(packet, arrival, source)

    def _place(self, packet: TelemetryPacket, arrival: Arrival, source: str) -> list[ClockedPacket]:
        linked = self._link_offset(source)
        if linked is not None:
            return self._place_linked(packet, arrival, source, linked)
        producer_us = _sck_producer_us(packet)
        device = None if producer_us is None else self._device(packet.device_id, source)
        if device is None or producer_us is None:
            return [ClockedPacket(packet, arrival, None)]
        if device.packets == 0:
            return self._open(device, packet, arrival, producer_us, restart=False)
        epoch = self._epoch_of(arrival)
        restepped = device.epoch < epoch
        if restepped:
            if device.basis != "wall":
                return self._restep(device, packet, arrival, producer_us)
            device.restep_wall(epoch)
        if device.restarted(packet.seq):
            return self._reset(device, packet, arrival, producer_us)
        if not device.moved:
            if not restepped:  # S4.2: it may carry a time stamped before the step: no sample
                device.note_unmoved(arrival, producer_us)
            device.bookkeep(packet.seq, producer_us, arrival, late=False)
            return [ClockedPacket(packet, arrival, None)]
        return self._moved(device, packet, arrival, producer_us)

    def facts(self, device_ids: Sequence[str]) -> LinkClockFacts | None:
        """R14: the busiest tracked device's clock and delay; resets and wraps summed."""
        tracked = [(i, self._devices[i]) for i in dict.fromkeys(device_ids) if i in self._devices]
        if not tracked:
            return None
        _, busiest = min(tracked, key=lambda pair: (-pair[1].packets, pair[0]))
        return LinkClockFacts(
            clock=busiest.clock(),
            delay_ms=busiest.delay_ms(),
            resets=sum(device.resets for _, device in tracked),
            wraps=sum(device.wraps for _, device in tracked),
        )

    def run_rows(self) -> list[RunClock]:
        return [device.run_row(i) for i, device in sorted(self._devices.items())]

    def _device(self, device_id: str, source: str) -> _SckDevice | None:
        """R2: a new device past `MAX_CLOCK_DEVICES` keeps no state."""
        device = self._devices.get(device_id)
        if device is not None or len(self._devices) < MAX_CLOCK_DEVICES:
            fresh = _SckDevice(source=source[:_SCK_SOURCE_CHARS])
            return device or self._devices.setdefault(device_id, fresh)
        if not self._bound_warned:
            self._bound_warned = True
            logger.warning("session clock device bound reached: kept=%d", MAX_CLOCK_DEVICES)
        return None

    def _link_offset(self, source: str) -> int | None:
        """The offset of a robot link `source` names, in a real session; else None."""
        if not self._moves or self._offsets is None:
            return None
        return self._offsets().get(source)

    def _place_linked(
        self, packet: TelemetryPacket, arrival: Arrival, source: str, offset_us: int
    ) -> list[ClockedPacket]:
        """P10: a robot link's packet. One whose time is out of range is stored as sent; one of
        a device past `MAX_CLOCK_DEVICES` is still placed on the offset (capped at its arrival),
        with no state; any other through its device (`_linked`)."""
        producer_us = _sck_producer_us(packet)
        device = None if producer_us is None else self._device(packet.device_id, source)
        if producer_us is None:
            return [ClockedPacket(packet, arrival, None)]
        held = _SckHeld(packet, arrival, producer_us, False)
        if device is None:
            placed = _sck_wall(min(producer_us + offset_us, arrival.wall_us))
            return [ClockedPacket(packet, arrival, placed - packet.timestamp)]
        return self._linked(device, held, offset_us)

    def _linked(self, device: _SckDevice, held: _SckHeld, offset_us: int) -> list[ClockedPacket]:
        """P10: a robot link's packet, placed with the link's offset at once (R10: never after
        its arrival, after its device's previous one). An open hold (the device was seen before
        its link's offset) settles first; a host step (R17) or a device of P3's path starts a
        new segment on this packet. The link drops late packets before the session (1.8)."""
        released = self._settle(device, held.arrival) if device.hold else []
        epoch = self._epoch_of(held.arrival)
        if device.method not in _SCK_LINK_METHODS or device.epoch < epoch:
            device.link_start(held, offset_us, epoch)
        device.bookkeep(held.packet.seq, held.unwrapped, held.arrival, late=False)
        device.link_follow(held.arrival, offset_us)
        return [*released, device.place(held, offset_us)]

    def _open(
        self,
        device: _SckDevice,
        packet: TelemetryPacket,
        arrival: Arrival,
        producer_us: int,
        *,
        restart: bool,
    ) -> list[ClockedPacket]:
        """R3 on this packet, then hold it (moved) or return it as sent."""
        fact = _sck_stamps_fact(self._stamps, packet.device_id)
        device.start(arrival.wall_us - producer_us, producer_us, moves=self._moves, fact=fact)
        device.epoch = self._epoch_of(arrival)
        device.bookkeep(packet.seq, producer_us, arrival, late=False)
        if device.moved:
            return self._hold(device, _SckHeld(packet, arrival, producer_us, restart))
        device.note_unmoved(arrival, producer_us)
        return [ClockedPacket(packet, arrival, None, restart)]

    def _reset(
        self, device: _SckDevice, packet: TelemetryPacket, arrival: Arrival, producer_us: int
    ) -> list[ClockedPacket]:
        """R8: an open hold settles first; then a new segment starts on this packet."""
        released = self._settle(device, arrival) if device.hold else []
        _sck_count_reset(device, packet.device_id)
        return released + self._open(device, packet, arrival, producer_us, restart=True)

    def _epoch_of(self, arrival: Arrival) -> int:
        """R17: the epoch an arrival was stamped in. One stamped before the latest re-anchor
        (another link's arrival re-anchored while this packet was admitted) is of the one
        before."""
        if arrival.mono_ns >= self._mono_anchor_ns:
            return self._steps
        return max(self._steps - 1, 0)

    def _restep(
        self, device: _SckDevice, packet: TelemetryPacket, arrival: Arrival, producer_us: int
    ) -> list[ClockedPacket]:
        """R17 for a basis that is not `wall`: the device's segment began before a host step.
        Whether the producer restarted is decided first, from the old seq state (S3.1). An open
        hold settles on the old axis; the last placed time is cleared (a step back must not pin
        the device to it); then a new segment starts on this packet. A step alone is no reset;
        a restart seen at this packet is one (`resets`, `restart` True)."""
        restart = device.restarted_at_step(packet.seq, producer_us, arrival)
        released = self._settle(device, arrival) if device.hold else []
        device.last_placed_us = None
        if restart:
            _sck_count_reset(device, packet.device_id)
        return released + self._open(device, packet, arrival, producer_us, restart=restart)

    def _settle_due(self, device_id: str, source: str, arrival: Arrival) -> list[ClockedPacket]:
        """R9: every other device of this `source` (S3.3: one brain's pump releases only its
        own holds) whose hold's first packet arrived `SETTLE_MAX_US` or more before this
        arrival on the monotonic clock settles, in the order of their first held arrival."""
        source = source[:_SCK_SOURCE_CHARS]
        due = sorted(
            (held.hold[0].arrival.mono_ns, i)
            for i, held in self._holding.items()
            if i != device_id
            and held.source == source
            and arrival.mono_ns - held.hold[0].arrival.mono_ns >= _SCK_SETTLE_MAX_NS
        )
        return [item for _, i in due for item in self._settle(self._devices[i], arrival)]

    def _moved(
        self, device: _SckDevice, packet: TelemetryPacket, arrival: Arrival, producer_us: int
    ) -> list[ClockedPacket]:
        """R6, R7 and R11 for a moved device's packet after its first."""
        late = device.out_of_order(packet.seq, producer_us)
        last_us = device.last_producer_us
        if not late and last_us is not None and producer_us < last_us:
            if not device.wrap(packet.seq, producer_us, arrival, last_us):
                return self._reset(device, packet, arrival, producer_us)
        unwrapped = producer_us + device.unwrap_base
        offset_us = device.offset_us
        if device.aligned() and offset_us is not None:
            if unwrapped + offset_us > arrival.wall_us + JUMP_US:
                return self._reset(device, packet, arrival, producer_us)
            device.bookkeep(packet.seq, producer_us, arrival, late=late)
            offset_us = device.refine(arrival, offset_us, arrival.wall_us - unwrapped)
            return [device.place(_SckHeld(packet, arrival, unwrapped, False), offset_us)]
        device.bookkeep(packet.seq, producer_us, arrival, late=late)
        return self._hold(device, _SckHeld(packet, arrival, unwrapped, False))

    def _hold(self, device: _SckDevice, held: _SckHeld) -> list[ClockedPacket]:
        """R9: hold the packet; settle when the hold is long, wide or full enough."""
        device.hold.append(held)
        self._holding.setdefault(held.packet.device_id, device)
        self._held += 1
        count = len(device.hold)
        span_ns = held.arrival.mono_ns - device.hold[0].arrival.mono_ns  # S3.4: never the axis
        settles = (
            (count >= SETTLE_PACKETS and span_ns >= _SCK_SETTLE_MIN_NS)
            or span_ns >= _SCK_SETTLE_MAX_NS
            or count >= SETTLE_MAX_PACKETS
            or self._held >= SESSION_HELD_MAX
        )
        return self._settle(device, held.arrival) if settles else []

    def _settle(self, device: _SckDevice, arrival: Arrival) -> list[ClockedPacket]:
        self._held -= len(device.hold)
        self._holding.pop(device.hold[0].packet.device_id, None)
        return device.settle(arrival)
