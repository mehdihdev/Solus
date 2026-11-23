"""SOLUSDEV-326 P8-T3: the driver loop, against a fake MotionOps and a fake clock."""

from collections.abc import Callable, Mapping, Sequence
from typing import Any

import pytest
from livebench.hardware.motion import PrepareWire
from livebench.hardware.motion_plan import PlannedRoutine, plan_motion_routine
from livebench.hardware.motion_runner import GAP_S, TICK_S, RoutineRunner
from livebench.recognition.active import MAX_DURATION_SECONDS

ZERO, PER = 2048.0, 10.0  # ticks = 2048 + unit * 10


class FakeClock:
    def __init__(self) -> None:
        self.t = 100.0
        self.on_sleep: Callable[[float], None] | None = None

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds
        if self.on_sleep:
            self.on_sleep(self.t)


class FakeOps:
    """A perfect servo: present follows the last goal unless frozen."""

    def __init__(self, clock: FakeClock, start_ticks: int = 2048) -> None:
        self.clock = clock
        self.closed = False
        self.calls: list[str] = []
        self.goals: list[int] = []
        self.pos = start_ticks
        self.frozen = False
        self.age = 0.0
        self.goal_ok = True
        self.goal_raises = False
        self.prepare_ok = True
        self.prepare_raises = False
        self.hold_result = True
        self.present_raises = False
        self.during_prepare: Callable[[], None] | None = None
        self.prepare_takes = 0.0

    def prepare(self, ids: Sequence[int], torque: float, speed: int, accel: int) -> PrepareWire:
        self.calls.append("prepare")
        self.clock.t += self.prepare_takes
        if self.during_prepare:
            self.during_prepare()
        if self.prepare_raises:
            raise RuntimeError("bus")
        return {
            "joints": [
                {"id": i, "before": {}, "after": {}, "verified": self.prepare_ok} for i in ids
            ]
        }

    def goal(self, servo_id: int, ticks: int) -> bool:
        self.calls.append("goal")
        if self.goal_raises:
            raise OSError("write")
        self.goals.append(ticks)
        if not self.frozen:
            self.pos = ticks
        return self.goal_ok

    def present(self) -> tuple[float, Mapping[int, int]]:
        self.calls.append("present")
        if self.present_raises:
            raise OSError("read")
        return self.clock.t - self.age, {1: self.pos}

    def hold(self, ids: Sequence[int]) -> Mapping[int, bool]:
        self.calls.append("hold")
        return {i: self.hold_result for i in ids}

    def close(self) -> None:
        self.closed = True


def planned(by: float = 10.0, speed: float = 10.0, kind: str = "jog") -> PlannedRoutine:
    joint = {
        "part_id": "p1",
        "label": "p1",
        "servo_id": 1,
        "unit": "deg",
        "span_lo": -100.0,
        "span_hi": 100.0,
        "start": 0.0,
        "zero_tick": ZERO,
        "ticks_per_unit": PER,
    }
    req: dict[str, Any] = {"routine": kind, "joint": "p1", "by": by, "speed": speed}
    out = plan_motion_routine(req, [joint])
    assert isinstance(out, PlannedRoutine), out
    return out


def long_move() -> PlannedRoutine:
    """0 -> 38 deg in 1 s, then held to 4 s (span 200: tracking limit 20 deg)."""
    joint = {
        "part_id": "p1",
        "label": "p1",
        "servo_id": 1,
        "unit": "deg",
        "span_lo": -100.0,
        "span_hi": 100.0,
        "start": 0.0,
        "zero_tick": ZERO,
        "ticks_per_unit": PER,
    }
    wps = [{"t_s": 1.0, "positions": [{"joint": "p1", "position": 38.0}]}]
    out = plan_motion_routine(
        {"routine": "joint_trajectory", "duration_s": 4.0, "waypoints": wps}, [joint]
    )
    assert isinstance(out, PlannedRoutine), out
    return out


def run(
    ops_setup: Callable[[FakeOps, FakeClock], None] | None = None,
    plan: PlannedRoutine | None = None,
) -> tuple[RoutineRunner, FakeOps, FakeClock]:
    clock = FakeClock()
    ops = FakeOps(clock)
    if ops_setup:
        ops_setup(ops, clock)
    runner = RoutineRunner(ops, plan or planned(), clock)
    runner.run()
    return runner, ops, clock


