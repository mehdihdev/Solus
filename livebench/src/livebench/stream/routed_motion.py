"""Motion on a servo bus behind a robot computer (SOLUSDEV-330 P12-11, spec 1.7 and 1.11).

`RoutedLocal`'s `live_ticks`, `fit` and `start_routine`: the session's ops go only to its own
member (the robot computer's serial owner); a routine starts after the fit, the slowest ping and
a quiet pause, under a permit, with `late_checks`. Each ops call that may send a motion frame is
a change step of the session's guard: its frames wait for the pipelined input resets to settle
(K5 (d)); the sweep's reads stay pipelined. A refusal grants and sends nothing. Nothing here
holds or logs a host, a user, a path or a delay.
"""

from __future__ import annotations

import dataclasses
import logging
import math
import statistics
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from livebench.hardware import motion as motion_seam
from livebench.hardware.bus_ops import BusRefused, RefusalReason
from livebench.hardware.motion import MotionOps, MotionStatusWire, PrepareWire, claim_motion
from livebench.hardware.motion_plan import PlannedRoutine
from livebench.hardware.motion_runner import NO_HOLD_NOTE, RoutineOutcome, RoutineRunner
from livebench.recognition.active import GAP_S
from livebench.remote.errors import RemoteHostError
from livebench.stream import remote_bus_gate
from livebench.stream.remote_bus_gate import GATE_NOT_QUIET, GatedListen, GateHeldBackError
from livebench.stream.routed_bus import QUIET_S, RELAY_DELAY_MAX_MS, GuardedChannel

if TYPE_CHECKING:
    from livebench.remote.host import RemoteHost

log = logging.getLogger(__name__)

FIT_MAX_MS: Final = 80.0  # the routine's fit bound
SWEEP_FACTOR: Final = 1.2  # one sweep with the every-10th health reads averaged in
# A joint's prepare, counted in the servo plugin's own prepare, the larger of its two cases
# (K10 (a)): 1 Present read, 5 reads before, 5 writes each read back, a second Present read
# before torque on, 5 reads after: 22 with torque off; torque already on adds a second Present
# read before the goal: 23. Each runs under a change step, so it first settles its input
# reset (one relay round trip) and then waits for its own reply (one more), where a sweep read,
# which r95 measures, costs one. The gate times a change-step exchange from before its settle to
# its reply, so a measured w95 already holds the settle: a joint's prepare is 18 x 2 x r95 +
# 5 x max(w95, 2 x r95), each settle counted once (pinned on the real relay by
# lb_motion_slow_link_test).
PREPARE_EXCHANGES: Final = 23
PREPARE_WRITES: Final = 5  # of the 23: the writes (their read-backs are reads)
_RM_PREPARE_MAX_MS: Final = GAP_S * 1000.0  # prepare must end within one stream gap
PERMIT_EXTRA_S: Final = 12.0  # a permit expires at the routine's duration + this
_RM_QUIET_WAIT_S: Final = 1.0  # the quiet check waits this long for an exchange after its pause
_RM_POLL_S: Final = 0.01
_RM_NOTHING: Final = " Nothing moved."
_RM_R4B: Final = (
    "The robot computer answers too slowly for a routine right now (slowest {b} ms of 8 tries; "
    "at most {cap} ms)." + _RM_NOTHING
)
_RM_R5: Final = (
    "The robot computer answers too slowly to move {n} at 10 Hz ({e} ms a bus exchange; at most "
    "{m} ms for this routine): move fewer joints or use a wired link." + _RM_NOTHING
)
_RM_R6: Final = GATE_NOT_QUIET + _RM_NOTHING
_RM_R14: Final = (
    "The link to the robot computer stalled, so no hold was written: the arm keeps its last goal "
    "with torque on. If the robot computer does not answer, cut the servo power."
)
_RM_R19: Final = (
    "Solus is still measuring the link to the robot computer: try again in a few seconds."
    + _RM_NOTHING
)
_RM_SILENT: Final = "The adapter stopped answering." + _RM_NOTHING
_RM_NO_SESSION: Final = "Connect the robot on Live Bench first."  # the seam's own words


def _rm_refused(code: str, words: str, reason: RefusalReason = "precondition") -> BusRefused:
    log.info("routed routine refused: reason=%s", code)  # a closed set of codes, no words
    return BusRefused(reason, words)


def _rm_p95(times_ms: Sequence[float]) -> float:
    return sorted(times_ms)[math.ceil(0.95 * len(times_ms)) - 1]


def _rm_ops(host: RemoteHost, device_ref: str, project_id: UUID, user_id: UUID) -> MotionOps:
    return motion_seam.MOTION_PORTS.port_for(device_ref, project_id, user_id, owner=host.owner)


