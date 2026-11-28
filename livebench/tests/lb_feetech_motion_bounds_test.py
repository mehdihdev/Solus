"""FeetechMotionOps' motion bounds (SOLUSDEV-330 P12-16, spec 1.5; ADR-043 D3(ii), D4 (a)).

Prepare reads Present twice and turns torque on only when the joint held still (one step: 0.02
of the span); the hold falls back to a sweep only while it is at most `SWEEP_FRESH_S` old; and
neither writes a reading that lies outside the joint's FULL stored span. The arm is moved "by
hand" between two reads by a channel that acts on the Nth Present read of one servo. Never a
real port."""

import threading
from collections.abc import Callable
from types import SimpleNamespace

import pytest
from livebench.hardware.channel import Frame, as_bus_port
from livebench.plugins.feetech import feetech_motion
from livebench.plugins.feetech.feetech_codec import FeetechBus, FeetechCodec
from livebench.plugins.feetech.feetech_driver import _FeetechJoint
from livebench.plugins.feetech.feetech_motion import SWEEP_FRESH_S, FeetechMotionOps
from servo_bus_sim import ServoBusSim, SimServo
from solus_api.hardware.config import CalibrationMode

_READ, _WRITE = 0x02, 0x03
TORQUE, ACCEL, GOAL, SPEED, LIMIT, PRESENT = 40, 41, 42, 46, 48, 56
BOUNDS_SPAN = (1000.0, 3000.0)  # 2000 ticks wide: one step is 40 ticks
BOUNDS_STEP = 40
BOUNDS_SWEEP_AT = 100.0
BOUNDS_DROP = None  # an `on_present` action: the read gets no answer


class BoundsHandBus(ServoBusSim):
    """The simulator, plus a hand on the arm: `on_present[(id, n)]` runs at the n-th Present
    read of servo `id`, after its reply (a move), or replaces the reply (`BOUNDS_DROP`)."""

    def __init__(self, servos: list[SimServo]) -> None:
        super().__init__(servos)
        self.on_present: dict[tuple[int, int], Callable[[], None] | None] = {}
        self._present_reads: dict[int, int] = {}
        self.on_drop: Callable[[], None] = lambda: None  # runs for every dropped Present read
        self.silent: set[int] = set()  # register addresses whose reads get no answer

    def send(self, frame: Frame) -> None:
        data = frame.payload
        if data[4] == _READ and data[5] in self.silent:
            self.transcript.append((data, b""))
            return
        if data[4] != _READ or data[5] != PRESENT:
            super().send(frame)
            return
        n = self._present_reads.get(data[2], 0) + 1
        self._present_reads = {**self._present_reads, data[2]: n}
        if (data[2], n) not in self.on_present:
            super().send(frame)
            return
        act = self.on_present[(data[2], n)]
        if act is None:
            self.transcript.append((data, b""))  # the request goes out; nothing answers
            self.on_drop()
            return
        super().send(frame)
        act()


def bounds_joint(servo_id: int, span: tuple[float, float] | None) -> _FeetechJoint:
    mode = CalibrationMode.RANGE_0_100 if span is not None else CalibrationMode.DEGREES
    return _FeetechJoint(servo_id, f"j{servo_id}", 4096, 2047, mode, span)


def bounds_rig(
    *servos: SimServo,
    spans: dict[int, tuple[float, float] | None] | None = None,
    sweep_age_s: float = 0.0,
    monkeypatch: pytest.MonkeyPatch | None = None,
) -> tuple[BoundsHandBus, FeetechMotionOps]:
    """Ops over a hand bus; every joint calibrated with `BOUNDS_SPAN` unless `spans` says
    otherwise. The sweep is stamped at `BOUNDS_SWEEP_AT`; with `monkeypatch`, the ops' clock
    reads `BOUNDS_SWEEP_AT + sweep_age_s`."""
    sim = BoundsHandBus(list(servos))
    bus = FeetechBus(as_bus_port(sim), FeetechCodec(0))
    chosen = spans or {}
    joints = [bounds_joint(s.servo_id, chosen.get(s.servo_id, BOUNDS_SPAN)) for s in servos]
    sweep = (BOUNDS_SWEEP_AT, {s.servo_id: s.position for s in servos})
    if monkeypatch is not None:
        now = BOUNDS_SWEEP_AT + sweep_age_s
        monkeypatch.setattr(feetech_motion, "time", SimpleNamespace(monotonic=lambda: now))
    return sim, FeetechMotionOps(bus, threading.Lock(), joints, lambda: sweep)


