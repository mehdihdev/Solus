"""SOLUSDEV-326 P8-T3: the pure routine planner."""

from typing import Any

import pytest
from livebench.hardware.motion_plan import (
    PlannedRoutine,
    RoutineRefusal,
    plan_motion_routine,
    setpoints,
)
from livebench.recognition.active import TICK_S


def jw(part: str = "p1", **over: Any) -> dict[str, Any]:
    base = {
        "part_id": part,
        "label": part,
        "servo_id": 1,
        "unit": "deg",
        "span_lo": -100.0,
        "span_hi": 100.0,  # span 200: cap 40 deg, speed cap 40 deg/s, margin 10 deg
        "start": 0.0,
        "zero_tick": 2048.0,
        "ticks_per_unit": 11.0,
    }
    return {**base, **over}


def planned_ok(req: dict[str, Any], joints: list[dict[str, Any]] | None = None) -> PlannedRoutine:
    out = plan_motion_routine(req, joints or [jw()])
    assert isinstance(out, PlannedRoutine), out
    return out


def refusal_words(req: dict[str, Any], joints: list[dict[str, Any]] | None = None) -> str:
    out = plan_motion_routine(req, joints or [jw()])
    assert isinstance(out, RoutineRefusal), out
    return out.words


JOG = {"routine": "jog", "joint": "p1", "by": 10.0, "speed": 10.0}


def traj(*wps: tuple[float, dict[str, float]], duration: float = 4.0) -> dict[str, Any]:
    return {
        "routine": "joint_trajectory",
        "duration_s": duration,
        "waypoints": [
            {"t_s": t, "positions": [{"joint": j, "position": v} for j, v in pose.items()]}
            for t, pose in wps
        ],
    }


def test_jog_goes_start_to_target_with_duration_from_speed() -> None:
    p = planned_ok(JOG).plan
    assert p.kind == "jog" and p.duration_s == pytest.approx(1.0)
    assert setpoints(p, 0) == {"p1": 0.0}
    assert setpoints(p, 0.5)["p1"] == pytest.approx(5.0)
    assert setpoints(p, 9)["p1"] == pytest.approx(10.0)
    assert p.joints[0].bound == "request"


def test_jog_default_speed_is_half_the_cap() -> None:
    p = planned_ok({"routine": "jog", "joint": "p1", "by": 10.0}).plan
    assert p.joints[0].speed == pytest.approx(20.0)


def test_jog_over_magnitude_cap_refused() -> None:
    assert "more than 20% of its range" in refusal_words({**JOG, "by": 41.0})


def test_jog_speed_clamped_by_config_and_cap() -> None:
    cfg = planned_ok(JOG | {"speed": 30.0}, [jw(velocity_max=5.0)]).plan.joints[0]
    assert (cfg.speed, cfg.bound) == (5.0, "config")
    cap = planned_ok(JOG | {"speed": 500.0}).plan.joints[0]
    assert (cap.speed, cap.bound) == (40.0, "cap")


def test_jog_duration_over_five_seconds_refused() -> None:
    assert refusal_words(JOG | {"speed": 1.0}) == "A routine lasts at most 5 seconds."


def test_config_limit_clamps_and_wins() -> None:
    j = planned_ok(JOG | {"by": 30.0}, [jw(config_hi=12.0)]).plan.joints[0]
    assert (j.requested_upper, j.upper, j.bound) == (30.0, 12.0, "config")


def test_calibration_margin_clamps() -> None:
    j = planned_ok(JOG | {"by": 30.0}, [jw(start=65.0)]).plan.joints[0]
    assert j.upper == pytest.approx(90.0) and j.bound == "calibration"


def test_uncalibrated_joint_refused() -> None:
    assert "Calibrate it first" in refusal_words(JOG, [jw(span_lo=None)])


def test_unknown_joint_refused() -> None:
    assert "is not a joint" in refusal_words(JOG | {"joint": "nope"})


def test_sweep_shape_and_bounds() -> None:
    req = {
        "routine": "sweep",
        "sweep": {"joint": "p1", "lower": -10.0, "upper": 10.0, "speed": 20.0},
        "duration_s": 5.0,
    }
    p = planned_ok(req).plan
    assert p.kind == "sweep"
    seen = [setpoints(p, i * TICK_S)["p1"] for i in range(51)]
    assert min(seen) >= -10.0 - 1e-9 and max(seen) <= 10.0 + 1e-9
    assert max(seen) == pytest.approx(10.0) and min(seen) == pytest.approx(-10.0)


def test_sweep_unordered_and_over_duration_refused() -> None:
    sw = {"joint": "p1", "lower": 5.0, "upper": 5.0, "speed": 10.0}
    got = refusal_words({"routine": "sweep", "sweep": sw, "duration_s": 2})
    assert "lower end must be below" in got
    sw = {"joint": "p1", "lower": -5.0, "upper": 5.0, "speed": 10.0}
    got = refusal_words({"routine": "sweep", "sweep": sw, "duration_s": 6})
    assert "at most 5 seconds" in got


