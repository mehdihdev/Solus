"""The routine driver loop (SOLUSDEV-326 P8-T3): a thread that walks a plan at 10 Hz.

Vendor-free: it speaks only `MotionOps`. Each tick it checks every stop condition it can see, then
writes one goal per joint, at most one tick of capped speed from the last and always inside the
plan joint's bounds. Speed: a jog or sweep asked above the cap is slowed to it by the planner, a
trajectory segment above it is refused; the runner only follows the planned speed (its absolute
value) and never exceeds it. Every goal is read back by the ops; a write is never retried. One
runner per ops at a time (`claim_motion`). A stop ends in a hold (the latest present reading as the
goal, torque left on), except when the port is closed or the session ended: then nothing is written.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Protocol

from livebench.hardware.motion import MotionOps, MotionState, MotionStatusWire, claim_motion
from livebench.hardware.motion_plan import PlannedRoutine, setpoints
from livebench.recognition.active import (
    GAP_S,
    START_DRIFT_FRACTION,
    TICK_S,
    TRACKING_FRACTION,
    TRACKING_S,
)

logger = logging.getLogger(__name__)

#: A routine that has run this long past its duration is ended, whatever else is going on.
HARD_CAP_EXTRA_S: Final = 10.0
#: Servo acceleration set before motion: an authored knob, unverified on a real servo until P10.
PREPARE_ACCELERATION: Final = 20
#: Goal-speed register headroom over the fastest planned joint (the loop's slew is the real limit).
_SPEED_HEADROOM: Final = 1.5
#: Reasons after which nothing is written: the port is not ours, or prepare did not verify.
_NO_WRITE: Final = frozenset({"session_ended", "prepare_failed"})
#: With `late_checks` (a routine behind a robot computer), a tick or a goal this late: slow_link.
LATE_TICK_S: Final = 0.25
STALL_S: Final = 0.5  # no hold after an ops call longer than this, whatever the reason
NO_HOLD_NOTE: Final = "No hold was written: the link stalled."
_R20: Final = "{} moved while Solus prepared it, so Solus wrote nothing more to it. Nothing moved."

__all__ = ["GAP_S", "TICK_S", "Clock", "RoutineOutcome", "RoutineRunner"]


class Clock(Protocol):
    def now(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class _MonotonicClock:
    def now(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


@dataclass(frozen=True)
class RoutineOutcome:
    """How a routine ended. `held_verified` is None when no hold was attempted."""

    reason: str
    elapsed_s: float
    torque_verified: bool
    held_verified: bool | None
    hold_note: str | None = None


class RoutineRunner:
    """One routine on one open `MotionOps`. `start()` runs it on a thread; `run()` blocks."""

    def __init__(self, ops: MotionOps, planned: PlannedRoutine, clock: Clock | None = None, *,
                 late_checks: bool = False) -> None:  # fmt: skip
        self._ops, self._planned = ops, planned
        self._late_checks, self._stalled = late_checks, False  # stalled: the last call > STALL_S
        self._moved: int | None = None  # D3(i): the first joint prepare could not verify
        self._clock: Clock = clock or _MonotonicClock()
        self._lock = threading.Lock()
        self._stop_reason: str | None = None
        self._state: MotionState = "preparing"
        self._reason: str | None = None
        self._elapsed = 0.0
        self._positions: dict[str, float] = {}
        self._torque_verified = False
        self._seen: dict[str, float] = {}
        self._last: dict[str, float] = {}  # part -> the goal last written, in joint units
        self._off_since: float | None = None
        self._thread: threading.Thread | None = None
        self._release: Callable[[], None] | None = None
        self.outcome: RoutineOutcome | None = None

    # -- public -----------------------------------------------------------------------------

    def _claim(self) -> None:
        """Take the one-runner-per-ops claim (BusRefused when taken); idempotent."""
        if self._release is None:
            self._release = claim_motion(self._ops)

    def start(self) -> None:
        self._claim()
        self._thread = threading.Thread(target=self.run, name="routine-runner", daemon=True)
        try:
            self._thread.start()
        except BaseException:
            if self._release is not None:
                self._release()
                self._release = None
            raise

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def stop(self, reason: str = "stopped") -> None:
        """Ask the loop to end at its next tick. Idempotent: the first reason wins."""
        with self._lock:
            if self._stop_reason is None and self._state != "ended":
                self._stop_reason = reason

    def status(self) -> MotionStatusWire:
        with self._lock:
            total = self._planned.plan.duration_s
            return {
                "state": self._state,
                "reason": self._reason,
                "elapsed_s": self._elapsed,
                "total_s": total,
                "line": f"Moving: {self._elapsed:.1f} s of {total:g} s",
                "positions": dict(self._positions),
            }

    def run(self) -> None:
        self._claim()
        try:
            self._run()
        finally:
            if self._release is not None:
                self._release()

    def _run(self) -> None:
        try:
            reason = self._drive(self._clock.now())
        except Exception:
            logger.exception("routine loop failed")
            reason = "uncertain"
        held, note = self._ending(reason)
        with self._lock:
            self._state, self._reason = "ended", reason
            elapsed = self._elapsed
        self.outcome = RoutineOutcome(reason, elapsed, self._torque_verified, held, note)

    def _ending(self, reason: str) -> tuple[bool | None, str | None]:
        """The hold, or none: after prepare (R20 names the joint that moved), on a closed
        port, or when the last goal or prepare call took longer than STALL_S."""
        if self._moved is not None:
            named = {self._planned.servo_ids[j.part_id]: j.label for j in self._planned.plan.joints}
            return None, _R20.format(named[self._moved])
        if reason in _NO_WRITE or self._ops.closed:
            return None, None
        return (None, NO_HOLD_NOTE) if self._stalled else self._hold()

    # -- the loop ---------------------------------------------------------------------------

    def _requested(self) -> str | None:
        with self._lock:
            return self._stop_reason

    def _prepare(self) -> bool:
        plan = self._planned
        ids = [self._planned.servo_ids[j.part_id] for j in plan.plan.joints]
        began = self._clock.now()
        try:
            fastest = max(
                abs(
                    j.speed * self._planned.to_ticks(j.part_id, 1.0)
                    - j.speed * self._planned.to_ticks(j.part_id, 0.0)
                )
                for j in plan.plan.joints
            )
            speed = max(1, math.ceil(_SPEED_HEADROOM * fastest))
            result = self._ops.prepare(
                ids, plan.plan.torque_limit_fraction, speed, PREPARE_ACCELERATION
            )
            verified = all(j["verified"] for j in result["joints"])
            self._moved = next((j["id"] for j in result["joints"] if not j["verified"]), None)
        except Exception:
            logger.exception("routine prepare failed")
            return False
        finally:
            self._stalled = self._clock.now() - began > STALL_S
        self._torque_verified = verified
        return verified

    def _read(self, now: float) -> dict[str, float] | None:
        """Present positions in joint units, or None when the stream is not fresh and whole."""
        try:
            stamp, ticks = self._ops.present()
        except Exception:
            logger.warning("routine present read failed", exc_info=True)
            return None
        if now - stamp > GAP_S:
            return None
        ids = self._planned.servo_ids
        if any(ids[p] not in ticks for p in ids):
            return None
        return {p: self._planned.to_unit(p, ticks[ids[p]]) for p in ids}

    def _write_goals(self, t: float, tick_start: float) -> str | None:
        target = setpoints(self._planned.plan, t)
        for j in self._planned.plan.joints:
            if self._requested():
                return "stopped"  # never write after the flag is up
            prev = self._last.get(j.part_id, self._seen[j.part_id])
            step = abs(j.speed) * TICK_S
            cmd = prev + max(-step, min(step, target[j.part_id] - prev))
            ends = (j.lower, j.upper) if j.start is None else (j.lower, j.upper, j.start)
            cmd = min(max(cmd, min(ends)), max(ends))  # never outside the plan, lead-in included
            began = self._clock.now()
            try:
                landed = self._ops.goal(
                    self._planned.servo_ids[j.part_id], self._planned.to_ticks(j.part_id, cmd)
                )
            except Exception:
                logger.warning("routine goal write failed", exc_info=True)
                return "uncertain"
            finally:
                self._stalled = self._clock.now() - began > STALL_S
            if not landed:
                return "uncertain"
            self._last[j.part_id] = cmd
            if self._late_checks and self._clock.now() - tick_start > LATE_TICK_S:
                return "slow_link"
        return None

    def _off_track(self, seen: dict[str, float]) -> bool:
        spans = self._planned.spans
        return any(abs(seen[p] - c) > TRACKING_FRACTION * spans[p] for p, c in self._last.items())

    def _guard(self, now: float, began: float, first: bool) -> str | None:
        """The stop conditions the runner can see, in order; also refreshes the readings."""
        plan = self._planned.plan
        if (asked := self._requested()) is not None:
            return asked
        if self._ops.closed:
            return "session_ended"
        if now - began > plan.duration_s + HARD_CAP_EXTRA_S:
            return "timeout"
        seen = self._read(now)
        if seen is None:
            return "stream_gap"
        self._seen = seen
        with self._lock:
            self._positions = dict(seen)
        spans = self._planned.spans
        if first and any(
            abs(seen[j.part_id] - j.start) > START_DRIFT_FRACTION * spans[j.part_id]
            for j in plan.joints
            if j.start is not None
        ):
            return "start_drift"
        if self._off_track(seen):
            self._off_since = now if self._off_since is None else self._off_since
            return "tracking" if now - self._off_since >= TRACKING_S else None
        self._off_since = None
        return None

    def _swept(self) -> str | None:
        """K10 (a): prepare held the bus, so wait for a sweep newer than its end (half a tick a
        pass, a Stop seen each pass); none within GAP_S: stream_gap."""
        ready = self._clock.now()
        while (asked := self._requested()) is None:
            try:
                if self._ops.present()[0] >= ready:
                    return None
            except Exception:
                logger.warning("routine present read failed", exc_info=True)
            if self._clock.now() - ready > GAP_S:
                return "stream_gap"
            self._clock.sleep(TICK_S / 2)
        return asked

    def _drive(self, began: float) -> str:
        plan = self._planned.plan
        if not self._prepare():
            return "prepare_failed"
        if (reason := self._swept()) is not None:
            return reason
        t0 = self._clock.now()  # after the sweep: prepare eats none of the plan's timeline
        with self._lock:
            self._state = "moving"
        tick = 0
        while True:
            now = self._clock.now()
            t = now - t0
            with self._lock:
                self._elapsed = min(max(t, 0.0), plan.duration_s)
            if (reason := self._guard(now, began, tick == 0)) is not None:
                return reason
            if self._late_checks and tick and now - (t0 + tick * TICK_S) > LATE_TICK_S:
                return "slow_link"
            if (reason := self._write_goals(t, now)) is not None:
                return reason
            if t >= plan.duration_s:
                return "done"  # the final setpoint was written once, just above
            tick += 1
            self._clock.sleep(max(0.0, t0 + tick * TICK_S - self._clock.now()))

    def _hold(self) -> tuple[bool, str | None]:
        """The hold (the ops read the bus fresh). Reported, never retried."""
        with self._lock:
            self._state = "holding"
        note = None
        ids = list(self._planned.servo_ids.values())
        try:
            verified = self._ops.hold(ids)
            if getattr(self._ops, "hold_used_sweep", False):  # the ops' own fresh read failed
                note = note or "The hold used the latest sweep: the fresh read failed."
            return all(verified.get(i, False) for i in ids), note
        except Exception:
            logger.warning("routine hold failed", exc_info=True)
            return False, note
