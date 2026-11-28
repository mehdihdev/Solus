"""SOLUSDEV-326 P7-T3: the bus hold. A fake transport over loop:// ports, a fake driver and a fake
BusOps; the serial owner is a private instance. No real port is ever opened."""

from __future__ import annotations

import threading
import time
from collections.abc import Collection, Mapping, Sequence
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
import serial
from livebench.hardware import bus_hold
from livebench.hardware.bus_ops import (
    BusHandle,
    BusRefused,
    CalibrationValues,
    FieldRule,
    Reply,
    WriteResult,
)
from livebench.hardware.channel import Channel, TransportRegistry
from livebench.hardware.driver import DriverRegistry
from livebench.hardware.interrogator import InterrogatorRegistry
from livebench.hardware.registries import Registries
from livebench.hardware.serial_owner import Claimant, SerialOwner
from livebench.hardware.usb_serial import register_usb_serial
from livebench.plugins.lerobot import register
from livebench.recognition.passive import identify_port
from solus_api.hardware.config import TransportKind
from solus_api.livebench.sessions import DeviceBusyError

from livebench import local

BOARD = identify_port(device="/dev/fake-bus", vid=0x1A86, pid=0x55D3, serial="BUS1")
REF = "usb:BUS1"
SERVO = 777


class FakeOps:
    def __init__(self, channel: Channel, params: Mapping[str, Any]) -> None:
        self.channel, self.params = channel, dict(params)
        self.closed = 0
        self.writes: list[tuple[int, str, int]] = []
        self.busy, self.peak = 0, 0
        self.responders: list[Reply] = [Reply(2, "clean", SERVO)]
        self.positions = {1: 100, 2: 3000}
        self.recorded: tuple[Any, Any, Any] | None = None

    def _enter(self) -> None:
        self.busy += 1
        self.peak = max(self.peak, self.busy)
        time.sleep(0.01)
        self.busy -= 1

    def rules(self) -> Mapping[str, FieldRule]:
        return _RULES

    def scan(self, ids: Sequence[int]) -> list[Reply]:
        self._enter()
        return [r for r in self.responders if r.servo_id in ids]

    def collides(self, servo_id: int) -> bool:
        return False

    def read(self, servo_id: int, name: str) -> int | None:
        return {"position": self.positions.get(servo_id), "homing_offset": 7, "model": SERVO}.get(
            name
        )

    def model_label(self, model: int) -> str | None:
        return "test servo"

    def resolution(self, model: int) -> int:
        return 4096

    def write(self, servo_id: int, field: str, value: int) -> WriteResult:
        self._enter()
        self.writes.append((servo_id, field, value))
        return WriteResult(servo_id, field, 1, value, True, False, "clean", ("wrote", "verified"))

    def calibration_blocker(self, servo_id: int) -> str | None:
        return None

    def calibration(
        self,
        middle: Mapping[int, int],
        offsets: Mapping[int, int],
        ranges: Mapping[int, tuple[int, int]],
        wrapped: Collection[int] = (),
    ) -> dict[int, CalibrationValues]:
        self.recorded = (dict(middle), dict(offsets), dict(ranges))
        self.wrapped = sorted(wrapped)
        return {
            i: {"homing_offset": 1, "range_min": 2, "range_max": 3, "full_turn": 0} for i in middle
        }

    def apply_calibration(self, servo_id: int, values: CalibrationValues) -> WriteResult:
        return WriteResult(servo_id, "homing_offset", None, 1, True, False, "clean", ())

    def close(self) -> None:
        self.closed += 1


_RULES = {
    "id": FieldRule("id", "eeprom", None, 1, 253, frozenset({SERVO}), "torque_off", "renames it"),
    "baud": FieldRule("baud", "eeprom", frozenset({0, 1}), None, None, frozenset(), None, "speed"),
}


