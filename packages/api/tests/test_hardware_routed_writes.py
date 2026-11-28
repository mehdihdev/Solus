"""SOLUSDEV-330 P12-08: the three write tools through a robot computer.

`hardware.bus_write`, `hardware.run_guided` (with its steps) and `hardware.save_calibration` reach
an adapter behind a robot computer the caller connected, through the routed facade
(`bus_route.local_for`). The facade is a stand-in (`bus_route._routed` patched) that records every
delay it measures and every bus it opens; the handle it opens is P12-06's real `RoutedHandle`
around a fake bus, so the routed words are the facade's own. The graph, the gates, the cards, the
confirmation gate and the events are real. Nothing opens a port or reaches a host; no model is
called (0 model calls).
"""
# ruff: noqa: F401, F811 — the rigs' fixtures are imported into this namespace for pytest to find

from __future__ import annotations

import asyncio
import errno
import logging
import threading
import uuid
from collections.abc import AsyncIterator, Iterator
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from hardware_host_rig import P12FakeChannel, _hc_logged, _hc_park, hc_identity, hc_keys, hc_room
from livebench.hardware.bus_ops import BusRefused, BusUncertain
from livebench.plugins.feetech.feetech_bus_ops import FEETECH_BUS_RULES
from livebench.stream.routed_bus import RoutedHandle
from solus_api.agent.modes import ActionMode, build_mode_dispatch
from solus_api.agent.runtime import build_sol_registry
from solus_api.agent.tools import hardware_bus_gate as gate
from solus_api.agent.tools import hardware_calibration as cal
from solus_api.agent.tools.hardware_bus_names import BUS_WRITE, RUN_GUIDED, SAVE_CALIBRATION
from solus_api.agent.tools.hardware_bus_write import BusWrite
from solus_api.agent.tools.hardware_cards import CHANGED as CAL_CHANGED
from solus_api.agent.tools.hardware_guided import CHANGED as GUIDED_CHANGED
from solus_api.agent.tools.hardware_guided import RunGuided
from solus_api.agent.tools.hardware_guided_step import GuidedStepTool
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolErrorCode, ToolResult
from solus_api.agent.tools.tool import ToolException
from solus_api.graph.live import LiveHub
from solus_api.hardware.config import EntityHardwareConfig
from solus_api.hardware.guided import OPERATIONS
from solus_api.hardware.ssh_hosts import device_ref
from solus_api.hardware.store import put_entity_config, read_entity_config
from solus_api.livebench.robot_link import bus_route
from solus_api.models import GraphEntity, ToolConfirmation, User
from solus_api.services.machines import MachineIn, upsert_machine
from sqlalchemy.ext.asyncio import AsyncEngine
from test_bus_route import (
    MATE_HOST,
    MATES,
    MINE,
    PARAMS,
    R1,
    R16,
    USER,
    _tbr_computer,
    _tbr_mates_machine,
    _tbr_mates_robot,
    _tbr_part,
    _tbr_robot,
    _TbrHosts,
    _TbrLocal,
    tbr_hosts,
    tbr_lap,
    tbr_switch_on,
)
from test_hardware_bus_gate import DRIVER, REF, local
from test_hardware_bus_write import WriteLocal, _bw_parked, _bw_wire, wl
from test_hardware_cards import _approve, _factory
from test_hardware_guided_card import conversation_of, park_guided
from test_hardware_guided_step import message_of, press
from test_hardware_save_calibration import READINGS, CalHandle, CalLocal, bound_robot, keep
from test_ssh_hosts import HOST_ID, World, _team_project

pytestmark = pytest.mark.usefixtures("switch_on")

