"""FeetechMotionOps over the AUTHORED simulator (SOLUSDEV-326 P8-T2). The Acceleration (41),
Goal_Speed (46) and Torque_Limit (48) addresses are AUTHORED vendor facts: nothing here proves
them on a real servo (P10 checks them live). Never a real port."""

import threading
from types import SimpleNamespace

import pytest
from livebench.hardware.bus_ops import BusRefused, BusUncertain
from livebench.hardware.channel import as_bus_port
from livebench.plugins.feetech.feetech_codec import FeetechBus, FeetechCodec
from livebench.plugins.feetech.feetech_definitions import STS_CONTROL_TABLE
from livebench.plugins.feetech.feetech_driver import _FeetechJoint
from livebench.plugins.feetech.feetech_motion import (
    ACCELERATION_FLOOR,
    SPEED_FLOOR,
    TORQUE_LIMIT_FULL,
    FeetechMotionOps,
)
from servo_bus_sim import ServoBusSim, SimServo
from solus_api.hardware.config import CalibrationMode

_READ, _WRITE = 0x02, 0x03
TORQUE, ACCEL, GOAL, SPEED, LIMIT, PRESENT = 40, 41, 42, 46, 48, 56
Sweep = list[tuple[float, dict[int, int]]]


def cal(
    servo_id: int, mode: CalibrationMode | None, span: tuple[float, float] | None = None
) -> _FeetechJoint:
    return _FeetechJoint(servo_id, f"j{servo_id}", 4096, 2047, mode, span)


def make(
    *servos: SimServo, protocol: int = 0, joints: list[_FeetechJoint] | None = None
) -> tuple[ServoBusSim, FeetechMotionOps, Sweep]:
    sim = ServoBusSim(list(servos))
    bus = FeetechBus(as_bus_port(sim), FeetechCodec(protocol))
    sweep: Sweep = [(1.0, {s.servo_id: s.position for s in servos})]
    ops = FeetechMotionOps(bus, threading.Lock(), joints or [], lambda: sweep[0])
    return sim, ops, sweep


def is_closed(ops: FeetechMotionOps) -> bool:
    return ops.closed  # a call, so mypy does not narrow the attribute across ops.close()


def _trace(sim: ServoBusSim, servo_id: int) -> list[tuple[str, int]]:
    """(r|w, address) of every frame to one servo, in order."""
    return [
        ("r" if req[4] == _READ else "w", req[5])
        for req, _ in sim.transcript
        if req[2] == servo_id and req[4] in (_READ, _WRITE)
    ]


def test_authored_register_addresses_are_the_vendor_table() -> None:
    assert STS_CONTROL_TABLE["Acceleration"] == (41, 1)
    assert STS_CONTROL_TABLE["Goal_Speed"] == (46, 2)
    assert STS_CONTROL_TABLE["Torque_Limit"] == (48, 2)


def test_prepare_order_and_readbacks() -> None:
    servo = SimServo(1, position=1800)
    servo.poke(GOAL, 0, 2)  # a stale goal: torque-on would jump there
    sim, ops, _ = make(servo)
    result = ops.prepare([1], 0.5, 300, 20)
    assert _trace(sim, 1) == [
        ("r", PRESENT),
        ("r", GOAL), ("r", LIMIT), ("r", ACCEL), ("r", SPEED), ("r", TORQUE),  # before
        ("w", GOAL), ("r", GOAL),
        ("w", LIMIT), ("r", LIMIT),
        ("w", ACCEL), ("r", ACCEL),
        ("w", SPEED), ("r", SPEED),
        ("r", PRESENT), ("w", TORQUE), ("r", TORQUE),  # the second read, then torque
        ("r", GOAL), ("r", LIMIT), ("r", ACCEL), ("r", SPEED), ("r", TORQUE),  # after
    ]  # fmt: skip
    assert [servo.get(GOAL, 2), servo.get(LIMIT, 2), servo.get(ACCEL), servo.get(SPEED, 2)] == [
        1800, 500, 20, 300,
    ]  # fmt: skip
    assert servo.get(TORQUE) == 1
    (joint,) = result["joints"]
    assert joint["verified"] and joint["before"]["Goal_Position"] == 0
    assert joint["after"] == {
        "Goal_Position": 1800, "Torque_Limit": 500, "Acceleration": 20,
        "Goal_Speed": 300, "Torque_Enable": 1,
    }  # fmt: skip


