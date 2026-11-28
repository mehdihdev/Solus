"""Cross-layer acceptance on fixtures (SOLUSDEV-326 P8-T12): motion on the simulator.

The REAL stack runs end to end: the usb_serial transport and a private serial owner hand a
member's session the port; the real FeetechPacketSource sweeps it and registers its
FeetechMotionOps with MOTION_PORTS; `local.plan_routine` plans, `local.start_routine` starts a
real RoutineRunner on the caller's own port. Only the bottom is fake: the serial opener returns a
port whose far end is the AUTHORED servo-bus simulator (six SimServos, SO-101 ids 1-6), and the
runner's clock. Time is virtual: each `sleep` advances the simulator and takes the source's own
sweep, so a 5 s routine runs in milliseconds and every fault lands at an exact instant. One test
(decision 12) runs on the wall clock to measure the sweep rate while the 10 Hz loop writes.
No real port is ever opened.

Assumptions this test relies on, for P10 (the real-hardware pass) to replace or confirm:

AUTHORED (written from the vendor memory map; the simulator)
- Goal_Position 42, Acceleration 41, Goal_Speed 46, Torque_Limit 48, Torque_Enable 40 addresses.
- A servo follows its goal at Goal_Speed ticks/s only with torque on and a non-zero torque limit;
  a `stuck` address acks a write and ignores it; a disconnected servo is silent.
- Serial latency (wall-clock test): 1 ms a transaction, the order of a USB-serial adapter.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from livebench.hardware import motion as motion_seam
from livebench.hardware import motion_runner
from livebench.hardware.bus_ops import BusRefused
from livebench.hardware.channel import Frame, TransportRegistry
from livebench.hardware.driver import DriverRegistry
from livebench.hardware.motion import MotionPorts
from livebench.hardware.serial_owner import Claimant, SerialOwner, claiming
from livebench.hardware.usb_serial import register_usb_serial
from livebench.plugins.feetech import feetech_driver, feetech_motion
from livebench.plugins.feetech.feetech_driver import FeetechPacketSource, FeetechStsDriver
from livebench.recognition.active import GAP_S, TICK_S
from servo_bus_sim import ServoBusSim, SimServo
from solus_api.hardware.config import (
    BusMapEntry,
    CalibrationMode,
    FieldProvenance,
    HardwareConfig,
    PartCalibration,
    PartConfig,
    ProtocolBinding,
    ProvenanceRecord,
    TransportBinding,
    TransportKind,
)

from livebench import local

DRIVER = "feetech-sts"
SERIAL = "SIM0000001"
REF = f"usb:{SERIAL}"
NAMES = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
RANGE_MIN, RANGE_MAX = 1024, 3071  # calibrated ticks: a span of ~180 degrees
POLL_HZ = 30.0
SWEEP_S = 1.0 / POLL_HZ
_WRITE, _READ = 0x03, 0x02
_TORQUE, _ACCEL, _GOAL, _SPEED, _LIMIT, _PRESENT = 40, 41, 42, 46, 48, 56
_USER = ProvenanceRecord(by=FieldProvenance.USER)


class VirtualClock:
    """The runner's clock. `sleep` advances the simulator and takes the source's sweeps, in
    sweep-sized steps; hooks fire (at routine-relative times) when a sleep ends."""

    def __init__(self) -> None:
        self.t = 1000.0
        self.origin = 0.0
        self.step: Callable[[float], None] = lambda dt: None
        self.hooks: list[tuple[float, Callable[[], None]]] = []

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        end = self.t + max(seconds, 0.0)
        while self.t < end - 1e-9:
            dt = min(SWEEP_S, end - self.t)
            self.t += dt
            self.step(dt)
        due = [h for h in self.hooks if self.t - self.origin >= h[0] - 1e-9]
        self.hooks = [h for h in self.hooks if h not in due]
        for _, fire in due:
            fire()

    def at(self, seconds: float, fire: Callable[[], None]) -> None:
        self.hooks.append((seconds, fire))


class FakePort:
    """The serial-port shape the real usb_serial channel wraps, backed by the simulator."""

    def __init__(self, sim: ServoBusSim, baud: int, latency_s: float = 0.0) -> None:
        self.sim, self.latency_s = sim, latency_s
        sim.port_baud = baud

    @property
    def baudrate(self) -> int:
        return self.sim.port_baud

    @baudrate.setter
    def baudrate(self, value: int) -> None:
        self.sim.port_baud = value

    def write(self, data: bytes, /) -> int:
        if self.latency_s:
            time.sleep(self.latency_s)
        self.sim.send(Frame(payload=data))
        return len(data)

    def read(self, size: int = 1, /) -> bytes:
        frame = self.sim.recv(size)
        return frame.payload if frame else b""

    def reset_input_buffer(self) -> None:
        self.sim.flush_input()

    def close(self) -> None:
        self.sim.close()


def so101_config(parts: list[UUID]) -> HardwareConfig:
    calibration = PartCalibration(
        mode=CalibrationMode.DEGREES, values={"range_min": RANGE_MIN, "range_max": RANGE_MAX}
    )
    return HardwareConfig(
        robot_entity_id=uuid4(),
        identity=TransportBinding(kind=TransportKind.USB_SERIAL, binding=SERIAL),
        protocol=ProtocolBinding(driver_id=DRIVER, params={"poll_hz": POLL_HZ, "timeout_s": 0.05}),
        bus_map=[
            BusMapEntry(protocol=DRIVER, address=str(i + 1), part_entity_id=p, model="STS3215")
            for i, p in enumerate(parts)
        ],
        parts={str(p): PartConfig(calibration=calibration) for p in parts},
        provenance={"identity": _USER, "protocol": _USER, "bus_map": _USER, "parts": _USER},
    )


class MotionRig:
    """One adapter, six calibrated motors, a member's live session over it, the real facade."""

    def __init__(self, *, latency_s: float = 0.0, virtual: bool = True) -> None:
        self.owner = SerialOwner()
        self.project, self.user = uuid4(), uuid4()
        self.sim = ServoBusSim([SimServo(i) for i in range(1, 7)], binding=SERIAL)
        self.parts = [uuid4() for _ in NAMES]
        self.config = so101_config(self.parts)
        self.clock = VirtualClock()
        self.virtual = virtual
        self.sweeping = True
        self.ready = threading.Event()
        self.handle: Any = None
        self.trace: list[tuple[float, list[int]]] = []
        self.ports = MotionPorts(owner=self.owner)
        self.transports = TransportRegistry()
        register_usb_serial(
            self.transports,
            opener=lambda path, baud, **kw: FakePort(self.sim, baud, latency_s),  # type: ignore[arg-type]
            resolver=lambda *a, **k: "/dev/fake-bus",
            owner=self.owner,
        )
        self.source: FeetechPacketSource
        self.stream: Any

    async def connect(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(feetech_driver, "MOTION_PORTS", self.ports)
        monkeypatch.setattr(motion_seam, "MOTION_PORTS", self.ports)
        if self.virtual:
            monkeypatch.setattr(feetech_driver, "time", SimpleNamespace(monotonic=self.clock.now))
            # the hold judges a sweep's age (SOLUSDEV-330 P12): on the same virtual clock
            monkeypatch.setattr(feetech_motion, "time", SimpleNamespace(monotonic=self.clock.now))
            monkeypatch.setattr(motion_runner, "_MonotonicClock", lambda: self.clock)
            self.clock.step = self._advance
        drivers = DriverRegistry()
        drivers.register(FeetechStsDriver)
        assert self.config.identity is not None
        with claiming(Claimant.of("session", self.project, self.user)):
            channel = self.transports.open(self.config.identity, {"baud": 1_000_000})
        source = drivers.open_source(self.config, channel)
        assert isinstance(source, FeetechPacketSource)
        self.source, self.stream = source, source.__aiter__()
        await asyncio.wait_for(anext(self.stream), 2)  # registers with MOTION_PORTS, one sweep

    async def disconnect(self) -> None:
        await self.source.aclose()
        await self.stream.aclose()

    def _advance(self, dt: float) -> None:
        self.sim.advance(dt)
        if self.sweeping:
            self.source._sweep(False)  # the source's own sweep, at its own poll rate
        self.trace.append((self.clock.now(), [s.position for s in self.sim.servos]))

    # -- plans ------------------------------------------------------------------------------

    def deg(self, index: int, ticks: int | None = None) -> float:
        ops = self.source.motion_ops
        return ops.from_ticks(
            index + 1, self.sim.servos[index].position if ticks is None else ticks
        )

    def joints(self, **over: dict[str, Any]) -> list[dict[str, Any]]:
        pairs = FeetechStsDriver().tick_pairs(self.config)
        out = []
        for i, (pid, name) in enumerate(zip(self.parts, NAMES, strict=True)):
            servo_id, zero, per = pairs[str(pid)]
            out.append(
                {
                    "part_id": str(pid),
                    "label": name,
                    "servo_id": servo_id,
                    "unit": "deg",
                    "span_lo": (RANGE_MIN - zero) / per,
                    "span_hi": (RANGE_MAX - zero) / per,
                    "start": self.deg(i),
                    "zero_tick": zero,
                    "ticks_per_unit": per,
                    **over.get(name, {}),
                }
            )
        return out

    def plan(self, request: dict[str, Any], **over: dict[str, Any]) -> dict[str, Any]:
        out = local.plan_routine(request, self.joints(**over))
        assert "refusal" not in out, out
        plan: dict[str, Any] = out["plan"]
        return plan

    def part(self, name: str) -> str:
        return str(self.parts[NAMES.index(name)])

    def jog(self, name: str, by: float, speed: float = 10.0) -> dict[str, Any]:
        return {"routine": "jog", "joint": self.part(name), "by": by, "speed": speed}

    def sweep(
        self, name: str, lower: float, upper: float, speed: float, secs: float
    ) -> dict[str, Any]:
        spec = {"joint": self.part(name), "lower": lower, "upper": upper, "speed": speed}
        return {"routine": "sweep", "sweep": spec, "duration_s": secs}

    def trajectory(self, secs: float, *poses: tuple[float, dict[str, float]]) -> dict[str, Any]:
        waypoints = [
            {
                "t_s": t,
                "positions": [{"joint": self.part(n), "position": v} for n, v in pose.items()],
            }
            for t, pose in poses
        ]
        return {"routine": "joint_trajectory", "duration_s": secs, "waypoints": waypoints}

    # -- running ----------------------------------------------------------------------------

    def start(self, plan: dict[str, Any]) -> Any:
        self.clock.origin = self.clock.now()
        self.ready.clear()
        self.handle = local.start_routine(REF, plan, project_id=self.project, user_id=self.user)
        self.ready.set()
        return self.handle

    def stop_run(self) -> None:
        """Stop the running routine; callable from a clock hook (waits for `start` to return)."""
        assert self.ready.wait(5)
        self.handle.stop("stopped")

    async def run(self, plan: dict[str, Any]) -> Any:
        handle = self.start(plan)
        await asyncio.to_thread(handle.join, 30)
        assert handle.outcome is not None, "the routine never ended"
        return handle

    def tell(self, index: int, address: int, size: int = 1) -> int:
        return self.sim.servos[index].get(address, size)

    def goals(self, servo_id: int) -> list[int]:
        """Every Goal_Position written to one servo, in order (ticks)."""
        return [
            int.from_bytes(req[6:8], "little")
            for req in self.sim.frames(_WRITE)
            if req[2] == servo_id and req[5] == _GOAL
        ]

    def writes(self) -> int:
        return len(self.sim.frames(_WRITE))

    def assert_holding(self, index: int) -> None:
        """Torque still on, and the goal is where the joint is."""
        assert self.tell(index, _TORQUE) == 1
        assert self.tell(index, _GOAL, 2) == self.sim.servos[index].position

    def reached(self, index: int) -> tuple[float, float]:
        """The (lowest, highest) position the joint reached, in its unit."""
        seen = [self.deg(index, ticks[index]) for _, ticks in self.trace]
        return min(seen), max(seen)


@pytest.fixture
async def rig(monkeypatch: pytest.MonkeyPatch) -> Any:
    live = MotionRig()
    await live.connect(monkeypatch)
    yield live
    await live.disconnect()


# ── 1. a trajectory and a sweep reach their targets ────────────────────────────────────────


async def test_each_joint_five_degrees_and_back_completes_and_holds(rig: MotionRig) -> None:
    starts = [rig.deg(i) for i in range(6)]
    pose_out = {n: s + 5 for n, s in zip(NAMES, starts, strict=True)}
    pose_back = dict(zip(NAMES, starts, strict=True))
    plan = rig.plan(rig.trajectory(2.0, (1.0, pose_out), (2.0, pose_back)))
    assert plan["kind"] == "joint_trajectory" and len(plan["joints"]) == 6

    handle = await rig.run(plan)

    out = handle.outcome
    assert (out.reason, out.torque_verified, out.held_verified) == ("done", True, True)
    for i in range(6):
        low, high = rig.reached(i)
        assert high == pytest.approx(starts[i] + 5, abs=1.5), NAMES[i]
        assert low == pytest.approx(starts[i], abs=0.5)
        assert rig.deg(i) == pytest.approx(starts[i], abs=1.0)  # and back
        rig.assert_holding(i)
    assert handle.status()["state"] == "ended" and handle.status()["reason"] == "done"


async def test_a_sweep_within_the_caps_reaches_both_ends_and_holds(rig: MotionRig) -> None:
    start = rig.deg(0)
    plan = rig.plan(rig.sweep("shoulder_pan", start - 10, start + 10, 10.0, 5.0))

    handle = await rig.run(plan)

    assert handle.outcome.reason == "done" and handle.outcome.held_verified is True
    low, high = rig.reached(0)
    assert low == pytest.approx(start - 10, abs=1.5)
    assert high == pytest.approx(start + 10, abs=1.5)
    rig.assert_holding(0)
    assert all(
        rig.goals(i) == [] and rig.tell(i - 1, _TORQUE) == 0 for i in range(2, 7)
    )  # untouched


# ── 2. prepare, in the order the transcript shows ──────────────────────────────────────────


async def test_prepare_writes_goal_then_limits_then_torque_on_in_that_order(rig: MotionRig) -> None:
    handle = await rig.run(rig.plan(rig.jog("shoulder_pan", 4.0)))
    assert handle.outcome.reason == "done"

    first = [req for req in rig.sim.frames(_WRITE) if req[2] == 1]
    order = [req[5] for req in first]
    assert order[:5] == [_GOAL, _LIMIT, _ACCEL, _SPEED, _TORQUE]  # torque on is the last of five
    assert int.from_bytes(first[0][6:8], "little") == 2047  # goal := the pose before moving
    assert int.from_bytes(first[1][6:8], "little") == 500  # half the torque, never full
    assert first[2][6] > 0 and int.from_bytes(first[3][6:8], "little") > 0  # accel, speed non-zero


# ── 3. above a cap: refused before any frame; clamps and limits ───────────────────────────


@pytest.mark.parametrize(
    ("request_for", "words"),
    [
        (lambda r: r.jog("shoulder_pan", 50.0), "more than 20% of its range"),
        (lambda r: r.sweep("elbow_flex", -5, 5, 5.0, 6.0), "at most 5 seconds"),
        (lambda r: r.trajectory(1.0, (0.5, {"wrist_flex": 34.0})), "faster than 20%"),
    ],
)
async def test_a_request_above_a_cap_is_refused_before_any_frame(
    rig: MotionRig, request_for: Callable[[MotionRig], dict[str, Any]], words: str
) -> None:
    frames = len(rig.sim.transcript)

    out = local.plan_routine(request_for(rig), rig.joints())

    assert "plan" not in out and words in out["refusal"]
    assert len(rig.sim.transcript) == frames and rig.writes() == 0


async def test_an_uncalibrated_joint_is_refused_before_any_frame(rig: MotionRig) -> None:
    joints = rig.joints(shoulder_pan={"span_lo": None, "span_hi": None})
    out = local.plan_routine(rig.jog("shoulder_pan", 3.0), joints)
    assert "Calibrate it first" in out["refusal"] and rig.writes() == 0


async def test_a_config_limit_wins_and_the_joint_never_passes_it(rig: MotionRig) -> None:
    start = rig.deg(0)
    plan = rig.plan(rig.jog("shoulder_pan", 10.0), shoulder_pan={"config_hi": start + 3.0})
    joint = plan["joints"][0]
    assert joint["bound"] == "config"
    assert (joint["requested_upper"], joint["upper"]) == (start + 10.0, start + 3.0)

    handle = await rig.run(plan)

    assert handle.outcome.reason == "done"
    assert rig.reached(0)[1] == pytest.approx(start + 3.0, abs=1.0)
    assert rig.reached(0)[1] <= start + 3.0 + 1.0


async def test_the_calibrated_edge_clamps_and_shows_which_bound_won(rig: MotionRig) -> None:
    start = rig.deg(0)
    plan = rig.plan(rig.jog("shoulder_pan", 8.0), shoulder_pan={"span_hi": start + 10.0})
    joint = plan["joints"][0]
    span = (start + 10.0) - rig.joints()[0]["span_lo"]
    assert joint["bound"] == "calibration"
    assert joint["upper"] == pytest.approx(start + 10.0 - 0.05 * span)  # 5 % in from the end
    assert joint["upper"] < joint["requested_upper"]

    await rig.run(plan)

    assert rig.reached(0)[1] <= joint["upper"] + 1.0


async def test_a_config_velocity_limit_slows_the_goals_to_one_capped_step_a_tick(
    rig: MotionRig,
) -> None:
    plan = rig.plan(rig.jog("shoulder_pan", 8.0, speed=20.0), shoulder_pan={"velocity_max": 4.0})
    assert plan["joints"][0]["speed"] == 4.0 and plan["joints"][0]["bound"] == "config"

    handle = await rig.run(plan)

    assert handle.outcome.reason == "done"
    per = plan["joints"][0]["ticks_per_unit"]
    goals = rig.goals(1)[1:-1]  # drop prepare's goal := present and the hold
    steps = [abs(b - a) for a, b in zip(goals, goals[1:], strict=False)]
    assert steps and max(steps) <= 4.0 * TICK_S * per + 1  # never more than one tick of 4 deg/s
    assert handle.status()["total_s"] == pytest.approx(2.0)


async def test_a_sweep_speed_above_the_cap_is_slowed_to_it_and_shown(rig: MotionRig) -> None:
    plan = rig.plan(rig.sweep("elbow_flex", -5, 5, 99.0, 3.0))
    joint = plan["joints"][0]
    assert joint["bound"] == "cap" and joint["speed"] == pytest.approx(
        0.2 * joint["span"], rel=1e-6
    )


# ── 4. every stop, and the hold after it ──────────────────────────────────────────────────


async def test_stop_mid_sweep_writes_nothing_more_and_holds_where_it_is(rig: MotionRig) -> None:
    start = rig.deg(0)
    plan = rig.plan(rig.sweep("shoulder_pan", start - 15, start + 15, 15.0, 5.0))
    seen: dict[str, int] = {}

    def stop() -> None:
        seen["pos"], seen["goals"] = rig.sim.servos[0].position, len(rig.goals(1))
        rig.stop_run()

    rig.clock.at(1.0, stop)
    handle = rig.start(plan)
    await asyncio.to_thread(handle.join, 30)

    out = handle.outcome
    assert (out.reason, out.held_verified) == ("stopped", True)
    assert len(rig.goals(1)) == seen["goals"] + 1  # the hold, and no setpoint after the flag
    step = plan["joints"][0]["speed"] * TICK_S * plan["joints"][0]["ticks_per_unit"]
    assert abs(rig.sim.servos[0].position - seen["pos"]) <= step
    rig.assert_holding(0)
    assert out.elapsed_s == pytest.approx(1.0, abs=TICK_S + 0.05)


async def test_a_servo_that_goes_silent_is_a_stream_gap_and_the_others_still_hold(
    rig: MotionRig,
) -> None:
    starts = [rig.deg(i) for i in range(2)]
    pose = {"shoulder_pan": starts[0] + 15, "shoulder_lift": starts[1] + 15}
    plan = rig.plan(rig.trajectory(3.0, (3.0, pose)))

    def unplug() -> None:
        rig.sim.servos[1].connected = False
        rig.source._sweep(False)  # the next sweep finds it gone

    rig.clock.at(1.0, unplug)

    handle = await rig.run(plan)

    assert handle.outcome.reason == "stream_gap"
    assert handle.outcome.held_verified is False  # the silent servo could not be verified
    rig.assert_holding(0)  # the one that answers is held where it is
    # flagged only when a sweep value was used (SOLUSDEV-330 P12): the silent servo has none
    assert rig.source.motion_ops.hold_used_sweep is False


async def test_a_servo_lost_between_two_sweeps_fails_its_goal_read_back_as_uncertain(
    rig: MotionRig,
) -> None:
    plan = rig.plan(rig.jog("shoulder_pan", 15.0, speed=5.0))
    rig.clock.at(1.0, lambda: setattr(rig.sim.servos[0], "connected", False))

    handle = await rig.run(plan)

    assert handle.outcome.reason == "uncertain" and handle.outcome.held_verified is False


async def test_a_sweep_that_stops_arriving_is_a_stream_gap_after_the_gap_limit(
    rig: MotionRig,
) -> None:
    plan = rig.plan(rig.jog("shoulder_pan", 15.0, speed=5.0))
    rig.clock.at(1.0, lambda: setattr(rig, "sweeping", False))

    handle = await rig.run(plan)

    out = handle.outcome
    assert out.reason == "stream_gap" and out.held_verified is True
    assert out.elapsed_s - 1.0 >= GAP_S - TICK_S  # not tripped before the limit
    assert rig.source.motion_ops.hold_used_sweep is False  # the hold read the bus fresh
    rig.assert_holding(0)


async def test_a_joint_that_stops_following_is_a_tracking_stop_and_holds(rig: MotionRig) -> None:
    start = rig.deg(0)
    plan = rig.plan(rig.sweep("shoulder_pan", start - 34, start + 34, 30.0, 5.0))
    # a stalled joint: the torque limit drops to zero, so the goal runs ahead of the position
    rig.clock.at(0.2, lambda: rig.sim.servos[0].poke(_LIMIT, 0, 2))

    handle = await rig.run(plan)

    out = handle.outcome
    assert out.reason == "tracking" and out.elapsed_s < 3.0
    assert out.held_verified is True
    assert rig.tell(0, _GOAL, 2) == rig.sim.servos[0].position  # goal pulled back to the pose


async def test_a_joint_moved_since_approval_refuses_the_start_and_holds(rig: MotionRig) -> None:
    plan = rig.plan(rig.jog("shoulder_pan", 6.0))
    rig.sim.servos[0].set_position(rig.sim.servos[0].position + 100)  # a hand moved it: ~9 deg
    rig.source._sweep(False)

    handle = await rig.run(plan)

    assert handle.outcome.reason == "start_drift" and handle.outcome.held_verified is True
    assert max(rig.goals(1)) <= 2047 + 100  # no setpoint ever left from the stale start
    rig.assert_holding(0)


async def test_a_stalled_loop_ends_at_the_hard_cap(rig: MotionRig) -> None:
    plan = rig.plan(rig.jog("shoulder_pan", 6.0))
    rig.clock.at(0.5, lambda: setattr(rig.clock, "t", rig.clock.t + 60.0))  # the thread starved

    handle = await rig.run(plan)

    assert handle.outcome.reason == "timeout" and handle.outcome.held_verified is True
    rig.assert_holding(0)


async def test_the_session_ending_mid_run_stops_with_no_write(rig: MotionRig) -> None:
    plan = rig.plan(rig.sweep("shoulder_pan", -10, 10, 10.0, 5.0))
    seen: dict[str, int] = {}

    def end_session() -> None:
        seen["writes"] = rig.writes()
        asyncio.run(rig.source.aclose())  # the connection closes: unregisters, closes the ops

    rig.clock.at(1.0, end_session)
    handle = await rig.run(plan)

    out = handle.outcome
    assert out.reason == "session_ended" and out.held_verified is None  # no hold: not our port
    assert rig.writes() == seen["writes"]
    assert rig.source.motion_ops.closed


async def test_a_newer_registration_replacing_the_ops_ends_the_run_with_no_write(
    rig: MotionRig,
) -> None:
    plan = rig.plan(rig.sweep("shoulder_pan", -10, 10, 10.0, 5.0))
    seen: dict[str, int] = {}

    def replaced() -> None:
        seen["writes"] = rig.writes()
        rig.ports.register(REF, SimpleNamespace(closed=False, close=lambda: None))

    rig.clock.at(1.0, replaced)
    handle = await rig.run(plan)

    assert handle.outcome.reason == "session_ended" and rig.writes() == seen["writes"]


async def test_a_torque_enable_that_does_not_stick_fails_prepare_and_writes_no_hold(
    rig: MotionRig,
) -> None:
    rig.sim.servos[0].stuck.add(_TORQUE)  # acks the write, ignores it
    plan = rig.plan(rig.jog("shoulder_pan", 6.0))

    handle = await rig.run(plan)

    out = handle.outcome
    assert (out.reason, out.torque_verified, out.held_verified) == ("prepare_failed", False, None)
    assert rig.goals(1) == [2047]  # only prepare's goal := present: no setpoint, no hold
    assert rig.tell(0, _TORQUE) == 0 and rig.sim.servos[0].position == 2047


async def test_an_unanswering_motor_at_prepare_fails_with_no_setpoint_and_no_hold(
    rig: MotionRig,
) -> None:
    plan = rig.plan(rig.trajectory(1.0, (1.0, {"shoulder_pan": 3.0, "elbow_flex": 3.0})))
    rig.sim.servos[2].connected = False

    handle = await rig.run(plan)

    out = handle.outcome
    assert (out.reason, out.torque_verified, out.held_verified) == ("prepare_failed", False, None)
    assert rig.goals(1) == [2047] and rig.goals(3) == []  # prepare only; nothing after it
    assert rig.tell(2, _TORQUE) == 0 and rig.tell(5, _TORQUE) == 0  # nothing reached the rest


# ── 5. a write that does not land is uncertain, and is never retried ──────────────────────


async def test_a_goal_the_servo_ignores_is_uncertain_and_never_retried(rig: MotionRig) -> None:
    plan = rig.plan(rig.sweep("shoulder_pan", -10, 10, 10.0, 5.0))
    before: dict[str, int] = {}

    def jam() -> None:
        rig.sim.servos[0].stuck.update({_GOAL, _GOAL + 1})
        rig.sim.servos[0].set_position(rig.sim.servos[0].position + 60)  # and a jolt moves it
        before["goals"] = len(rig.goals(1))

    rig.clock.at(0.5, jam)
    handle = await rig.run(plan)

    out = handle.outcome
    assert out.reason == "uncertain" and out.held_verified is False
    # one failed setpoint (not retried) and one hold attempt that also cannot land
    assert len(rig.goals(1)) - before["goals"] == 2


async def test_a_garbled_goal_read_back_is_uncertain_and_the_next_setpoint_is_not_sent(
    rig: MotionRig,
) -> None:
    plan = rig.plan(rig.sweep("shoulder_pan", -10, 10, 10.0, 5.0))
    real_send, armed = rig.sim.send, {"on": False}

    def garble(frame: Frame) -> None:
        real_send(frame)
        data = frame.payload
        if armed["on"] and data[4] == _READ and data[5] == _GOAL:  # the goal's read-back reply
            armed["on"] = False
            rig.sim._pending = rig.sim._pending[:-1] + b"\x00"  # a bad checksum

    rig.sim.send = garble  # type: ignore[method-assign]
    before: dict[str, int] = {}

    def arm() -> None:
        armed["on"], before["goals"] = True, len(rig.goals(1))

    rig.clock.at(0.5, arm)
    handle = await rig.run(plan)

    assert handle.outcome.reason == "uncertain"
    assert len(rig.goals(1)) - before["goals"] == 2  # the unread setpoint, then the hold


async def test_the_hold_falls_back_to_the_latest_sweep_and_says_so(rig: MotionRig) -> None:
    plan = rig.plan(rig.sweep("shoulder_pan", -10, 10, 10.0, 5.0))
    real_send, drop = rig.sim.send, {"on": False}

    def lossy(frame: Frame) -> None:
        data = frame.payload
        if drop["on"] and data[2] == 1 and data[4] == _READ and data[5] == _PRESENT:
            rig.sim.transcript.append((data, b""))  # the request goes out; no answer comes back
            return
        real_send(frame)

    rig.sim.send = lossy  # type: ignore[method-assign]

    def stop_and_drop() -> None:
        drop["on"] = True
        rig.stop_run()

    rig.clock.at(1.0, stop_and_drop)
    handle = rig.start(plan)
    await asyncio.to_thread(handle.join, 30)

    assert handle.outcome.reason == "stopped" and handle.outcome.held_verified is True
    assert rig.source.motion_ops.hold_used_sweep is True
    rig.assert_holding(0)


# ── 6. who may move ───────────────────────────────────────────────────────────────────────


async def test_another_members_or_projects_session_is_refused_with_no_frame(rig: MotionRig) -> None:
    plan = rig.plan(rig.jog("shoulder_pan", 4.0))
    frames = len(rig.sim.transcript)
    for project, user in ((rig.project, uuid4()), (uuid4(), rig.user)):
        with pytest.raises(BusRefused):
            local.start_routine(REF, plan, project_id=project, user_id=user)
    assert len(rig.sim.transcript) == frames and rig.writes() == 0


async def test_a_paused_session_and_a_session_that_ended_are_refused(rig: MotionRig) -> None:
    plan = rig.plan(rig.jog("shoulder_pan", 4.0))
    resume = rig.owner.pause(REF, Claimant.of("upload", rig.project, rig.user))
    with pytest.raises(BusRefused, match="paused"):
        local.start_routine(REF, plan, project_id=rig.project, user_id=rig.user)
    resume()
    await rig.source.aclose()  # the session ends
    with pytest.raises(BusRefused):
        local.start_routine(REF, plan, project_id=rig.project, user_id=rig.user)
    assert rig.writes() == 0


# ── 7. decision 12: the sweep rate while the 10 Hz loop writes, on the wall clock ─────────


async def sweep_arrivals(rig: MotionRig, seconds: float) -> list[float]:
    """Arrival times of the stream's sweeps over `seconds`."""
    arrivals: list[float] = []
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        await asyncio.wait_for(anext(rig.stream), 2)
        arrivals.append(time.monotonic())
    return arrivals


def tick_sim(sim: ServoBusSim, stop: threading.Event) -> threading.Thread:
    def tick() -> None:
        last = time.monotonic()
        while not stop.is_set():
            time.sleep(0.005)
            now = time.monotonic()
            sim.advance(now - last)
            last = now

    thread = threading.Thread(target=tick, daemon=True)
    thread.start()
    return thread


async def test_the_sweep_rate_holds_while_the_ten_hz_loop_writes_and_no_gap_trips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = MotionRig(latency_s=0.001, virtual=False)  # real time; a USB-serial adapter's latency
    await live.connect(monkeypatch)
    stop = threading.Event()
    ticker = tick_sim(live.sim, stop)
    try:
        idle = await sweep_arrivals(live, 1.0)  # the baseline: sweeping with nothing writing
        starts = [live.deg(i) for i in range(6)]
        out = {n: s + 5 for n, s in zip(NAMES, starts, strict=True)}
        back = dict(zip(NAMES, starts, strict=True))
        plan = live.plan(live.trajectory(2.0, (1.0, out), (2.0, back)))  # all six joints move
        handle = local.start_routine(REF, plan, project_id=live.project, user_id=live.user)
        writing_from = time.monotonic()
        loaded: list[float] = []
        while handle.outcome is None:
            loaded.extend(await sweep_arrivals(live, 0.25))
        loaded = [t for t in loaded if t >= writing_from]
        handle.join(5)
    finally:
        stop.set()
        ticker.join(1)
        await live.disconnect()

    def rate(arrivals: list[float]) -> float:
        return (len(arrivals) - 1) / (arrivals[-1] - arrivals[0])

    worst = max(b - a for a, b in zip(loaded, loaded[1:], strict=False))
    print(  # noqa: T201
        f"sweep rate idle {rate(idle):.1f} Hz, writing {rate(loaded):.1f} Hz, "
        f"worst gap {worst * 1e3:.0f} ms"
    )
    assert handle.outcome.reason == "done"  # a gap never tripped spuriously
    assert len(live.goals(1)) >= 15  # the loop wrote at ~10 Hz for two seconds
    assert rate(idle) >= 0.7 * POLL_HZ
    assert rate(loaded) >= 0.8 * rate(idle) and rate(loaded) >= 0.6 * POLL_HZ
    assert worst < GAP_S / 2  # the longest silence is well inside the gap limit