def test_done_writes_the_final_setpoint_then_holds_once_and_keeps_torque() -> None:
    runner, ops, _ = run()
    out = runner.outcome
    assert out is not None and out.reason == "done" and out.held_verified is True
    assert out.torque_verified is True and out.hold_note is None
    assert ops.calls.count("hold") == 1 and ops.calls.count("prepare") == 1
    assert ops.calls[-2:] == ["goal", "hold"]  # the final setpoint, then the hold
    assert ops.calls[0] == "prepare" and "goal" in ops.calls
    assert runner.status()["state"] == "ended" and runner.status()["reason"] == "done"


def test_goals_step_at_most_one_tick_of_speed_and_each_is_read_back() -> None:
    _, ops, _ = run()
    step = 10.0 * TICK_S * PER  # 10 deg/s
    prev = 2048
    for g in ops.goals:
        assert abs(g - prev) <= step + 1
        prev = g
    assert ops.goals[-1] > 2048 + 80  # it did move toward +10 deg


def test_stop_ends_at_next_tick_writes_no_goal_after_and_holds_stopped() -> None:
    clock = FakeClock()
    ops = FakeOps(clock)
    runner = RoutineRunner(ops, planned(), clock)
    seen: list[int] = []

    def stop_at(t: float) -> None:
        if t >= 100.3 and not seen:
            seen.append(len(ops.goals))
            runner.stop("stopped")
            runner.stop("finding")  # idempotent: the first reason wins

    clock.on_sleep = stop_at
    runner.run()
    assert runner.outcome is not None and runner.outcome.reason == "stopped"
    assert len(ops.goals) == seen[0] and ops.calls.count("hold") == 1


def test_stop_during_prepare_holds_and_commands_nothing() -> None:
    clock = FakeClock()
    ops = FakeOps(clock)
    runner = RoutineRunner(ops, planned(), clock)
    ops.during_prepare = lambda: runner.stop("stopped")
    runner.run()
    assert runner.outcome is not None and runner.outcome.reason == "stopped"
    assert ops.goals == [] and ops.calls.count("hold") == 1


def test_closed_port_writes_nothing_more() -> None:
    clock = FakeClock()
    ops = FakeOps(clock)
    runner = RoutineRunner(ops, planned(), clock)

    def close_at(t: float) -> None:
        if t >= 100.3:
            ops.closed = True

    clock.on_sleep = close_at
    runner.run()
    n = len(ops.goals)
    assert runner.outcome is not None and runner.outcome.reason == "session_ended"
    assert ops.calls.count("hold") == 0 and n > 0
    assert runner.outcome.held_verified is None


def test_stream_gap_holds() -> None:
    def setup(ops: FakeOps, clock: FakeClock) -> None:
        clock.on_sleep = lambda t: setattr(ops, "age", GAP_S + 0.1) if t >= 100.3 else None

    runner, ops, _ = run(setup)
    assert runner.outcome is not None and runner.outcome.reason == "stream_gap"
    assert ops.calls.count("hold") == 1


def test_present_read_failure_is_a_gap() -> None:
    def setup(ops: FakeOps, clock: FakeClock) -> None:
        clock.on_sleep = lambda t: setattr(ops, "present_raises", True) if t >= 100.3 else None

    runner, _, _ = run(setup)
    assert runner.outcome is not None and runner.outcome.reason == "stream_gap"


def test_a_hold_that_fell_back_to_the_last_sweep_says_so() -> None:
    runner, ops, _ = run(lambda o, c: setattr(o, "hold_used_sweep", True))
    assert runner.outcome is not None and runner.outcome.reason == "done"
    assert runner.outcome.hold_note is not None and "sweep" in runner.outcome.hold_note


def test_a_hold_with_a_fresh_read_has_no_note() -> None:
    runner, ops, _ = run(lambda o, c: None)
    assert runner.outcome is not None and runner.outcome.hold_note is None


def test_tracking_error_for_half_a_second_holds() -> None:
    runner, ops, _ = run(lambda o, c: setattr(o, "frozen", True), long_move())
    assert runner.outcome is not None and runner.outcome.reason == "tracking"
    assert ops.calls.count("hold") == 1


