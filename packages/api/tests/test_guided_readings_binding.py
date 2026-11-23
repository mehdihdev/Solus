"""SOLUSDEV-326 P7 fix B: kept guided readings are bound to the project and adapter they came from,
named on the card, and good for one save (ADR-043 points 1 and 2)."""
# ruff: noqa: F401, F811 — the save_calibration rig's fixtures are imported for pytest to find

from __future__ import annotations

import uuid
from typing import Any

from hardware_host_rig import (
    _hc_approve,
    _hc_park,
    _hc_refused,
    _hc_rows,
    hc_fake,
    hc_identity,
    hc_room,
)
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.hardware.guided import OPERATIONS
from sqlalchemy.ext.asyncio import AsyncEngine
from test_hardware_cards import _approve
from test_hardware_save_calibration import (
    GONE,
    OP,
    READINGS,
    SAVE,
    CalLocal,
    bound_robot,
    cal_tools,
    keep,
    kept_readings,
    local,
)
from test_ssh_hosts import World


async def _refused(engine: AsyncEngine, world: World, local: CalLocal, robot: Any) -> str:
    registry = cal_tools(engine, world, local)
    args = {"robot_id": str(robot.id), "operation_id": OP}
    return await _hc_refused(engine, registry, world, SAVE, args, ToolErrorCode.INVALID_ARGS)


async def test_readings_from_another_adapter_are_refused(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, _ = await bound_robot(hc_room)
    keep(OP, hc_room.owner.id, hc_room.project.id, READINGS, device_ref="usb:LEADER")
    message = await _refused(engine, hc_room, local, robot)
    assert "nothing was written" in message.lower() and "usb:LEADER" in message


async def test_readings_from_another_project_are_refused(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, _ = await bound_robot(hc_room)
    keep(OP, hc_room.owner.id, uuid.uuid4(), READINGS)
    assert "nothing was written" in (await _refused(engine, hc_room, local, robot)).lower()


async def test_the_card_names_where_the_readings_came_from(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, _ = await bound_robot(hc_room)
    registry = cal_tools(engine, hc_room, local)
    args = {"robot_id": str(robot.id), "operation_id": OP}
    parked = await _hc_park(engine, registry, hc_room, SAVE, args)
    said = _hc_rows(parked.preview)["Readings"]
    assert said.startswith("Guided steps on usb:AAA at ") and len(said.split(" at ")[1]) == 5


async def test_the_card_names_the_file(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, _ = await bound_robot(hc_room)
    registry = cal_tools(engine, hc_room, local)
    args = {"robot_id": str(robot.id), "source_ref": "source:calfile"}
    parked = await _hc_park(engine, registry, hc_room, SAVE, args)
    assert _hc_rows(parked.preview)["Readings"] == "File source:calfile"


async def test_readings_are_good_for_one_save(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    robot, _ = await bound_robot(hc_room)
    registry = cal_tools(engine, hc_room, local)
    args = {"robot_id": str(robot.id), "operation_id": OP}
    first = await _hc_park(engine, registry, hc_room, SAVE, args)
    second = await _hc_park(engine, registry, hc_room, SAVE, args)
    await _hc_approve(engine, registry, hc_room, first)
    assert OPERATIONS.readings(OP, hc_room.owner.id) is None
    assert await _refused(engine, hc_room, local, robot) == GONE
    opened = len(local.opened)
    twin = await _approve(engine, registry, second, hc_room.project.id, hc_room.owner.id)
    assert not twin.ok and len(local.opened) == opened  # the parked twin writes nothing