def hand_moved_by(servo: SimServo, ticks: int) -> Callable[[], None]:
    return lambda: servo.set_position(servo.position + ticks)


def writes_to_servo(sim: ServoBusSim, servo_id: int) -> list[int]:
    """The register address of every write frame sent to one servo, in order."""
    return [req[5] for req, _ in sim.transcript if req[2] == servo_id and req[4] == _WRITE]


def frames_to_servo(sim: ServoBusSim, servo_id: int) -> int:
    return sum(1 for req, _ in sim.transcript if req[2] == servo_id)


# -- prepare's second read ------------------------------------------------------------------


def test_the_sweep_bound_is_half_a_second() -> None:
    assert SWEEP_FRESH_S == 0.5


def test_a_joint_moved_two_steps_between_the_reads_keeps_torque_off_and_prepare_stops() -> None:
    first, second = SimServo(1, position=2000), SimServo(2, position=2000)
    sim, ops = bounds_rig(first, second)
    sim.on_present[(1, 1)] = hand_moved_by(first, 2 * BOUNDS_STEP)

    result = ops.prepare([1, 2], 0.5, 300, 20)

    (only,) = result["joints"]  # stopped at the first unverified joint
    assert only["id"] == 1 and only["verified"] is False
    assert first.get(TORQUE) == 0
    assert TORQUE not in writes_to_servo(sim, 1)
    assert frames_to_servo(sim, 2) == 0  # the second joint was never touched


