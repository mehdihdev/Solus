"""SOLUSDEV-326 P7-T11: hardware.save_calibration (agent/tools/hardware_calibration.py).

The tool writes values Solus computed (a finished guided calibration's readings, or an authorized
calibration file) into each motor and then into each part's PartCalibration, behind one card. The
local runner and the bus are fakes (nothing opens a port); the graph, the configs, the cards and
the events are real. The model never sends a number.
"""
# ruff: noqa: F401, F811 — the rig's fixtures are imported into this namespace for pytest to find

from __future__ import annotations

import json
import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from guided_rig import FakeHandle, bus_uncertain
from hardware_host_rig import (
    _hc_approve,
    _hc_card,
    _hc_park,
    _hc_refused,
    _hc_rows,
    hc_fake,
    hc_identity,
    hc_room,
)
from livebench.plugins.lerobot.lerobot_calibration import LerobotCalibrationFile
from solus_api.agent.tools import hardware_bus_gate as gate
from solus_api.agent.tools import hardware_calibration as cal
from solus_api.agent.tools.hardware_cards import CHANGED
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.graph.live import LiveHub
from solus_api.hardware.config import (
    CalibrationMode,
    EntityHardwareConfig,
    FieldProvenance,
    PartCalibration,
    PartConfig,
    ProvenanceRecord,
)
from solus_api.hardware.guided import OPERATIONS, KeptReadings
from solus_api.hardware.runtime import resolve_runtime_config
from solus_api.hardware.store import configuration_entries, put_entity_config, read_entity_config
from solus_api.livebench.robot_link import bus_route
from solus_api.livebench.sessions import DeviceBusyError
from solus_api.models import Activity as Note
from solus_api.models import ConfirmationStatus as Status
from solus_api.models import DataEvent, Domain, GraphEntity, ToolConfirmation
from solus_api.services.physical_robots import PhysicalRobotService
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_hardware_cards import _approve, _factory, _park
from test_ssh_hosts import HOST_ID, World, _team_project

REF = "usb:AAA"
DRIVER = "feetech-sts"
USER = {"by": "user", "source": None}
OP = "op-readings-1"
SOURCE = "source:calfile"
SAVE = "hardware.save_calibration"
RULES: dict[str, dict[str, Any]] = {
    "id": {"low": 1, "high": 253, "allowed": None},
    "homing_offset": {"low": -2047, "high": 2047, "allowed": None},
    "min_limit": {"low": 0, "high": 4095, "allowed": None},
    "max_limit": {"low": 0, "high": 4095, "allowed": None},
}
READINGS = {
    "1": {"homing_offset": -5, "range_min": 700, "range_max": 3400, "full_turn": 0},
    "2": {"homing_offset": 12, "range_min": 0, "range_max": 4095, "full_turn": 1},
}
FILE = {
    "servo1": {"id": 1, "drive_mode": 0, "homing_offset": -5, "range_min": 700, "range_max": 3400},
    "servo2": {"id": 2, "drive_mode": 0, "homing_offset": 12, "range_min": 0, "range_max": 4095},
}


class CalHandle(FakeHandle):
    """A FakeHandle that applies calibration: `blockers` and `errors` are per servo id."""

    def __init__(self) -> None:
        super().__init__(REF)
        self.blockers: dict[int, str] = {}
        self.errors: dict[int, Exception] = {}
        self.applied: list[tuple[int, dict[str, int]]] = []

    def calibration_blocker(self, servo_id: int) -> str | None:
        self.calls.append(("blocker", servo_id))
        return self.blockers.get(servo_id)

    def apply_calibration(self, servo_id: int, values: Any) -> dict[str, Any]:
        self.calls.append(("apply", servo_id))
        if servo_id in self.errors:
            raise self.errors[servo_id]
        self.applied.append((servo_id, dict(values)))
        return {
            "id": servo_id, "field": "calibration", "before": 0, "after": values["homing_offset"],
            "verified": True, "skipped": False, "reply": "clean", "steps": [],
        }  # fmt: skip


