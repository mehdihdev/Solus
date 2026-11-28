"""SOLUSDEV-330 P12-11 (spec 1.6): the runner's late checks, the no-hold-after-a-stall rule, R20.

A fake `MotionOps` and the runner's injectable clock: a sleep or a goal call takes exactly the
time a test gives it. With `late_checks` (a routine behind a robot computer) a tick that starts
more than 0.25 s late, or a goal that returns more than 0.25 s after its tick began, ends
`slow_link` and no further goal is written. Without it (a bus on this computer) the same timings
never end `slow_link`. On every runner an ops call longer than 0.5 s means no hold is written.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

import pytest
from livebench.hardware.bus_ops import BusRefused
from livebench.hardware.channel import as_bus_port
from livebench.hardware.motion import PrepareWire
from livebench.hardware.motion_plan import PlannedRoutine, plan_motion_routine
from livebench.hardware.motion_runner import (
    GAP_S,
    LATE_TICK_S,
    NO_HOLD_NOTE,
    STALL_S,
    TICK_S,
    RoutineRunner,
)
from livebench.plugins.feetech.feetech_codec import FeetechBus, FeetechCodec
from livebench.plugins.feetech.feetech_driver import _FeetechJoint
from livebench.plugins.feetech.feetech_motion import FeetechMotionOps
from livebench.stream import remote_bus_gate, routed_motion
from servo_bus_sim import ServoBusSim, SimServo
from solus_api.hardware.config import CalibrationMode

_ZERO, _PER = 2048.0, 10.0  # ticks = 2048 + degrees x 10
_LABELS: Final = {1: "shoulder", 2: "elbow"}
_R20_ELBOW: Final = "elbow moved while Solus prepared it, so Solus wrote nothing more to it. " + (
    "Nothing moved."
)
_GOALS_A_TICK: Final = 2
_SL_TORQUE_ENABLE: Final = 40  # the register address prepare turns torque on at


class _SlClock:
    """Virtual time: a sleep advances by what was asked plus the test's lateness for it."""

    def __init__(self) -> None:
        self.t, self.sleeps = 100.0, 0
        self.late: dict[int, float] = {}  # sleep number (1-based) -> extra seconds
        self.asked: list[float] = []  # every sleep's asked seconds, in order
        self.on_sleep: Callable[[int], None] | None = None  # called with the sleep's number

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps += 1
        self.asked.append(seconds)
        self.t += seconds + self.late.get(self.sleeps, 0.0)
        if self.on_sleep is not None:
            self.on_sleep(self.sleeps)


class _SlOps:
    """Two perfect servos (ids 1 and 2); a goal call may take time, fail or raise."""

    def __init__(self, clock: _SlClock) -> None:
        self.clock, self.closed = clock, False
        self.calls: list[str] = []
        self.goals: list[tuple[int, int]] = []
        self.pos = {1: 2048, 2: 2048}
        self.goal_takes: dict[int, float] = {}  # goal number (1-based) -> seconds
        self.goal_fails: dict[int, str] = {}  # goal number -> "false" | "raise"
        self.verified = {1: True, 2: True}
        self.prepare_raises = False
        self.prepare_takes = 0.0  # prepare holds the bus this long: no sweep finishes meanwhile
        self.fresh_after = 0  # the sweep's stamp stays prepare's start until this many sleeps
        self.swept = clock.t

    def prepare(self, ids: Sequence[int], torque: float, speed: int, accel: int) -> PrepareWire:
        self.calls.append("prepare")
        self.swept = self.clock.t
        self.clock.t += self.prepare_takes
        if self.prepare_raises:
            raise OSError("bus")
        joints: list[Any] = []
        for i in ids:
            joints.append({"id": i, "before": {}, "after": {}, "verified": self.verified[i]})
            if not self.verified[i]:
                break  # the plugin stops at the first unverified joint
        return {"joints": joints}

    def goal(self, servo_id: int, ticks: int) -> bool:
        self.calls.append("goal")
        number = len(self.goals) + 1
        self.clock.t += self.goal_takes.get(number, 0.0)
        self.goals.append((servo_id, ticks))
        failure = self.goal_fails.get(number)
        if failure == "raise":
            raise OSError("link")
        self.pos[servo_id] = ticks
        return failure is None

    def present(self) -> tuple[float, Mapping[int, int]]:
        fresh = self.clock.sleeps >= self.fresh_after
        return (self.clock.t if fresh else self.swept), dict(self.pos)

    def hold(self, ids: Sequence[int]) -> Mapping[int, bool]:
        self.calls.append("hold")
        return dict.fromkeys(ids, True)

    def close(self) -> None:
        self.closed = True