def test_start_drift_holds_before_any_goal() -> None:
    runner, ops, _ = run(lambda o, c: setattr(o, "pos", 2048 + 50))  # 5 deg > 2 % of 200
    assert runner.outcome is not None and runner.outcome.reason == "start_drift"
    assert ops.goals == [] and ops.calls.count("hold") == 1


def test_readback_mismatch_is_uncertain_and_never_retried() -> None:
    runner, ops, _ = run(lambda o, c: setattr(o, "goal_ok", False))
    assert runner.outcome is not None and runner.outcome.reason == "uncertain"
    assert len(ops.goals) == 1 and ops.calls.count("hold") == 1


def test_goal_write_error_is_uncertain_and_never_retried() -> None:
    runner, ops, _ = run(lambda o, c: setattr(o, "goal_raises", True))
    assert runner.outcome is not None and runner.outcome.reason == "uncertain"
    assert ops.calls.count("goal") == 1 and ops.calls.count("hold") == 1


@pytest.mark.parametrize("field", ["prepare_ok", "prepare_raises"])
def test_prepare_failure_writes_nothing_after_it(field: str) -> None:
    runner, ops, _ = run(lambda o, c: setattr(o, field, field == "prepare_raises"))
    assert runner.outcome is not None and runner.outcome.reason == "prepare_failed"
    assert runner.outcome.torque_verified is False
    assert ops.calls == ["prepare"]


def test_hold_failure_is_reported_never_retried() -> None:
    runner, ops, _ = run(lambda o, c: setattr(o, "hold_result", False))
    assert runner.outcome is not None and runner.outcome.reason == "done"
    assert runner.outcome.held_verified is False and ops.calls.count("hold") == 1


def test_hard_cap_ends_a_routine_that_overran() -> None:
    runner, ops, _ = run(lambda o, c: setattr(o, "prepare_takes", MAX_DURATION_SECONDS + 20))
    assert runner.outcome is not None and runner.outcome.reason == "timeout"
    assert ops.goals == []


def test_external_session_end_reason_writes_nothing() -> None:
    clock = FakeClock()
    ops = FakeOps(clock)
    runner = RoutineRunner(ops, planned(), clock)
    runner.stop("session_ended")
    runner.run()
    assert runner.outcome is not None and runner.outcome.reason == "session_ended"
    assert ops.calls == ["prepare"] or ops.calls == []


def test_status_reports_progress_and_positions() -> None:
    clock = FakeClock()
    ops = FakeOps(clock)
    runner = RoutineRunner(ops, planned(), clock)
    assert runner.status()["state"] == "preparing"
    snaps: list[Any] = []
    clock.on_sleep = lambda t: snaps.append(runner.status()) if t >= 100.5 and not snaps else None
    runner.run()
    mid = snaps[0]
    assert mid["state"] == "moving" and mid["total_s"] == pytest.approx(1.0)
    assert mid["line"].startswith("Moving: ") and "s of 1 s" in mid["line"]
    assert "p1" in mid["positions"]


def test_stop_after_the_end_is_a_no_op() -> None:
    runner, ops, _ = run()
    before = list(ops.calls)
    runner.stop("stopped")
    assert ops.calls == before and runner.outcome is not None and runner.outcome.reason == "done"


def test_runs_as_a_thread_on_the_real_clock() -> None:
    joint = {
        "part_id": "p1",
        "label": "p1",
        "servo_id": 1,
        "unit": "deg",
        "span_lo": -100.0,
        "span_hi": 100.0,
        "start": 0.0,
        "zero_tick": ZERO,
        "ticks_per_unit": PER,
    }
    out = plan_motion_routine({"routine": "jog", "joint": "p1", "by": 3.0, "speed": 10.0}, [joint])
    assert isinstance(out, PlannedRoutine)

    class RealOps(FakeOps):
        def present(self) -> tuple[float, Mapping[int, int]]:
            import time

            return time.monotonic(), {1: self.pos}

    ops = RealOps(FakeClock())
    runner = RoutineRunner(ops, out)
    runner.start()
    runner.join(5)
    assert runner.outcome is not None and runner.outcome.reason == "done"


def test_a_thread_that_cannot_start_releases_the_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    clock = FakeClock()
    ops = FakeOps(clock)
    runner = RoutineRunner(ops, planned(), clock)

    def boom(self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", boom)
    with pytest.raises(RuntimeError):
        runner.start()
    monkeypatch.undo()
    RoutineRunner(ops, planned(), clock).run()  # the claim is free again
