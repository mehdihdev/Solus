"""Cross-layer acceptance on fixtures (SOLUSDEV-326 P7-T18): the SO-101 ID plan and calibration.

The API's DB-free guided runtime (`solus_api.hardware.guided`, `guided_plan`) drives the REAL
facade (`livebench.local.open_bus`) and the real Feetech plugin. Only the bottom of the stack is
fake: a serial opener (over the real usb_serial transport and a private serial owner) hands out
a port whose far end is the AUTHORED servo-bus simulator. No real port is ever opened.

Assumptions this test relies on, for P10 (the real-hardware pass) to replace or confirm:

RECORDED (from the user's own SO-101 pair; fixtures/servo_bus/recorded.json, lerobot_calibration)
- The follower's motor names, order, IDs 1..6 and the model label are what the lerobot parser
  reads from the SO follower source bytes (the exact idiom of lerobot's so_follower.py).
- A Feetech STS3215 answers a ping and a Present_Position read as the codec expects.

AUTHORED (written from the vendor memory map; the simulator, fixtures/servo_bus/authored.json)
- Factory motors all answer at ID 1; an ID write acks with the old ID; EEPROM writes persist only
  under Lock 0; `power_cycle()` clears RAM and keeps the persisted image.
- Two motors at one ID garble the bus (`in_sync=False`); torque starts on (poked here).
- Homing_Offset (31), Min/Max_Position_Limit (9/11) and Torque_Enable (40) addresses.
- A wrist roll that wraps reads as a jump over half a turn; the test drives positions directly.
- The calibration arithmetic expected below is re-derived from the spec, not read from the code.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import serial
from livebench.hardware.channel import Frame, TransportRegistry
from livebench.hardware.driver import DriverRegistry
from livebench.hardware.interrogator import InterrogatorRegistry
from livebench.hardware.registries import Registries
from livebench.hardware.serial_owner import Claimant, SerialOwner
from livebench.hardware.usb_serial import register_usb_serial
from livebench.plugins import feetech, lerobot
from livebench.plugins.feetech.feetech_codec import FeetechCodec
from livebench.recognition.passive import identify_port
from servo_bus_sim import ServoBusSim, SimServo
from solus_api.hardware.guided import (
    GuidedOperation,
    GuidedRegistry,
    StepAdvanced,
    StepDone,
    StepEnded,
    StepRepeat,
)
from solus_api.hardware.guided_plan import GuidedPlan, derive_plan
from solus_api.livebench.sessions import DeviceBusyError

from livebench import local

BOARD = identify_port(device="/dev/fake-bus", vid=0x1A86, pid=0x55D3, serial="SIM0000001")
REF = "usb:SIM0000001"
DRIVER = "feetech-sts"
STS3215 = 777
_WRITE = 0x03
_TORQUE, _MIN, _MAX, _OFFSET = 40, 9, 11, 31
_LATER = datetime(2100, 1, 1, tzinfo=UTC)

# The exact idiom of lerobot's so_follower.py (v0.4.4): the parser, not this test, reads it.
SO_FOLLOWER = b"""
from lerobot.motors import Motor, MotorNormMode
from lerobot.motors.feetech import FeetechMotorsBus


class SOFollower(Robot):
    config_class = SomeConfig
    name = "so_follower"

    def __init__(self, config):
        super().__init__(config)
        self.bus = FeetechMotorsBus(
            port=self.config.port,
            motors={
                "shoulder_pan": Motor(1, "sts3215", MotorNormMode.DEGREES),
                "shoulder_lift": Motor(2, "sts3215", MotorNormMode.DEGREES),
                "elbow_flex": Motor(3, "sts3215", MotorNormMode.DEGREES),
                "wrist_flex": Motor(4, "sts3215", MotorNormMode.DEGREES),
                "wrist_roll": Motor(5, "sts3215", MotorNormMode.DEGREES),
                "gripper": Motor(6, "sts3215", MotorNormMode.RANGE_0_100),
            },
        )