def _sl_joint(servo_id: int) -> dict[str, Any]:
    return {
        "part_id": f"p{servo_id}",
        "label": _LABELS[servo_id],
        "servo_id": servo_id,
        "unit": "deg",
        "span_lo": -100.0,
        "span_hi": 100.0,
        "start": 0.0,
        "zero_tick": _ZERO,
        "ticks_per_unit": _PER,
    }


def _sl_plan() -> PlannedRoutine:
    """Both joints 0 -> 5 deg in 1 s, held to 2 s: two goals a tick, twenty ticks."""
    pose = [{"joint": "p1", "position": 5.0}, {"joint": "p2", "position": 5.0}]
    request = {
        "routine": "joint_trajectory",
        "duration_s": 2.0,
        "waypoints": [{"t_s": 1.0, "positions": pose}],
    }
    out = plan_motion_routine(request, [_sl_joint(1), _sl_joint(2)])
    assert isinstance(out, PlannedRoutine), out
    return out


def _sl_run(late_checks: bool | None, **setup: Any) -> tuple[RoutineRunner, _SlOps, _SlClock]:
    """Run to the end; `late_checks=None` builds the runner as `livebench.local` does."""
    clock = _SlClock()
    ops = _SlOps(clock)
    clock.late = setup.pop("late", {})
    for name, value in setup.items():
        setattr(ops, name, value)
    if late_checks is None:
        runner = RoutineRunner(ops, _sl_plan(), clock)
    else:
        runner = RoutineRunner(ops, _sl_plan(), clock, late_checks=late_checks)
    runner.run()
    assert runner.outcome is not None
    return runner, ops, clock


def test_the_numbers_and_the_local_note() -> None:
    assert (LATE_TICK_S, STALL_S) == (0.25, 0.5)
    assert NO_HOLD_NOTE == "No hold was written: the link stalled."


# --------------------------------------------------------------------------- late checks


def test_a_tick_started_late_ends_slow_link_with_no_further_goal() -> None:
    runner, ops, _ = _sl_run(True, late={3: 0.3})  # tick 3 starts 0.3 s after its slot
    assert runner.outcome is not None and runner.outcome.reason == "slow_link"
    assert len(ops.goals) == 3 * _GOALS_A_TICK  # ticks 0, 1 and 2 only
    assert ops.calls[-1] == "hold" and runner.outcome.held_verified is True  # not a stall
    assert runner.status()["reason"] == "slow_link"


def test_a_goal_returning_late_ends_slow_link_before_the_next_joint() -> None:
    runner, ops, _ = _sl_run(True, goal_takes={3: 0.3})  # tick 1's first joint
    assert runner.outcome is not None and runner.outcome.reason == "slow_link"
    assert [sid for sid, _ in ops.goals] == [1, 2, 1]  # joint 2 of tick 1 never written
    assert runner.outcome.held_verified is True and runner.outcome.hold_note is None


@pytest.mark.parametrize("late_checks", [None, False])
@pytest.mark.parametrize(
    "setup",
    [
        pytest.param({"late": {3: 0.3}}, id="late_tick"),
        pytest.param({"goal_takes": {3: 0.3}}, id="late_goal"),
    ],
)
def test_without_late_checks_the_same_timings_never_end_slow_link(
    late_checks: bool | None, setup: dict[str, Any]
) -> None:
    runner, _, _ = _sl_run(late_checks, **setup)
    assert runner.outcome is not None and runner.outcome.reason == "done"
    assert runner.outcome.held_verified is True