class FakeDriver:
    driver_id = "fake-bus"
    display_name = "Fake"
    transports = frozenset({TransportKind.USB_SERIAL})
    made: list[FakeOps] = []
    bus_rules = _RULES
    bus_timeout_s = 0.05

    @staticmethod
    def bus_ops(channel: Channel, params: Mapping[str, Any]) -> FakeOps:
        ops = FakeOps(channel, params)
        FakeDriver.made.append(ops)
        return ops


class PlainDriver:
    driver_id = "plain"
    display_name = "Plain"
    transports = frozenset({TransportKind.USB_SERIAL})


class Env:
    def __init__(self) -> None:
        self.owner = SerialOwner()
        self.opened: list[dict[str, Any]] = []
        self.project, self.member = uuid4(), uuid4()
        transports = TransportRegistry()

        def opener(path: str, baud: int, **kw: Any) -> serial.Serial:
            self.opened.append({"path": path, "baud": baud, **kw})
            return serial.serial_for_url("loop://", baud, timeout=0.05)

        register_usb_serial(
            transports, opener=opener, resolver=lambda *a, **k: "/dev/fake-bus", owner=self.owner
        )
        self.registries = Registries(transports, DriverRegistry(), InterrogatorRegistry())
        self.registries.drivers.register(FakeDriver)  # type: ignore[arg-type]
        self.registries.drivers.register(PlainDriver)  # type: ignore[arg-type]
        register(self.registries)
        FakeDriver.made.clear()

    def devices(self) -> list[local.LocalDevice]:
        return [local.LocalDevice(BOARD, None, False)]

    def open(self, ref: str = REF, driver: str = "fake-bus", **kw: Any) -> BusHandle:
        return bus_hold.open_bus(
            ref,
            driver,
            {"baud": 1_000_000, "timeout_s": 9.0},
            project_id=kw.pop("project_id", self.project),
            user_id=kw.pop("user_id", self.member),
            registries=self.registries,
            list_devices=self.devices,
        )


@pytest.fixture
def env() -> Env:
    return Env()


def _claimant(env: Env, purpose: Any, project: UUID | None = None, user: UUID | None = None) -> Any:
    return Claimant.of(purpose, project or env.project, user or env.member)


def _busy(call: Any) -> DeviceBusyError:
    with pytest.raises(DeviceBusyError) as raised:
        call()
    return raised.value


def test_a_free_device_is_held_at_the_baud_with_the_plugin_timeout_and_released_by_close(
    env: Env,
) -> None:
    handle = env.open()
    assert handle.device_ref == REF
    assert env.opened[0]["baud"] == 1_000_000 and env.opened[0]["timeout"] == 0.05  # not 9.0
    holder = _busy(lambda: env.owner.hold(REF, _claimant(env, "session"), lambda: None))  # type: ignore[arg-type,return-value]
    assert holder.holder == "bus_operation"
    handle.close()
    handle.close()  # idempotent
    assert FakeDriver.made[0].closed == 1
    env.owner.hold(REF, _claimant(env, "session"), lambda: serial.serial_for_url("loop://")).close()


def test_the_members_own_session_is_named_a_strangers_holder_is_not(env: Env) -> None:
    session = env.owner.hold(
        REF, _claimant(env, "session"), lambda: serial.serial_for_url("loop://")
    )
    assert _busy(env.open).holder == "session"
    assert _busy(lambda: env.open(user_id=uuid4())).holder is None  # a teammate
    assert _busy(lambda: env.open(project_id=uuid4())).holder is None  # another project
    session.close()
    env.open().close()


def test_an_interrogation_during_the_hold_is_busy_naming_the_bus_operation(env: Env) -> None:
    handle = env.open()
    refused = _busy(lambda: env.owner.claim(REF, _claimant(env, "interrogation"), lambda: None))  # type: ignore[arg-type,return-value]
    assert refused.holder == "bus_operation"
    assert "a guided hardware step is using it" in str(refused)
    other = _claimant(env, "interrogation", user=uuid4())
    assert _busy(lambda: env.owner.claim(REF, other, lambda: None)).holder is None  # type: ignore[arg-type,return-value]
    handle.close()