def test_a_joint_moved_half_a_step_is_prepared_as_today() -> None:
    servo = SimServo(1, position=2000)
    sim, ops = bounds_rig(servo)
    sim.on_present[(1, 1)] = hand_moved_by(servo, BOUNDS_STEP // 2)

    (only,) = ops.prepare([1], 0.5, 300, 20)["joints"]

    assert only["verified"] is True
    assert servo.get(TORQUE) == 1
    assert servo.get(GOAL, 2) == 2000  # the goal is the first reading, as today


def test_exactly_one_step_is_still_steady() -> None:
    servo = SimServo(1, position=2000)
    sim, ops = bounds_rig(servo)
    sim.on_present[(1, 1)] = hand_moved_by(servo, -BOUNDS_STEP)

    (only,) = ops.prepare([1], 0.5, 300, 20)["joints"]

    assert only["verified"] is True and servo.get(TORQUE) == 1


def test_a_silent_second_read_is_unverified_and_torque_stays_off() -> None:
    servo = SimServo(1, position=2000)
    sim, ops = bounds_rig(servo)
    sim.on_present[(1, 2)] = BOUNDS_DROP

    (only,) = ops.prepare([1], 0.5, 300, 20)["joints"]

    assert only["verified"] is False
    assert servo.get(TORQUE) == 0
    assert TORQUE not in writes_to_servo(sim, 1)


def test_the_second_read_comes_after_the_four_writes_and_before_torque() -> None:
    servo = SimServo(1, position=2000)
    sim, ops = bounds_rig(servo)

    ops.prepare([1], 0.5, 300, 20)

    trace = [(req[4], req[5]) for req, _ in sim.transcript if req[2] == 1]
    present_reads = [i for i, frame in enumerate(trace) if frame == (_READ, PRESENT)]
    assert len(present_reads) == 2
    assert writes_to_servo(sim, 1) == [GOAL, LIMIT, ACCEL, SPEED, TORQUE]
    assert trace.index((_WRITE, SPEED)) < present_reads[1] < trace.index((_WRITE, TORQUE))


def test_a_joint_with_no_span_measures_its_step_in_the_resolution() -> None:
    servo = SimServo(1, position=2000)
    sim, ops = bounds_rig(servo, spans={1: None})
    sim.on_present[(1, 1)] = hand_moved_by(servo, 100)  # 0.02 x 4096 = 81.9 ticks: too far

    (only,) = ops.prepare([1], 0.5, 300, 20)["joints"]

    assert only["verified"] is False and servo.get(TORQUE) == 0


# -- the hold's fresh sweep -----------------------------------------------------------------


def test_the_hold_never_falls_back_to_a_sweep_older_than_the_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    servo = SimServo(1, position=2000)
    sim, ops = bounds_rig(servo, sweep_age_s=0.6, monkeypatch=monkeypatch)
    sim.on_present[(1, 1)] = BOUNDS_DROP  # the fresh read fails

    assert ops.hold([1]) == {1: False}
    assert ops.hold_used_sweep is False
    assert writes_to_servo(sim, 1) == []  # no goal for that joint


def test_the_hold_falls_back_to_a_young_sweep_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    servo = SimServo(1, position=2000)
    sim, ops = bounds_rig(servo, sweep_age_s=0.2, monkeypatch=monkeypatch)
    sim.on_present[(1, 1)] = BOUNDS_DROP

    assert ops.hold([1]) == {1: True}
    assert ops.hold_used_sweep is True
    assert writes_to_servo(sim, 1) == [GOAL] and servo.get(GOAL, 2) == 2000


def test_the_flag_is_false_when_the_young_sweep_has_no_value_for_the_joint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    servo = SimServo(1, position=2000)
    sim, ops = bounds_rig(servo, sweep_age_s=0.2, monkeypatch=monkeypatch)
    sim.servos.append(SimServo(2, position=2000))  # on the bus, but the sweep never saw it
    sim.on_present[(2, 1)] = BOUNDS_DROP

    assert ops.hold([1, 2]) == {1: True, 2: False}
    assert ops.hold_used_sweep is False  # joint 1 was read fresh; no sweep value was used


# -- the span rule (D3(ii); D4 (a): the full stored span) ----------------------------------


@pytest.mark.parametrize("position", [999, 3001, 4000])
def test_the_hold_writes_no_goal_for_a_reading_outside_the_span(position: int) -> None:
    servo = SimServo(1, position=position)
    sim, ops = bounds_rig(servo)

    assert ops.hold([1]) == {1: False}
    assert writes_to_servo(sim, 1) == []


@pytest.mark.parametrize("position", [1000, 2000, 3000])
def test_the_hold_inside_the_span_is_as_today(position: int) -> None:
    servo = SimServo(1, position=position)
    _, ops = bounds_rig(servo)

    assert ops.hold([1]) == {1: True}
    assert servo.get(GOAL, 2) == position


def test_the_hold_never_writes_a_young_sweep_value_outside_the_span(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    servo = SimServo(1, position=3200)
    sim, ops = bounds_rig(servo, sweep_age_s=0.2, monkeypatch=monkeypatch)
    sim.on_present[(1, 1)] = BOUNDS_DROP

    assert ops.hold([1]) == {1: False}
    assert ops.hold_used_sweep is False
    assert writes_to_servo(sim, 1) == []


def test_a_fresh_reading_outside_the_span_never_falls_back_to_the_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    servo = SimServo(1, position=2000)  # the sweep saw 2000, inside
    sim, ops = bounds_rig(servo, sweep_age_s=0.2, monkeypatch=monkeypatch)
    servo.set_position(3100)  # ...the arm is now outside

    assert ops.hold([1]) == {1: False}
    assert ops.hold_used_sweep is False
    assert writes_to_servo(sim, 1) == []


@pytest.mark.parametrize("position", [999, 3001])
def test_prepare_writes_nothing_for_a_reading_outside_the_span_and_stops(position: int) -> None:
    servo, other = SimServo(1, position=position), SimServo(2, position=2000)
    sim, ops = bounds_rig(servo, other)

    result = ops.prepare([1, 2], 0.5, 300, 20)

    (only,) = result["joints"]
    assert only["id"] == 1 and only["verified"] is False
    assert sim.frames(_WRITE) == []  # no frame written to any servo
    assert servo.get(TORQUE) == 0 and frames_to_servo(sim, 2) == 0


def test_a_joint_with_no_span_is_held_and_prepared_as_today() -> None:
    servo = SimServo(1, position=3500)
    _, ops = bounds_rig(servo, spans={1: None})

    assert ops.hold([1]) == {1: True}
    (only,) = ops.prepare([1], 0.5, 300, 20)["joints"]
    assert only["verified"] is True and servo.get(TORQUE) == 1


# -- prepare when torque is already on (a goal moves the arm at once) ----------------------


def live_arm_misread_once(first_read: int, true_position: int) -> SimServo:
    """Torque on and Goal at the true pose (a routine ended with a hold); the first Present
    read says `first_read`, every later read the true position."""
    servo = SimServo(1, position=first_read)
    servo.poke(GOAL, true_position, 2)
    servo.poke(TORQUE, 1)
    return servo


def test_a_live_arm_misread_once_gets_no_goal_and_does_not_move() -> None:
    servo = live_arm_misread_once(2900, 2000)
    sim, ops = bounds_rig(servo)
    sim.on_present[(1, 1)] = lambda: servo.set_position(2000)  # the first read lied

    (only,) = ops.prepare([1], 0.5, 300, 20)["joints"]

    assert only["verified"] is False
    assert writes_to_servo(sim, 1) == []  # no goal, limit, acceleration, speed or torque
    assert servo.get(GOAL, 2) == 2000
    sim.advance(2.0)
    assert servo.position == 2000  # never driven toward 2900


def test_a_live_arm_whose_reads_agree_is_prepared_as_today() -> None:
    servo = live_arm_misread_once(2000, 2000)
    sim, ops = bounds_rig(servo)

    (only,) = ops.prepare([1], 0.5, 300, 20)["joints"]

    assert only["verified"] is True
    assert writes_to_servo(sim, 1) == [GOAL, LIMIT, ACCEL, SPEED, TORQUE]
    assert servo.get(GOAL, 2) == 2000 and servo.get(TORQUE) == 1


def test_an_unreadable_torque_is_treated_as_live() -> None:
    servo = live_arm_misread_once(2900, 2000)
    sim, ops = bounds_rig(servo)
    sim.silent.add(TORQUE)
    sim.on_present[(1, 1)] = lambda: servo.set_position(2000)

    (only,) = ops.prepare([1], 0.5, 300, 20)["joints"]

    assert only["verified"] is False
    assert writes_to_servo(sim, 1) == []
    assert servo.get(GOAL, 2) == 2000


# -- the hold judges the sweep's age when it uses it ----------------------------------------


def ticking_clock_rig(
    monkeypatch: pytest.MonkeyPatch, start_age_s: float, per_drop_s: float, *servos: SimServo
) -> tuple[BoundsHandBus, FeetechMotionOps]:
    """`bounds_rig`, but the ops' clock starts `start_age_s` after the sweep and every dropped
    Present read costs `per_drop_s` (a read that times out)."""
    sim, ops = bounds_rig(*servos)
    now = [BOUNDS_SWEEP_AT + start_age_s]

    def tick() -> None:
        now[0] += per_drop_s

    sim.on_drop = tick
    monkeypatch.setattr(feetech_motion, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return sim, ops


def test_each_fallback_judges_the_sweep_age_at_its_own_moment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    servos = [SimServo(1, position=2000), SimServo(2, position=2100), SimServo(3, position=2200)]
    sim, ops = ticking_clock_rig(monkeypatch, 0.1, 0.3, *servos)
    servos[2].set_position(2600)  # joint 3 moved since the sweep
    for servo in servos:
        sim.on_present[(servo.servo_id, 1)] = BOUNDS_DROP

    assert ops.hold([1, 2, 3]) == {1: True, 2: False, 3: False}  # ages 0.4, 0.7, 1.0
    assert ops.hold_used_sweep is True  # joint 1's value
    assert servos[0].get(GOAL, 2) == 2000
    assert writes_to_servo(sim, 2) == [] and writes_to_servo(sim, 3) == []


def test_a_sweep_that_ages_past_the_bound_during_the_failed_read_is_not_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    servo = SimServo(1, position=2000)
    sim, ops = ticking_clock_rig(monkeypatch, 0.45, 0.1, servo)
    sim.on_present[(1, 1)] = BOUNDS_DROP

    assert ops.hold([1]) == {1: False}
    assert ops.hold_used_sweep is False
    assert writes_to_servo(sim, 1) == []
