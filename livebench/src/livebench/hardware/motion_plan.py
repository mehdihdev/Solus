"""The routine planner (SOLUSDEV-326 P8-T3): pure, vendor-free, no I/O.

`plan_motion_routine` turns a request (jog / sweep / joint_trajectory) plus what Solus knows about
each joint into a `PlannedRoutine`, or into a `RoutineRefusal` carrying the exact words. A request
above a cap is refused, never scaled; a target beyond a config limit or the calibrated range (minus
a margin) is clamped and the bound that won is kept. `setpoints(plan, t)` is the commanded pose.

Joint wire (one dict per joint of the robot): part_id, label, servo_id, unit, span_lo, span_hi,
start, and optionally config_lo, config_hi, velocity_max, zero_tick, ticks_per_unit (ticks =
zero_tick + value * ticks_per_unit, the driver's own unit conversion, which the runner needs).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Final, Literal

from livebench.recognition.active import (
    EDGE_MARGIN_FRACTION,
    MAX_DURATION_SECONDS,
    MAX_MAGNITUDE,
    MAX_ROUTINE_JOINTS,
    MAX_SPEED_FRACTION_PER_S,
    MAX_WAYPOINTS,
    TORQUE_LIMIT_FRACTION,
    RoutineJoint,
    RoutinePlan,
)

#: Jog/sweep speed when the request gives none: half the cap.
DEFAULT_SPEED_FRACTION_PER_S: Final = MAX_SPEED_FRACTION_PER_S / 2
_EPS: Final = 1e-9
_Bound = Literal["cap", "config", "calibration", "request"]
_Dict = Mapping[str, Any]


@dataclass(frozen=True)
class RoutineRefusal:
    words: str


@dataclass(frozen=True)
class PlannedRoutine:
    """A plan plus what the driver loop needs and the plan does not carry."""

    plan: RoutinePlan
    servo_ids: Mapping[str, int]
    spans: Mapping[str, float]
    ticks: Mapping[str, tuple[float, float] | None]  # part -> (zero_tick, ticks_per_unit)

    def to_ticks(self, part_id: str, value: float) -> int:
        zero, per = self._affine(part_id)
        return round(zero + value * per)

    def to_unit(self, part_id: str, ticks: int) -> float:
        zero, per = self._affine(part_id)
        return (ticks - zero) / per

    def _affine(self, part_id: str) -> tuple[float, float]:
        pair = self.ticks.get(part_id)
        if pair is None or pair[1] == 0:
            raise ValueError(f"no tick conversion for {part_id}")
        return pair

    def to_wire(self) -> dict[str, Any]:
        joints = []
        for j in self.plan.joints:
            zero, per = self.ticks.get(j.part_id) or (None, None)
            joints.append(
                {
                    **asdict(j),
                    "servo_id": self.servo_ids[j.part_id],
                    "span": self.spans[j.part_id],
                    "zero_tick": zero,
                    "ticks_per_unit": per,
                }
            )
        p = self.plan
        return {
            "kind": p.kind,
            "joints": joints,
            "duration_s": p.duration_s,
            "waypoints": [[t, [list(pt) for pt in pts]] for t, pts in p.waypoints],
            "torque_limit_fraction": p.torque_limit_fraction,
            "from_sim_run": p.from_sim_run,
        }

    @classmethod
    def from_wire(cls, wire: _Dict) -> PlannedRoutine:
        """Rebuild a stored plan and check the wire is self-consistent (counts, duration, torque,
        and each joint's speed and reach against ITS OWN span). It does not trust the spans: they
        come from the wire, so the caller re-derives them and compares at approval, and the driver
        refuses ticks outside the calibrated span. Raises ValueError on a malformed wire."""
        try:
            raw = list(wire["joints"])
            if not 0 < len(raw) <= MAX_ROUTINE_JOINTS or len(wire["waypoints"]) > MAX_WAYPOINTS:
                raise ValueError("too many joints or waypoints")
            names = set(RoutineJoint.__dataclass_fields__)
            joints = tuple(RoutineJoint(**{k: j[k] for k in names if k in j}) for j in raw)
            plan = RoutinePlan(
                kind=str(wire["kind"]),
                joints=joints,
                duration_s=float(wire["duration_s"]),
                waypoints=tuple(
                    (float(t), tuple((str(p), float(v)) for p, v in pts))
                    for t, pts in wire["waypoints"]
                ),
                torque_limit_fraction=float(wire["torque_limit_fraction"]),
                from_sim_run=wire.get("from_sim_run"),
            )
            ticks = {
                j["part_id"]: (float(j["zero_tick"]), float(j["ticks_per_unit"]))
                if j.get("zero_tick") is not None and j.get("ticks_per_unit") is not None
                else None
                for j in raw
            }
            ids = {j["part_id"]: int(j["servo_id"]) for j in raw}
            spans = {j["part_id"]: float(j["span"]) for j in raw}
            _recheck_caps(plan, spans)
            return cls(plan, ids, spans, ticks)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"malformed routine plan: {exc}") from exc


class _RefusedError(Exception):
    pass


def _recheck_caps(plan: RoutinePlan, spans: Mapping[str, float]) -> None:
    """A stored plan is re-held to the planner's caps, measured against the wire's own spans."""
    if not 0 < plan.duration_s <= MAX_DURATION_SECONDS:
        raise ValueError("duration is outside the cap")
    if plan.torque_limit_fraction != TORQUE_LIMIT_FRACTION:
        raise ValueError("torque limit is not the routine limit")
    for j in plan.joints:
        span = spans[j.part_id]
        reach = MAX_MAGNITUDE * span + _EPS
        if not (math.isfinite(span) and span > 0 and j.start is not None):
            raise ValueError(f"{j.part_id} has no usable span or start")
        if not 0 < j.speed <= MAX_SPEED_FRACTION_PER_S * span + _EPS:
            raise ValueError(f"{j.part_id} speed is outside the cap")
        if not (abs(j.lower - j.start) <= reach and abs(j.upper - j.start) <= reach):
            raise ValueError(f"{j.part_id} reach is outside the cap")


def _as_number(value: object, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise _RefusedError(f"{what} must be a number.")
    return float(value)


def _opt_number(wire: _Dict, key: str) -> float | None:
    value = wire.get(key)
    return None if value is None else _as_number(value, key)


@dataclass(frozen=True)
class _Joint:
    part_id: str
    label: str
    servo_id: int
    unit: str
    span_lo: float
    span_hi: float
    start: float
    config_lo: float | None
    config_hi: float | None
    velocity_max: float | None
    ticks: tuple[float, float] | None

    @property
    def span(self) -> float:
        return self.span_hi - self.span_lo

    @classmethod
    def of(cls, w: _Dict) -> _Joint:
        label = str(w["label"])
        if w.get("span_lo") is None or w.get("span_hi") is None:
            raise _RefusedError(f"{label} is not calibrated: Calibrate it first.")
        lo, hi = _as_number(w["span_lo"], "span_lo"), _as_number(w["span_hi"], "span_hi")
        if hi - lo <= 0:
            raise _RefusedError(f"{label} is not calibrated: Calibrate it first.")
        if w.get("start") is None:
            raise _RefusedError(f"{label} has no reading yet.")
        zero, per = _opt_number(w, "zero_tick"), _opt_number(w, "ticks_per_unit")
        vmax = w.get("velocity_max")
        if vmax is not None and not (
            isinstance(vmax, int | float) and not isinstance(vmax, bool) and 0 < vmax < math.inf
        ):
            raise _RefusedError(
                f"{label}'s speed limit in its config is not a positive number: "
                "fix the config first."
            )
        return cls(
            str(w["part_id"]),
            label,
            int(w["servo_id"]),
            str(w["unit"]),
            lo,
            hi,
            _as_number(w["start"], "start"),
            _opt_number(w, "config_lo"),
            _opt_number(w, "config_hi"),
            None if vmax is None else float(vmax),
            None if zero is None or per is None else (zero, per),
        )

    def bounds(self) -> tuple[tuple[float, _Bound], tuple[float, _Bound]]:
        margin = EDGE_MARGIN_FRACTION * self.span
        lo: tuple[float, _Bound] = (self.span_lo + margin, "calibration")
        hi: tuple[float, _Bound] = (self.span_hi - margin, "calibration")
        if self.config_lo is not None and self.config_lo >= lo[0]:
            lo = (self.config_lo, "config")
        if self.config_hi is not None and self.config_hi <= hi[0]:
            hi = (self.config_hi, "config")
        if lo[0] >= hi[0]:
            raise _RefusedError(f"{self.label} has no room to move.")
        return lo, hi

    def clamp(self, v: float) -> tuple[float, _Bound | None]:
        lo, hi = self.bounds()
        if v < lo[0]:
            return lo
        if v > hi[0]:
            return hi
        return v, None

    def check_start(self) -> None:
        """A start past the config limits or the calibrated span is refused. A start inside the
        edge margin is not (an arm may rest there): settle() then refuses any move that a clamp
        would turn around, so only moves away from the edge pass."""
        lo = max(self.span_lo, self.config_lo if self.config_lo is not None else self.span_lo)
        hi = min(self.span_hi, self.config_hi if self.config_hi is not None else self.span_hi)
        if not lo - _EPS <= self.start <= hi + _EPS:
            raise _RefusedError(f"{self.label} is outside its limits: move it by hand first.")

    def settle(self, asked: float) -> tuple[float, _Bound | None]:
        """Clamp `asked`, then hold the clamped target to the reach cap and to the asked side.
        An `asked` equal to the start stays there (an arm may rest in the edge margin)."""
        if abs(asked - self.start) < _EPS:
            return self.start, None
        target, bound = self.clamp(asked)
        if abs(target - self.start) > MAX_MAGNITUDE * self.span + _EPS:
            raise _RefusedError(
                f"{self.label} would move more than 20% of its range: a routine may not."
            )
        if (target - self.start) * (asked - self.start) < 0:
            raise _RefusedError(f"{self.label} is at its limit: it cannot move that way.")
        return target, bound

    def speed_cap(self) -> float:
        return MAX_SPEED_FRACTION_PER_S * self.span

    def speed_limit(self) -> float:
        """The fastest a segment may go: the cap, or the config's velocity_max when lower."""
        return min(self.speed_cap(), self.velocity_max or math.inf)

    def too_fast(self) -> _RefusedError:
        if self.velocity_max is not None and self.velocity_max < self.speed_cap():
            return _RefusedError(
                f"{self.label} would move faster than its config allows "
                f"({self.velocity_max:g} {self.unit}/s): slow the routine down."
            )
        return _RefusedError(
            f"{self.label} would move faster than 20% of its range a second: a routine may not."
        )

    def limited_speed(self, asked: float | None) -> tuple[float, _Bound]:
        used = DEFAULT_SPEED_FRACTION_PER_S * self.span if asked is None else asked
        if used <= 0:
            raise _RefusedError("A speed must be above zero.")
        bound: _Bound = "request"
        if self.velocity_max is not None and self.velocity_max < used:
            used, bound = self.velocity_max, "config"
        if self.speed_cap() < used:
            used, bound = self.speed_cap(), "cap"
        if not 0 < used <= self.speed_cap() + _EPS:
            raise _RefusedError(f"{self.label} has no usable speed: refused.")
        return used, bound


def _bound_of(clamps: Sequence[_Bound | None], fallback: _Bound = "request") -> _Bound:
    hit = [c for c in clamps if c is not None]
    if not hit:
        return fallback
    return "config" if "config" in hit else hit[0]


def _plan_joint(joints: Mapping[str, _Dict], part_id: object) -> _Joint:
    if not isinstance(part_id, str) or part_id not in joints:
        raise _RefusedError(f"{part_id} is not a joint of this robot.")
    return _Joint.of(joints[part_id])


def _seconds(value: object) -> float:
    seconds = _as_number(value, "duration_s")
    if not 0 < seconds <= MAX_DURATION_SECONDS:
        raise _RefusedError("A routine lasts at most 5 seconds.")
    return seconds


def _make_joint(
    j: _Joint, asked: Sequence[float], used: Sequence[float], speed: float, bound: _Bound
) -> RoutineJoint:
    return RoutineJoint(
        part_id=j.part_id,
        label=j.label,
        unit=j.unit,
        requested_lower=min(asked),
        requested_upper=max(asked),
        lower=min(used),
        upper=max(used),
        bound=bound,
        speed=speed,
        start=j.start,
    )


def _plan_jog(req: _Dict, joints: Mapping[str, _Dict]) -> RoutinePlan:
    j = _plan_joint(joints, req.get("joint"))
    by = _as_number(req.get("by"), "by")
    if by == 0:
        raise _RefusedError("A jog must move the joint.")
    j.check_start()
    target, clamped = j.settle(j.start + by)
    if abs(target - j.start) < _EPS:
        raise _RefusedError(f"{j.label} has no room to move that way.")
    asked = None if req.get("speed") is None else _as_number(req["speed"], "speed")
    speed, speed_bound = j.limited_speed(asked)
    duration = _seconds(abs(target - j.start) / speed)
    joint = _make_joint(
        j, (j.start, j.start + by), (j.start, target), speed, _bound_of([clamped], speed_bound)
    )
    waypoints = ((0.0, ((j.part_id, j.start),)), (duration, ((j.part_id, target),)))
    return RoutinePlan("jog", (joint,), duration, waypoints, TORQUE_LIMIT_FRACTION)


def _plan_sweep(req: _Dict, joints: Mapping[str, _Dict]) -> RoutinePlan:
    spec = req.get("sweep")
    if not isinstance(spec, Mapping):
        raise _RefusedError("A sweep needs joint, lower, upper and speed.")
    j = _plan_joint(joints, spec.get("joint"))
    lower, upper = _as_number(spec.get("lower"), "lower"), _as_number(spec.get("upper"), "upper")
    if lower >= upper:
        raise _RefusedError("The sweep's lower end must be below its upper end.")
    duration = _seconds(req.get("duration_s"))
    j.check_start()
    (used_lo, c_lo), (used_hi, c_hi) = j.settle(lower), j.settle(upper)
    if used_hi - used_lo < _EPS:
        raise _RefusedError(f"{j.label} has no room to sweep.")
    speed, speed_bound = j.limited_speed(_as_number(spec.get("speed"), "speed"))
    joint = _make_joint(
        j, (lower, upper), (used_lo, used_hi), speed, _bound_of([c_lo, c_hi], speed_bound)
    )
    return RoutinePlan("sweep", (joint,), duration, (), TORQUE_LIMIT_FRACTION)


def _pose_of(positions: object) -> dict[str, float]:
    if not isinstance(positions, Sequence) or isinstance(positions, str):
        raise _RefusedError("Each waypoint needs t_s and positions.")
    pose: dict[str, float] = {}
    for p in positions:
        if not isinstance(p, Mapping) or not isinstance(p.get("joint"), str):
            raise _RefusedError("Each position needs a joint and a position.")
        pose[p["joint"]] = _as_number(p.get("position"), "position")
    return pose


def _parse_waypoints(req: _Dict) -> tuple[float, list[tuple[float, dict[str, float]]]]:
    duration = _seconds(req.get("duration_s"))
    raw = req.get("waypoints")
    if not isinstance(raw, Sequence) or isinstance(raw, str) or not raw:
        raise _RefusedError("A routine needs at least one waypoint.")
    if len(raw) > MAX_WAYPOINTS:
        raise _RefusedError("A routine has at most 16 waypoints.")
    parsed: list[tuple[float, dict[str, float]]] = []
    for wp in raw:
        if not isinstance(wp, Mapping):
            raise _RefusedError("Each waypoint needs t_s and positions.")
        t = _as_number(wp.get("t_s"), "t_s")
        if not 0 <= t <= duration or (parsed and t <= parsed[-1][0]):
            raise _RefusedError("Waypoint times must rise from 0 to the duration.")
        parsed.append((t, _pose_of(wp.get("positions"))))
    names = set(parsed[0][1])
    if not names or any(set(pose) != names for _, pose in parsed):
        raise _RefusedError("Every waypoint must give the same joints.")
    if len(names) > MAX_ROUTINE_JOINTS:
        raise _RefusedError("A routine moves at most 8 joints.")
    return duration, parsed


def _plan_trajectory(req: _Dict, joints: Mapping[str, _Dict]) -> RoutinePlan:
    duration, parsed = _parse_waypoints(req)
    js = {n: _plan_joint(joints, n) for n in parsed[0][1]}
    used: dict[str, dict[float, float]] = {}  # part -> {t: clamped position}
    clamps: dict[str, list[_Bound | None]] = {n: [] for n in js}
    for n, j in js.items():
        j.check_start()
        prev_t, prev_p, points = 0.0, j.start, {}
        for t, pose in parsed:
            points[t], c = j.settle(pose[n])
            if t > prev_t and abs(pose[n] - prev_p) / (t - prev_t) > j.speed_limit() + _EPS:
                raise j.too_fast()
            prev_t, prev_p = t, pose[n]
            clamps[n].append(c)
        used[n] = points
    # A waypoint at t=0 is the pose the arm is already in; the planner takes the real start there.
    times = [t for t, _ in parsed]
    timeline = times if times[0] == 0 else [0.0, *times]
    waypoints = tuple(
        (t, tuple((n, j.start if t == 0 else used[n][t]) for n, j in js.items())) for t in timeline
    )
    out = []
    for n, j in js.items():
        track = [(t, dict(pts)[n]) for t, pts in waypoints]
        speed = max(
            (abs(b - a) / (tb - ta) for (ta, a), (tb, b) in zip(track, track[1:], strict=False)),
            default=0.0,
        )
        if speed > j.speed_limit() + _EPS:
            raise j.too_fast()
        at_config = j.velocity_max is not None and abs(speed - j.velocity_max) <= _EPS
        asked = [pose[n] for _, pose in parsed]
        out.append(
            _make_joint(
                j,
                asked,
                list(used[n].values()),
                speed,
                _bound_of(clamps[n], "config" if at_config else "request"),
            )
        )
    return RoutinePlan("joint_trajectory", tuple(out), duration, waypoints, TORQUE_LIMIT_FRACTION)


_BUILDERS = {"jog": _plan_jog, "sweep": _plan_sweep, "joint_trajectory": _plan_trajectory}


def plan_motion_routine(
    request: _Dict, joints: Sequence[_Dict], from_sim: _Dict | None = None
) -> PlannedRoutine | RoutineRefusal:
    """Plan `request` against `joints`; `from_sim` ({"run_id"}) marks a mapped sim routine."""
    try:
        by_id = {str(w["part_id"]): w for w in joints}
        build = _BUILDERS.get(str(request.get("routine")))
        if build is None:
            raise _RefusedError("The routine must be jog, sweep or joint_trajectory.")
        plan = build(request, by_id)
        if from_sim is not None:
            plan = RoutinePlan(**{**plan.__dict__, "from_sim_run": str(from_sim["run_id"])})
        parsed = {j.part_id: _Joint.of(by_id[j.part_id]) for j in plan.joints}
        return PlannedRoutine(
            plan,
            {p: j.servo_id for p, j in parsed.items()},
            {p: j.span for p, j in parsed.items()},
            {p: j.ticks for p, j in parsed.items()},
        )
    except _RefusedError as refusal:
        return RoutineRefusal(str(refusal))
    except (KeyError, TypeError, ValueError) as exc:
        return RoutineRefusal(f"The routine request is malformed: {exc}")


def _sweep_at(j: RoutineJoint, t: float) -> float:
    start = j.start if j.start is not None else j.lower
    near, far = (
        (j.lower, j.upper) if abs(j.lower - start) <= abs(j.upper - start) else (j.upper, j.lower)
    )
    run, lead = j.speed * t, abs(near - start)
    if run <= lead:
        return start + math.copysign(run, near - start)
    width = j.upper - j.lower
    phase = (run - lead) % (2 * width)
    along = phase if phase <= width else 2 * width - phase
    return near + math.copysign(along, far - near)


def setpoints(plan: RoutinePlan, t: float) -> dict[str, float]:
    """The commanded pose at `t` seconds: piecewise-linear, held at the end."""
    t = max(t, 0.0)
    if plan.kind == "sweep":
        return {j.part_id: _sweep_at(j, t) for j in plan.joints}
    marks = plan.waypoints
    if t >= marks[-1][0]:
        return dict(marks[-1][1])
    for (t0, a), (t1, b) in zip(marks, marks[1:], strict=False):
        if t0 <= t < t1:
            f = (t - t0) / (t1 - t0)
            end = dict(b)
            return {p: va + (end[p] - va) * f for p, va in a}
    return dict(marks[0][1])