def test_an_absent_or_remote_device_is_refused_with_nothing_opened(env: Env) -> None:
    for ref in ("usb:GONE", "ssh:abcdef0123456789:usb:BUS1"):
        with pytest.raises(BusRefused) as refused:
            env.open(ref)
        assert refused.value.reason == "not_here"
        assert refused.value.words == "The adapter is no longer connected."
    assert env.opened == [] and FakeDriver.made == []


def test_a_driver_without_bus_ops_is_refused_and_unknown_is_a_key_error(env: Env) -> None:
    with pytest.raises(BusRefused) as refused:
        env.open(driver="plain")
    assert refused.value.reason == "unsupported" and env.opened == []
    with pytest.raises(KeyError):
        env.open(driver="nope")


def test_a_failed_driver_open_releases_the_device(env: Env) -> None:
    def boom(channel: Channel, params: Mapping[str, Any]) -> Any:
        raise RuntimeError("no")

    FakeDriver.bus_ops = staticmethod(boom)  # type: ignore[method-assign]
    try:
        with pytest.raises(RuntimeError):
            env.open()
    finally:
        FakeDriver.bus_ops = staticmethod(_make_ops)  # type: ignore[method-assign]
    env.open().close()


def _make_ops(channel: Channel, params: Mapping[str, Any]) -> FakeOps:
    ops = FakeOps(channel, params)
    FakeDriver.made.append(ops)
    return ops


def test_check_and_write_none_address_the_sole_responder_of_the_last_passing_check(
    env: Env,
) -> None:
    handle = env.open()
    with pytest.raises(BusRefused) as refused:
        handle.write(None, "id", 3)
    assert refused.value.reason == "zero_responders" and FakeDriver.made[0].writes == []
    verdict = handle.check("exactly_one_responder", {"ids": [1, 2], "models": [SERVO]})
    assert verdict["ok"]
    assert handle.write(None, "id", 3)["steps"] == ["wrote", "verified"]
    assert FakeDriver.made[0].writes == [(2, "id", 3)]
    FakeDriver.made[0].responders = []  # a later failing check forgets the sole responder
    assert not handle.check("exactly_one_responder", {"ids": [1, 2]})["ok"]
    with pytest.raises(BusRefused):
        handle.write(None, "baud", 1)
    handle.close()


def test_record_middle_range_and_calibration(env: Env) -> None:
    handle = env.open()
    middle = handle.record("middle", [1, 2])
    assert middle["positions"] == {1: 100, 2: 3000} and middle["offsets"] == {1: 7, 2: 7}
    handle.check("joint_moved", {"ids": [1, 2]})
    FakeDriver.made[0].positions[1] = 900
    handle.check("joint_moved", {"ids": [1, 2]})
    ranges = handle.record("range", [1, 2])
    recorded = cast("dict[int, dict[str, Any]]", ranges["ranges"])
    assert recorded[1] == {"min": 100, "max": 900, "wrapped": False}
    values = handle.calibration()
    assert set(values) == {"1", "2"}
    assert FakeDriver.made[0].recorded == (
        {1: 100, 2: 3000},
        {1: 7, 2: 7},
        {1: (100, 900), 2: (3000, 3000)},
    )
    assert FakeDriver.made[0].wrapped == []
    assert handle.apply_calibration(1, values["1"])["field"] == "homing_offset"
    handle.close()


def test_calibration_tells_the_driver_which_joints_wrapped(env: Env) -> None:
    handle = env.open()
    handle.record("middle", [1])
    for position in (150, 3950, 100, 3900):  # one full turn polled coarsely
        FakeDriver.made[0].positions[1] = position
        handle.check("joint_moved", {"ids": [1]})
    handle.calibration()
    assert FakeDriver.made[0].wrapped == [1]
    handle.close()


def test_the_handle_writes_only_id_and_torque(env: Env) -> None:
    handle = env.open()
    for field in ("homing_offset", "min_limit", "max_limit", "baud", "colour"):
        with pytest.raises(BusRefused) as caught:
            handle.write(1, field, 5)
        assert caught.value.reason == "unsupported"
    assert FakeDriver.made[0].writes == []
    handle.close()