WRITE_RULES = {name: _bw_wire(rule) for name, rule in FEETECH_BUS_RULES.items()}
LABEL = "robotlogin@rover-c.local"
MOVED = "10.9.8.70"
LEAKS = (*MINE, *MATES, LABEL, MOVED)
OP = "op-thrw-readings"
SECOND_HOST = "bench-two-p12"
TORQUE = {"device_ref": REF, "id": 1, "field": "torque_enable", "value": 0}
STEPS = [
    {
        "title": "Look at the arm",
        "say": "Is torque off?",
        "check": "torque_is_off",
        "primary": "Yes",
    }
]
THREE = {**READINGS, "3": {"homing_offset": 0, "range_min": 100, "range_max": 3000, "full_turn": 0}}
ROUTE_ROWS = ["Computer", "Path", "Delay", "Be there", "If the link drops"]
NOTHING = " Nothing was written."
NOT_RETRIED = " It was not retried: check the motor before trying again."
R4_PARK = (
    "The robot computer answers too slowly for a write right now (slowest 101 ms of 8 tries; at "
    "most 100 ms). Nothing was written."
)
R4_RUN = R4_PARK.replace("101 ms", "130 ms")
R6 = "Another program is talking on this bus on the robot computer: stop it there first."
R6B = (
    "Another program started talking on this bus on the robot computer during the write: it may "
    "have landed."
)
R7 = "That device is in use by another program on the robot computer."
R9 = (
    "The adapter stopped answering during the write: it may have landed. If it landed, it reached "
    "the robot computer within 0.5 s of being sent."
)
R11B = "The adapter stopped answering."
R11C = "Solus could not reach the robot computer over SSH."
WRITE_CHANGED = "What this card showed has changed. Nothing was written."
LATE = (
    "The write did not confirm in time and may have landed. It was not retried. Its motor may "
    "have changed; its config was left unchanged."
)
LATER = (
    "Not written: an earlier motor did not confirm in time. Its motor and config were left "
    "unchanged."
)
DESCRIPTION = (
    "Set a servo motor's ID (to one of the robot's motor IDs) or turn its torque off, on an "
    "adapter plugged into this computer or into a robot computer you connected. `id` is the "
    "motor's current ID. Parks a card."
)


# --- the stand-ins -------------------------------------------------------------------------------


_ThrwChannel = P12FakeChannel  # the relayed channel as `RoutedHandle` asks it (the shared rig)


class _ThrwClock:
    """The robot computer's clock, for the handle's keepalive (never due within a test)."""

    def mono_clock(self) -> dict[str, float]:
        return {"slowest_ms": 1.0, "best_ms": 1.0}


class _ThrwHang(CalHandle):
    """Motor 2's calibration write does not return until the test lets it (at most 10 s)."""

    def __init__(self) -> None:
        super().__init__()
        self.release, self.returned = threading.Event(), threading.Event()

    def apply_calibration(self, servo_id: int, values: Any) -> dict[str, Any]:
        if servo_id != 2:
            return super().apply_calibration(servo_id, values)
        try:
            self.release.wait(10)
            return super().apply_calibration(servo_id, values)
        finally:
            self.returned.set()


class _ThrwRig:
    """The routed facade's stand-in, shared by every `RoutedLocal` the tools make."""

    def __init__(self, inner: CalHandle) -> None:
        self.inner, self.channel = inner, _ThrwChannel()
        self.delays: list[int] = [42]
        self.measured: list[str] = []
        self.opens: list[tuple[Any, ...]] = []
        self.open_error: Exception | None = None

    def module(self) -> SimpleNamespace:
        return SimpleNamespace(RoutedLocal=self.facade, RELAY_DELAY_MAX_MS=100)

    def facade(self, local: Any, host: Any) -> _ThrwFacade:
        return _ThrwFacade(self, host)


class _ThrwFacade:
    def __init__(self, rig: _ThrwRig, host: Any) -> None:
        self.rig, self.host = rig, host

    def relay_delay(self, ref: str) -> dict[str, int]:
        self.rig.measured.append(ref)
        delays = self.rig.delays
        return {"slowest_ms": delays.pop(0) if len(delays) > 1 else delays[0]}

    def open_bus(
        self, ref: str, driver_id: str, params: Any, *, project_id: Any, user_id: Any
    ) -> RoutedHandle:
        self.rig.opens.append((ref, driver_id, dict(params), user_id, self.host.target.host))
        if self.rig.open_error is not None:
            raise self.rig.open_error
        inner: Any = self.rig.inner  # the fake bus answers the handle's calls, not its types
        return RoutedHandle(inner, cast(Any, _ThrwClock()), cast(Any, self.rig.channel))