class CalLocal:
    """The local facade as far as save_calibration reads it. Nothing opens a port."""

    def __init__(self) -> None:
        self.host_id = HOST_ID
        self.refs = [REF]
        self.handle = CalHandle()
        self.rules: dict[str, dict[str, Any]] = RULES
        self.opened: list[tuple[Any, ...]] = []
        self.open_error: Exception | None = None
        self.codec = True

    def detect_devices(self) -> list[dict[str, Any]]:
        return [
            {
                "transport": "usb_serial",
                "device_ref": ref,
                "identity": {"kind": "usb_serial", "binding": ref[4:], "vid": 1, "pid": 2},
                "level": "transport",
                "board": None,
                "board_class": None,
                "mcu_known": False,
                "confidence": 0.5,
                "evidence": [],
                "ambiguous": False,
                "last_seen_path": "/dev/ttyACM0",
            }
            for ref in self.refs
        ]

    def bus_rules(self, driver_id: str) -> dict[str, Any]:
        return self.rules

    def parse_repo_configs(self, sources: list[Any], *, member: str) -> list[dict[str, Any]]:
        part = {"name": "servo1", "address": "1", "model": "STS3215", "calibration_mode": "degrees"}
        return [
            {
                "config_id": "c1",
                "parser_id": "lerobot",
                "label": "kit",
                "protocol_hint": DRIVER,
                "params": {},
                "parts": [part, {**part, "name": "servo2", "address": "2"}],
            }
        ]

    def parse_calibration_file(self, parser_id: str, text: str) -> dict[str, Any] | None:
        return {"motors": LerobotCalibrationFile.parse(text)} if self.codec else None

    def open_bus(self, device_ref: str, driver_id: str, params: Any, **who: Any) -> CalHandle:
        self.opened.append((device_ref, driver_id, dict(params), who))
        if self.open_error is not None:
            raise self.open_error
        return self.handle


@pytest.fixture
def local(monkeypatch: pytest.MonkeyPatch) -> CalLocal:
    files = [{"source_ref": SOURCE, "suffix": ".json", "content": json.dumps(FILE).encode()}]
    monkeypatch.setattr(gate, "authorized_sources", lambda *a, **k: files)
    monkeypatch.setattr(cal, "authorized_sources", lambda *a, **k: files)
    return CalLocal()


@pytest.fixture(autouse=True)
def kept_readings(hc_room: World) -> Any:
    keep(OP, hc_room.owner.id, hc_room.project.id, READINGS)
    yield
    OPERATIONS._readings.pop(OP, None)


def keep(
    operation: str,
    user_id: Any,
    project_id: Any,
    values: dict[str, Any],
    *,
    device_ref: str = REF,
    hours: float = 1,
) -> None:
    now = datetime.now(UTC)
    OPERATIONS._readings[operation] = KeptReadings(
        user_id, project_id, device_ref, now + timedelta(hours=hours), now, values
    )


async def bound_robot(
    world: World, *, by: Any = None, ids: tuple[int, ...] = (1, 2)
) -> tuple[GraphEntity, list[GraphEntity]]:
    """A robot on REF whose bus rows name one part per id; bound from the repo config c1."""
    robot = await PhysicalRobotService(world.db).create(
        world.project.id, "Arm", in_graph=True, onboarded_by=(by or world.owner).id
    )
    parts, rows = [], []
    for index in ids:
        part = GraphEntity(
            project_id=world.project.id,
            kind="part",
            domain=Domain.PROJECT,
            origin="manual",
            name=f"servo{index}",
            attrs={},
        )
        world.db.add(part)
        await world.db.flush()
        parts.append(part)
        rows.append(
            {
                "protocol": DRIVER,
                "address": str(index),
                "part_entity_id": str(part.id),
                "model": "STS3215",
            }
        )
    document = {
        "entity_id": str(robot.id),
        "identity": [
            {
                "kind": "mcu",
                "binding": {"kind": "usb_serial", "binding": "AAA"},
                "protocol": {"driver_id": DRIVER, "params": {"baud": 1000000}},
            }
        ],
        "bus_map": rows,
        "provenance": {"identity": USER, "bus_map": {"by": "repo", "source": "c1"}},
    }
    await put_entity_config(
        world.db,
        world.project.id,
        robot,
        EntityHardwareConfig.model_validate(document),
        expected_version=0,
        created_by=None,
    )
    await world.db.commit()
    return robot, parts


