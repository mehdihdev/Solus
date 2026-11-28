"""SOLUSDEV-330 P12-07: the routed lookup and the who-rule (livebench/robot_link/bus_route.py).

An adapter that is not plugged in here is found from Solus's own records alone: a robot the
caller can see binds it with a `via` naming a robot computer. Who may write through it follows the
hardware API doc's "Behind a robot computer" (0 to 4, then R17 for one plugged in here). Nothing
here reaches a relay: the facade is a spy that records every call; the graph and the gates are
real. No refusal or log line names the computer's login or address (D2 (a)).
"""
# ruff: noqa: F401, F811 — the rig's fixtures are imported into this namespace for pytest to find

from __future__ import annotations

import inspect
import json
import logging
import threading
import uuid
from collections.abc import Iterator
from contextlib import nullcontext
from typing import Any

import pytest
from hardware_host_rig import hc_identity, hc_keys, hc_room
from livebench.deploy.ssh import HostTarget
from livebench.remote.errors import RemoteHostError
from solus_api.agent.tools import hardware_bus_gate as gate
from solus_api.agent.tools.hardware_bus_gate import BusTarget, bus_target
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.core.config import Settings
from solus_api.graph.edges import write_edge
from solus_api.hardware import bindings
from solus_api.hardware.config import EntityHardwareConfig
from solus_api.hardware.device_memory import this_machine
from solus_api.hardware.runtime import resolve_runtime_config
from solus_api.hardware.ssh_host_facts import SshFacts
from solus_api.hardware.ssh_hosts import connect_brain, device_ref
from solus_api.hardware.store import configuration_entries, put_entity_config, read_entity_config
from solus_api.hardware.topology import MARKER, MEMBERSHIP
from solus_api.livebench.robot_link import bus_route
from solus_api.models import Activity, Domain, GraphEntity, User
from solus_api.services.machines import MachineIn, upsert_machine
from solus_api.services.physical_robots import PhysicalRobotService
from test_hardware_bus_gate import (
    DRIVER,
    REF,
    BusLocal,
    _cfg_wire,
    _inspected_by,
    _make_card,
    local,
)
from test_hardware_bus_write import WriteLocal, _bw_parked, wl
from test_hardware_save_calibration import _tsc_seed, bound_robot
from test_ssh_hosts import HOST_ID, World, _team_project
from test_vendor_hygiene_api import VENDOR_WORDS

OTHER_REF = "usb:ZZZ"
SWITCH = "SOLUS_HARDWARE_REMOTE_BUS_WRITES"
MATE_HOST = "companion-mate-p12"
USER = {"by": "user", "source": None}
PARAMS = {"baud": 1000000, "protocol_version": 0}
MINE = ("robotlogin", "10.9.8.7", "rover-c.local")
MATES = ("matelogin", "10.1.1.9", "mate-c.local")
LEAKS = (*MINE, *MATES)
FOUR = ("brain_id", "host", "user", "port")

R1 = "That adapter is not connected to this computer or to a robot computer you connected."
R12 = "Writes through a robot computer are turned off on this computer. Nothing was written."
R15 = (
    "Add this adapter to your robot first: Solus writes through a robot computer only to an "
    "adapter on a robot you added. Nothing was written."
)
R16 = "Only the person who added it can change its motors."
R17 = (
    "This adapter is plugged into this computer, and your robot's config also names it behind a "
    "robot computer: unplug one, or if you moved it here, change the robot's config first. "
    "Nothing was written."
)
R2 = "Connect this robot computer yourself first"
NOT_PINNED = "This computer's host key is not pinned: connect to it first (hardware.connect_host)"
CHANGED = (
    "The host key changed: nothing runs on this computer under its pinned key. If it was "
    "reinstalled, connect to it again (hardware.connect_host): its new key is a new computer "
    "to trust"
)
ROUTE = {
    "brain_id": "6f1c1c1e-5a8b-4c43-9a51-0f4c3e2b1a00",
    "fingerprint": "SHA256:abc",
    "host": "10.9.8.7",
    "user": "robotlogin",
    "port": 22,
    "label": "robotlogin@rover-c.local",
    "machine": "0b6f1c1e-5a8b-4c43-9a51-0f4c3e2b1a01",
    "adapter": REF,
}


