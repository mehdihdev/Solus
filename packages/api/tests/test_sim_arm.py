"""SOLUSDEV-326 FU-D: the simulated arm is dev-only (setting + not production + a local runner),
never registered otherwise, and every card it produces says "Simulated arm". No port is opened."""
# ruff: noqa: F401, F811 — the rigs' fixtures are imported into this namespace for pytest to find

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from hardware_host_rig import hc_identity, hc_room
from livebench.hardware.channel import TransportRegistry
from livebench.hardware.driver import DriverRegistry
from livebench.hardware.interrogator import InterrogatorRegistry
from livebench.hardware.registries import Registries
from livebench.hardware.usb_serial import register_usb_serial
from solus_api.agent.tools import hardware_bus_gate as gate
from solus_api.agent.tools.hardware_bus_gate import bus_target
from solus_api.agent.tools.hardware_bus_write import BusWrite
from solus_api.agent.tools.hardware_calibration import SaveCalibration
from solus_api.agent.tools.hardware_guided import RunGuided
from solus_api.agent.tools.hardware_routine import RunHardwareRoutine
from solus_api.core.config import Settings
from solus_api.hardware.sim_arm import (
    SIM_DEVICE_REF,
    SIM_LABEL,
    device_words,
    install_sim_arm,
    remove_sim_arm,
    sim_arm_wanted,
)
from test_hardware_bus_gate import BusLocal, _cfg_wire, _inspected_by
from test_ssh_hosts import World


def _dev_settings(*, flag: bool, env: str = "dev") -> Settings:
    return Settings.model_construct(app_env=env, dev_simulated_arm=flag)


def _fake_runner() -> Any:
    return SimpleNamespace(list_devices=lambda **kw: [])


def _sim_registries() -> Registries:
    registries = Registries(TransportRegistry(), DriverRegistry(), InterrogatorRegistry())
    register_usb_serial(registries.transports)
    return registries


@pytest.fixture(autouse=True)
def _unregister_sim() -> Any:
    yield
    remove_sim_arm()


def test_the_setting_is_off_by_default_and_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert Settings.model_fields["dev_simulated_arm"].default is False
    monkeypatch.setenv("SOLUS_DEV_SIMULATED_ARM", "true")
    assert Settings(supabase_jwt_secret="x").dev_simulated_arm is True


@pytest.mark.parametrize(
    ("flag", "env", "has_runner", "wanted"),
    [
        (True, "dev", True, True),
        (False, "dev", True, False),
        (True, "production", True, False),
        (True, "dev", False, False),
    ],
)
def test_it_is_wanted_only_with_the_setting_outside_production_and_a_local_runner(
    flag: bool, env: str, has_runner: bool, wanted: bool
) -> None:
    runner = _fake_runner() if has_runner else None
    assert sim_arm_wanted(_dev_settings(flag=flag, env=env), runner) is wanted


def test_production_never_registers_it_even_with_the_setting_on() -> None:
    runner, registries = _fake_runner(), _sim_registries()
    before = runner.list_devices
    settings = _dev_settings(flag=True, env="production")
    assert install_sim_arm(settings, runner, registries) is False
    assert runner.list_devices is before and device_words(SIM_DEVICE_REF) is None


def test_setting_off_registers_nothing() -> None:
    assert install_sim_arm(_dev_settings(flag=False), _fake_runner(), _sim_registries()) is False
    assert device_words(SIM_DEVICE_REF) is None


def test_dev_with_the_setting_registers_one_device_and_labels_it() -> None:
    runner = _fake_runner()
    assert install_sim_arm(_dev_settings(flag=True), runner, _sim_registries(), start_thread=False)
    assert [d.identity.serial for d in runner.list_devices()] == ["SIM-ARM-1"]
    assert device_words(SIM_DEVICE_REF) == SIM_LABEL == "Simulated arm"
    assert device_words("usb:OTHER") is None
    remove_sim_arm()
    assert device_words(SIM_DEVICE_REF) is None


# --- cards: one of each kind -------------------------------------------------------------------


def _sim_card_text(kind: Any, shown: dict[str, Any]) -> str:
    card = object.__new__(kind)  # rows/card read `shown` only, never the constructor's wiring
    stored = {"shown": shown}
    built = card.card(stored)
    return " ".join([built.title, built.body, *(str(r.get("after")) for r in card.rows(stored))])


def test_a_bus_write_card_says_simulated_arm() -> None:
    shown = {
        "target": {"subject": None, "identity": {"serial": "SIM-ARM-1"}, "device_label": SIM_LABEL},
        "from_id": 1, "field": "id", "value": 2, "area": "eeprom",
        "consequence": "changes its number",
    }  # fmt: skip
    assert SIM_LABEL in _sim_card_text(BusWrite, shown)


def test_a_guided_card_says_simulated_arm() -> None:
    shown = {"target": {"device_ref": SIM_DEVICE_REF, "device_label": SIM_LABEL}, "plan": None}
    assert SIM_LABEL in _sim_card_text(RunGuided, shown)


def test_a_routine_card_says_simulated_arm() -> None:
    shown = {
        "robot_name": "arm", "device_label": SIM_LABEL, "sim": False, "rows": [], "predicted": [],
        "plan": {"kind": "jog", "duration_s": 4, "joints": [{"label": "servo1"}]},
    }  # fmt: skip
    assert SIM_LABEL in _sim_card_text(RunHardwareRoutine, shown)


def test_a_calibration_card_says_simulated_arm() -> None:
    shown = {
        "robot": {"id": "r", "name": "arm"}, "device_label": SIM_LABEL, "origin": "File f",
        "joints": [], "source": "f", "identity": {},
    }  # fmt: skip
    assert SIM_LABEL in _sim_card_text(SaveCalibration, shown)


def test_a_real_device_card_names_no_simulated_arm() -> None:
    shown = {"target": {"device_ref": "usb:AAA", "device_label": None}, "plan": None}
    assert SIM_LABEL not in _sim_card_text(RunGuided, shown)


# --- the gate stamps the label -----------------------------------------------------------------


@pytest.fixture
def sim_local(monkeypatch: pytest.MonkeyPatch) -> BusLocal:
    monkeypatch.setattr(gate, "authorized_sources", lambda *a, **k: [{"source_ref": "s"}])
    found = BusLocal()
    found.refs = [SIM_DEVICE_REF, "usb:AAA"]
    return found


async def _sim_gate_stamp(world: World, runner: BusLocal, ref: str) -> Any:
    _inspected_by(world, ref=ref)
    runner.configs = [_cfg_wire()]
    return await bus_target(world.db, world.project.id, world.owner.id, runner, ref)


async def test_the_gate_stamps_simulated_arm_only_for_the_registered_device(
    hc_room: World, sim_local: BusLocal
) -> None:
    install_sim_arm(_dev_settings(flag=True), _fake_runner(), _sim_registries(), start_thread=False)
    sim = await _sim_gate_stamp(hc_room, sim_local, SIM_DEVICE_REF)
    real = await _sim_gate_stamp(hc_room, sim_local, "usb:AAA")
    assert (sim.device_label, real.device_label) == (SIM_LABEL, None)
    assert sim.stamp()["device_label"] == SIM_LABEL


async def test_a_real_device_claiming_the_serial_is_not_labelled_in_production(
    hc_room: World, sim_local: BusLocal
) -> None:
    settings = _dev_settings(flag=True, env="production")
    install_sim_arm(settings, _fake_runner(), _sim_registries())
    assert (await _sim_gate_stamp(hc_room, sim_local, SIM_DEVICE_REF)).device_label is None