"""


class SimPort:
    """The serial-port shape the real usb_serial channel wraps, backed by the simulator."""

    def __init__(self, sim: ServoBusSim, baud: int) -> None:
        self.sim = sim
        sim.port_baud = baud

    @property
    def baudrate(self) -> int:
        return self.sim.port_baud

    @baudrate.setter
    def baudrate(self, value: int) -> None:
        self.sim.port_baud = value

    def write(self, data: bytes, /) -> int:
        self.sim.send(Frame(payload=data))
        return len(data)

    def read(self, size: int = 1, /) -> bytes:
        frame = self.sim.recv(size)
        return frame.payload if frame else b""

    def reset_input_buffer(self) -> None:
        self.sim.flush_input()

    def close(self) -> None:
        self.sim.close()


class Hooks:
    """Stands in for the card layer (T8): parks a card per step, records how it ended."""

    def __init__(self) -> None:
        self.parked: list[int] = []
        self.ended: list[tuple[str, str | None]] = []

    async def park(self, op: GuidedOperation, index: int) -> tuple[str, datetime]:
        self.parked.append(index)
        return f"card-{index}", _LATER

    async def on_end(self, op: GuidedOperation, reason: str, detail: str | None) -> None:
        self.ended.append((reason, detail))

    async def still_wanted(self, op: GuidedOperation) -> bool:
        return True


class Rig:
    """One adapter on this computer, six factory motors, the real facade over it."""

    def __init__(self, servos: list[SimServo], **sim_kw: Any) -> None:
        self.owner = SerialOwner()
        self.project, self.user = uuid4(), uuid4()
        self.sim = ServoBusSim(servos, binding="SIM0000001", **sim_kw)
        transports = TransportRegistry()
        register_usb_serial(
            transports,
            opener=lambda path, baud, **kw: SimPort(self.sim, baud),  # type: ignore[arg-type]
            resolver=lambda *a, **k: "/dev/fake-bus",
            owner=self.owner,
        )
        self.registries = Registries(transports, DriverRegistry(), InterrogatorRegistry())
        feetech.register(self.registries)
        lerobot.register(self.registries)
        self.registry = GuidedRegistry()
        self.hooks = Hooks()

    def devices(self) -> list[local.LocalDevice]:
        return [local.LocalDevice(BOARD, None, False)]

    def open(self) -> Any:
        return local.open_bus(
            REF,
            DRIVER,
            {"baud": 1_000_000},
            project_id=self.project,
            user_id=self.user,
            registries=self.registries,
            list_devices=self.devices,
        )

    def writes(self) -> int:
        return len(self.sim.frames(_WRITE))

    def config(self) -> dict[str, Any]:
        """The follower config as the repo parser reads it from the source bytes."""
        sources = [{"source_ref": "source:follower", "suffix": ".py", "content": SO_FOLLOWER}]
        configs = local.parse_repo_configs(sources, member="m")
        assert len(configs) == 1
        return configs[0]

    def table(self, order: slice = slice(None)) -> list[dict[str, Any]]:
        parts = self.config()["parts"][order]
        return [{"name": p["name"], "id": int(p["address"]), "model": STS3215} for p in parts]

    def rules(self) -> dict[str, Any]:
        from livebench.hardware.bus_ops import FieldRule

        wire = local.bus_rules(DRIVER, registries=self.registries)
        return {
            name: FieldRule(
                **{
                    **rule,
                    "allowed": None if rule["allowed"] is None else frozenset(rule["allowed"]),  # type: ignore[call-overload]
                    "models": frozenset(rule["models"]),  # type: ignore[call-overload]
                }
            )
            for name, rule in wire.items()
        }

    def plan(self, steps: list[dict[str, Any]], table: list[dict[str, Any]]) -> GuidedPlan:
        return derive_plan(steps, table, self.rules(), device_label=REF)

    async def start(self, plan: GuidedPlan) -> GuidedOperation:
        handle = await _off_loop(self.open)
        return await self.registry.start(
            plan,
            handle,
            project_id=self.project,
            user_id=self.user,
            conversation_id=uuid4(),
            device_ref=REF,
            callbacks=self.hooks,
        )

    async def press(self, op: GuidedOperation, step: int | None = None) -> Any:
        return await self.registry.advance(
            op.id, op.current if step is None else step, user_id=self.user
        )


async def _off_loop(fn: Any, *args: Any) -> Any:
    import asyncio

    return await asyncio.to_thread(fn, *args)


def factory_motors(count: int = 6) -> list[SimServo]:
    return [SimServo(1, connected=False) for _ in range(count)]


def id_steps(table: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "title": f"Set {m['name']}",
            "say": "Connect only this motor.",
            "write": "set_id",
            "motor": m["name"],
        }
        for m in table
    ]


async def refused_press(rig: Rig, op: GuidedOperation) -> StepEnded:
    with pytest.raises(StepEnded) as ended:
        await rig.press(op)
    return ended.value


# ── 1. the six-motor ID plan ───────────────────────────────────────────────────


async def test_six_id_steps_from_the_parsed_follower_one_motor_at_a_time() -> None:
    rig = Rig(factory_motors())
    config = rig.config()
    assert [p["name"] for p in config["parts"]] == [
        "shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"
    ]  # fmt: skip
    # Factory motors answer at ID 1, so the plan sets the gripper (6) first and works down.
    table = rig.table(slice(None, None, -1))
    assert [m["id"] for m in table] == [6, 5, 4, 3, 2, 1]
    plan = rig.plan(id_steps(table), table)
    assert plan.summary_title == "Approve: set 6 motor IDs" and plan.writes == 6

    op = await rig.start(plan)
    for index, motor in enumerate(table):
        servo = rig.sim.servos[index]
        servo.connected = True  # the person plugs in the next motor, alone on the bus
        done = await rig.press(op)
        servo.connected = False  # ... and unplugs it before the next
        assert servo.current_id == motor["id"]
        assert isinstance(done, StepDone if index == 5 else StepAdvanced)
    assert rig.hooks.parked == [0, 1, 2, 3, 4, 5]
    assert done == StepDone("6 motor IDs set") and rig.sim.closed
    assert [s.current_id for s in rig.sim.servos] == [6, 5, 4, 3, 2, 1]

    rig.sim.power_cycle()  # the IDs were written under Lock 0 and relocked: they persist
    assert [s.current_id for s in rig.sim.servos] == [6, 5, 4, 3, 2, 1]
    assert all(s.get(55) == 1 for s in rig.sim.servos)  # every memory lock is back on
    for servo in rig.sim.servos:
        servo.connected = True
    sole = await _off_loop(rig.open)
    verdict = sole.check("responders_equal", {"expected": [1, 2, 3, 4, 5, 6], "models": [STS3215]})
    sole.close()
    assert verdict["ok"] and verdict["line"].startswith("6 of 6 answer")


def test_a_plan_in_table_order_is_refused_before_anything_opens() -> None:
    """A new motor answers at ID 1, so ID 1 must be set last (guided_plan._set_id)."""
    from solus_api.hardware.guided_plan import PlanRefused

    rig = Rig(factory_motors())
    table = rig.table()
    with pytest.raises(PlanRefused, match="highest to the lowest"):
        rig.plan(id_steps(table), table)
    assert rig.writes() == 0


# ── 2. refused ID writes ───────────────────────────────────────────────────────


async def test_an_id_write_with_no_motor_connected_ends_the_operation_unwritten() -> None:
    rig = Rig(factory_motors(2))
    table = rig.table(slice(5, 6))
    op = await rig.start(rig.plan(id_steps(table), table))
    ended = await refused_press(rig, op)
    assert ended.reason == "check_failed" and "No motor answers" in ended.words
    assert rig.writes() == 0 and rig.sim.closed and rig.registry._ops == {}
    assert [s.current_id for s in rig.sim.servos] == [1, 1]


@pytest.mark.parametrize(
    "in_sync",
    [
        False,
        True,
    ],
)
async def test_an_id_write_with_two_motors_on_the_bus_ends_unwritten(in_sync: bool) -> None:
    servos = [SimServo(1), SimServo(1)]
    servos[1].set_position(2100)  # two motors that read differently
    rig = Rig(servos, in_sync=in_sync)
    table = rig.table(slice(5, 6))
    op = await rig.start(rig.plan(id_steps(table), table))
    ended = await refused_press(rig, op)
    assert ended.reason == "check_failed"
    assert "Two motors" in ended.words or "collided" in ended.words
    assert rig.writes() == 0 and rig.sim.closed
    assert [s.current_id for s in rig.sim.servos] == [1, 1]
    assert rig.hooks.ended == []  # the press reported the end; nothing was said twice


# ── 3. a step out of order ─────────────────────────────────────────────────────


async def test_a_press_for_a_step_that_is_not_current_ends_the_operation() -> None:
    rig = Rig(factory_motors(2))
    rig.sim.servos[0].connected = True
    table = rig.table(slice(5, 6))
    op = await rig.start(rig.plan(id_steps(table), table))
    ended = await refused_press_for(rig, op, step=3)
    assert ended.reason == "mismatch" and "Nothing was written" in ended.words
    assert rig.writes() == 0 and rig.sim.closed and rig.registry._ops == {}
    assert rig.sim.servos[0].current_id == 1


async def refused_press_for(rig: Rig, op: GuidedOperation, step: int) -> StepEnded:
    with pytest.raises(StepEnded) as ended:
        await rig.press(op, step)
    return ended.value


# ── 4. calibration ─────────────────────────────────────────────────────────────

NAMES = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
MIDDLE = {1: 2000, 2: 2100, 3: 2047, 4: 1990, 5: 2200, 6: 2047}
SWEPT = {1: (1500, 2500), 2: (1700, 2600), 3: (1000, 3000), 4: (1400, 2600), 6: (2047, 3000)}
WRIST_ROLL = 5  # the one joint that wraps: seen 10 and 4090, a full turn


def record_steps() -> list[dict[str, Any]]:
    middle = {"title": "Middle", "say": "Put every joint mid-range.", "primary": "At the middle"}
    sweep = {"title": "Range", "say": "Move every joint end to end.", "primary": "Done moving"}
    return [{**middle, "record": "middle"}, {**sweep, "record": "range"}]


def calibration_steps() -> list[dict[str, Any]]:
    return [{"title": "Torque off", "say": "Hold the arm.", "write": "torque_off"}, *record_steps()]


def calibrated_arm() -> list[SimServo]:
    servos = [SimServo(i) for i in range(1, 7)]
    for servo in servos:
        servo.poke(_TORQUE, 1)  # torque on, as after a normal session
        servo.set_position(MIDDLE[servo.servo_id])
    return servos


def expected_values() -> dict[int, dict[str, int]]:
    """Re-derived from the spec: the middle pose becomes 2047; ranges move with it."""
    out: dict[int, dict[str, int]] = {}
    for sid, mid in MIDDLE.items():
        if sid == WRIST_ROLL:
            out[sid] = {
                "homing_offset": mid - 2047,
                "range_min": 0,
                "range_max": 4095,
                "full_turn": 1,
            }
            continue
        low, high = SWEPT[sid]
        out[sid] = {
            "homing_offset": mid - 2047,
            "range_min": 2047 + low - mid,
            "range_max": 2047 + high - mid,
            "full_turn": 0,
        }
    return out


async def sweep(rig: Rig, op: GuidedOperation) -> None:
    """Move every joint through its ends, sampled by the guided poll (a real arm is hand-moved)."""
    steps = []
    for sid, (low, high) in SWEPT.items():
        steps += [(sid, low), (sid, high), (sid, MIDDLE[sid])]
    steps += [(WRIST_ROLL, 10), (WRIST_ROLL, 4090), (WRIST_ROLL, MIDDLE[WRIST_ROLL])]
    for sid, ticks in steps:
        rig.sim.servos[sid - 1].set_position(ticks)
        await rig.registry.poll_once(op)


async def test_calibration_records_writes_and_round_trips_through_the_lerobot_file(
    tmp_path: Path,
) -> None:
    rig = Rig(calibrated_arm())
    table = rig.table()
    torque = await _off_loop(rig.open)  # torque off on six, one checked write each
    for sid in MIDDLE:
        assert torque.write(sid, "torque_enable", 0)["verified"]
    torque.close()
    assert [s.get(_TORQUE) for s in rig.sim.servos] == [0] * 6 and rig.writes() == 6
    plan = rig.plan(record_steps(), table)
    assert plan.calibrates
    op = await rig.start(plan)

    assert isinstance(await rig.press(op), StepAdvanced)  # the middle
    assert isinstance(await rig.press(op), StepRepeat)  # nothing moved yet
    await sweep(rig, op)
    done = await rig.press(op)
    assert done == StepDone("calibration readings taken")

    readings = rig.registry.readings(op.id, rig.user)
    assert readings is not None
    values = {int(k): v for k, v in readings.values.items()}
    assert values == expected_values()
    assert readings.device_ref == REF  # bound to the adapter it was measured on
    assert rig.writes() == 6  # recording wrote nothing

    # Apply through a second hold, as the save step does.
    handle = await _off_loop(rig.open)
    for sid, value in values.items():
        assert handle.apply_calibration(sid, value)["verified"]
    handle.close()
    rig.sim.power_cycle()  # EEPROM, not RAM: the values survive
    for sid, value in values.items():
        servo = rig.sim.servos[sid - 1]
        assert FeetechCodec.homing_offset(servo.get(_OFFSET, 2)) == value["homing_offset"]
        assert (servo.get(_MIN, 2), servo.get(_MAX, 2)) == (value["range_min"], value["range_max"])
        assert servo.get(55) == 1  # relocked

    composed = local.compose_calibration_file(
        "lerobot", rig.config()["params"], [dict(m) for m in table], values, "arm1"
    )
    assert composed is not None and composed["path"] == "calibration/robots/so_follower/arm1.json"
    parsed = local.parse_calibration_file("lerobot", composed["content"])
    assert parsed is not None
    assert parsed["motors"] == {
        m["name"]: {
            "id": m["id"],
            "drive_mode": 0,
            **{k: values[m["id"]][k] for k in ("homing_offset", "range_min", "range_max")},
        }
        for m in table
    }
    assert list(parsed["motors"]) == NAMES  # declaration order kept
    lerobot_loads(composed["content"], tmp_path, len(NAMES))


_LOADER = (
    "import sys, draccus\n"
    "from lerobot.motors import MotorCalibration\n"
    "with draccus.config_type('json'):\n"
    "    out = draccus.load(dict[str, MotorCalibration], open(sys.argv[1]))\n"
    "print(len(out))\n"
)


def lerobot_loads(content: str, tmp_path: Path, count: int) -> None:
    """LeRobot's own loader reads the composed file (only when an interpreter with it is named)."""
    python = os.environ.get("SOLUS_TEST_LEROBOT_PYTHON")
    if not python:
        return
    target = tmp_path / "composed.json"
    target.write_text(content)
    done = subprocess.run(  # noqa: S603 - argv only, interpreter named by the test operator
        [python, "-I", "-c", _LOADER, str(target)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={"HF_HOME": str(tmp_path / "hf"), "PATH": os.environ.get("PATH", "")},
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == str(count)
    assert json.loads(content)  # and it is still the same JSON


async def test_the_torque_off_step_writes_torque_off_on_all_six() -> None:
    rig = Rig(calibrated_arm())
    plan = rig.plan(calibration_steps(), rig.table())
    assert plan.summary_title == "Approve: turn torque off and calibrate"
    op = await rig.start(plan)
    assert isinstance(await rig.press(op), StepAdvanced)
    assert [s.get(_TORQUE) for s in rig.sim.servos] == [0] * 6 and op.limp


# ── 5. a Live Bench session on the adapter ─────────────────────────────────────


async def test_a_session_hold_makes_open_bus_busy_naming_it_to_the_same_member() -> None:
    rig = Rig(factory_motors(1))
    session = rig.owner.hold(
        REF,
        Claimant.of("session", rig.project, rig.user),
        lambda: serial.serial_for_url("loop://"),
    )
    with pytest.raises(DeviceBusyError) as busy:
        rig.open()
    assert busy.value.holder == "session"
    stranger = rig.user
    rig.user = uuid4()  # a teammate asks: busy, but the holder is not named
    with pytest.raises(DeviceBusyError) as other:
        rig.open()
    assert other.value.holder is None and rig.sim.transcript == []
    rig.user = stranger
    session.close()
    rig.open().close()


async def test_one_bus_at_a_time_a_second_guided_run_is_refused_and_the_first_still_works() -> None:
    rig = Rig(factory_motors(1))
    table = rig.table(slice(5, 6))
    op = await rig.start(rig.plan(id_steps(table), table))
    assert op.id in rig.registry._ops
    with pytest.raises(DeviceBusyError):
        rig.open()  # the first operation holds the adapter as a bus operation
    await rig.registry.end(op.id, "timeout")
    rig.open().close()
