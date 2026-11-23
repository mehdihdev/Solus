"""SOLUSDEV-326 P8 review fixes (lane A): a routine can never be widened past its caps."""

import random
from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from livebench.hardware.bus_ops import BusRefused
from livebench.hardware.motion import claim_motion
from livebench.hardware.motion_plan import (
    PlannedRoutine,
    RoutineRefusal,
    plan_motion_routine,
    setpoints,
)
from livebench.hardware.motion_runner import RoutineRunner
from livebench.recognition.active import (
    MAX_MAGNITUDE,
    MAX_SPEED_FRACTION_PER_S,
    TORQUE_LIMIT_FRACTION,
)

ZERO, PER = 2048.0, 10.0


def jw(**over: Any) -> dict[str, Any]:
    base = {
        "part_id": "p1",
        "label": "p1",
        "servo_id": 1,
        "unit": "deg",
        "span_lo": 0.0,
        "span_hi": 300.0,  # span 300: reach 60, speed cap 60/s, margin 15
        "start": 150.0,
        "zero_tick": ZERO,
        "ticks_per_unit": PER,
    }
    return {**base, **over}


def words(req: dict[str, Any], joint: dict[str, Any]) -> str:
    out = plan_motion_routine(req, [joint])
    assert isinstance(out, RoutineRefusal), out
    return out.words


def ok(req: dict[str, Any], joint: dict[str, Any]) -> PlannedRoutine:
    out = plan_motion_routine(req, [joint])
    assert isinstance(out, PlannedRoutine), out
    return out


def jog(by: float, speed: float | None = 10.0) -> dict[str, Any]:
    return {"routine": "jog", "joint": "p1", "by": by, "speed": speed}


SWEEP: dict[str, Any] = {
    "routine": "sweep",
    "duration_s": 3.0,
    "sweep": {"joint": "p1", "lower": 140.0, "upper": 160.0, "speed": 10.0},
}


def traj(*wps: tuple[float, float]) -> dict[str, Any]:
    return {
        "routine": "joint_trajectory",
        "duration_s": 4.0,
        "waypoints": [{"t_s": t, "positions": [{"joint": "p1", "position": v}]} for t, v in wps],
    }


# -- 1. a bad speed limit in the config -------------------------------------------------------


@pytest.mark.parametrize("bad", [-1000.0, 0.0, float("nan"), float("inf"), "fast", True])
@pytest.mark.parametrize("req", [jog(10.0), SWEEP, traj((1.0, 160.0))])
def test_a_non_positive_or_non_finite_speed_limit_is_refused(bad: Any, req: dict[str, Any]) -> None:
    assert "speed limit in its config is not a positive number" in words(req, jw(velocity_max=bad))


def test_a_positive_speed_limit_still_clamps() -> None:
    assert ok(jog(10.0, 30.0), jw(velocity_max=5.0)).plan.joints[0].speed == 5.0


# -- 2. reach is checked after clamping -------------------------------------------------------

LIMITED = {"config_lo": 20.0, "config_hi": 30.0}  # start 150 is outside


@pytest.mark.parametrize("req", [jog(1.0), SWEEP, traj((1.0, 151.0))])
def test_a_start_outside_its_limits_is_refused(req: dict[str, Any]) -> None:
    assert "p1 is outside its limits: move it by hand first." in words(req, jw(**LIMITED))


def test_jog_reach_is_checked_on_the_clamped_target() -> None:
    # config 100..200, start 150, by +60 (cap) -> clamped to 200: a 50-degree move, allowed
    p = ok(jog(60.0), jw(config_lo=100.0, config_hi=200.0)).plan
    assert p.joints[0].upper == 200.0 and p.joints[0].bound == "config"


def test_edge_margin_start_cannot_jog_the_wrong_way() -> None:
    joint = jw(span_lo=0.0, span_hi=100.0, start=2.0)  # margin 5: start is inside the margin
    # toward the edge would clamp to 5, i.e. move UP: refused, never turned around
    assert "cannot move that way" in words(jog(-5.0), joint)
    # away from the edge is allowed (an arm may rest in the margin)
    assert ok(jog(5.0), joint).plan.joints[0].upper == 7.0


def test_a_start_past_the_config_limits_or_the_span_is_refused() -> None:
    assert "outside its limits" in words(jog(-1.0), jw(config_lo=160.0, config_hi=200.0))
    assert "outside its limits" in words(jog(1.0), jw(span_lo=0.0, span_hi=100.0, start=101.0))


def test_a_jog_that_clamps_to_no_move_is_refused() -> None:
    joint = jw(config_lo=100.0, config_hi=150.0)  # start sits on the top limit
    assert "no room to move that way" in words(jog(5.0), joint)
    assert ok(jog(-5.0), joint).plan.joints[0].lower == 145.0


