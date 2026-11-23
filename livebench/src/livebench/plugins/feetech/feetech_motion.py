"""Feetech motion ops (SOLUSDEV-326 P8-T2): `MotionOps` over a live session's bus.

The packet source owns the bus and one lock; every call here runs under that lock, so a write
lands between two sweeps and never inside one. Nothing is retried: a goal whose read-back does
not match is reported, and `prepare` raises `BusUncertain` naming what may have changed.

The Acceleration, Goal_Speed and Torque_Limit addresses are AUTHORED vendor facts (see
`feetech_definitions`), unverified on a real servo until P10.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Final

from livebench.hardware.bus_ops import BusRefused, BusUncertain
from livebench.hardware.motion import JointPrepareWire, PrepareWire
from livebench.plugins.feetech.feetech_codec import FeetechBus

if TYPE_CHECKING:
    from livebench.plugins.feetech.feetech_driver import _FeetechJoint

logger = logging.getLogger(__name__)

# ponytail: calibration knobs, authored from the vendor's units; tune on real servos at P10.
TORQUE_LIMIT_FULL: Final = 1000  # Torque_Limit full scale (0.1 % steps)
ACCELERATION_FLOOR: Final = 1  # 0 means unlimited on STS: never written
ACCELERATION_MAX: Final = 254
SPEED_FLOOR: Final = 1  # 0 means unlimited on STS: never written
SPEED_MAX: Final = 0xFFFF

_PREPARED: Final = ("Goal_Position", "Torque_Limit", "Acceleration", "Goal_Speed", "Torque_Enable")
_CLOSED: Final = "Live Bench no longer holds that adapter."

SweepReading = tuple[float, Mapping[int, int]]


class FeetechMotionOps:
    """One session's bus for motion (blocking; called from the routine's setpoint thread)."""

    def __init__(
        self,
        bus: FeetechBus,
        lock: threading.Lock,
        joints: Sequence[_FeetechJoint],
        last_sweep: Callable[[], SweepReading],
    ) -> None:
        self._bus = bus
        self._lock = lock
        self._joints = {j.servo_id: j for j in joints}
        self._last_sweep = last_sweep
        self.closed = False
        #: True when the last `hold` fell back to the latest sweep (its fresh read failed).
        self.hold_used_sweep = False

    # -- guards ---------------------------------------------------------------------------

    def _live(self) -> None:
        if self.closed:
            raise BusRefused("not_here", _CLOSED)
        if self._bus.codec.protocol_version != 0:
            raise BusRefused("unsupported", "Only STS servos can be moved; SCS servos are read.")

    def _joint(self, servo_id: int) -> _FeetechJoint:
        joint = self._joints.get(servo_id)
        if joint is None or joint.tick_pair() is None:
            raise BusRefused("not_calibratable", "Calibrate that joint first.")
        return joint

    def _inside_span(self, servo_id: int, ticks: int) -> None:
        """A goal outside the joint's calibrated range is refused before any frame."""
        joint = self._joints.get(servo_id)
        if joint is not None and joint.span is not None:
            low, high = min(joint.span), max(joint.span)
            if not low <= ticks <= high:
                raise BusRefused("precondition", "That position is outside the joint's range.")

    # -- unit <-> tick --------------------------------------------------------------------

    def to_ticks(self, servo_id: int, value: float) -> int:
        zero, per = self._joint(servo_id).tick_pair() or (0.0, 1.0)
        return round(zero + value * per)

    def from_ticks(self, servo_id: int, ticks: int) -> float:
        zero, per = self._joint(servo_id).tick_pair() or (0.0, 1.0)
        return (ticks - zero) / per

    # -- MotionOps ------------------------------------------------------------------------

    def _set(self, servo_id: int, name: str, value: int, changed: list[str]) -> None:
        """One write, one read-back; a mismatch is uncertain and is never retried."""
        changed.append(f"{name}@{servo_id}")
        self._bus.write_register(servo_id, name, value)
        if self._bus.read_register(servo_id, name) != value:
            raise BusUncertain(f"The motor's {name} may have changed.", tuple(changed))

    def prepare(
        self, ids: Sequence[int], torque_limit_fraction: float, speed_ticks_s: int, accel: int
    ) -> PrepareWire:
        """Per id: Goal := present, torque limit, acceleration, speed, then torque on."""
        if not 0 < torque_limit_fraction <= 1:
            raise ValueError("The torque limit is a fraction above 0 and up to 1.")
        speed = min(max(speed_ticks_s, SPEED_FLOOR), SPEED_MAX)
        acceleration = min(max(accel, ACCELERATION_FLOOR), ACCELERATION_MAX)
        limit = round(torque_limit_fraction * TORQUE_LIMIT_FULL)
        with self._lock:
            self._live()
            return {"joints": [self._prepare_one(i, limit, acceleration, speed) for i in ids]}

    def _prepare_one(self, servo_id: int, limit: int, accel: int, speed: int) -> JointPrepareWire:
        present = self._bus.read_register(servo_id, "Present_Position")
        if present is None:
            raise BusRefused("precondition", "A motor did not answer; nothing was changed.")
        before = {name: self._bus.read_register(servo_id, name) for name in _PREPARED}
        changed: list[str] = []
        for name, value in (
            ("Goal_Position", present),
            ("Torque_Limit", limit),
            ("Acceleration", accel),
            ("Goal_Speed", speed),
            ("Torque_Enable", 1),
        ):
            self._set(servo_id, name, value, changed)
        after = {name: self._bus.read_register(servo_id, name) for name in _PREPARED}
        return {"id": servo_id, "before": before, "after": after, "verified": True}

    def goal(self, servo_id: int, ticks: int) -> bool:
        with self._lock:
            self._live()
            self._inside_span(servo_id, ticks)
            self._bus.write_register(servo_id, "Goal_Position", ticks)
            return self._bus.read_register(servo_id, "Goal_Position") == ticks

    def present(self) -> tuple[float, Mapping[int, int]]:
        """The source's latest sweep. The hold's fresh read is inside `hold`, not here: the
        runner uses this stamp to detect a gap, so it must not read the bus itself."""
        return self._last_sweep()

    def hold(self, ids: Sequence[int]) -> Mapping[int, bool]:
        """Goal := Present read NOW (the latest sweep only if that read fails); torque stays on."""
        with self._lock:
            self._live()
            _, sweep = self._last_sweep()
            self.hold_used_sweep = False
            held: dict[int, bool] = {}
            for servo_id in ids:
                ticks = self._bus.read_register(servo_id, "Present_Position")
                if ticks is None:
                    self.hold_used_sweep = True
                    ticks = sweep.get(servo_id)
                if ticks is None:
                    held[servo_id] = False
                    continue
                self._bus.write_register(servo_id, "Goal_Position", ticks)
                held[servo_id] = self._bus.read_register(servo_id, "Goal_Position") == ticks
            return held

    def close(self) -> None:
        """Mark closed; the source owns the bus and closes it."""
        self.closed = True