class _ThrwLocal(_TbrLocal):
    """The laptop: nothing plugged in here, and its own `open_bus` is never reached."""

    def __init__(self, hosts: _TbrHosts, host_id: str = HOST_ID) -> None:
        super().__init__(hosts, host_id)
        self.rules = {DRIVER: WRITE_RULES}

    def open_bus(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a routed adapter is never opened through this computer's runner")


@pytest.fixture(name="rig")
def thrw_rig(monkeypatch: pytest.MonkeyPatch) -> _ThrwRig:
    rig = _ThrwRig(CalHandle())
    monkeypatch.setattr(bus_route, "_routed", rig.module)
    return rig


@pytest.fixture(name="laptop")
def thrw_laptop(hosts: _TbrHosts, lap: _TbrLocal) -> _ThrwLocal:
    return _ThrwLocal(hosts)  # `lap` cleared the switch and the authorized sources first


@pytest.fixture(autouse=True)
def _thrw_no_leaks(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """Every test of this file: no log line names a computer's label, login, host or address."""
    caplog.set_level(logging.DEBUG)
    yield
    names = ("solus", "livebench")
    text = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith(names))
    assert [leak for leak in LEAKS if leak in text] == []


@pytest.fixture(autouse=True)
async def _thrw_operations(engine: AsyncEngine) -> AsyncIterator[None]:
    yield
    await OPERATIONS.end_all("test over")
    OPERATIONS._timer = None  # noqa: SLF001
    OPERATIONS._readings.pop(OP, None)  # noqa: SLF001


# --- the scene -----------------------------------------------------------------------------------


async def _thrw_bus(
    w: World, subject: Any, via: str | None, *, ref: str = REF, ids: tuple[int, ...] = (1, 2)
) -> None:
    """`subject`'s config gains the adapter `ref` (reached through `via`) and one part per motor
    ID on it, after what it holds already (a connected computer's own identity item)."""
    entry, config = await read_entity_config(w.db, w.project.id, subject.id)
    document: dict[str, Any] = (
        config.model_dump(mode="json")
        if config is not None
        else {"entity_id": str(subject.id), "identity": [], "bus_map": [], "provenance": {}}
    )
    binding = {"kind": "usb_serial", "binding": ref[4:], "vid": 6790, "pid": 29987}
    protocol = {"driver_id": DRIVER, "params": PARAMS}
    document["identity"].append(
        {"kind": "mcu", "binding": binding, "via": via, "protocol": protocol}
    )
    for motor in ids:
        part = await _tbr_part(w, f"servo{motor}")
        row = {"protocol": DRIVER, "address": str(motor), "model": "STS3215", "brain": ref}
        document["bus_map"].append({**row, "part_entity_id": str(part.id)})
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


async def _thrw_mine(
    w: World, keys: dict[str, Any], hosts: _TbrHosts, ids: tuple[int, ...] = (1, 2)
) -> tuple[Any, uuid.UUID]:
    """The owner's robot with the owner's computer and, behind it, the adapter and its motors."""
    robot = await _tbr_robot(w, w.owner)
    brain = await _tbr_computer(w, robot, keys["a"], hosts)
    await _thrw_bus(w, robot, device_ref(keys["a"][1]), ids=ids)
    return robot, brain


async def _thrw_relocate(w: World, brain: uuid.UUID) -> None:
    """The computer answers at another address now (its record says so)."""
    node = await w.db.get(GraphEntity, brain)
    assert node is not None
    node.attrs = {**node.attrs, "ssh": {**node.attrs["ssh"], "address": MOVED}}
    await w.db.commit()


def _thrw_tools(engine: AsyncEngine, w: World, local: Any, user: User | None = None) -> Any:
    who, sessions = (user or w.owner).id, _factory(engine)
    registry = ToolRegistry()
    registry.register(BusWrite(sessions, w.project.id, who, local, LiveHub()))
    registry.register(RunGuided(sessions, w.project.id, who, local, LiveHub()))
    registry.register(GuidedStepTool(sessions, w.project.id, who))
    registry.register(cal.SaveCalibration(sessions, w.project.id, who, local, LiveHub()))
    return registry


def _thrw_write(engine: AsyncEngine, w: World, local: Any) -> BusWrite:
    return BusWrite(_factory(engine), w.project.id, w.owner.id, local, LiveHub())


async def _thrw_stored(engine: AsyncEngine, parked: Any) -> dict[str, Any]:
    async with _factory(engine)() as session:
        row = await session.get(ToolConfirmation, parked.confirmation_id)
        assert row is not None
        return dict(row.args)


async def _thrw_park(
    engine: AsyncEngine, w: World, local: Any, name: str, robot_id: str, user: User | None = None
) -> tuple[Any, Any]:
    """Park `name` as `user` (a conversation of theirs for the guided plan); the registry too."""
    registry = _thrw_tools(engine, w, local, user)
    conversation = await conversation_of(w, user)
    table: dict[str, dict[str, Any]] = {
        BUS_WRITE: TORQUE,
        RUN_GUIDED: {"device_ref": REF, "steps": STEPS},
        SAVE_CALIBRATION: {"robot_id": robot_id, "operation_id": OP},
    }
    args = table[name]
    if name == RUN_GUIDED:
        return registry, await park_guided(engine, registry, w, conversation, args, user)
    return registry, await _hc_park(engine, registry, w, name, args, user)


def _thrw_refused(parked: Any) -> tuple[str, ToolErrorCode]:
    error = parked.result.error
    assert parked.confirmation_id is None and error is not None
    return error.message, error.code


# --- bus_write ----------------------------------------------------------------------------------


async def test_a_routed_write_parks_with_the_computers_rows_the_route_and_the_delay(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrwLocal,
    rig: _ThrwRig,
) -> None:
    _, brain = await _thrw_mine(hc_room, hc_keys, hosts)
    tool = _thrw_write(engine, hc_room, laptop)
    stored = await tool.stored_args(dict(TORQUE))
    route = stored["shown"]["target"]["route"]
    assert (route["brain_id"], route["host"], route["label"]) == (str(brain), MINE[1], LABEL)
    assert stored["shown"]["delay"] == {"slowest_ms": 42}
    rows = await tool.preview(stored)
    assert [r["label"] for r in rows[-5:]] == ROUTE_ROWS
    assert rows[-3]["after"] == "slowest 42 ms of 8 tries (at most 100 ms)"
    assert rig.measured == [REF] and rig.opens == []


async def test_guide_mode_refuses_the_three_write_tools_and_reaches_no_facade(
    laptop: _ThrwLocal, rig: _ThrwRig
) -> None:
    registry = build_sol_registry(
        MagicMock(),
        uuid.uuid4(),
        user_id=uuid.uuid4(),
        graph_hub=LiveHub(),
        hardware_local=laptop,
        hardware_bus_writes=True,
    )
    ran: list[str] = []

    async def inner(call: ToolCall) -> ToolResult:
        ran.append(call.tool)
        return ToolResult.success(call.call_id, {})

    guide = build_mode_dispatch(ActionMode.GUIDE, registry.list(), inner, registry=registry)
    calls: dict[str, dict[str, Any]] = {
        BUS_WRITE: TORQUE,
        RUN_GUIDED: {"device_ref": REF, "steps": STEPS},
        SAVE_CALIBRATION: {"robot_id": str(uuid.uuid4()), "operation_id": OP},
    }
    assert set(calls) <= {d.name for d in registry.list()}
    for name, args in calls.items():
        result = await guide(ToolCall(tool=name, args=args, call_id="g"))
        assert not result.ok and result.error is not None, name
        assert result.error.code is ToolErrorCode.UNAUTHORIZED, name
        assert result.error.message.startswith(f"{name} changes the connected tool."), name
    assert ran == [] and rig.measured == [] and rig.opens == []


async def test_a_write_slower_than_100_ms_at_park_parks_nothing(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrwLocal,
    rig: _ThrwRig,
) -> None:
    await _thrw_mine(hc_room, hc_keys, hosts)
    rig.delays = [101]
    _, parked = await _thrw_park(engine, hc_room, laptop, BUS_WRITE, "")
    assert _thrw_refused(parked) == (R4_PARK, ToolErrorCode.UNAVAILABLE)
    assert rig.opens == []


async def test_a_write_slower_than_100_ms_at_approval_opens_nothing(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrwLocal,
    rig: _ThrwRig,
) -> None:
    await _thrw_mine(hc_room, hc_keys, hosts)
    rig.delays = [50, 130]
    tool = _thrw_write(engine, hc_room, laptop)
    stored = await tool.stored_args(dict(TORQUE))
    with pytest.raises(ToolException) as caught:
        await tool.invoke(stored)
    assert (str(caught.value), caught.value.code) == (R4_RUN, ToolErrorCode.UNAVAILABLE)
    assert rig.measured == [REF, REF] and rig.opens == []


async def test_approval_toward_a_relocated_computer_reads_changed(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrwLocal,
    rig: _ThrwRig,
) -> None:
    _, brain = await _thrw_mine(hc_room, hc_keys, hosts)
    tool = _thrw_write(engine, hc_room, laptop)
    stored = await tool.stored_args(dict(TORQUE))
    await _thrw_relocate(hc_room, brain)
    with pytest.raises(ToolException, match="^What this card showed has changed") as caught:
        await tool.invoke(stored)
    assert str(caught.value) == WRITE_CHANGED
    assert rig.measured == [REF] and rig.opens == []


async def test_approval_on_another_machine_reads_changed(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrwLocal,
    rig: _ThrwRig,
) -> None:
    await _thrw_mine(hc_room, hc_keys, hosts)
    stored = await _thrw_write(engine, hc_room, laptop).stored_args(dict(TORQUE))
    machine = MachineIn(hostname="two", os="linux", arch="arm64")
    await upsert_machine(hc_room.db, hc_room.project.id, hc_room.owner.id, SECOND_HOST, machine)
    await hc_room.db.commit()
    elsewhere = _thrw_write(engine, hc_room, _ThrwLocal(hosts, SECOND_HOST))
    with pytest.raises(ToolException) as caught:
        await elsewhere.invoke(stored)
    assert str(caught.value) == WRITE_CHANGED
    assert rig.opens == []


async def test_approval_replays_the_stored_card_through_the_facade_when_only_the_delay_moved(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrwLocal,
    rig: _ThrwRig,
) -> None:
    await _thrw_mine(hc_room, hc_keys, hosts)
    rig.delays = [42, 60]
    tool = _thrw_write(engine, hc_room, laptop)
    stored = await tool.stored_args(dict(TORQUE))
    stored["value"] = 1  # a top-level argument is not what runs: the stored `shown` is
    result = await tool.invoke(stored)
    assert result["verified"] is True and rig.measured == [REF, REF]
    assert rig.opens == [(REF, DRIVER, PARAMS, hc_room.owner.id, MINE[1])]
    assert rig.inner.writes() == [("write", 1, "torque_enable", 0)] and rig.inner.closes == 1
    assert await _hc_logged(hc_room.db, "hardware.bus_written") == [
        {"field": "torque_enable", "verified": True, "skipped": False, "routed": True}
    ]


async def test_a_local_write_stamps_no_route_and_no_delay_and_says_it_was_not_routed(
    engine: AsyncEngine,
    hc_room: World,
    wl: WriteLocal,
    rig: _ThrwRig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gate, "authorized_sources", lambda *a, **k: [{"source_ref": "s"}])
    card, stored = await _bw_parked(engine, hc_room, wl)
    keys = {"target", "choice", "field", "from_id", "value", "area", "models", "consequence"}
    assert set(stored["shown"]) == keys and stored["shown"]["target"]["route"] is None
    await card.invoke(stored)
    assert await _hc_logged(hc_room.db, "hardware.bus_written") == [
        {"field": "id", "verified": True, "skipped": False, "routed": False}
    ]
    assert rig.measured == [] and rig.opens == []


@pytest.mark.parametrize(
    ("case", "words", "code"),
    [
        ("r6", R6 + NOTHING, ToolErrorCode.INVALID_ARGS),
        ("r7", R7 + NOTHING, ToolErrorCode.INVALID_ARGS),
        ("r11c", R11C + NOTHING, ToolErrorCode.INVALID_ARGS),
        ("r6b", R6B + NOT_RETRIED, ToolErrorCode.TOOL_ERROR),
        ("r9", R9 + NOT_RETRIED, ToolErrorCode.TOOL_ERROR),
    ],
)
async def test_the_facades_errors_reach_the_person_as_the_routed_words(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrwLocal,
    rig: _ThrwRig,
    case: str,
    words: str,
    code: ToolErrorCode,
) -> None:
    await _thrw_mine(hc_room, hc_keys, hosts)
    tool = _thrw_write(engine, hc_room, laptop)
    stored = await tool.stored_args(dict(TORQUE))
    opens = {"r6": ("precondition", R6), "r7": ("busy", R7), "r11c": ("not_here", R11C)}
    if case in opens:
        rig.open_error = BusRefused(cast(Any, opens[case][0]), opens[case][1])
    rig.channel.stray = case == "r6b"
    if case == "r6b":
        rig.inner.write_error = BusUncertain("Torque may be off.", ("torque",))
    if case == "r9":
        rig.inner.write_error = OSError(errno.EIO, "eio")
    with pytest.raises(ToolException) as caught:
        await tool.invoke(stored)
    assert (str(caught.value), caught.value.code) == (words, code)
    assert rig.inner.closes == (0 if case in opens else 1)


async def test_an_unexpected_facade_error_reaches_the_registry_as_a_tool_error(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrwLocal,
    rig: _ThrwRig,
) -> None:
    await _thrw_mine(hc_room, hc_keys, hosts)
    registry, parked = await _thrw_park(engine, hc_room, laptop, BUS_WRITE, "")
    rig.open_error = RuntimeError("boom")
    result = await _approve(engine, registry, parked, hc_room.project.id, hc_room.owner.id)
    assert not result.ok and result.error is not None
    assert result.error.code is ToolErrorCode.TOOL_ERROR and "boom" not in result.error.message
    assert len(rig.opens) == 1


# --- run_guided and its steps --------------------------------------------------------------------


async def test_a_routed_guided_plan_runs_through_the_facade_and_every_event_says_routed(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrwLocal,
    rig: _ThrwRig,
) -> None:
    await _thrw_mine(hc_room, hc_keys, hosts)
    registry, parked = await _thrw_park(engine, hc_room, laptop, RUN_GUIDED, "")
    shown = (await _thrw_stored(engine, parked))["shown"]
    assert shown["target"]["route"]["host"] == MINE[1] and shown["delay"] == {"slowest_ms": 42}
    assert [r["label"] for r in parked.preview[-5:]] == ROUTE_ROWS
    approved = await _approve(engine, registry, parked, hc_room.project.id, hc_room.owner.id)
    assert approved.ok, approved.error
    assert rig.measured == [REF, REF] and len(rig.opens) == 1
    assert await _hc_logged(hc_room.db, "hardware.guided_started") == [
        {"steps": 1, "writes": 0, "routed": True}
    ]
    rig.inner.check_error = OSError(errno.EIO, "eio")
    assert message_of(await press(engine, registry, hc_room)) == R11B
    assert await _hc_logged(hc_room.db, "hardware.guided_step") == [
        {"step": 0, "ok": False, "wrote": False, "routed": True}
    ]
    assert await _hc_logged(hc_room.db, "hardware.guided_ended") == [
        {"reason": "check_failed", "steps_done": 0, "routed": True}
    ]
    assert rig.inner.closes == 1


@pytest.mark.parametrize("case", ["relocated", "slow"])
async def test_a_guided_plan_approved_toward_another_address_or_too_slowly_opens_nothing(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrwLocal,
    rig: _ThrwRig,
    case: str,
) -> None:
    _, brain = await _thrw_mine(hc_room, hc_keys, hosts)
    rig.delays = [42, 130]
    registry, parked = await _thrw_park(engine, hc_room, laptop, RUN_GUIDED, "")
    if case == "relocated":
        await _thrw_relocate(hc_room, brain)
    result = await _approve(engine, registry, parked, hc_room.project.id, hc_room.owner.id)
    assert message_of(result) == (GUIDED_CHANGED if case == "relocated" else R4_RUN)
    assert rig.opens == [] and OPERATIONS._ops == {}  # noqa: SLF001


# --- save_calibration ----------------------------------------------------------------------------


async def test_a_routed_calibration_resolves_the_adapter_behind_the_computer_and_saves(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrwLocal,
    rig: _ThrwRig,
) -> None:
    robot, _ = await _thrw_mine(hc_room, hc_keys, hosts)
    _, config = await read_entity_config(hc_room.db, hc_room.project.id, robot.id)
    assert config is not None and [b.device_ref for b in config.identity][1] == REF
    keep(OP, hc_room.owner.id, hc_room.project.id, READINGS)
    registry, parked = await _thrw_park(engine, hc_room, laptop, SAVE_CALIBRATION, str(robot.id))
    shown = (await _thrw_stored(engine, parked))["shown"]
    assert shown["route"]["label"] == LABEL and shown["delay"] == {"slowest_ms": 42}
    assert [r["label"] for r in parked.preview[-5:]] == ROUTE_ROWS
    approved = await _approve(engine, registry, parked, hc_room.project.id, hc_room.owner.id)
    assert approved.value == {"robot_id": str(robot.id), "joints": 2, "written": 2}
    assert rig.measured == [REF, REF] and len(rig.opens) == 1
    assert [servo for servo, _ in rig.inner.applied] == [1, 2] and rig.inner.closes == 1
    assert await _hc_logged(hc_room.db, "hardware.calibration_saved") == [
        {"joints": 2, "written": 2, "failed": 0, "routed": True}
    ]


async def test_two_adapter_refs_that_are_not_a_computer_still_have_no_servo_bus(
    engine: AsyncEngine, hc_room: World, laptop: _ThrwLocal, rig: _ThrwRig
) -> None:
    robot = await _tbr_robot(hc_room, hc_room.owner)
    await _thrw_bus(hc_room, robot, None, ids=(1,))
    await _thrw_bus(hc_room, robot, None, ref="usb:BBB", ids=(2,))
    _, parked = await _thrw_park(engine, hc_room, laptop, SAVE_CALIBRATION, str(robot.id))
    words = "That robot has no servo bus Solus can write to."
    assert _thrw_refused(parked) == (words, ToolErrorCode.INVALID_ARGS) and rig.measured == []


async def test_a_calibration_approved_toward_a_relocated_computer_reads_changed(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrwLocal,
    rig: _ThrwRig,
) -> None:
    robot, brain = await _thrw_mine(hc_room, hc_keys, hosts)
    keep(OP, hc_room.owner.id, hc_room.project.id, READINGS)
    registry, parked = await _thrw_park(engine, hc_room, laptop, SAVE_CALIBRATION, str(robot.id))
    await _thrw_relocate(hc_room, brain)
    result = await _approve(engine, registry, parked, hc_room.project.id, hc_room.owner.id)
    assert message_of(result) == CAL_CHANGED
    assert rig.opens == [] and rig.inner.applied == []


async def _thrw_late_motor(
    engine: AsyncEngine, w: World, local: Any, robot: Any, hang: _ThrwHang
) -> None:
    """Approve a three-motor calibration whose second motor never confirms: motor 2 reads the
    deadline's words, motor 3 is not written, and only motor 1's part is saved."""
    keep(OP, w.owner.id, w.project.id, THREE)
    registry, parked = await _thrw_park(engine, w, local, SAVE_CALIBRATION, str(robot.id))
    try:
        result = await _approve(engine, registry, parked, w.project.id, w.owner.id)
    finally:
        hang.release.set()
        assert await asyncio.to_thread(hang.returned.wait, 10)
    assert message_of(result) == f"servo2: {LATE}; servo3: {LATER}"
    assert [c for c in hang.calls if c[0] == "apply"] == [("apply", 1), ("apply", 2)]


async def test_a_routed_motor_past_its_deadline_stops_the_motors_after_it(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrwLocal,
    rig: _ThrwRig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cal, "MOTOR_DEADLINE_S", 0.05)  # stands for 10 s: motor 2 hangs past it
    robot, _ = await _thrw_mine(hc_room, hc_keys, hosts, ids=(1, 2, 3))
    rig.inner = hang = _ThrwHang()
    await _thrw_late_motor(engine, hc_room, laptop, robot, hang)
    assert await _hc_logged(hc_room.db, "hardware.calibration_saved") == [
        {"joints": 3, "written": 1, "failed": 2, "routed": True}
    ]


async def test_a_local_motor_past_its_deadline_stops_the_motors_after_it_the_same_way(
    engine: AsyncEngine, hc_room: World, rig: _ThrwRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert cal.MOTOR_DEADLINE_S == 10.0
    monkeypatch.setattr(cal, "MOTOR_DEADLINE_S", 0.05)
    robot, parts = await bound_robot(hc_room, ids=(1, 2, 3))
    here = CalLocal()
    here.handle = hang = _ThrwHang()
    await _thrw_late_motor(engine, hc_room, here, robot, hang)
    assert await _hc_logged(hc_room.db, "hardware.calibration_saved") == [
        {"joints": 3, "written": 1, "failed": 2, "routed": False}
    ]
    saved = [(await read_entity_config(hc_room.db, hc_room.project.id, p.id))[1] for p in parts]
    calibrated = [bool(c and c.component and c.component.calibration) for c in saved]
    assert calibrated == [True, False, False] and rig.measured == []


# --- who: a teammate, another team, a robot hidden from the caller --------------------------------


@pytest.mark.parametrize("name", [BUS_WRITE, RUN_GUIDED, SAVE_CALIBRATION])
async def test_a_teammate_asking_for_the_callers_routed_adapter_is_r16(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrwLocal,
    rig: _ThrwRig,
    name: str,
) -> None:
    robot, _ = await _thrw_mine(hc_room, hc_keys, hosts)
    await _tbr_mates_machine(hc_room)
    mates = _ThrwLocal(hosts, MATE_HOST)
    _, parked = await _thrw_park(engine, hc_room, mates, name, str(robot.id), hc_room.mate)
    assert _thrw_refused(parked) == (R16, ToolErrorCode.UNAUTHORIZED)
    assert rig.measured == [] and rig.opens == []


@pytest.mark.parametrize("name", [BUS_WRITE, RUN_GUIDED, SAVE_CALIBRATION])
async def test_another_team_is_refused_for_every_routed_write_tool(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrwLocal,
    rig: _ThrwRig,
    name: str,
) -> None:
    robot, _ = await _thrw_mine(hc_room, hc_keys, hosts)
    tag = uuid.uuid4().hex[:8]
    stranger = User(supabase_user_id=f"sub-x-{tag}", email=f"x-{tag}@example.com")
    hc_room.db.add(stranger)
    await hc_room.db.flush()
    project = await _team_project(hc_room.db, f"other-{tag}", stranger)
    await hc_room.db.commit()
    other = World(hc_room.db, project, stranger, stranger)
    _, parked = await _thrw_park(engine, other, laptop, name, str(robot.id))
    expected = (R1, ToolErrorCode.UNAVAILABLE)
    if name == SAVE_CALIBRATION:
        expected = ("Robot not found", ToolErrorCode.NOT_FOUND)
    assert _thrw_refused(parked) == expected
    assert rig.measured == [] and rig.opens == []


@pytest.mark.parametrize("name", [BUS_WRITE, RUN_GUIDED, SAVE_CALIBRATION])
async def test_a_robot_hidden_from_the_caller_answers_as_one_that_does_not_exist(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrwLocal,
    rig: _ThrwRig,
    name: str,
) -> None:
    hidden = await _tbr_mates_robot(hc_room, hc_keys, hosts, in_graph=False)
    _, parked = await _thrw_park(engine, hc_room, laptop, name, str(hidden.id))
    answer = _thrw_refused(parked)
    if name == SAVE_CALIBRATION:
        _, unknown = await _thrw_park(engine, hc_room, laptop, name, str(uuid.uuid4()))
        assert answer == _thrw_refused(unknown) == ("Robot not found", ToolErrorCode.NOT_FOUND)
    else:
        assert answer == (R1, ToolErrorCode.UNAVAILABLE)
    assert rig.measured == [] and rig.opens == []


# --- the model-visible words ---------------------------------------------------------------------


def test_the_bus_write_description_names_a_robot_computer_the_caller_connected() -> None:
    assert BusWrite.description == DESCRIPTION
    assert len(BusWrite.description) == 207  # 168 before P12-08