def test_sweep_end_that_clamps_across_the_start_is_refused() -> None:
    joint = jw(config_lo=100.0, config_hi=150.0)  # start 150 is the top limit
    req = {**SWEEP, "sweep": {**SWEEP["sweep"], "lower": 155.0, "upper": 160.0}}
    assert "no room to sweep" in words(req, joint)


def test_a_clamped_target_never_lands_across_the_start() -> None:
    # with the start inside its limits a clamp can reach the start but never cross it
    joint = jw(config_lo=100.0, config_hi=150.0)
    plan = ok(traj((1.0, 155.0)), joint).plan
    assert setpoints(plan, 2.0) == {"p1": 150.0}


def test_reach_is_judged_after_clamping() -> None:
    joint = jw(config_lo=100.0, config_hi=200.0)
    assert ok(jog(50.0), joint).plan.joints[0].upper == 200.0
    assert "more than 20% of its range" in words(jog(61.0), jw())


# -- from_wire cannot widen a cap -------------------------------------------------------------


def good_wire() -> dict[str, Any]:
    return ok(jog(10.0), jw()).to_wire()


def with_joint(**over: Any) -> dict[str, Any]:
    wire = good_wire()
    wire["joints"] = [{**wire["joints"][0], **over}]
    return wire


@pytest.mark.parametrize(
    "mutate",
    [
        lambda w: with_joint(speed=-5.0),
        lambda w: with_joint(speed=0.0),
        lambda w: with_joint(speed=MAX_SPEED_FRACTION_PER_S * 300.0 + 1),
        lambda w: with_joint(speed=float("nan")),
        lambda w: {**w, "torque_limit_fraction": 1.0},
        lambda w: {**w, "torque_limit_fraction": TORQUE_LIMIT_FRACTION + 0.01},
        lambda w: with_joint(upper=150.0 + MAX_MAGNITUDE * 300.0 + 1),
        lambda w: with_joint(lower=150.0 - MAX_MAGNITUDE * 300.0 - 1),
        lambda w: with_joint(span=0.0),
        lambda w: {**w, "duration_s": 9.0},
        lambda w: {**w, "duration_s": 0.0},
        lambda w: {**w, "duration_s": float("nan")},
    ],
)
def test_a_wire_that_bypasses_the_planner_is_refused(mutate: Any) -> None:
    with pytest.raises(ValueError):
        PlannedRoutine.from_wire(mutate(good_wire()))


def test_a_planner_wire_round_trips() -> None:
    assert PlannedRoutine.from_wire(good_wire()).plan.joints[0].speed == 10.0


# -- the runner never commands outside the plan's bounds --------------------------------------


class TickClock:
    def __init__(self) -> None:
        self.t = 100.0

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


class GoalOps:
    closed = False

    def __init__(self, clock: TickClock, start: float = 150.0) -> None:
        self.clock, self.pos = clock, round(ZERO + start * PER)
        self.goals: list[int] = []
        self.calls: list[str] = []

    def prepare(self, ids: Sequence[int], torque: float, speed: int, accel: int) -> Any:
        self.calls.append("prepare")
        return {"joints": [{"id": i, "before": {}, "after": {}, "verified": True} for i in ids]}

    def goal(self, servo_id: int, ticks: int) -> bool:
        self.calls.append("goal")
        self.goals.append(ticks)
        self.pos = ticks
        return True

    def present(self) -> tuple[float, Mapping[int, int]]:
        self.calls.append("present")
        return self.clock.t, {1: self.pos}

    def hold(self, ids: Sequence[int]) -> Mapping[int, bool]:
        self.calls.append("hold")
        return {i: True for i in ids}

    def close(self) -> None:
        self.closed = True


def run_plan(plan: PlannedRoutine, start: float = 150.0) -> GoalOps:
    clock = TickClock()
    ops = GoalOps(clock, start)
    RoutineRunner(ops, plan, clock).run()
    return ops


def within(plan: PlannedRoutine, ops: GoalOps) -> bool:
    j = plan.plan.joints[0]
    assert j.start is not None
    lo, hi = min(j.lower, j.start), max(j.upper, j.start)
    return all(lo - 0.06 <= (g - ZERO) / PER <= hi + 0.06 for g in ops.goals)


def test_a_negative_speed_in_a_wire_is_refused() -> None:
    wire = ok(SWEEP, jw()).to_wire()
    wire["joints"][0]["speed"] = -1000.0
    with pytest.raises(ValueError):
        PlannedRoutine.from_wire(wire)


def test_runner_uses_the_absolute_speed_and_clamps_every_goal_to_the_plan_bounds() -> None:
    plan = ok(SWEEP, jw())
    object.__setattr__(plan.plan.joints[0], "speed", -1000.0)  # a plan that slipped through
    ops = run_plan(plan)
    assert ops.goals and within(plan, ops)