def test_a_stale_goal_never_moves_the_arm_after_prepare() -> None:
    servo = SimServo(1, position=1800)
    servo.poke(GOAL, 0, 2)
    _, ops, _ = make(servo)
    ops.prepare([1], 0.5, 300, 20)
    servo.advance(5.0)
    assert servo.position == 1800


def test_speed_and_acceleration_are_never_written_as_zero() -> None:
    servo = SimServo(1)
    sim, ops, _ = make(servo)
    ops.prepare([1], 0.5, 0, 0)
    assert servo.get(SPEED, 2) == SPEED_FLOOR >= 1
    assert servo.get(ACCEL) == ACCELERATION_FLOOR >= 1
    for req, _ in sim.transcript:
        if req[4] == _WRITE and req[5] in (ACCEL, SPEED):
            assert any(req[6:-1])


def test_torque_limit_is_written_before_torque_enable() -> None:
    servo = SimServo(1)
    sim, ops, _ = make(servo)
    ops.prepare([1], 1.0, 100, 10)
    writes = [a for kind, a in _trace(sim, 1) if kind == "w"]
    assert writes.index(LIMIT) < writes.index(TORQUE)
    assert servo.get(LIMIT, 2) == TORQUE_LIMIT_FULL


def test_a_bad_fraction_is_refused_before_any_frame() -> None:
    sim, ops, _ = make(SimServo(1))
    for bad in (0.0, -0.1, 1.5):
        with pytest.raises(ValueError):
            ops.prepare([1], bad, 100, 10)
    assert sim.transcript == []


def test_a_stuck_goal_is_uncertain_and_nothing_is_retried_or_enabled() -> None:
    servo = SimServo(1, position=1800, stuck={GOAL, GOAL + 1})
    servo.mem[GOAL : GOAL + 2] = b"\x00\x00"  # stale goal the stuck write cannot replace
    sim, ops, _ = make(servo)
    with pytest.raises(BusUncertain) as caught:
        ops.prepare([1], 0.5, 300, 20)
    assert any("Goal_Position" in name for name in caught.value.may_have_changed)
    writes = [a for kind, a in _trace(sim, 1) if kind == "w"]
    assert writes == [GOAL]  # one attempt, no retry, no torque enable
    assert servo.get(TORQUE) == 0


def test_a_silent_servo_refuses_prepare_before_any_write() -> None:
    servo = SimServo(1)
    servo.connected = False
    sim, ops, _ = make(servo)
    with pytest.raises(BusRefused):
        ops.prepare([1], 0.5, 300, 20)
    assert not sim.frames(_WRITE)


def test_goal_writes_then_reads_back() -> None:
    servo = SimServo(1)
    sim, ops, _ = make(servo)
    assert ops.goal(1, 2300) is True
    assert servo.get(GOAL, 2) == 2300
    assert _trace(sim, 1) == [("w", GOAL), ("r", GOAL)]


def test_a_stuck_goal_reports_false_and_is_not_retried() -> None:
    servo = SimServo(1, stuck={GOAL, GOAL + 1})
    sim, ops, _ = make(servo)
    assert ops.goal(1, 2300) is False
    assert len(sim.frames(_WRITE)) == 1


def test_goal_outside_the_calibrated_span_is_refused_before_any_frame() -> None:
    sim, ops, _ = make(SimServo(1), joints=[cal(1, CalibrationMode.RANGE_0_100, (1000.0, 3000.0))])
    for ticks in (999, 3001):
        with pytest.raises(BusRefused) as caught:
            ops.goal(1, ticks)
        assert caught.value.reason == "precondition"
    assert sim.transcript == []
    assert ops.goal(1, 3000) is True


def test_goal_outside_the_register_is_refused_before_any_frame() -> None:
    sim, ops, _ = make(SimServo(1))
    with pytest.raises(ValueError):
        ops.goal(1, -5)
    assert sim.transcript == []


def test_present_is_the_latest_sweep_not_a_bus_read() -> None:
    sim, ops, sweep = make(SimServo(1, position=1000))
    assert ops.present() == (1.0, {1: 1000})
    assert sim.transcript == []
    sweep[0] = (2.0, {1: 1100})
    assert ops.present() == (2.0, {1: 1100})