def test_a_healthy_routine_with_late_checks_ends_done_and_holds() -> None:
    runner, ops, _ = _sl_run(True)
    assert runner.outcome is not None and runner.outcome.reason == "done"
    assert ops.calls[-1] == "hold" and runner.outcome.held_verified is True
    assert runner.outcome.hold_note is None


# --------------------------------------------------------------------------- the stall rule


@pytest.mark.parametrize("late_checks", [False, True])
@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        pytest.param("false", "uncertain", id="read_back_failed"),
        pytest.param("raise", "uncertain", id="raised"),
    ],
)
def test_a_goal_call_over_half_a_second_writes_no_hold(
    late_checks: bool, failure: str, reason: str
) -> None:
    runner, ops, _ = _sl_run(late_checks, goal_takes={3: 0.6}, goal_fails={3: failure})
    out = runner.outcome
    assert out is not None and out.reason == reason
    assert "hold" not in ops.calls and len(ops.goals) == 3
    assert out.held_verified is None and out.hold_note == NO_HOLD_NOTE


def test_a_slow_goal_that_landed_ends_slow_link_with_no_hold() -> None:
    runner, ops, _ = _sl_run(True, goal_takes={3: 0.6})
    out = runner.outcome
    assert out is not None and out.reason == "slow_link"
    assert "hold" not in ops.calls and (out.held_verified, out.hold_note) == (None, NO_HOLD_NOTE)


def test_a_slow_prepare_and_a_stop_write_no_hold() -> None:
    clock = _SlClock()
    ops = _SlOps(clock)
    runner = RoutineRunner(ops, _sl_plan(), clock)
    original = ops.prepare

    def slow_prepare(ids: Sequence[int], torque: float, speed: int, accel: int) -> PrepareWire:
        clock.t += 0.6
        runner.stop()
        return original(ids, torque, speed, accel)

    ops.prepare = slow_prepare  # type: ignore[method-assign]
    runner.run()
    out = runner.outcome
    assert out is not None and out.reason == "stopped" and ops.goals == []
    assert "hold" not in ops.calls and (out.held_verified, out.hold_note) == (None, NO_HOLD_NOTE)


# ------------------------------------------------- K10 (a): after prepare, a sweep newer than it


@pytest.mark.parametrize("late_checks", [None, True])
def test_a_slow_prepare_waits_for_a_fresh_sweep_then_runs_the_whole_plan(
    late_checks: bool | None,
) -> None:
    """Prepare held the bus 0.6 s, so the last sweep predates it: the runner waits (half a tick
    a pass) for a newer one and starts the plan's clock after it, so no tick of the plan is lost."""
    runner, ops, clock = _sl_run(late_checks, prepare_takes=0.6, fresh_after=3)
    out = runner.outcome
    assert out is not None and out.reason == "done" and out.torque_verified is True
    assert ops.calls[-1] == "hold" and (out.held_verified, out.hold_note) == (True, None)
    assert clock.asked[:3] == [TICK_S / 2] * 3
    _, quick, _ = _sl_run(late_checks)
    assert ops.goals == quick.goals  # the same goals as a routine whose prepare was quick


def test_a_sweep_that_never_refreshes_after_prepare_ends_stream_gap_after_gap_s() -> None:
    runner, ops, clock = _sl_run(True, prepare_takes=0.6, fresh_after=10**6)
    out = runner.outcome
    assert out is not None and out.reason == "stream_gap" and ops.goals == []
    assert set(clock.asked) == {TICK_S / 2}  # polled at half a tick, nothing else
    assert GAP_S <= sum(clock.asked) <= GAP_S + TICK_S
    assert "hold" not in ops.calls and (out.held_verified, out.hold_note) == (None, NO_HOLD_NOTE)