# --- the stand-ins -------------------------------------------------------------------------------


class _TbrRemote:
    """The spy `RemoteHost`: its target and key; any other attribute is a relay call, recorded."""

    def __init__(self, target: dict[str, Any], fingerprint: str) -> None:
        self.touched: list[str] = []
        self.target = HostTarget(**target)
        self.fingerprint = fingerprint

    def __getattr__(self, name: str) -> Any:
        self.touched.append(name)
        raise AttributeError(name)


class _TbrHosts:
    """The facade's pin file and host cache, in memory."""

    def __init__(self) -> None:
        self.pins: dict[str, dict[str, str]] = {}
        self.calls: list[tuple[dict[str, Any], str]] = []
        self.made: list[_TbrRemote] = []

    def pinned(self, brain_id: str, *, home: Any = None) -> dict[str, str] | None:
        return self.pins.get(brain_id)

    def host(self, target: dict[str, Any], fingerprint: str, *, home: Any = None) -> _TbrRemote:
        self.calls.append((dict(target), fingerprint))
        self.made.append(_TbrRemote(target, fingerprint))
        return self.made[-1]


class _TbrLocal(BusLocal):
    """The laptop: nothing plugged in unless a test says so, and the SSH facade."""

    def __init__(self, hosts: _TbrHosts, host_id: str = HOST_ID) -> None:
        super().__init__()
        self.host_id, self.fake = host_id, hosts
        self.refs = []

    def hosts(self) -> _TbrHosts:
        return self.fake


class _TbrRelayHost:
    """What `RoutedLocal` asks for the delay: the robot's devices and the 8 pings."""

    def __init__(self, slowest_ms: float, devices: list[str] | None = None) -> None:
        self.slowest_ms, self.devices = slowest_ms, [REF] if devices is None else devices
        self.fail: Exception | None = None
        self.threads: list[int] = []

    def detect_devices(self) -> list[dict[str, Any]]:
        return [{"device_ref": ref} for ref in self.devices]

    def mono_clock(self) -> dict[str, float]:
        self.threads.append(threading.get_ident())
        if self.fail is not None:
            raise self.fail
        return {"slowest_ms": self.slowest_ms, "best_ms": 1.0}


class _TbrRelayHosts:
    def __init__(self, host: _TbrRelayHost) -> None:
        self.relay = host
        self.calls: list[dict[str, Any]] = []

    def host(self, target: dict[str, Any], fingerprint: str, *, home: Any = None) -> _TbrRelayHost:
        self.calls.append(dict(target))
        return self.relay


class _TbrRelayLocal:
    def __init__(self, host: _TbrRelayHost) -> None:
        self.fake = _TbrRelayHosts(host)

    def hosts(self) -> _TbrRelayHosts:
        return self.fake


@pytest.fixture(autouse=True)
def _tbr_no_leaks(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """Every test of this file: no Solus log record names a computer's login, host or address."""
    caplog.set_level(logging.DEBUG)
    yield
    text = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("solus"))
    assert [leak for leak in LEAKS if leak in text] == []


@pytest.fixture(name="hosts")
def tbr_hosts() -> _TbrHosts:
    return _TbrHosts()


@pytest.fixture(name="lap")
def tbr_lap(monkeypatch: pytest.MonkeyPatch, hosts: _TbrHosts) -> _TbrLocal:
    monkeypatch.setattr(gate, "authorized_sources", lambda *a, **k: [])
    monkeypatch.delenv(SWITCH, raising=False)
    return _TbrLocal(hosts)


@pytest.fixture(name="switch_on")
def tbr_switch_on(monkeypatch: pytest.MonkeyPatch, lap: _TbrLocal) -> None:
    monkeypatch.setenv(SWITCH, "1")  # after `lap`, which starts every test with it unset


# --- the scene -----------------------------------------------------------------------------------


async def _tbr_robot(w: World, by: User | None, *, in_graph: bool = True, name: str = "Arm") -> Any:
    robot = await PhysicalRobotService(w.db).create(
        w.project.id, name, in_graph=in_graph, onboarded_by=by.id if by else None
    )
    await w.db.commit()
    return robot