def test_sweep_over_magnitude_refused() -> None:
    sw = {"joint": "p1", "lower": -5.0, "upper": 50.0, "speed": 10.0}
    assert "more than 20%" in refusal_words({"routine": "sweep", "sweep": sw, "duration_s": 2})


def test_trajectory_interpolates_and_holds_after_last_waypoint() -> None:
    p = planned_ok(traj((0.0, {"p1": 0.0}), (2.0, {"p1": 20.0}), (3.0, {"p1": 0.0}))).plan
    assert setpoints(p, 1.0)["p1"] == pytest.approx(10.0)
    assert setpoints(p, 2.5)["p1"] == pytest.approx(10.0)
    assert setpoints(p, 3.9)["p1"] == pytest.approx(0.0)
    assert p.duration_s == 4.0


def test_trajectory_without_t0_starts_from_the_real_start() -> None:
    p = planned_ok(traj((2.0, {"p1": 20.0})), [jw(start=4.0)]).plan
    assert setpoints(p, 0)["p1"] == 4.0
    assert setpoints(p, 1.0)["p1"] == pytest.approx(12.0)


def test_trajectory_segment_too_fast_refused() -> None:
    got = refusal_words(traj((0.0, {"p1": 0.0}), (0.5, {"p1": 30.0})))
    assert "faster than 20% of its range a second" in got


def test_trajectory_caps() -> None:
    many = [jw(f"j{i}", servo_id=i) for i in range(9)]
    pose = {f"j{i}": 1.0 for i in range(9)}
    assert refusal_words(traj((1.0, pose)), many) == "A routine moves at most 8 joints."
    wps = [(i * 0.2, {"p1": 1.0}) for i in range(17)]
    assert refusal_words(traj(*wps)) == "A routine has at most 16 waypoints."
    got = refusal_words(traj((0.0, {"p1": 0.0}), duration=6.0))
    assert got == "A routine lasts at most 5 seconds."
    assert "Waypoint times must rise" in refusal_words(traj((2.0, {"p1": 1.0}), (1.0, {"p1": 2.0})))
    assert "Waypoint times must rise" in refusal_words(traj((5.0, {"p1": 1.0}), duration=4.0))


def test_trajectory_same_joint_set_per_waypoint() -> None:
    js = [jw("a"), jw("b", servo_id=2)]
    got = refusal_words(traj((1.0, {"a": 1.0, "b": 1.0}), (2.0, {"a": 2.0})), js)
    assert "same joints" in got


def test_trajectory_clamps_target_and_shows_bound() -> None:
    p = planned_ok(traj((2.0, {"p1": 30.0})), [jw(config_hi=15.0)]).plan
    j = p.joints[0]
    assert (j.requested_upper, j.upper, j.bound) == (30.0, 15.0, "config")
    assert setpoints(p, 3.0)["p1"] == pytest.approx(15.0)


@pytest.mark.parametrize(
    "req",
    [
        JOG,
        {
            "routine": "sweep",
            "sweep": {"joint": "p1", "lower": -3.0, "upper": 20.0, "speed": 40.0},
            "duration_s": 5.0,
        },
        traj((0.0, {"p1": 0.0}), (1.0, {"p1": 25.0}), (2.0, {"p1": -15.0})),
    ],
)
def test_setpoints_never_jump_more_than_one_tick_step(req: dict[str, Any]) -> None:
    p = planned_ok(req).plan
    last = setpoints(p, 0)["p1"]
    for i in range(1, int(p.duration_s / TICK_S) + 1):
        now = setpoints(p, i * TICK_S)["p1"]
        assert abs(now - last) <= p.joints[0].speed * TICK_S + 1e-9
        last = now


def test_wire_round_trip_and_units() -> None:
    planned = planned_ok(JOG)
    again = PlannedRoutine.from_wire(planned.to_wire())
    assert again.plan == planned.plan and again.servo_ids == {"p1": 1}
    assert again.to_ticks("p1", 10.0) == 2048 + 110
    assert again.to_unit("p1", 2048 + 110) == pytest.approx(10.0)


def test_from_wire_rejects_garbage() -> None:
    with pytest.raises(ValueError):
        PlannedRoutine.from_wire({"kind": "jog"})


def test_from_sim_marks_the_plan() -> None:
    out = plan_motion_routine(JOG, [jw()], from_sim={"run_id": "r1"})
    assert isinstance(out, PlannedRoutine) and out.plan.from_sim_run == "r1"


@pytest.mark.parametrize(
    "bad", [{}, {"routine": "spin"}, {**JOG, "by": "x"}, {**JOG, "by": float("nan")}]
)
def test_malformed_requests_are_refusals_not_crashes(bad: dict[str, Any]) -> None:
    assert isinstance(plan_motion_routine(bad, [jw()]), RoutineRefusal)