def test_a_stop_while_waiting_for_the_sweep_ends_stopped_with_no_goal() -> None:
    clock = _SlClock()
    ops = _SlOps(clock)
    ops.prepare_takes, ops.fresh_after = 0.6, 10**6
    runner = RoutineRunner(ops, _sl_plan(), clock, late_checks=True)
    clock.on_sleep = lambda number: runner.stop() if number == 2 else None
    runner.run()
    out = runner.outcome
    assert out is not None and out.reason == "stopped" and ops.goals == []
    assert clock.sleeps == 2  # the Stop is seen on the very next pass
    assert "hold" not in ops.calls and (out.held_verified, out.hold_note) == (None, NO_HOLD_NOTE)


@pytest.mark.parametrize("late_checks", [False, True])
def test_a_goal_call_of_a_fifth_of_a_second_still_holds(late_checks: bool) -> None:
    runner, ops, _ = _sl_run(late_checks, goal_takes={3: 0.2}, goal_fails={3: "false"})
    out = runner.outcome
    assert out is not None and out.reason == "uncertain"
    assert ops.calls[-1] == "hold" and out.held_verified is True and out.hold_note is None


# --------------------------------------------------------------------------- R20


@pytest.mark.parametrize("late_checks", [None, True])
def test_a_joint_that_moved_during_prepare_is_named(late_checks: bool | None) -> None:
    runner, ops, _ = _sl_run(late_checks, verified={1: True, 2: False})
    out = runner.outcome
    assert out is not None and (out.reason, out.torque_verified) == ("prepare_failed", False)
    assert ops.calls == ["prepare"] and out.held_verified is None
    assert out.hold_note == _R20_ELBOW


def test_a_prepare_that_raised_names_no_joint() -> None:
    runner, ops, _ = _sl_run(True, prepare_raises=True)
    out = runner.outcome
    assert out is not None and out.reason == "prepare_failed"
    assert ops.calls == ["prepare"] and (out.held_verified, out.hold_note) == (None, None)


# ------------------------------------- K10 (a): the routed fit counts prepare (routed_motion.py)


def _sl_fit(
    monkeypatch: pytest.MonkeyPatch,
    ms: float,
    joints: int,
    motors: int,
    writes: tuple[float, ...] = (),
) -> object:
    stats = {"reads_ms": (ms,) * 64, "writes_ms": writes, "others_ms": 0.0}
    monkeypatch.setattr(remote_bus_gate, "relayed_stats", lambda brain, ref: stats)
    return routed_motion.routed_fit("b-one", "usb:FIT1", joints, motors)


@pytest.mark.parametrize(
    ("ms", "joints", "motors", "words"),
    [
        pytest.param(
            4.0,
            6,
            6,
            "The robot computer answers too slowly to move 6 joints at 10 Hz (4 ms a bus "
            "exchange; at most 1 ms for this routine): move fewer joints or use a wired link. "
            "Nothing moved.",  # 6 x 8 + 1.2 x 6 x 4 = 76.8 fits; 23 x 6 x 8 > 500; 500 / 276
            id="six_joints_at_4_ms",
        ),
        pytest.param(
            6.0,
            2,
            2,
            "The robot computer answers too slowly to move 2 joints at 10 Hz (6 ms a bus "
            "exchange; at most 5 ms for this routine): move fewer joints or use a wired link. "
            "Nothing moved.",  # 24 + 14.4 fits; 23 x 2 x 12 = 552 > 500; floor(500 / 92) = 5
            id="two_joints_at_6_ms",
        ),
        pytest.param(
            11.0,
            1,
            1,
            "The robot computer answers too slowly to move 1 joint at 10 Hz (11 ms a bus "
            "exchange; at most 10 ms for this routine): move fewer joints or use a wired link. "
            "Nothing moved.",  # 22 + 13.2 fits; 23 x 22 = 506 > 500; floor(500 / 46) = 10
            id="one_joint_at_11_ms",
        ),
        pytest.param(
            15.0,
            1,
            1,
            "The robot computer answers too slowly to move 1 joint at 10 Hz (15 ms a bus "
            "exchange; at most 10 ms for this routine): move fewer joints or use a wired link. "
            "Nothing moved.",  # the review's case: 23 x 15 = 345 admitted it; prepare is 690
            id="one_joint_at_15_ms",
        ),
    ],
)
def test_the_fit_refuses_r5_a_plan_that_cannot_prepare_within_the_gap(
    monkeypatch: pytest.MonkeyPatch, ms: float, joints: int, motors: int, words: str
) -> None:
    """Prepare is at most 23 exchanges a joint, each under a change step: its input reset's
    settle (one relay round trip) and then the exchange (one more), where a sweep read, which
    `r95` measures, costs one. A plan it cannot finish within GAP_S never starts (the runner
    would end it `stream_gap` waiting for a sweep)."""
    with pytest.raises(BusRefused) as raised:
        _sl_fit(monkeypatch, ms, joints, motors)
    assert (raised.value.reason, str(raised.value)) == ("precondition", words)