async def _tbr_computer(
    w: World,
    robot: Any,
    key: tuple[str, str, str],
    hosts: _TbrHosts,
    *,
    user: User | None = None,
    host_id: str = HOST_ID,
    facts: tuple[str, str, str] = MINE,
) -> uuid.UUID:
    """A robot computer `user` connected to `robot`: its brain in the graph and its pin on file."""
    login, address, name = facts
    brain = await connect_brain(
        w.db,
        w.project.id,
        (user or w.owner).id,
        local=_TbrLocal(hosts, host_id),
        target_spec={"robot_id": str(robot.id)},
        key_type=key[0],
        key=key[1],
        ssh=SshFacts(host=name, address=address, user=login, port=22),
    )
    await w.db.commit()
    hosts.pins[str(brain)] = {"key_type": key[0], "fingerprint": key[2]}
    return brain


async def _tbr_part(w: World, name: str) -> GraphEntity:
    part = GraphEntity(
        project_id=w.project.id,
        kind="part",
        domain=Domain.PROJECT,
        origin="manual",
        name=name,
        attrs={},
    )
    w.db.add(part)
    await w.db.flush()
    return part


async def _tbr_adapter(
    w: World, subject: Any, via: str | None, *, ref: str = REF, brain: str | None = None
) -> None:
    """`subject`'s config gains the adapter `ref` (reached through `via`) and two motors on it;
    `brain` adds that robot computer's identity item first (a config written without the card)."""
    entry, config = await read_entity_config(w.db, w.project.id, subject.id)
    document: dict[str, Any] = (
        config.model_dump(mode="json")
        if config is not None
        else {"entity_id": str(subject.id), "identity": [], "bus_map": [], "provenance": {}}
    )
    if brain is not None:
        ssh = {"kind": "ssh", "binding": brain.removeprefix("ssh:")}
        document["identity"].append({"kind": "onboard", "binding": ssh})
    document["identity"].append(
        {
            "kind": "mcu",
            "binding": {"kind": "usb_serial", "binding": ref[4:], "vid": 6790, "pid": 29987},
            "via": via,
            "protocol": {"driver_id": DRIVER, "params": PARAMS},
        }
    )
    rows = []
    for index in (1, 2):
        part = await _tbr_part(w, f"servo{index}")
        rows.append(
            {
                "protocol": DRIVER,
                "address": str(index),
                "part_entity_id": str(part.id),
                "model": "STS3215",
                "brain": ref,
            }
        )
    document["bus_map"] = [*document["bus_map"], *rows]
    document["provenance"] = {**document["provenance"], "identity": USER, "bus_map": USER}
    await put_entity_config(
        w.db,
        w.project.id,
        subject,
        EntityHardwareConfig.model_validate(document),
        expected_version=entry.config_version if entry is not None else 0,
        created_by=None,
        allow_ssh_identity=True,
    )
    await w.db.commit()


async def _tbr_mine(w: World, keys: dict[str, Any], hosts: _TbrHosts) -> tuple[Any, uuid.UUID]:
    """A's robot R (in the graph) with A's computer C, and the adapter behind C."""
    robot = await _tbr_robot(w, w.owner)
    brain = await _tbr_computer(w, robot, keys["a"], hosts)
    await _tbr_adapter(w, robot, device_ref(keys["a"][1]))
    return robot, brain


async def _tbr_mates_machine(w: World) -> None:
    machine = MachineIn(hostname="m", os="linux", arch="arm64")
    await upsert_machine(w.db, w.project.id, w.mate.id, MATE_HOST, machine)
    await w.db.commit()


async def _tbr_mates_robot(
    w: World, keys: dict[str, Any], hosts: _TbrHosts, *, in_graph: bool
) -> Any:
    """B's robot (B onboarded it) with B's own computer, naming the same adapter behind it."""
    await _tbr_mates_machine(w)
    robot = await _tbr_robot(w, w.mate, in_graph=in_graph, name="Mate arm")
    await _tbr_computer(w, robot, keys["b"], hosts, user=w.mate, host_id=MATE_HOST, facts=MATES)
    await _tbr_adapter(w, robot, device_ref(keys["b"][1]))
    return robot


async def _tbr_refused(
    w: World, lap: Any, user: User | None = None, ref: str = REF
) -> tuple[str, Any]:
    with pytest.raises(ToolException) as caught:
        await bus_target(w.db, w.project.id, (user or w.owner).id, lap, ref)
    return str(caught.value), caught.value.code


