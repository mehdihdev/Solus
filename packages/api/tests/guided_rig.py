"""Test rig for the guided runtime (P7-T6): a scripted bus handle, callbacks and a fake clock.

Read-only for later tasks. FakeHandle implements the BusHandle wire shapes of
livebench/hardware/bus_ops.py without any vendor code.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from livebench.hardware.bus_ops import BusRefused, BusUncertain

NAMES = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
TABLE = [{"name": n, "id": i + 1, "model": 777} for i, n in enumerate(NAMES)]


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class FakeHandle:
    """`responders` is what answers on the bus now; `scripted` is what answers after each write."""

    def __init__(self, device_ref: str = "dev-1") -> None:
        self.device_ref = device_ref
        self.responders: list[int] = [1]
        self.scripted: list[list[int]] = []
        self.torque_off = True
        self.moved = True
        self.calls: list[tuple[Any, ...]] = []
        self.closes = 0
        self.write_error: Exception | None = None
        self.write_delay = 0.0
        self.check_error: Exception | None = None
        self._lock = threading.Lock()

    def writes(self) -> list[tuple[Any, ...]]:
        return [c for c in self.calls if c[0] == "write"]

    def rules(self) -> dict[str, dict[str, object]]:
        return {}

    def check(self, name: str, params: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.calls.append(("check", name))
            if self.check_error is not None:
                raise self.check_error
            ids = list(self.responders)
            if name == "exactly_one_responder":
                ok = len(ids) == 1
                line = f"1 motor answers at ID {ids[0]}." if ok else f"{len(ids)} motors answered."
            elif name == "responders_equal":
                ok = sorted(ids) == sorted(params["expected"])
                line = f"{len(ids)} of {len(params['expected'])} motors answer."
            elif name == "torque_is_off":
                ok, line = self.torque_off, "Torque is off." if self.torque_off else "Torque is on."
            else:
                ok, line = self.moved, "Every joint moved." if self.moved else "Move each joint."
            responders = [{"id": i, "model": 777, "label": None} for i in ids]
            return {"ok": ok, "line": line, "done": int(ok), "total": 1, "responders": responders}

    def record(self, kind: str, ids: Any) -> dict[str, object]:
        with self._lock:
            self.calls.append(("record", kind, tuple(ids)))
            return {"kind": kind}

    def write(self, servo_id: int | None, field: str, value: int) -> dict[str, Any]:
        with self._lock:
            self.calls.append(("write", servo_id, field, value))
            if self.write_delay:
                time.sleep(self.write_delay)
            if self.write_error is not None:
                raise self.write_error
            if self.scripted:
                self.responders = self.scripted.pop(0)
            return {
                "id": servo_id or 0, "field": field, "before": 1, "after": value,
                "verified": True, "skipped": False, "reply": "clean", "steps": [],
            }  # fmt: skip

    def calibration(self) -> dict[str, Any]:
        self.calls.append(("calibration",))
        return {"1": {"homing_offset": 1, "range_min": 2, "range_max": 3, "full_turn": 4095}}

    def apply_calibration(self, servo_id: int, values: Any) -> dict[str, Any]:
        raise AssertionError("the runtime never applies calibration")

    def close(self) -> None:
        self.calls.append(("close",))
        self.closes += 1


def bus_refused(words: str = "No.") -> BusRefused:
    return BusRefused("zero_responders", words)


def bus_uncertain(words: str = "ID 6 may have landed.") -> BusUncertain:
    return BusUncertain(words, ("ID 6",))


class FakeCallbacks:
    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.parks: list[int] = []
        self.ends: list[tuple[str, str | None]] = []
        self.wanted = True

    async def park(self, op: Any, index: int) -> tuple[str, datetime]:
        self.parks.append(index)
        return f"conf-{index}", self.clock() + timedelta(minutes=30)

    async def on_end(self, op: Any, reason: str, detail: str | None) -> None:
        self.ends.append((reason, detail))

    async def still_wanted(self, op: Any) -> bool:
        return self.wanted
