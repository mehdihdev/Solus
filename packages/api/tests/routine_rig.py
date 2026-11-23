"""Test rig for the routine registry (P8-T6): a scripted running motion and callbacks. DB-free.

FakeRoutineHandle satisfies solus_api.hardware.routines.RunningMotion (the shape of
livebench.hardware.motion.MotionStatusWire); FakeCallbacks satisfies RoutineCallbacks.
Reused by the T7, T9 and T12 tests.
"""

from __future__ import annotations

import threading
from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Any

from guided_rig import FakeClock


class FakeRoutineHandle:
    """`status_error` makes status() raise; `finish(reason)` ends the motion by itself."""

    def __init__(self, *, total_s: float = 4.0, state: str = "moving") -> None:
        self.total_s = total_s
        self.state = state
        self.reason: str | None = None
        self.elapsed_s = 0.0
        self.status_error: Exception | None = None
        self.stops: list[str] = []
        self.joins = 0
        self._lock = threading.Lock()

    def finish(self, reason: str) -> None:
        with self._lock:
            self.state, self.reason = "ended", reason

    def status(self) -> dict[str, Any]:
        with self._lock:
            if self.status_error is not None:
                raise self.status_error
            return {
                "state": self.state, "reason": self.reason, "elapsed_s": self.elapsed_s,
                "total_s": self.total_s, "line": "x", "positions": {},
            }  # fmt: skip

    def stop(self, reason: str) -> None:
        with self._lock:
            self.stops.append(reason)
            if self.state != "ended":
                self.state, self.reason = "ended", reason

    def join(self, timeout: float | None = None) -> None:
        with self._lock:
            self.joins += 1


class FakeCallbacks:
    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.parks: list[str] = []
        self.ends: list[tuple[str, str | None]] = []
        self.wanted = True
        self.severe = True
        self.runs = 0
        self.park_error: Exception | None = None

    async def park(self, op: Any) -> tuple[str, datetime]:
        if self.park_error is not None:
            raise self.park_error
        self.parks.append(op.id)
        return f"conf-{len(self.parks)}", self.clock() + timedelta(minutes=30)

    async def on_end(self, op: Any, reason: str, detail: str | None) -> None:
        self.ends.append((reason, detail))

    async def still_wanted(self, op: Any) -> bool:
        return self.wanted

    async def is_severe(self, op: Any, ids: Collection[Any]) -> bool:
        return self.severe

    async def active_runs(self, project_id: Any, run_id: str) -> int:
        return self.runs