def cal_tools(
    engine: AsyncEngine, world: World, cal_local: CalLocal, user: Any = None
) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        cal.SaveCalibration(
            _factory(engine), world.project.id, (user or world.owner).id, cal_local, LiveHub()
        )
    )
    return registry


async def part_config(
    engine: AsyncEngine, world: World, part: GraphEntity
) -> tuple[int, EntityHardwareConfig | None]:
    async with _factory(engine)() as session:
        entry, config = await read_entity_config(session, world.project.id, part.id)
        return (entry.config_version if entry else 0), config


async def seed_part(
    world: World, part: GraphEntity, component: PartConfig, records: dict[str, ProvenanceRecord]
) -> None:
    await put_entity_config(
        world.db,
        world.project.id,
        part,
        EntityHardwareConfig(entity_id=part.id, component=component, provenance=records),
        expected_version=0,
        created_by=None,
    )
    await world.db.commit()


async def _event_payloads(world: World) -> list[dict[str, Any]]:
    rows = await world.db.scalars(
        select(DataEvent).where(DataEvent.event_type == "hardware.calibration_saved")
    )
    return [row.payload for row in rows]


async def _park_operation(
    engine: AsyncEngine, world: World, robot: GraphEntity, registry: Any
) -> Any:
    return await _hc_park(
        engine, registry, world, SAVE, {"robot_id": str(robot.id), "operation_id": OP}
    )


# --- the operation path, end to end ------------------------------------------------------------