def _tbr_spy(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    """Every unscoped binding query, by the project it filtered on."""
    seen: list[uuid.UUID] = []
    real = bus_route._br_bound

    async def spy(session: Any, project_id: uuid.UUID, ref: str) -> Any:
        seen.append(project_id)
        return await real(session, project_id, ref)

    monkeypatch.setattr(bus_route, "_br_bound", spy)
    return seen


# --- 1. the routed target ------------------------------------------------------------------------


@pytest.mark.usefixtures("switch_on")
async def test_the_callers_routed_target_stamps_the_computer_and_reaches_no_relay(
    hc_room: World, hc_keys: dict[str, Any], hosts: _TbrHosts, lap: _TbrLocal
) -> None:
    robot, brain = await _tbr_mine(hc_room, hc_keys, hosts)
    target = await bus_target(hc_room.db, hc_room.project.id, hc_room.owner.id, lap, REF)
    machine = await this_machine(hc_room.db, hc_room.project.id, HOST_ID)
    assert machine is not None
    assert target.route == {
        "brain_id": str(brain),
        "fingerprint": hc_keys["a"][2],
        "host": "10.9.8.7",
        "user": "robotlogin",
        "port": 22,
        "label": "robotlogin@rover-c.local",
        "machine": str(machine.id),
        "adapter": REF,
    }
    assert (target.gate, target.source, target.driver_id) == ("onboarder", "config", DRIVER)
    assert target.subject == {"id": str(robot.id), "name": "Arm"}
    assert [(m.name, m.id) for m in target.motors or ()] == [("servo1", 1), ("servo2", 2)]
    assert target.identity == {"vid": 6790, "pid": 29987, "serial": "AAA", "port_note": None}
    four = {"brain_id": str(brain), "host": "10.9.8.7", "user": "robotlogin", "port": 22}
    assert hosts.calls == [(four, hc_keys["a"][2])]
    assert hosts.made[0].touched == []
    json.dumps(target.stamp())


# --- 2. R1, the switch and a local adapter -------------------------------------------------------


@pytest.mark.usefixtures("switch_on")
async def test_a_ref_nobody_binds_is_r1(hc_room: World, hosts: _TbrHosts, lap: _TbrLocal) -> None:
    assert await _tbr_refused(hc_room, lap, ref=OTHER_REF) == (R1, ToolErrorCode.UNAVAILABLE)
    assert hosts.calls == []


async def test_the_switch_off_reads_only_the_callers_own_robots(
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    lap: _TbrLocal,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _tbr_mine(hc_room, hc_keys, hosts)
    hosts.calls.clear()
    seen = _tbr_spy(monkeypatch)
    assert await _tbr_refused(hc_room, lap) == (R12, ToolErrorCode.UNAVAILABLE)
    assert await _tbr_refused(hc_room, lap, ref=OTHER_REF) == (R1, ToolErrorCode.UNAVAILABLE)
    assert await _tbr_refused(hc_room, lap, user=hc_room.mate) == (R1, ToolErrorCode.UNAVAILABLE)
    assert seen == [] and hosts.calls == []


async def test_a_local_adapters_target_is_todays_stamp_plus_no_route(
    hc_room: World, lap: _TbrLocal
) -> None:
    lap.refs, lap.configs = ["usb:LOC"], [_cfg_wire()]
    _inspected_by(hc_room, ref="usb:LOC")
    target = await bus_target(hc_room.db, hc_room.project.id, hc_room.owner.id, lap, "usb:LOC")
    stamp = target.stamp()
    assert list(stamp) == [
        "device_ref",
        "identity",
        "driver_id",
        "params",
        "subject",
        "motors",
        "config",
        "source",
        "gate",
        "device_label",
        "route",
    ]
    assert stamp["route"] is None and stamp["gate"] == "owner"


# --- 3. R15 and R16 ------------------------------------------------------------------------------


@pytest.mark.usefixtures("switch_on")
async def test_a_robot_with_no_recorded_onboarder_is_r15(
    hc_room: World, hc_keys: dict[str, Any], hosts: _TbrHosts, lap: _TbrLocal
) -> None:
    robot = await _tbr_robot(hc_room, None)
    await _tbr_computer(hc_room, robot, hc_keys["a"], hosts)
    await _tbr_adapter(hc_room, robot, device_ref(hc_keys["a"][1]))
    hosts.calls.clear()
    assert await _tbr_refused(hc_room, lap) == (R15, ToolErrorCode.UNAUTHORIZED)
    assert hosts.calls == []


@pytest.mark.usefixtures("switch_on")
async def test_an_adapter_bound_to_a_part_is_r15(
    hc_room: World, hc_keys: dict[str, Any], lap: _TbrLocal
) -> None:
    part = await _tbr_part(hc_room, "gripper")
    await hc_room.db.commit()
    brain = device_ref(hc_keys["a"][1])
    await _tbr_adapter(hc_room, part, brain, brain=brain)
    assert await _tbr_refused(hc_room, lap) == (R15, ToolErrorCode.UNAUTHORIZED)


@pytest.mark.usefixtures("switch_on")
async def test_a_teammates_visible_robot_is_r16(
    hc_room: World, hc_keys: dict[str, Any], hosts: _TbrHosts, lap: _TbrLocal
) -> None:
    robot = await _tbr_robot(hc_room, hc_room.mate, name="Mate arm")
    await _tbr_computer(hc_room, robot, hc_keys["a"], hosts)
    await _tbr_adapter(hc_room, robot, device_ref(hc_keys["a"][1]))
    hosts.calls.clear()
    words, code = await _tbr_refused(hc_room, lap)
    assert (words, code) == (R16, ToolErrorCode.UNAUTHORIZED) and "Mate" not in words
    assert hosts.calls == []


@pytest.mark.usefixtures("switch_on")
async def test_a_teammates_hidden_robot_holding_the_computer_is_r16_and_never_named(
    hc_room: World, hc_keys: dict[str, Any], hosts: _TbrHosts, lap: _TbrLocal
) -> None:
    _, brain = await _tbr_mine(hc_room, hc_keys, hosts)
    hidden = await _tbr_robot(hc_room, hc_room.mate, in_graph=False, name="Mate arm")
    await write_edge(
        hc_room.db,
        project_id=hc_room.project.id,
        src_id=hidden.id,
        dst_id=brain,
        relation_type=MEMBERSHIP,
        origin="manual",
        confidence=1.0,
        evidence=[],
        created_by=None,
        attrs={"managed_by": MARKER, "robot_id": str(hidden.id)},
        managed_by=MARKER,
    )
    await hc_room.db.commit()
    words, code = await _tbr_refused(hc_room, lap)
    assert (words, code) == (R16, ToolErrorCode.UNAUTHORIZED) and "Mate" not in words


@pytest.mark.usefixtures("switch_on")
async def test_a_teammates_hidden_robot_also_binding_the_ref_is_r16_and_never_named(
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    lap: _TbrLocal,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _tbr_mine(hc_room, hc_keys, hosts)

    async def nobody(*args: Any) -> list[Any]:
        return []

    monkeypatch.setattr(bindings, "bound_elsewhere", nobody)  # an inconsistent graph, on purpose
    hidden = await _tbr_robot(hc_room, hc_room.mate, in_graph=False, name="Mate arm")
    await _tbr_adapter(hc_room, hidden, None)
    hosts.calls.clear()
    words, code = await _tbr_refused(hc_room, lap)
    assert (words, code) == (R16, ToolErrorCode.UNAUTHORIZED) and "Mate" not in words
    assert hosts.calls == []


# --- 4. R2 and the pin ---------------------------------------------------------------------------


@pytest.mark.usefixtures("switch_on")
async def test_a_computer_a_teammate_connected_is_r2_and_the_pin_must_be_the_records(
    hc_room: World, hc_keys: dict[str, Any], hosts: _TbrHosts, lap: _TbrLocal
) -> None:
    _, brain = await _tbr_mine(hc_room, hc_keys, hosts)
    node = await hc_room.db.get(GraphEntity, brain)
    assert node is not None
    ssh = dict(node.attrs["ssh"])
    node.attrs = {**node.attrs, "ssh": {**ssh, "by": str(hc_room.mate.id)}}
    await hc_room.db.commit()
    assert (await _tbr_refused(hc_room, lap))[0] == R2
    node.attrs = {**node.attrs, "ssh": ssh}
    await hc_room.db.commit()
    pin = hosts.pins.pop(str(brain))
    assert (await _tbr_refused(hc_room, lap))[0] == NOT_PINNED
    hosts.pins[str(brain)] = {**pin, "fingerprint": hc_keys["b"][2]}
    assert (await _tbr_refused(hc_room, lap))[0] == CHANGED
    assert hosts.calls == []


# --- 5. and 6. decision 17 and R17 ---------------------------------------------------------------


@pytest.mark.usefixtures("switch_on")
async def test_a_ref_only_a_hidden_robot_binds_answers_exactly_as_one_nobody_binds(
    hc_room: World, hc_keys: dict[str, Any], hosts: _TbrHosts, lap: _TbrLocal
) -> None:
    await _tbr_mates_robot(hc_room, hc_keys, hosts, in_graph=False)
    hosts.calls.clear()
    hidden = await _tbr_refused(hc_room, lap)
    nobody = await _tbr_refused(hc_room, lap, ref=OTHER_REF)
    assert hidden == nobody == (R1, ToolErrorCode.UNAVAILABLE)
    lap.refs = [REF]  # plugged in here: today's answer for a hidden robot's adapter, no R17
    _inspected_by(hc_room)
    words, code = await _tbr_refused(hc_room, lap)
    assert (words, code) == ("Hardware not found.", ToolErrorCode.NOT_FOUND)
    assert hosts.calls == []


async def test_an_adapter_here_that_the_callers_robot_names_behind_a_computer_is_r17(
    hc_room: World, hc_keys: dict[str, Any], hosts: _TbrHosts, lap: _TbrLocal
) -> None:
    await _tbr_mine(hc_room, hc_keys, hosts)
    hosts.calls.clear()
    lap.refs = [REF]
    assert await _tbr_refused(hc_room, lap) == (R17, ToolErrorCode.UNAVAILABLE)
    assert hosts.calls == []


async def test_a_teammates_robot_naming_the_ref_behind_their_computer_changes_nothing_here(
    hc_room: World, hc_keys: dict[str, Any], hosts: _TbrHosts, lap: _TbrLocal
) -> None:
    await _tbr_mates_robot(hc_room, hc_keys, hosts, in_graph=True)
    lap.refs = [REF]
    words, code = await _tbr_refused(hc_room, lap)
    assert (words, code) == (R16, ToolErrorCode.UNAUTHORIZED)  # today's onboarder gate
    assert [leak for leak in LEAKS if leak in words] == []


# --- 7. and 8. another team, another machine -----------------------------------------------------


@pytest.mark.usefixtures("switch_on")
async def test_another_teams_binding_of_the_same_ref_is_never_read(
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    lap: _TbrLocal,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tag = uuid.uuid4().hex[:8]
    stranger = User(supabase_user_id=f"sub-x-{tag}", email=f"x-{tag}@example.com")
    hc_room.db.add(stranger)
    await hc_room.db.flush()
    project = await _team_project(hc_room.db, f"other-{tag}", stranger)
    other = World(hc_room.db, project, stranger, stranger)
    robot = await _tbr_robot(other, stranger)
    brain = device_ref(hc_keys["b"][1])
    await _tbr_adapter(other, robot, brain, brain=brain)
    seen = _tbr_spy(monkeypatch)
    assert await _tbr_refused(hc_room, lap) == (R1, ToolErrorCode.UNAVAILABLE)
    assert seen == [hc_room.project.id]
    lap.refs = [REF]  # as today: a project the caller's machine is not in is not found
    with pytest.raises(ToolException) as caught:
        await bus_target(hc_room.db, project.id, hc_room.owner.id, lap, REF)
    assert (str(caught.value), caught.value.code) == ("Machine not found", ToolErrorCode.NOT_FOUND)
    assert hosts.calls == []


@pytest.mark.usefixtures("switch_on")
async def test_a_request_through_another_machine_node_is_not_found(
    hc_room: World, hc_keys: dict[str, Any], hosts: _TbrHosts, lap: _TbrLocal
) -> None:
    await _tbr_mine(hc_room, hc_keys, hosts)
    hosts.calls.clear()
    elsewhere = _TbrLocal(hosts, "some-other-machine")
    words, code = await _tbr_refused(hc_room, elsewhere)
    assert (words, code) == ("Machine not found", ToolErrorCode.NOT_FOUND)
    assert hosts.calls == []


# --- 9. the card rows ----------------------------------------------------------------------------


def test_route_rows_name_the_computer_for_a_write_and_a_routine() -> None:
    write = bus_route.route_rows({"target": {"route": ROUTE}, "delay": {"slowest_ms": 42}})
    assert write == [
        {"label": "Computer", "before": None, "after": "robotlogin@rover-c.local"},
        {
            "label": "Path",
            "before": None,
            "after": "This computer → SSH → robotlogin@rover-c.local → usb:AAA",
        },
        {"label": "Delay", "before": None, "after": "slowest 42 ms of 8 tries (at most 100 ms)"},
        {
            "label": "Be there",
            "before": None,
            "after": "Approve only beside the arm, with its power switch in reach.",
        },
        {
            "label": "If the link drops",
            "before": None,
            "after": "If it lands, it reaches robotlogin@rover-c.local within 0.5 s of being "
            "sent; otherwise it is dropped there.",
        },
    ]
    delay = {"typical_ms": 12, "slowest_ms": 30, "measured": 64}
    routine = bus_route.route_rows({"route": ROUTE, "delay": delay})
    assert [r["label"] for r in routine] == [r["label"] for r in write]
    assert routine[2]["after"] == "typical 12 ms, slowest 30 ms a bus exchange (64 measured)"
    assert routine[4]["after"] == (
        "The arm holds its last goal with torque on. If robotlogin@rover-c.local stops "
        "answering, Solus cannot turn torque off: cut the servo power."
    )
    assert bus_route.route_rows({"target": {"route": None}}) == []
    assert bus_route.route_rows({}) == []


async def test_a_card_appends_the_rows_only_when_its_stored_shown_carries_a_route() -> None:
    card = _make_card()
    routed = {"rows": 1, "shown": {"target": {"route": ROUTE}, "delay": {"slowest_ms": 7}}}
    assert [r["label"] for r in await card.preview(routed)] == [
        "r0",
        "Computer",
        "Path",
        "Delay",
        "Be there",
        "If the link drops",
    ]
    local_card = {"rows": 1, "shown": {"target": {"route": None}}}
    assert await card.preview(local_card) == [{"label": "r0", "before": None, "after": "x"}]


# --- 10. and 11. the delay and the switch --------------------------------------------------------


def _tbr_routed_target(route: dict[str, Any] | None = ROUTE) -> BusTarget:
    return BusTarget(
        device_ref=REF,
        identity={},
        driver_id=DRIVER,
        params={},
        subject=None,
        motors=None,
        config=None,
        source="config",
        gate="onboarder",
        route=route,
    )


async def _tbr_measure_refused(host: _TbrRelayHost) -> str:
    with pytest.raises(bus_route.RouteRefusal) as caught:
        await bus_route.relay_measured(_TbrRelayLocal(host), _tbr_routed_target())
    return str(caught.value)


async def test_the_delay_is_measured_off_the_loop_and_bounded_at_100_ms() -> None:
    host = _TbrRelayHost(99.0)
    local_ = _TbrRelayLocal(host)
    assert await bus_route.relay_measured(local_, _tbr_routed_target()) == {"slowest_ms": 99}
    assert local_.fake.calls == [{k: ROUTE[k] for k in FOUR}]
    assert host.threads and threading.get_ident() not in host.threads
    # no session open while measuring: test_routed_open_cancel.py's session spy, per write tool
    assert await _tbr_measure_refused(_TbrRelayHost(101.0)) == (
        "The robot computer answers too slowly for a write right now (slowest 101 ms of 8 "
        "tries; at most 100 ms). Nothing was written."
    )


async def test_a_local_target_is_not_measured() -> None:
    host = _TbrRelayHost(5.0)
    assert await bus_route.relay_measured(_TbrRelayLocal(host), _tbr_routed_target(None)) is None
    assert host.threads == []


async def test_a_missing_agent_or_adapter_is_one_fixed_sentence() -> None:
    host = _TbrRelayHost(5.0)
    host.fail = RemoteHostError("agent_missing")
    assert await _tbr_measure_refused(host) == "Install the agent first (hardware.install_agent)"
    gone = _TbrRelayHost(5.0, devices=[])
    assert await _tbr_measure_refused(gone) == (
        "The adapter is no longer connected. Nothing was written."
    )


def test_local_for_is_the_laptop_for_a_local_target_and_the_routed_facade_otherwise() -> None:
    local_ = _TbrRelayLocal(_TbrRelayHost(5.0))
    assert bus_route.local_for(local_, None) is local_
    routed = bus_route.local_for(local_, ROUTE)
    assert isinstance(routed, bus_route._routed().RoutedLocal)
    assert local_.fake.calls == [{k: ROUTE[k] for k in FOUR}]


@pytest.mark.parametrize(("value", "on"), [(None, False), ("1", True), ("0", False)])
def test_remote_writes_on_reads_the_second_switch(
    monkeypatch: pytest.MonkeyPatch, value: str | None, on: bool
) -> None:
    monkeypatch.delenv(SWITCH, raising=False)
    if value is not None:
        monkeypatch.setenv(SWITCH, value)
    assert bus_route.remote_writes_on() is on
    assert Settings.model_fields["hardware_remote_bus_writes"].default is False


# --- 12. and 13. a teammate, a viewer, a card from before ----------------------------------------


@pytest.mark.usefixtures("switch_on")
async def test_a_teammate_asking_for_the_callers_adapter_is_r16(
    hc_room: World, hc_keys: dict[str, Any], hosts: _TbrHosts, lap: _TbrLocal
) -> None:
    await _tbr_mine(hc_room, hc_keys, hosts)
    await _tbr_mates_machine(hc_room)
    hosts.calls.clear()
    mates = _TbrLocal(hosts, MATE_HOST)
    words, code = await _tbr_refused(hc_room, mates, user=hc_room.mate)
    assert (words, code) == (R16, ToolErrorCode.UNAUTHORIZED) and "Arm" not in words
    assert hosts.calls == []


# a viewer: test_routed_open_cancel.py drives the decide route (this file is at its line bound)


async def test_a_card_parked_before_the_route_was_stamped_reads_changed_and_opens_nothing(
    engine: Any, hc_room: World, wl: WriteLocal
) -> None:
    card, stored = await _bw_parked(engine, hc_room, wl)
    assert stored["shown"]["target"]["route"] is None
    before = {k: v for k, v in stored["shown"]["target"].items() if k != "route"}
    old = {**stored, "shown": {**stored["shown"], "target": before}}
    with pytest.raises(ToolException) as caught:
        await card.invoke(old)
    assert str(caught.value) == "What this card showed has changed. Nothing was written."
    assert wl.opens == []


@pytest.mark.parametrize("notes", ["L", "Ls*", "L-*", "R L*", "L R*", "X*"])  # * R22 refuses
async def test_r22_a_note_decides_only_for_its_current_entry(hc_room: World, notes: str) -> None:
    robot, parts = await bound_robot(hc_room)
    await _tsc_seed(hc_room, parts, version=0)  # each part at v1; the routed fallback refuses
    ids = (hc_room.project.id, hc_room.owner.id)
    entries = await configuration_entries(hc_room.db, ids[0], [p.id for p in parts])
    now = {str(e.configured_entity_id): str(e.id) for e in entries}
    for note in notes.rstrip("*").split():  # P12 r4, oldest first: R/L the caller's routed/local
        named = {p: str(robot.id) if "s" in note else e for p, e in now.items() if "-" not in note}
        payload = {"routed": note[0] == "R", "versions": dict.fromkeys(now, 1), "entries": named}
        team = uuid.uuid4() if note[0] == "X" else hc_room.project.team_id  # X: another team's
        row = {"team_id": team, "project_id": ids[0], "actor_id": ids[1], "type": bus_route.SAVED}
        hc_room.db.add(Activity(**row, payload=payload))
        await hc_room.db.commit()
    brain = await resolve_runtime_config(hc_room.db, ids[0], robot.id)
    joints = [{"part_id": str(p.id), "label": p.name} for p in parts]
    with pytest.raises(bus_route.RouteRefusal) if notes.endswith("*") else nullcontext():
        await bus_route.calibrated_through(hc_room.db, *ids, brain, joints)


# --- 14. no vendor ------------------------------------------------------------------------------


def test_bus_route_names_no_vendor() -> None:
    assert VENDOR_WORDS.search(inspect.getsource(bus_route)) is None