@pytest.mark.parametrize(
    ("ms", "joints", "motors"),
    [
        pytest.param(2.0, 1, 6, id="one_joint_at_2_ms"),
        pytest.param(5.0, 2, 2, id="two_joints_at_the_edge"),  # 23 x 2 x 10 = 460
        pytest.param(1.0, 6, 6, id="six_joints_at_the_edge"),  # 23 x 6 x 2 = 276
        pytest.param(10.0, 1, 1, id="at_the_edge"),
    ],
)
def test_the_fit_admits_a_plan_that_prepares_within_the_gap(
    monkeypatch: pytest.MonkeyPatch, ms: float, joints: int, motors: int
) -> None:
    fit = _sl_fit(monkeypatch, ms, joints, motors)  # at the edge: 23 x (10 + 10) = 460 <= 500
    assert isinstance(fit, dict) and fit["measured"] == 64


_SL_R5: Final = (
    "The robot computer answers too slowly to move {} at 10 Hz ({} ms a bus exchange; at most {} "
    "ms for this routine): move fewer joints or use a wired link. Nothing moved."
)


@pytest.mark.parametrize(
    ("ms", "writes", "joints"),
    [
        pytest.param(10.0, (20.8,) * 64, 1, id="one_joint_full_ring"),  # 360 + 104 = 464
        pytest.param(5.0, (10.5,) * 64, 2, id="two_joints_full_ring"),  # 2 x (180 + 52.5)
        pytest.param(1.0, (2.2,) * 64, 6, id="six_joints_full_ring"),  # 6 x (36 + 11) = 282
        pytest.param(10.0, (15.0,) * 64, 1, id="writes_under_two_reads"),  # 23 x 20 = 460
        pytest.param(10.0, (30.0,) * 63, 1, id="sixty_three_writes"),  # never wrote: 460
    ],
)
def test_the_fit_admits_a_full_write_ring_whose_writes_hold_their_settle(
    monkeypatch: pytest.MonkeyPatch, ms: float, writes: tuple[float, ...], joints: int
) -> None:
    """The gate times a change-step write from before its settle to its reply (two round trips,
    measured on the real relay): a prepare's 18 reads cost two sweep reads each, its 5 writes
    the larger of the measured write and two sweep reads; each settle is counted once."""
    fit = _sl_fit(monkeypatch, ms, joints, joints, writes)
    assert isinstance(fit, dict) and fit["measured"] == 64


@pytest.mark.parametrize(
    ("ms", "writes", "joints", "words"),
    [
        pytest.param(11.0, (22.0,) * 64, 1, ("1 joint", 11, 10), id="one_joint_at_11_ms"),
        pytest.param(12.0, (25.0,) * 64, 1, ("1 joint", 13, 10), id="one_joint_at_12_ms"),
        pytest.param(6.0, (12.0,) * 64, 2, ("2 joints", 6, 5), id="two_joints_at_6_ms"),
        pytest.param(2.0, (4.0,) * 64, 6, ("6 joints", 2, 1), id="six_joints_at_2_ms"),
        pytest.param(11.0, (12.0,) * 64, 1, ("1 joint", 11, 10), id="writes_under_two_reads"),
    ],
)
def test_the_fit_refuses_r5_a_full_write_ring_that_cannot_prepare_within_the_gap(
    monkeypatch: pytest.MonkeyPatch,
    ms: float,
    writes: tuple[float, ...],
    joints: int,
    words: tuple[str, int, int],
) -> None:
    """11 / 22 ms: 36 x 11 + 5 x 22 = 506 > 500. The figure is the prepare's own round trip
    (its cost / 46), so it reads 11 ms, not the write's 22, against at most floor(500 / 46J)."""
    with pytest.raises(BusRefused) as raised:
        _sl_fit(monkeypatch, ms, joints, joints, writes)
    assert (raised.value.reason, str(raised.value)) == ("precondition", _SL_R5.format(*words))