def test_hold_reads_the_bus_now_and_holds_there() -> None:
    servo = SimServo(1, position=2000)
    sim, ops, _ = make(servo)  # the sweep says 2000
    servo.set_position(2600)  # ...but the arm has moved since
    assert ops.hold([1]) == {1: True}
    assert servo.get(GOAL, 2) == 2600
    assert _trace(sim, 1)[0] == ("r", PRESENT)  # the fresh read came first
    assert ops.hold_used_sweep is False
    assert servo.get(TORQUE) == 0  # hold never touches torque


def test_hold_falls_back_to_the_latest_sweep_when_the_fresh_read_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    servo = SimServo(2, position=1500)
    sim, ops, _ = make(servo)
    young = SimpleNamespace(monotonic=lambda: 1.2)  # the sweep (stamped 1.0) is 0.2 s old
    monkeypatch.setattr("livebench.plugins.feetech.feetech_motion.time", young)
    servo.connected = False  # nothing answers: the fallback goal cannot verify either
    assert ops.hold([2]) == {2: False}
    assert ops.hold_used_sweep is True
    assert len(sim.frames(_WRITE)) == 1  # the one fallback write, never retried


def test_hold_with_a_stuck_goal_reports_unverified() -> None:
    servo = SimServo(1, stuck={GOAL, GOAL + 1})
    servo.mem[GOAL : GOAL + 2] = b"\x00\x00"
    _, ops, _ = make(servo)
    assert ops.hold([1]) == {1: False}


def test_unit_tick_round_trip_degrees_with_a_calibrated_span() -> None:
    joint = cal(1, CalibrationMode.DEGREES, (1000.0, 3000.0))
    _, ops, _ = make(SimServo(1), joints=[joint])
    assert ops.to_ticks(1, 0.0) == 2000  # the range midpoint
    for deg in (-30.0, 0.0, 12.5, 90.0):
        assert ops.from_ticks(1, ops.to_ticks(1, deg)) == pytest.approx(deg, abs=0.05)
    assert joint.position(ops.to_ticks(1, 45.0))[0] == pytest.approx(45.0, abs=0.05)


@pytest.mark.parametrize(
    ("mode", "values"),
    [
        (CalibrationMode.RANGE_0_100, (0.0, 50.0, 100.0)),
        (CalibrationMode.RANGE_M100_100, (-100.0, 0.0, 37.0, 100.0)),
    ],
)
def test_unit_tick_round_trip_percent_modes(
    mode: CalibrationMode, values: tuple[float, ...]
) -> None:
    joint = cal(1, mode, (2036.0, 3486.0))
    _, ops, _ = make(SimServo(1), joints=[joint])
    for value in values:
        ticks = ops.to_ticks(1, value)
        assert joint.position(ticks)[0] == pytest.approx(value, abs=0.1)
        assert ops.from_ticks(1, ticks) == pytest.approx(value, abs=0.1)
    assert ops.to_ticks(1, values[0]) == 2036 and ops.to_ticks(1, values[-1]) == 3486


def test_the_pair_matches_the_affine_form_the_planner_uses() -> None:
    joint = cal(1, CalibrationMode.RANGE_0_100, (2036.0, 3486.0))
    assert joint.tick_pair() == (2036.0, 14.5)


def test_raw_and_unknown_joints_are_refused() -> None:
    raw = cal(1, None)
    assert raw.tick_pair() is None
    _, ops, _ = make(SimServo(1), joints=[raw])
    for call in (
        lambda: ops.to_ticks(1, 1.0),
        lambda: ops.from_ticks(1, 5),
        lambda: ops.to_ticks(9, 1.0),
    ):
        with pytest.raises(BusRefused):
            call()


def test_scs_protocol_is_unsupported_and_sends_nothing() -> None:
    sim, ops, _ = make(SimServo(1), protocol=1)
    for call in (
        lambda: ops.prepare([1], 0.5, 100, 10),
        lambda: ops.goal(1, 2000),
        lambda: ops.hold([1]),
    ):
        with pytest.raises(BusRefused) as caught:
            call()
        assert caught.value.reason == "unsupported"
    assert sim.transcript == []


def test_close_marks_closed_and_closed_ops_refuse() -> None:
    sim, ops, _ = make(SimServo(1))
    assert is_closed(ops) is False
    ops.close()
    assert is_closed(ops) is True
    ops.close()  # idempotent
    with pytest.raises(BusRefused):
        ops.goal(1, 2000)
    assert sim.transcript == []
    assert sim.closed is False  # the source owns the bus; ops never closes it