def test_every_commanded_tick_stays_within_the_plans_bounds() -> None:
    rng = random.Random(326)
    ran = 0
    for _ in range(40):
        start = rng.uniform(40.0, 260.0)
        joint = jw(
            start=start, config_lo=rng.uniform(0.0, start), config_hi=rng.uniform(start, 300.0)
        )
        sweep = {
            "joint": "p1",
            "lower": start - rng.uniform(0.0, 30.0),
            "upper": start + rng.uniform(1.0, 30.0),
            "speed": rng.uniform(1.0, 80.0),
        }
        jogged = jog(rng.uniform(-60.0, 60.0) or 1.0, rng.uniform(1.0, 80.0))
        out = plan_motion_routine(rng.choice([jogged, {**SWEEP, "sweep": sweep}]), [joint])
        if isinstance(out, RoutineRefusal):
            continue
        ran += 1
        j = out.plan.joints[0]
        assert 0 < j.speed <= MAX_SPEED_FRACTION_PER_S * 300.0 + 1e-9
        for t in (0.0, 0.7, 1.9, 3.0, 9.0):
            v = setpoints(out.plan, t)["p1"]
            assert min(j.lower, start) - 1e-6 <= v <= max(j.upper, start) + 1e-6
        assert within(out, run_plan(out, start))
    assert ran > 10


# -- 3. one runner per device -----------------------------------------------------------------


def test_a_second_claim_on_the_same_ops_is_refused_until_the_first_ends() -> None:
    ops: Any = GoalOps(TickClock())
    release = claim_motion(ops)
    with pytest.raises(BusRefused) as raised:
        claim_motion(ops)
    assert raised.value.reason == "precondition"
    assert "A routine is already running on this adapter. Stop it first." in str(raised.value)
    release()
    claim_motion(ops)()


def test_a_runner_holds_the_claim_while_running_and_releases_it_at_the_end() -> None:
    clock = TickClock()
    ops = GoalOps(clock)
    seen: list[str] = []
    original = ops.prepare

    def prepare(*a: Any) -> Any:
        try:
            claim_motion(ops)
            seen.append("claimed")
        except BusRefused:
            seen.append("refused")
        return original(*a)

    ops.prepare = prepare  # type: ignore[method-assign, assignment]
    RoutineRunner(ops, ok(jog(3.0), jw()), clock).run()
    assert seen == ["refused"]
    claim_motion(ops)()


def test_a_second_runner_on_a_busy_ops_is_refused_before_prepare() -> None:
    clock = TickClock()
    ops = GoalOps(clock)
    release = claim_motion(ops)
    runner = RoutineRunner(ops, ok(jog(3.0), jw()), clock)
    with pytest.raises(BusRefused):
        runner.start()
    assert ops.calls == []
    release()


# -- 4. the final setpoint is written once before done ----------------------------------------


def test_the_final_setpoint_is_written_before_done_with_no_fresh_read_before_the_hold() -> None:
    plan = ok(jog(3.0, 10.0), jw())
    ops = run_plan(plan)
    assert ops.goals[-1] == round(ZERO + 153.0 * PER)
    assert ops.calls[-2:] == ["goal", "hold"]


# -- P8 re-review: a trajectory honours the config speed limit, and an edge start can hold -----

CAL = {"span_lo": 0.0, "span_hi": 100.0, "start": 50.0, "velocity_max": 1.0}  # cap 20/s


def test_a_trajectory_faster_than_the_config_speed_limit_is_refused() -> None:
    req = {**traj((1.0, 60.0)), "duration_s": 1.0}
    msg = words(req, jw(**CAL))
    assert msg == "p1 would move faster than its config allows (1 deg/s): slow the routine down."


def test_a_sim_replay_shaped_trajectory_honours_the_config_speed_limit() -> None:
    req = {**traj((0.0, 50.0), (1.0, 50.5), (2.0, 53.0)), "duration_s": 2.0}
    out = plan_motion_routine(req, [jw(**CAL)], from_sim={"run_id": "r1"})
    assert isinstance(out, RoutineRefusal) and "faster than its config allows" in out.words


def test_a_trajectory_within_the_config_speed_limit_is_accepted() -> None:
    plan = ok({**traj((1.0, 50.5)), "duration_s": 1.0}, jw(**CAL)).plan
    assert plan.joints[0].speed == pytest.approx(0.5)


def test_a_trajectory_at_the_config_speed_limit_reports_config() -> None:
    plan = ok({**traj((1.0, 51.0)), "duration_s": 1.0}, jw(**CAL)).plan
    assert plan.joints[0].bound == "config"


def test_a_trajectory_waypoint_at_an_edge_start_holds_there() -> None:
    joint = jw(span_lo=0.0, span_hi=100.0, start=0.0)  # margin 5: start is inside it
    plan = ok(traj((1.0, 0.0), (2.0, 0.0)), joint).plan
    assert setpoints(plan, 1.5) == {"p1": 0.0} and plan.joints[0].lower == 0.0