def routed_live_ticks(
    host: RemoteHost, device_ref: str, *, project_id: UUID, user_id: UUID
) -> dict[int, int] | None:
    """As `livebench.local.live_ticks`, for a bus behind `host`. Opens no port."""
    stamp, ticks = _rm_ops(host, device_ref, project_id, user_id).present()
    return None if time.monotonic() - stamp > GAP_S else dict(ticks)


def routed_fit(brain_id: str, device_ref: str, joints: int, motors: int) -> dict[str, float]:
    """Spec 1.2's fit on the session's rings: R19 under `RING` reads, R5 over `FIT_MAX_MS` or
    when prepare (`PREPARE_EXCHANGES` a joint, each an exchange and its settle, counted once)
    cannot end within GAP_S. R5's "ms a bus exchange" is the figure of the term that refused,
    rounded up: prepare's round trip (its cost over 2 x `PREPARE_EXCHANGES`, r95 before any
    write is measured), the tick's time an exchange, or the larger; "at most" is under it.
    The reads' median and max in ms to 0.1 (a relayed exchange can take under 1 ms)."""
    stats = remote_bus_gate.relayed_stats(brain_id, device_ref)
    reads, writes, others = stats["reads_ms"], stats["writes_ms"], stats["others_ms"]
    if len(reads) < remote_bus_gate.RING:
        raise _rm_refused("r19", _RM_R19)
    r95 = _rm_p95(reads)
    w95 = _rm_p95(writes) if len(writes) >= remote_bus_gate.RING else r95  # never wrote: reads
    fit = joints * (w95 + r95) + SWEEP_FACTOR * motors * r95 + others
    joint_ms = (PREPARE_EXCHANGES - PREPARE_WRITES) * 2 * r95 + PREPARE_WRITES * max(w95, 2 * r95)
    prepare = PREPARE_EXCHANGES * max(1, joints)
    slow, long = fit > FIT_MAX_MS, max(1, joints) * joint_ms > _RM_PREPARE_MAX_MS
    if slow or long:
        each = 2 * joints + SWEEP_FACTOR * motors  # the tick term's exchanges
        most = min(
            math.floor((FIT_MAX_MS - others) / each),
            math.floor(_RM_PREPARE_MAX_MS / (2 * prepare)),
        )
        what = "1 joint" if joints == 1 else f"{joints} joints"
        trip = joint_ms / (2 * PREPARE_EXCHANGES)  # r95 until a write ring is measured
        took = max(trip if long else 0.0, (fit - others) / each if slow else 0.0)
        most = max(0, most)
        shown = max(math.ceil(took - 1e-9), most + 1)  # a float step over a whole ms is that ms
        raise _rm_refused("r5", _RM_R5.format(n=what, e=shown, m=most))
    mid, top = round(statistics.median(reads), 1), round(max(reads), 1)
    return {"typical_ms": mid, "slowest_ms": top, "measured": len(reads), "fit_ms": round(fit)}


def _rm_quiet(host: RemoteHost, brain_id: str, device_ref: str) -> GatedListen:
    """The session pauses its sends QUIET_S; after the input reset of an exchange BEGUN after the
    pause began is settled, a byte thrown away means another program talks on the bus (R6).
    The one exchange that may be in flight at the pause is counted when its reply comes, so
    only the count past `count + 1` is an exchange sent after the pause (K10 (b))."""
    channel = remote_bus_gate.gated(brain_id, device_ref)
    if channel is None:
        raise _rm_refused("no_session", _RM_NO_SESSION, "not_here")
    count = channel.pause_sends(QUIET_S) + 1  # an exchange in flight at the pause proves nothing
    end = time.monotonic() + _RM_QUIET_WAIT_S
    while channel.exchanges() <= count:
        if remote_bus_gate.strayed(brain_id, device_ref):  # the gate sends nothing after a stray
            raise _rm_refused("not_quiet", _RM_R6)
        if time.monotonic() >= end:
            raise _rm_refused("no_exchange", _RM_SILENT, "not_here")
        time.sleep(_RM_POLL_S)
    host.settle()
    if remote_bus_gate.strayed(brain_id, device_ref):
        raise _rm_refused("not_quiet", _RM_R6)
    return channel


