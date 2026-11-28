"""SOLUSDEV-330 P3: the session clock's frozen types (P3 spec section 1.2).

One session puts every source on one time axis: a host-stamped wall source keeps its times, a
since-boot or recorded source is held until its offset settles and then placed (rules R1 to R15
of section 1.5, `session_clock.py`). These are the thresholds those rules use, the arrival an
estimator reads, what it hands the session tap and what the link rows read back. Pure types: no
I/O, and no import of the session manager (`sessions.py`).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final, Literal, NamedTuple, Protocol

from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.session_link_types import SessionLinkClock

# thresholds (µs unless said); every one is used by rule number in section 1.5
WALL_WITHIN_US: Final = 5_000_000
SINCE_BOOT_BEFORE_US: Final = 978_307_200_000_000  # 2001-01-01T00:00:00Z
HOST_STAMP_WITHIN_US: Final = 50_000
SETTLE_PACKETS: Final = 8
SETTLE_MIN_US: Final = 500_000
SETTLE_MAX_US: Final = 2_000_000
SETTLE_MAX_PACKETS: Final = 256
SESSION_HELD_MAX: Final = 1024
ENVELOPE_SECONDS: Final = 10
SLEW_DIVISOR: Final = 100  # the offset moves at most 1/100 of the arrival time passed
JUMP_US: Final = 1_000_000
#: R17: a wall reading this far off the axis, either way, is a host step (a suspend, which the
#: monotonic clock does not count, a manual change or an NTP step); the axis re-anchors on it
AXIS_STEP_US: Final = 1_000_000
WRAP_MIN_BITS: Final = 20
WRAP_MAX_BITS: Final = 40  # 2^40 µs ≈ 12.7 days; keeps every count a safe JavaScript integer
WRAP_TOLERANCE_US: Final = 50_000
RESTART_SEQ_BELOW: Final = 16
MAX_CLOCK_DEVICES: Final = 256  # = MAX_LINK_DEVICE_IDS
DELAY_SAMPLES: Final = 256
ARRIVAL_METHOD: Final = "arrival_min"
DriverStampsFact = Literal["host", "device", "per_packet", "unknown"]

_UNIX_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)


class Arrival(NamedTuple):
    """When a packet arrived. `wall_us` is on the session's axis: the wall anchor plus the
    monotonic time passed since the monotonic anchor; both anchors move to the reading at a
    host step (R17), so the axis is the wall clock advanced by the monotonic clock between
    host steps."""

    wall_us: int
    mono_ns: int

    @property
    def wall(self) -> datetime:
        """The arrival as an aware UTC instant, exact to the µs."""
        return _UNIX_EPOCH + timedelta(microseconds=self.wall_us)

    @property
    def mono_s(self) -> float:
        return self.mono_ns / 1e9


@dataclass(frozen=True)
class ArrivalClock:
    """The two clocks a session reads its arrivals from, both at every arrival (R17); tests
    inject their own. A test's wall clock runs on with its monotonic clock, or it reads as a
    host step."""

    wall_ns: Callable[[], int] = time.time_ns
    mono_ns: Callable[[], int] = time.monotonic_ns


@dataclass(frozen=True)
class ClockedPacket:
    """What the session clock hands the tap, in order. `offset`: None to store the packet as
    sent, else the placed time minus `packet.timestamp`; `restart`: its device's producer
    restarted here (rule R8)."""

    packet: TelemetryPacket
    arrival: Arrival
    offset: timedelta | None
    restart: bool = False


@dataclass(frozen=True)
class LinkClockFacts:
    """What a link row reads from the session's clock (rule R14)."""

    clock: SessionLinkClock | None
    delay_ms: float | None
    resets: int
    wraps: int


class LinkClockSource(Protocol):
    """Anything that answers a link row's clock facts for the device ids behind it."""

    def facts(self, device_ids: Sequence[str]) -> LinkClockFacts | None: ...