@pytest.mark.parametrize(
    ("ms", "write", "joints", "motors"),
    [
        (8.0, 16.0, 1, 6),
        (4.0, 8.0, 2, 12),
        (1.0, 78.0, 1, 1),
        (9.2, 18.4, 1, 5),
        (11.0, 22.0, 1, 1),
    ],
)
def test_r5_s_exchange_figure_is_above_its_at_most_whichever_term_refused(
    monkeypatch: pytest.MonkeyPatch, ms: float, write: float, joints: int, motors: int
) -> None:
    """A full write ring refused by the 80 ms tick term while prepare fits (and the reverse):
    the sentence never reads an exchange time at or below its own "at most"."""
    with pytest.raises(BusRefused) as raised:
        _sl_fit(monkeypatch, ms, joints, motors, (write,) * 64)
    found = re.search(r"\((\d+) ms a bus exchange; at most (\d+) ms ", str(raised.value))
    assert found is not None and int(found[1]) > int(found[2]), str(raised.value)


def _sl_prepare_exchanges(torque: int) -> int:
    """Every exchange one joint's prepare makes on the emulated bus, torque off (0) or on (1)."""
    servo = SimServo(1, position=2000)
    servo.poke(_SL_TORQUE_ENABLE, torque)
    sim = ServoBusSim([servo])
    bus = FeetechBus(as_bus_port(sim), FeetechCodec(0))
    joint = _FeetechJoint(1, "j1", 4096, 2047, CalibrationMode.RANGE_0_100, (1000.0, 3000.0))
    ops = FeetechMotionOps(bus, threading.Lock(), [joint], lambda: (0.0, {1: 2000}))
    assert ops.prepare([1], 0.5, 100, 10)["joints"][0]["verified"]
    assert all(reply for _, reply in sim.transcript)  # every request answered: one exchange each
    return len(sim.transcript)


def test_the_prepare_term_is_the_plugins_own_count_in_both_torque_cases() -> None:
    """Torque off: 1 Present read, 5 reads before, 5 writes each read back, 1 second Present
    read before torque on, 5 reads after (22). Torque already on adds a second Present read
    before the goal (23). The fit counts the larger."""
    counts = [_sl_prepare_exchanges(torque) for torque in (0, 1)]
    assert counts == [22, 23]
    assert routed_motion.PREPARE_EXCHANGES == max(counts)


