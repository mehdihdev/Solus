"""The simulated arm (SOLUSDEV-326 FU-D): six simulated servos that appear as one plug-in device
and open through the SAME transport -> driver path as a real adapter. Never a real port."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest
from livebench.hardware.channel import TransportRegistry, as_bus_port
from livebench.hardware.driver import DriverRegistry
from livebench.hardware.interrogator import InterrogatorRegistry
from livebench.hardware.registries import Registries
from livebench.hardware.sim_arm import SIM_SERIAL, SIM_SERVO_IDS, install
from livebench.hardware.usb_serial import register_usb_serial
from livebench.plugins.feetech.feetech_codec import FeetechBus
from livebench.recognition.passive import binding_key
from solus_api.hardware.config import TransportBinding, TransportKind


def _fresh_registries() -> Registries:
    registries = Registries(TransportRegistry(), DriverRegistry(), InterrogatorRegistry())
    register_usb_serial(registries.transports)
    return registries


def _sim_binding(serial: str = SIM_SERIAL) -> TransportBinding:
    return TransportBinding(kind=TransportKind.USB_SERIAL, binding=serial)


def _no_devices(**_: Any) -> list[Any]:
    return []


@pytest.fixture
def rig() -> Any:
    registries = _fresh_registries()
    local = SimpleNamespace(list_devices=_no_devices)
    arm = install(local, registries, start_thread=False)
    yield arm, local, registries
    arm.remove()


def _open_bus(registries: Registries, baud: int = 1_000_000) -> tuple[Any, FeetechBus]:
    channel = registries.transports.open(_sim_binding(), {"baud": baud})
    return channel, FeetechBus(as_bus_port(channel))


def test_the_arm_is_one_plug_in_device_in_the_runners_list(rig: Any) -> None:
    _, local, _ = rig
    found = local.list_devices()
    assert [binding_key(d.identity) for d in found] == [SIM_SERIAL]
    assert found[0].ambiguous is False


def test_real_devices_stay_listed_beside_it() -> None:
    real = SimpleNamespace(identity=SimpleNamespace(serial="REAL"))
    local = SimpleNamespace(list_devices=lambda **kw: [real])
    arm = install(local, _fresh_registries(), start_thread=False)
    try:
        assert local.list_devices()[0] is real and len(local.list_devices()) == 2
    finally:
        arm.remove()


def test_six_servos_answer_through_the_ordinary_transport(rig: Any) -> None:
    _, _, registries = rig
    channel, bus = _open_bus(registries)
    try:
        assert [bus.ping(i) for i in (*SIM_SERVO_IDS, 7)] == [True] * 6 + [False]
        assert bus.read_register(1, "Present_Position") == 2047
    finally:
        channel.close()


def test_a_wrong_baud_hears_silence_like_a_real_bus(rig: Any) -> None:
    _, _, registries = rig
    channel, bus = _open_bus(registries, baud=115_200)
    try:
        assert bus.ping(1) is False
    finally:
        channel.close()


def test_torque_and_goal_move_the_arm_as_time_advances(rig: Any) -> None:
    arm, _, registries = rig
    channel, bus = _open_bus(registries)
    try:
        bus.write_register(3, "Goal_Position", 2600)
        arm.tick(1.0)
        assert bus.read_register(3, "Present_Position") == 2047  # torque is off: it stays put
        bus.write_register(3, "Torque_Enable", 1)
        arm.tick(1.0)
        assert bus.read_register(3, "Present_Position") == 2600
        assert bus.read_register(3, "Torque_Enable") == 1
    finally:
        channel.close()


def test_the_arm_keeps_its_state_when_a_session_closes_and_another_opens(rig: Any) -> None:
    _, _, registries = rig
    channel, bus = _open_bus(registries)
    bus.write_register(2, "Torque_Enable", 1)
    channel.close()
    again, bus = _open_bus(registries)
    try:
        assert bus.read_register(2, "Torque_Enable") == 1
    finally:
        again.close()


def test_the_background_thread_advances_the_arm_in_real_time() -> None:
    registries = _fresh_registries()
    arm = install(SimpleNamespace(list_devices=_no_devices), registries)
    channel, bus = _open_bus(registries)
    try:
        bus.write_register(4, "Goal_Position", 1500)
        bus.write_register(4, "Torque_Enable", 1)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and bus.read_register(4, "Present_Position") != 1500:
            time.sleep(0.02)
        assert bus.read_register(4, "Present_Position") == 1500
    finally:
        channel.close()
        arm.remove()
    assert arm.running is False


def test_another_serial_opens_through_the_original_transport() -> None:
    registries = _fresh_registries()
    opened: list[str] = []

    def original(binding: TransportBinding, params: Any) -> Any:
        opened.append(binding.binding)
        return "channel"

    registries.transports._openers[TransportKind.USB_SERIAL] = original  # noqa: SLF001
    arm = install(SimpleNamespace(list_devices=_no_devices), registries, start_thread=False)
    try:
        assert registries.transports.open(_sim_binding("OTHER"), {}) == "channel"  # type: ignore[comparison-overlap]
        assert opened == ["OTHER"]
    finally:
        arm.remove()


def test_remove_restores_the_list_and_the_transport() -> None:
    registries = _fresh_registries()
    local = SimpleNamespace(list_devices=_no_devices)
    before = registries.transports._openers[TransportKind.USB_SERIAL]  # noqa: SLF001
    install(local, registries, start_thread=False).remove()
    assert local.list_devices is _no_devices
    assert registries.transports._openers[TransportKind.USB_SERIAL] is before  # noqa: SLF001