class _RmOps:
    """The session's ops; every call that may send a motion frame is a change step (K5 (d))."""

    closed: bool  # the session's own, as `hold_used_sweep`: both read through `__getattr__`

    def __init__(self, ops: MotionOps, guard: GuardedChannel) -> None:
        self._ops, self._guard = ops, guard

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ops, name)

    def prepare(
        self, ids: Sequence[int], torque_limit_fraction: float, speed_ticks_s: int, accel: int
    ) -> PrepareWire:
        with self._guard.step("change"):
            return self._ops.prepare(ids, torque_limit_fraction, speed_ticks_s, accel)

    def goal(self, servo_id: int, ticks: int) -> bool:
        """A goal the gate held back after its wait (a Stop, its permit's end) was never sent:
        it is not "uncertain", so the runner's own checks end the routine as for a goal that
        took that long: late (slow_link), stalled (no hold), or at its Stop."""
        with self._guard.step("change"):
            try:
                return self._ops.goal(servo_id, ticks)
            except GateHeldBackError:
                log.info("routed routine goal held back: servo=%s", servo_id)
                return True

    def present(self) -> tuple[float, Mapping[int, int]]:
        return self._ops.present()

    def hold(self, ids: Sequence[int]) -> Mapping[int, bool]:
        with self._guard.step("change"):
            return self._ops.hold(ids)

    def close(self) -> None:
        self._ops.close()


class RoutedRun:
    """A routine behind a robot computer; `revoke()` ends its permit (also when the runner ends)."""

    def __init__(
        self, runner: RoutineRunner, token: int, channel: GatedListen, release: Callable[[], None]
    ) -> None:
        self._runner, self._token, self._channel, self._release = runner, token, channel, release
        self.key = channel.key  # (the robot computer's brain id, the device ref)
        self._watch = threading.Thread(target=self._ended, name="routed-run-permit", daemon=True)
        self._watch.start()

    def status(self) -> MotionStatusWire:
        return self._runner.status()

    def stop(self, reason: str = "stopped") -> None:
        self._channel.note_stop()  # first: a goal waiting now never leaves
        self._runner.stop(reason)

    def join(self, timeout: float | None = None) -> None:
        self._runner.join(timeout)

    def revoke(self) -> None:
        """End the permit now: no motion frame of this routine leaves after it."""
        remote_bus_gate.revoke_motion(self._token)

    @property
    def outcome(self) -> RoutineOutcome | None:
        """The runner's, with the routed words for a stray byte (R6) or a stall (R14)."""
        out = self._runner.outcome
        if out is None:
            return None
        if self._channel.strayed():
            return dataclasses.replace(out, hold_note=GATE_NOT_QUIET)
        if out.hold_note == NO_HOLD_NOTE:
            return dataclasses.replace(out, hold_note=_RM_R14)
        return out

    def _ended(self) -> None:
        self._runner.join()
        self.revoke()
        self._release()
        log.info("routed routine ended: token=%s", self._token)


def _rm_launch(
    host: RemoteHost, device_ref: str, ops: MotionOps, planned: PlannedRoutine
) -> tuple[RoutineRunner, int, GatedListen]:
    """Admission (fit, delay, quiet) then the permit and the runner; a refusal grants nothing."""
    brain, joints = host.target.brain_id, len(planned.plan.joints)
    routed_fit(brain, device_ref, joints, max(joints, len(ops.present()[1])))
    try:  # the slowest of 8 pings (it also re-learns the robot's clock offset): R4b
        if (slowest := round(host.mono_clock()["slowest_ms"])) > RELAY_DELAY_MAX_MS:
            raise _rm_refused("r4b", _RM_R4B.format(b=slowest, cap=RELAY_DELAY_MAX_MS))
        channel = _rm_quiet(host, brain, device_ref)
    except RemoteHostError as exc:  # a failed ping or settle: the relay's own fixed sentence
        raise _rm_refused("relay", str(exc), "not_here") from None
    ids, seconds = frozenset(planned.servo_ids.values()), planned.plan.duration_s + PERMIT_EXTRA_S
    token = remote_bus_gate.grant_motion(brain, device_ref, ids, seconds)
    try:
        runner = RoutineRunner(_RmOps(ops, channel.guard), planned, late_checks=True)
        runner.start()
    except BaseException:
        remote_bus_gate.revoke_motion(token)
        raise
    return runner, token, channel


def start_routed_routine(
    host: RemoteHost, device_ref: str, plan_wire: Mapping[str, Any], *, project_id: UUID,
    user_id: UUID,
) -> RoutedRun:  # fmt: skip
    """As `livebench.local.start_routine`, for a bus behind `host`; returns a `RoutedRun`.
    BLOCKING (the quiet pause). Raises ValueError for a bad plan, BusRefused for a refusal."""
    planned = PlannedRoutine.from_wire(plan_wire)
    for joint in planned.plan.joints:
        planned.to_ticks(joint.part_id, 0.0)  # ValueError when the conversion is missing
    ops = _rm_ops(host, device_ref, project_id, user_id)
    release = claim_motion(ops)  # first: a pause must never slow a routine already running
    try:
        runner, token, channel = _rm_launch(host, device_ref, ops, planned)
    except BaseException:
        release()
        raise
    log.info("routed routine started: token=%s joints=%s", token, len(planned.plan.joints))
    return RoutedRun(runner, token, channel, release)