class _SlTrips:
    """Relay round trips per thread on the REAL `RemoteHost`: a reply wait ends one trip after
    the trip its request was written in (a pipelined request's reply too), as on a link whose
    every reply comes one round trip after its request."""

    def __init__(self, host: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self._mine = threading.local()
        self._sent: dict[int, int] = {}
        send, reply = host._send_request, host._reply

        def sent(op: str, args: dict[str, Any], deadline: float) -> int:
            rid: int = send(op, args, deadline)
            self._sent[rid] = self.now()
            return rid

        def replied(rid: int, deadline: float) -> dict[str, Any]:
            self._mine.trip = max(self.now(), self._sent.pop(rid, self.now()) + 1)
            out: dict[str, Any] = reply(rid, deadline)
            return out

        monkeypatch.setattr(host, "_send_request", sent)
        monkeypatch.setattr(host, "_reply", replied)

    def now(self) -> int:
        return int(getattr(self._mine, "trip", 0))

    def of(self, call: Callable[[], object]) -> int:
        start = self.now()
        call()
        return self.now() - start


def _sl_relayed_config(binding: str) -> Any:
    from solus_api.hardware.config import HardwareConfig

    part = "00000000-0000-0000-0000-000000005101"
    calibration = {"mode": "degrees", "values": {"range_min": 1024, "range_max": 3071}}
    return HardwareConfig.model_validate(
        {
            "robot_entity_id": "00000000-0000-0000-0000-000000000003",
            "identity": {"kind": "usb_serial", "binding": binding},
            "protocol": {"driver_id": "feetech-sts", "params": {"baud": 1_000_000}},
            "bus_map": [
                {
                    "protocol": "feetech-sts",
                    "address": "1",
                    "part_entity_id": part,
                    "model": "STS3215",
                }
            ],  # fmt: skip
            "parts": {part: {"calibration": calibration}},
            "provenance": {k: {"by": "user"} for k in ("identity", "protocol", "bus_map", "parts")},
        }
    )


async def test_a_prepare_exchange_costs_two_relay_round_trips_where_a_sweep_read_costs_one(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real relay, host, gate, guard and plugin prepare: a read outside a step (as the sweep's,
    which `r95` measures) is one round trip; under a change step its input reset's settle adds
    one; one joint's prepare (torque on: 23 exchanges) is 2 x 23. The fit's prepare term,
    18 x 2 x r95 + 5 x max(w95, 2 x r95), counts exactly that at one round trip a read (the gate
    times a change-step write from before its settle, so a measured w95 is two)."""
    import asyncio
    import time
    from uuid import UUID

    import relay_test_build as rtb
    from livebench.hardware.detection import enumerate_devices
    from livebench.hardware.motion import MOTION_PORTS
    from livebench.stream import remote_bus
    from solus_api.agent.interfaces import TelemetryWindow

    project, user = UUID(int=0x51), UUID(int=0x52)
    with rtb.RelayRig(tmp_path, monkeypatch, [SimServo(1, position=2000)]) as rig:
        rig.pty.servo(1).poke(_SL_TORQUE_ENABLE, 1)
        monkeypatch.setattr(remote_bus_gate, "_RBG_PERMITS", {})
        monkeypatch.setattr(remote_bus_gate, "_RBG_GATED", {})
        trips = _SlTrips(rig.host, monkeypatch)
        (found,) = enumerate_devices(list_devices=rig.host.list_devices)
        assert found.identity is not None
        config = _sl_relayed_config(found.identity.binding)
        connection = await asyncio.to_thread(
            remote_bus.open_relayed, rig.host, config, project_id=project, user_id=user
        )

        async def tap(packet: object) -> None:
            return None

        try:
            connection.tap = tap
            await connection.subscribe(TelemetryWindow(duration_seconds=1.0))
            ref = found.identity.device_ref
            gate = remote_bus_gate.gated(rtb.RIG_BRAIN, ref)
            assert gate is not None
            end = time.monotonic() + 10.0
            while remote_bus_gate.relayed_stats(rtb.RIG_BRAIN, ref)["reads_ms"] == ():
                assert time.monotonic() < end, "the sweep never read"
                await asyncio.sleep(0.02)
            ops: Any = MOTION_PORTS.port_for(ref, project, user, owner=rig.host.owner)
            port = as_bus_port(gate)

            def read() -> None:
                port.reset_input_buffer()
                port.write(FeetechCodec.frame(1, 0x02, bytes([56, 2])))  # Present, 2 bytes
                assert len(port.read(8)) == 8

            with ops._lock:  # the sweep's own lock: nothing else on the bus meanwhile
                swept = trips.of(read)
                with gate.guard.step("change"):
                    changed = trips.of(read)
            token = remote_bus_gate.grant_motion(rtb.RIG_BRAIN, ref, frozenset({1}), 30.0)
            routed = routed_motion._RmOps(ops, gate.guard)
            prepared = trips.of(lambda: routed.prepare([1], 0.5, 100, 10))
            remote_bus_gate.revoke_motion(token)
        finally:
            await connection.aclose()
    assert (swept, changed) == (1, 2)
    # the fit's term at one sweep read a round trip: 18 x 2 + 5 x 2 round trips
    assert prepared == routed_motion.PREPARE_EXCHANGES * (swept + swept) == 46
