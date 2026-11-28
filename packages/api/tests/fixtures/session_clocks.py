"""SOLUSDEV-330 P3-10: arrival clocks for tests (P3 spec section 1.13).

From P3 a real session places every device whose first packet is more than 5 s from its
arrival, and holds it first. A test that dates its packets on a fixed day gives its session
manager an arrival clock that agrees with those dates. The wall clock of each runs on with its
monotonic clock, as a host's does: a wall clock pinned while the monotonic one moves would read
as a host step, and the session would re-anchor its axis (rule R17).

- `fixed_arrival_clock(at)`: the wall clock reads `at` when the fixture is made and runs on with
  the real monotonic clock, so a session's arrivals read `at` plus the time since the fixture;
- `FrameArrivalClock(wall_at)`: a monotonic clock the test moves (`move_to(seconds)`) and a wall
  clock that reads `wall_at` plus where the test moved it, so each arrival is `wall_at` plus the
  frame time; `step(seconds)` moves the wall alone (a host suspend or a clock change).
"""

from __future__ import annotations

import time
from datetime import UTC, datetime

from solus_api.livebench.session_clock_types import ArrivalClock

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_NS_PER_S = 1_000_000_000


def _epoch_ns(at: datetime) -> int:
    """The exact ns from 1970 to an aware instant (integer arithmetic, no float)."""
    delta = at - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * _NS_PER_S + delta.microseconds * 1000


def fixed_arrival_clock(at: datetime) -> ArrivalClock:
    """The wall clock at `at` now, running on with the real monotonic clock."""
    wall_ns, mono0_ns = _epoch_ns(at), time.monotonic_ns()
    return ArrivalClock(
        wall_ns=lambda: wall_ns + time.monotonic_ns() - mono0_ns, mono_ns=time.monotonic_ns
    )


class FrameArrivalClock:
    """A monotonic clock that reads where the test moved it (0 s until it moves); the wall
    clock reads `wall_at` plus that, plus every `step`."""

    def __init__(self, wall_at: datetime) -> None:
        self._wall_ns = _epoch_ns(wall_at)
        self._mono_ns = 0
        self.clock = ArrivalClock(
            wall_ns=lambda: self._wall_ns + self._mono_ns, mono_ns=lambda: self._mono_ns
        )

    def move_to(self, seconds: float) -> None:
        """The monotonic clock reads `seconds` from now on (it may move back: a test's call)."""
        self._mono_ns = round(seconds * _NS_PER_S)

    def step(self, seconds: float) -> None:
        """The wall clock steps by `seconds`, the monotonic clock stands: a host suspend (the
        monotonic clock does not count it) or a clock change."""
        self._wall_ns += round(seconds * _NS_PER_S)