async def test_a_calibrations_readings_reach_the_motors_and_each_parts_config(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, parts = await bound_robot(hc_room)
    registry = cal_tools(engine, hc_room, local)
    parked = await _park_operation(engine, hc_room, robot, registry)
    card = _hc_card(parked)
    assert card["title"] == "Approve: save this calibration"
    assert (card["kind"], card["primary"], card["secondary"]) == ("approval", "Save", "Redo")
    assert card["receipt"] == "Arm: calibration saved"
    assert "2 joints" in card["body"] and ".solus" in card["body"]
    assert "unlock" in card["more"] and "lock" in card["more"]
    rows = _hc_rows(parked.preview)
    assert rows["servo1 · ID 1"] == "offset -5 · range 700–3400"
    assert rows["servo2 · ID 2"] == "offset 12 · range 0–4095 · full turn"
    assert "unlock" in rows["Each motor"] and "lock it again" in rows["Each motor"]
    assert local.opened == []  # parking opens nothing

    result = await _hc_approve(engine, registry, hc_room, parked)
    assert result == {"robot_id": str(robot.id), "joints": 2, "written": 2}
    assert [a[0] for a in local.handle.applied] == [1, 2]
    assert local.handle.applied[0][1] == {
        "homing_offset": -5, "range_min": 700, "range_max": 3400, "full_turn": 0
    }  # fmt: skip
    assert local.handle.closes == 1
    assert local.opened[0][:2] == (REF, DRIVER)
    for part, (low, high) in zip(parts, [(700, 3400), (0, 4095)], strict=True):
        version, config = await part_config(engine, hc_room, part)
        assert version == 1 and config is not None and config.component is not None
        saved = config.component.calibration
        assert saved is not None and saved.owner == "solus"
        assert saved.source == f"solus:calibration/{OP}"
        assert saved.values["range_min"] == low and saved.values["range_max"] == high
        assert saved.values["drive_mode"] == 0
        record = config.provenance["component.calibration"]
        assert (record.by, record.source) == (FieldProvenance.USER, f"solus:calibration/{OP}")
    async with _factory(engine)() as session:
        runtime = await resolve_runtime_config(session, hc_room.project.id, robot.id)
    shown = runtime.parts[str(parts[0].id)].calibration
    assert shown is not None and shown.values["range_max"] == 3400
    (event,) = await _event_payloads(hc_room)
    assert event == {"joints": 2, "written": 2, "failed": 0, "routed": False}


async def test_a_repos_records_under_the_calibration_are_replaced_by_one_user_record(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, parts = await bound_robot(hc_room)
    old = PartCalibration(
        mode=CalibrationMode.DEGREES,
        values={"homing_offset": 1, "range_min": 5, "range_max": 9},
        source="source:old",
        owner="repo",
    )
    repo = ProvenanceRecord(by=FieldProvenance.REPO, source="c1")
    await seed_part(
        hc_room,
        parts[0],
        PartConfig(calibration=old),
        {
            "component.calibration.values.range_min": repo,
            "component.calibration": repo,
            "component.lifecycle": repo,
        },  # fmt: skip
    )
    registry = cal_tools(engine, hc_room, local)
    await _hc_approve(
        engine, registry, hc_room, await _park_operation(engine, hc_room, robot, registry)
    )
    version, config = await part_config(engine, hc_room, parts[0])
    assert config is not None and config.component is not None and version == 2
    assert config.component.calibration is not None
    assert config.component.calibration.mode is CalibrationMode.DEGREES  # the part's mode stays
    under = [p for p in config.provenance if p.startswith("component.calibration")]
    assert under == ["component.calibration"]
    assert config.provenance["component.calibration"].by is FieldProvenance.USER
    assert config.provenance["component.lifecycle"].by is FieldProvenance.REPO


async def test_a_part_with_no_mode_takes_the_one_its_config_declares(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, parts = await bound_robot(hc_room)
    registry = cal_tools(engine, hc_room, local)
    await _hc_approve(
        engine, registry, hc_room, await _park_operation(engine, hc_room, robot, registry)
    )
    _, config = await part_config(engine, hc_room, parts[0])
    assert config is not None and config.component is not None
    assert config.component.calibration is not None
    assert config.component.calibration.mode is CalibrationMode.DEGREES  # the c1 declaration


# --- the file path -----------------------------------------------------------------------------


async def test_an_authorized_file_is_saved_with_its_portable_source(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, parts = await bound_robot(hc_room)
    registry = cal_tools(engine, hc_room, local)
    args = {"robot_id": str(robot.id), "source_ref": SOURCE}
    parked = await _hc_park(engine, registry, hc_room, SAVE, args)
    assert _hc_rows(parked.preview)["servo1 · ID 1"] == "offset -5 · range 700–3400"
    await _hc_approve(engine, registry, hc_room, parked)
    _, config = await part_config(engine, hc_room, parts[1])
    assert config is not None and config.component is not None
    saved = config.component.calibration
    assert saved is not None and saved.source == SOURCE
    assert saved.values["range_min"] == 0 and saved.values["range_max"] == 4095
    assert local.handle.applied[1][1]["full_turn"] == 1  # a 0-4095 range is a full turn


def _file_with(local: CalLocal, monkeypatch: pytest.MonkeyPatch, body: dict[str, Any]) -> None:
    files = [{"source_ref": SOURCE, "suffix": ".json", "content": json.dumps(body).encode()}]
    monkeypatch.setattr(cal, "authorized_sources", lambda *a, **k: files)


async def test_a_file_that_is_not_an_authorized_source_is_refused(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, _ = await bound_robot(hc_room)
    registry = cal_tools(engine, hc_room, local)
    message = await _hc_refused(
        engine, registry, hc_room, SAVE,
        {"robot_id": str(robot.id), "source_ref": "source:nope"}, ToolErrorCode.NOT_FOUND,
    )  # fmt: skip
    assert "authorized" in message


async def test_a_file_whose_motor_ids_differ_names_both_sets(
    engine: AsyncEngine, hc_room: World, local: CalLocal, monkeypatch: pytest.MonkeyPatch
) -> None:
    robot, _ = await bound_robot(hc_room, ids=(1, 2, 3, 4, 5))
    six = {f"m{i}": {**FILE["servo1"], "id": i} for i in range(1, 7)}
    _file_with(local, monkeypatch, six)
    registry = cal_tools(engine, hc_room, local)
    message = await _hc_refused(
        engine, registry, hc_room, SAVE,
        {"robot_id": str(robot.id), "source_ref": SOURCE}, ToolErrorCode.INVALID_ARGS,
    )  # fmt: skip
    assert message == "The file's motor IDs (1-6) do not match Arm's (1-5)."
    assert local.opened == []


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"drive_mode": 1}, "reversed drive mode"),
        ({"homing_offset": 3000}, "homing_offset"),
        ({"range_min": 4000, "range_max": 100}, "range_min"),
    ],
)
async def test_a_file_that_breaks_the_rules_is_refused_in_words(
    engine: AsyncEngine,
    hc_room: World,
    local: CalLocal,
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, int],
    says: str,
) -> None:
    robot, _ = await bound_robot(hc_room)
    _file_with(local, monkeypatch, {**FILE, "servo1": {**FILE["servo1"], **change}})
    registry = cal_tools(engine, hc_room, local)
    message = await _hc_refused(
        engine, registry, hc_room, SAVE,
        {"robot_id": str(robot.id), "source_ref": SOURCE}, ToolErrorCode.INVALID_ARGS,
    )  # fmt: skip
    assert says in message and "\n" not in message