def test_a_poll_thread_and_a_write_thread_serialise(env: Env) -> None:
    handle = env.open()
    handle.check("exactly_one_responder", {"ids": [2]})
    errors: list[BaseException] = []

    def poll() -> None:
        for _ in range(10):
            handle.check("exactly_one_responder", {"ids": [2]})

    def write() -> None:
        try:
            for _ in range(10):
                handle.write(2, "torque_enable", 1)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=poll), threading.Thread(target=write)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and FakeDriver.made[0].peak == 1
    handle.close()


def test_a_closed_handle_refuses(env: Env) -> None:
    handle = env.open()
    handle.close()
    with pytest.raises(BusRefused):
        handle.write(2, "torque_enable", 1)


def test_bus_rules_and_parse_repo_configs_open_nothing(env: Env) -> None:
    rules = bus_hold.bus_rules("fake-bus", registries=env.registries)
    assert rules["id"]["allowed"] is None and rules["baud"]["allowed"] == [0, 1]
    assert rules["id"]["models"] == [SERVO] and rules["id"]["precondition"] == "torque_off"
    assert bus_hold.bus_rules("plain", registries=env.registries) == {}
    assert env.opened == [] and FakeDriver.made == []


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


def test_parse_repo_configs_reads_the_followers_six_motors_with_proposes_ids(env: Env) -> None:
    from livebench.hardware.repo_config import parse_repo_sources

    sources = [{"source_ref": f"source:{uuid4()}", "suffix": ".py", "content": SO_FOLLOWER}]
    configs = bus_hold.parse_repo_configs(sources, member="alice", registries=env.registries)
    expected = parse_repo_sources(sources, env.registries.repo_parsers)
    assert [c["config_id"] for c in configs] == [m.config_id for m in expected] != []
    follower = configs[0]
    assert follower["parser_id"] and follower["label"] and "protocol_hint" in follower
    assert [(p["name"], p["address"], p["model"]) for p in follower["parts"]] == [
        ("shoulder_pan", "1", "sts3215"),
        ("shoulder_lift", "2", "sts3215"),
        ("elbow_flex", "3", "sts3215"),
        ("wrist_flex", "4", "sts3215"),
        ("wrist_roll", "5", "sts3215"),
        ("gripper", "6", "sts3215"),
    ]
    assert set(follower["parts"][0]) == {"name", "address", "model"}
    junk = [{"source_ref": "source:x", "suffix": ".json", "content": b"{" * 3}]
    assert bus_hold.parse_repo_configs(junk, member="alice", registries=env.registries) == []
    assert env.opened == []


def test_the_local_facade_forwards(monkeypatch: pytest.MonkeyPatch, env: Env) -> None:
    monkeypatch.setattr(local, "list_devices", env.devices)
    assert (
        callable(local.open_bus)
        and callable(local.bus_rules)
        and callable(local.parse_repo_configs)
    )
    handle = local.open_bus(
        REF,
        "fake-bus",
        {"baud": 1_000_000},
        project_id=env.project,
        user_id=env.member,
        registries=env.registries,
    )
    handle.close()
    assert "id" in local.bus_rules("fake-bus", registries=env.registries)


def test_the_handle_passes_the_drivers_calibration_blocker_through() -> None:
    """Merge seam (P7-T11): save_calibration asks the handle; the handle asks the driver."""
    from livebench.hardware.bus_hold import _Handle

    class _Ops:
        def calibration_blocker(self, servo_id: int) -> str | None:
            return "multi-turn" if servo_id == 2 else None

    handle = _Handle.__new__(_Handle)
    handle._lock = __import__("threading").Lock()
    handle._open_ops = lambda: _Ops()  # type: ignore[method-assign, assignment, return-value]
    assert handle.calibration_blocker(1) is None
    assert handle.calibration_blocker(2) == "multi-turn"
