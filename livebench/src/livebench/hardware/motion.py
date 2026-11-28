"""The motion seam (SOLUSDEV-326 P8-T1): vendor-free contracts for a routine that moves servos.

A live session's packet source registers a `MotionOps` for its device (it shares the session's bus
and lock, so writes land between the session's reads). The registry hands the ops out only to the
person whose own, unpaused session holds that device. There is no loop here: the setpoint thread
is a later task, written against these Protocols and wire shapes.
"""

from __future__ import annotations

import itertools
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Final, Literal, Protocol, TypedDict
from uuid import UUID

from livebench.hardware.bus_ops import BusRefused
from livebench.hardware.serial_owner import SERIAL_OWNER, Claimant, SerialOwner

MotionState = Literal["preparing", "moving", "holding", "ended"]


class JointPrepareWire(TypedDict):
    """One joint after `prepare`: each register as it was and as it is now."""

    id: int
    before: Mapping[str, int | None]
    after: Mapping[str, int | None]
    verified: bool


class PrepareWire(TypedDict):
    joints: list[JointPrepareWire]


class MotionStatusWire(TypedDict):
    state: MotionState
    reason: str | None
    elapsed_s: float
    total_s: float
    line: str
    positions: Mapping[str, float]


class MotionOps(Protocol):
    """One open bus for motion (blocking). Never retries a write; a mismatch is reported."""

    closed: bool

    def prepare(
        self, ids: Sequence[int], torque_limit_fraction: float, speed_ticks_s: int, accel: int
    ) -> PrepareWire:
        """Goal := present, torque limit, non-zero accel and speed, torque on; each read back."""
        ...

    def goal(self, servo_id: int, ticks: int) -> bool:
        """Write one goal position; True when the read-back matches."""
        ...

    def present(self) -> tuple[float, Mapping[int, int]]:
        """(time.monotonic() of the source's last sweep, id -> ticks from that sweep)."""
        ...

    def hold(self, ids: Sequence[int]) -> Mapping[int, bool]:
        """Goal := latest present, read back; torque stays on. id -> verified."""
        ...

    def close(self) -> None: ...


class MotionPorts:
    """(Serial owner, device ref) -> the ops of the session holding it; a newer registration
    closes the older. The owner is part of the key (SOLUSDEV-330 P12): this computer and a robot
    computer can each hold an adapter with one USB serial (clone adapters share serials)."""

    def __init__(self, owner: SerialOwner | None = None) -> None:
        self._owner = owner or SERIAL_OWNER
        self._lock = threading.Lock()
        self._ops: dict[tuple[SerialOwner, str], tuple[int, MotionOps]] = {}
        self._tokens = itertools.count(1)
        self._refs: dict[int, tuple[SerialOwner, str]] = {}

    def register(self, device_ref: str, ops: MotionOps, owner: SerialOwner | None = None) -> int:
        key = (owner or self._owner, device_ref)
        with self._lock:
            token = next(self._tokens)
            older = self._ops.get(key)
            self._ops[key] = (token, ops)
            self._refs[token] = key
            if older is not None:
                self._refs.pop(older[0], None)
        if older is not None:
            older[1].close()
        return token

    def unregister(self, token: int) -> None:
        """Drop the registration `token` made; one a newer registration replaced is inert."""
        with self._lock:
            key = self._refs.pop(token, None)
            if key is not None and self._ops.get(key, (0, None))[0] == token:
                del self._ops[key]

    def port_for(
        self, device_ref: str, project_id: UUID, user_id: UUID, owner: SerialOwner | None = None
    ) -> MotionOps:
        """The ops, only for the caller's own unpaused session on `device_ref`. `owner`
        (SOLUSDEV-330 P12): a robot computer's own serial owner, for a bus behind it."""
        owner = owner or self._owner
        held = owner.holder(device_ref)
        if held is None:
            raise BusRefused("not_here", "Nothing is connected on that adapter.")
        claimant, paused = held
        if claimant.purpose != "session" or not Claimant.of(
            "session", project_id, user_id
        )._same_member(claimant):
            raise BusRefused("not_here", "Connect the robot on Live Bench first.")
        if paused:
            raise BusRefused("precondition", "Live Bench is paused on that adapter.")
        with self._lock:
            entry = self._ops.get((owner, device_ref))
        if entry is None or entry[1].closed:
            raise BusRefused("not_here", "Connect the robot on Live Bench first.")
        return entry[1]


MOTION_PORTS: Final = MotionPorts()


_CLAIMED: Final[set[int]] = set()
_CLAIM_LOCK: Final = threading.Lock()


def claim_motion(ops: MotionOps) -> Callable[[], None]:
    """Claim `ops` for one running routine; returns the release. A second claim is refused."""
    key = id(ops)
    with _CLAIM_LOCK:
        if key in _CLAIMED:
            raise BusRefused(
                "precondition", "A routine is already running on this adapter. Stop it first."
            )
        _CLAIMED.add(key)

    def release() -> None:
        with _CLAIM_LOCK:
            _CLAIMED.discard(key)

    return release