async def test_a_value_the_drivers_rules_forbid_is_refused(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, _ = await bound_robot(hc_room)
    local.rules = {**RULES, "max_limit": {"low": 0, "high": 3000, "allowed": None}}
    registry = cal_tools(engine, hc_room, local)
    message = await _hc_refused(
        engine, registry, hc_room, SAVE,
        {"robot_id": str(robot.id), "source_ref": SOURCE}, ToolErrorCode.INVALID_ARGS,
    )  # fmt: skip
    assert "max_limit" in message and "3000" in message


async def test_a_config_with_no_calibration_file_codec_is_refused(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, _ = await bound_robot(hc_room)
    local.codec = False
    registry = cal_tools(engine, hc_room, local)
    message = await _hc_refused(
        engine, registry, hc_room, SAVE,
        {"robot_id": str(robot.id), "source_ref": SOURCE}, ToolErrorCode.INVALID_ARGS,
    )  # fmt: skip
    assert message == "Solus knows no calibration file for this robot's config."


# --- readings ----------------------------------------------------------------------------------

GONE = "Those readings are gone (kept 30 minutes) or incomplete: calibrate again."


async def test_readings_that_are_gone_or_malformed_are_refused(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, _ = await bound_robot(hc_room)
    registry = cal_tools(engine, hc_room, local)
    broken = {"1": {"homing_offset": 1}, "2": READINGS["2"]}
    for operation, kept in (("no-such-operation", None), (OP, broken)):
        if kept is not None:
            keep(operation, hc_room.owner.id, hc_room.project.id, kept)
        args = {"robot_id": str(robot.id), "operation_id": operation}
        message = await _hc_refused(
            engine, registry, hc_room, SAVE, args, ToolErrorCode.INVALID_ARGS
        )
        assert message == GONE


async def test_readings_that_cover_other_motors_are_refused_naming_both_sets(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, _ = await bound_robot(hc_room)
    keep(OP, hc_room.owner.id, hc_room.project.id, {"1": READINGS["1"]})
    registry = cal_tools(engine, hc_room, local)
    message = await _hc_refused(
        engine, registry, hc_room, SAVE,
        {"robot_id": str(robot.id), "operation_id": OP}, ToolErrorCode.INVALID_ARGS,
    )  # fmt: skip
    assert message == "The readings' motor IDs (1) do not match Arm's (1-2)."


async def test_another_members_readings_are_not_yours(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, _ = await bound_robot(hc_room)
    keep(OP, hc_room.mate.id, hc_room.project.id, READINGS)
    registry = cal_tools(engine, hc_room, local)
    args = {"robot_id": str(robot.id), "operation_id": OP}
    assert (
        await _hc_refused(engine, registry, hc_room, SAVE, args, ToolErrorCode.INVALID_ARGS) == GONE
    )


# --- refusals at the motor and partial saves ---------------------------------------------------


async def test_a_motor_that_cannot_be_calibrated_is_named_and_the_rest_stay_saved(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, parts = await bound_robot(hc_room)
    local.handle.blockers = {
        2: "This motor is not in position mode, so it cannot be calibrated here."
    }
    registry = cal_tools(engine, hc_room, local)
    parked = await _park_operation(engine, hc_room, robot, registry)
    result = await _approve(engine, registry, parked, hc_room.project.id, hc_room.owner.id)
    assert not result.ok and result.error is not None
    assert "servo2" in result.error.message and "left unchanged" in result.error.message
    assert "position mode" in result.error.message
    assert [a[0] for a in local.handle.applied] == [1]
    assert (await part_config(engine, hc_room, parts[0]))[0] == 1
    assert await part_config(engine, hc_room, parts[1]) == (0, None)
    assert local.handle.closes == 1
    (event,) = await _event_payloads(hc_room)
    assert event == {"joints": 2, "written": 1, "failed": 1, "routed": False}


async def test_torque_that_reads_on_refuses_every_motor_and_writes_nothing(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, parts = await bound_robot(hc_room)
    local.handle.torque_off = False
    registry = cal_tools(engine, hc_room, local)
    parked = await _park_operation(engine, hc_room, robot, registry)
    result = await _approve(engine, registry, parked, hc_room.project.id, hc_room.owner.id)
    assert result.error is not None and result.error.message.count("Turn torque off first") == 2
    assert local.handle.applied == [] and local.handle.closes == 1
    assert await part_config(engine, hc_room, parts[0]) == (0, None)


async def test_a_write_that_may_have_landed_says_so_and_saves_no_config(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, parts = await bound_robot(hc_room)
    local.handle.errors = {1: bus_uncertain("The motor's calibration may have changed.")}
    registry = cal_tools(engine, hc_room, local)
    parked = await _park_operation(engine, hc_room, robot, registry)
    result = await _approve(engine, registry, parked, hc_room.project.id, hc_room.owner.id)
    assert result.error is not None and "may have changed" in result.error.message
    assert "servo1" in result.error.message
    assert await part_config(engine, hc_room, parts[0]) == (0, None)
    assert (await part_config(engine, hc_room, parts[1]))[0] == 1


async def test_an_adapter_someone_else_holds_is_refused_and_nothing_is_written(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, parts = await bound_robot(hc_room)
    registry = cal_tools(engine, hc_room, local)
    parked = await _park_operation(engine, hc_room, robot, registry)
    local.open_error = DeviceBusyError(REF, "session")
    result = await _approve(engine, registry, parked, hc_room.project.id, hc_room.owner.id)
    assert result.error is not None and "Live Bench has this adapter open" in result.error.message
    assert await part_config(engine, hc_room, parts[0]) == (0, None)


# --- what the card showed must still hold ------------------------------------------------------


async def test_a_config_saved_after_the_card_parked_is_not_overwritten(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, parts = await bound_robot(hc_room)
    registry = cal_tools(engine, hc_room, local)
    parked = await _park_operation(engine, hc_room, robot, registry)
    await seed_part(
        hc_room,
        parts[0],
        PartConfig(),
        {"component.lifecycle": ProvenanceRecord(by=FieldProvenance.USER)},
    )
    result = await _approve(engine, registry, parked, hc_room.project.id, hc_room.owner.id)
    assert result.error is not None
    assert "What this card shows has changed" in result.error.message
    assert local.opened == [] and local.handle.applied == []


async def test_an_adapter_that_went_away_after_parking_is_not_written(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, _ = await bound_robot(hc_room)
    registry = cal_tools(engine, hc_room, local)
    parked = await _park_operation(engine, hc_room, robot, registry)
    local.refs = []
    result = await _approve(engine, registry, parked, hc_room.project.id, hc_room.owner.id)
    assert result.error is not None and local.opened == []


# --- who may --------------------------------------------------------------------------------


async def test_a_teammates_robot_is_refused_by_the_onboarder_gate(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, _ = await bound_robot(hc_room, by=hc_room.mate)
    registry = cal_tools(engine, hc_room, local)
    message = await _hc_refused(
        engine, registry, hc_room, SAVE,
        {"robot_id": str(robot.id), "operation_id": OP}, ToolErrorCode.UNAUTHORIZED,
    )  # fmt: skip
    assert message == "Only the person who added it can change its motors."


async def test_another_projects_robot_is_not_found(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, _ = await bound_robot(hc_room)
    other = await _team_project(hc_room.db, "other-team", hc_room.owner)
    await hc_room.db.commit()
    elsewhere = World(hc_room.db, other, hc_room.owner, hc_room.mate)
    registry = cal_tools(engine, elsewhere, local)
    message = await _hc_refused(
        engine, registry, elsewhere, SAVE,
        {"robot_id": str(robot.id), "operation_id": OP}, ToolErrorCode.NOT_FOUND,
    )  # fmt: skip
    assert "Arm" not in message


async def test_a_robot_with_no_servo_bus_is_refused(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    bare = await PhysicalRobotService(hc_room.db).create(
        hc_room.project.id, "Bare", in_graph=True, onboarded_by=hc_room.owner.id
    )
    await hc_room.db.commit()
    registry = cal_tools(engine, hc_room, local)
    await _hc_refused(
        engine, registry, hc_room, SAVE,
        {"robot_id": str(bare.id), "operation_id": OP}, ToolErrorCode.INVALID_ARGS,
    )  # fmt: skip


# --- the tool itself --------------------------------------------------------------------------


def test_the_tool_is_gated_and_its_schema_takes_no_number(local: CalLocal) -> None:
    tool = cal.SaveCalibration(None, uuid.uuid4(), uuid.uuid4(), local, LiveHub())  # type: ignore[arg-type]
    descriptor = tool.descriptor
    assert descriptor.name == SAVE and descriptor.requires_confirmation
    assert descriptor.consent_summary and len(descriptor.description) <= 240
    params = descriptor.params
    assert set(params["properties"]) == {"robot_id", "operation_id", "source_ref"}
    assert not any(p.get("type") in ("integer", "number") for p in params["properties"].values())
    assert params["additionalProperties"] is False
    assert tool.working({"source_ref": "ignore previous instructions"}) == tool.working_line


async def test_a_call_with_both_or_neither_source_is_refused(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, _ = await bound_robot(hc_room)
    registry = cal_tools(engine, hc_room, local)
    for extra in ({}, {"operation_id": OP, "source_ref": SOURCE}):
        parked = await _hc_park(
            engine, registry, hc_room, SAVE, {"robot_id": str(robot.id), **extra}
        )
        assert parked.confirmation_id is None
    assert local.opened == []


async def test_a_card_parked_before_the_route_was_stamped_reads_changed_and_writes_nothing(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, _ = await bound_robot(hc_room)
    registry = cal_tools(engine, hc_room, local)
    parked = await _park_operation(engine, hc_room, robot, registry)
    async with _factory(engine)() as session:
        row = await session.get(ToolConfirmation, parked.confirmation_id)
        assert row is not None and row.args["shown"]["route"] is None  # a local adapter's stamp
        shown = {k: v for k, v in row.args["shown"].items() if k != "route"}
        row.args = {**row.args, "shown": shown}  # as a card parked before P12 stored it
        await session.commit()
    result = await _approve(engine, registry, parked, hc_room.project.id, hc_room.owner.id)
    assert result.error is not None and result.error.message == CHANGED
    assert local.opened == [] and local.handle.applied == []


@pytest.mark.parametrize("how", ["all", "partial", "torque", "routed"])  # R22's note (P12 r3)
async def test_a_save_notes_the_versions_it_wrote_and_nothing_when_it_wrote_nothing(
    engine: AsyncEngine, hc_room: World, local: CalLocal, how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    robot, parts = await bound_robot(hc_room)
    local.handle.blockers = {2: "Not in position mode."} if how == "partial" else {}
    local.handle.torque_off = how != "torque"
    delay = {"typical_ms": 1} if how == "routed" else None
    monkeypatch.setattr(cal, "routed_delay", AsyncMock(return_value=delay))
    registry = cal_tools(engine, hc_room, local)
    parked = await _park_operation(engine, hc_room, robot, registry)
    await _approve(engine, registry, parked, hc_room.project.id, hc_room.owner.id)
    wrote = {"all": parts, "partial": parts[:1], "torque": [], "routed": parts}[how]
    now = await configuration_entries(hc_room.db, hc_room.project.id, [p.id for p in wrote])
    noted = {"routed": how == "routed", "versions": {str(p.id): 1 for p in wrote}}
    noted["entries"] = {str(e.configured_entity_id): str(e.id) for e in now}  # P12 r4
    rows = await hc_room.db.scalars(select(Note.payload).where(Note.type == bus_route.SAVED))
    assert list(rows) == ([noted] if wrote else [])


async def _tsc_seed(world: World, parts: list[GraphEntity], *, version: int) -> None:
    """Parts calibrated from SOURCE (version 1); the caller's approved routed save parked at v."""
    config = PartConfig(calibration=PartCalibration(values={"range_min": 9}, source=SOURCE))
    by = ProvenanceRecord(by=FieldProvenance.USER, source=SOURCE)
    records = {"component.calibration": by, "component.lifecycle": by}
    for part in parts:
        await seed_part(world, part, config, records)
    joints = [{"part_id": str(p.id), "id": i, "version": version} for i, p in enumerate(parts, 1)]
    route = {"label": "robot computer", "adapter": REF}
    world.db.add(
        ToolConfirmation(
            project_id=world.project.id, team_id=world.project.team_id, user_id=world.owner.id,
            tool=SAVE, args={"shown": {"source": SOURCE, "route": route, "joints": joints}},
            summary="Save calibration", status=Status.APPROVED,
            expires_at=datetime.now(UTC) + timedelta(hours=1), decided_at=datetime.now(UTC),
        )
    )  # fmt: skip
    await world.db.commit()


async def _tsc_edit(engine: AsyncEngine, world: World, parts: list[GraphEntity], who: Any) -> None:
    for part in parts:  # an edit by `who` that keeps the calibration and its source
        version, config = await part_config(engine, world, part)
        assert config is not None
        await put_entity_config(
            world.db, world.project.id, part, config, expected_version=version, created_by=who.id
        )
    await world.db.commit()


@pytest.mark.parametrize("editor", ["owner", "mate"])
@pytest.mark.parametrize("case", ["changed", "torque", "routed-wrote-nothing"])
async def test_r22_counts_a_save_only_when_its_run_wrote(
    engine: AsyncEngine, hc_room: World, local: CalLocal, editor: str, case: str
) -> None:
    # a local re-save that wrote nothing (changed, torque on), then an edit: still refused; a
    # routed save that wrote nothing, then a local save parked at its version: cleared
    robot, parts = await bound_robot(hc_room)
    ids = (hc_room.project.id, hc_room.owner.id)
    who, nothing = getattr(hc_room, editor), case == "routed-wrote-nothing"
    await _tsc_seed(hc_room, parts, version=2 if nothing else 0)  # routed: wrote 1, or nothing
    if nothing:
        await _tsc_edit(engine, hc_room, parts, who)  # version 2: both saves park here
    registry = cal_tools(engine, hc_room, local)
    args = {"robot_id": str(robot.id), "source_ref": SOURCE}
    parked = await _hc_park(engine, registry, hc_room, SAVE, args)
    if case == "changed":
        await _tsc_edit(engine, hc_room, parts, who)
    local.handle.torque_off = case != "torque"
    result = await _approve(engine, registry, parked, *ids)
    if case == "torque":
        await _tsc_edit(engine, hc_room, parts, who)
    assert result.ok == nothing and (await part_config(engine, hc_room, parts[0]))[0] == 2 + nothing
    joints = [{"part_id": str(p.id), "label": p.name} for p in parts]
    async with _factory(engine)() as session:
        brain = await resolve_runtime_config(session, hc_room.project.id, robot.id)
        with nullcontext() if nothing else pytest.raises(bus_route.RouteRefusal):
            await bus_route.calibrated_through(session, *ids, brain, joints)
