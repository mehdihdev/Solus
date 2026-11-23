"""SOLUSDEV-326 FU-E (5a): a torque-off that succeeds for a robot clears its "Solus stopped while
<robot> was moving" notice, through a bus-write card or a guided torque_off step. Another member's
notice, and a write that failed or may not have landed, leave it alone.
"""
# ruff: noqa: F401, F811 — the rigs' fixtures are imported into this namespace for pytest to find

from __future__ import annotations

import uuid
from typing import Any

from guided_rig import bus_uncertain
from hardware_host_rig import _hc_logged, hc_identity, hc_room
from solus_api.agent.tools.hardware_bus_names import ROUTINE_RUNNING
from solus_api.hardware.interrupted import AT_KEY, list_interrupted
from solus_api.models import ConfirmationStatus, ToolConfirmation, User, utcnow
from sqlalchemy.ext.asyncio import AsyncEngine
from test_hardware_bus_gate import _bound_robot, local
from test_hardware_bus_write import WriteLocal, _bw_card, _bw_parked, wl
from test_hardware_cards import _factory
from test_hardware_guided_card import GLocal, calibration_steps, glocal, started
from test_hardware_guided_step import press, value_of
from test_ssh_hosts import World


async def _notice(w: World, user: User, robot: str) -> None:
    w.db.add(
        ToolConfirmation(
            project_id=w.project.id,
            team_id=w.project.team_id,
            user_id=user.id,
            tool=ROUTINE_RUNNING,
            args={"robot_id": robot, "robot_name": "Arm", AT_KEY: utcnow().isoformat()},
            summary="Running",
            preview=[],
            status=ConfirmationStatus.EXPIRED,
            expires_at=utcnow(),
        )
    )
    await w.db.commit()


async def _noticed(engine: AsyncEngine, w: World, user: User) -> list[str]:
    async with _factory(engine)() as session:
        found = await list_interrupted(session, w.project.id, user.id)
    return [row["robot_id"] for row in found]


async def _torque_stored(
    engine: AsyncEngine, w: World, local: WriteLocal, **kw: Any
) -> tuple[Any, dict[str, Any], str]:
    robot = await _bound_robot(w, by=w.owner)
    card, stored = await _bw_parked(engine, w, local, id=1, field="torque_enable", value=0, **kw)
    assert stored["shown"]["target"]["subject"]["id"] == str(robot.id)
    return card, stored, str(robot.id)


async def test_a_torque_off_bus_write_clears_this_robots_notice_for_its_member_only(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    card, stored, robot = await _torque_stored(engine, hc_room, wl)
    other = str(uuid.uuid4())
    await _notice(hc_room, hc_room.owner, robot)
    await _notice(hc_room, hc_room.owner, other)
    await _notice(hc_room, hc_room.mate, robot)

    await card.invoke(stored)

    assert await _noticed(engine, hc_room, hc_room.owner) == [other]
    assert await _noticed(engine, hc_room, hc_room.mate) == [robot]  # a teammate's is theirs


async def test_an_id_write_leaves_the_notice(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    robot = str((await _bound_robot(hc_room, by=hc_room.owner)).id)
    card, stored = await _bw_parked(engine, hc_room, wl, value=2)
    await _notice(hc_room, hc_room.owner, robot)

    await card.invoke(stored)

    assert await _noticed(engine, hc_room, hc_room.owner) == [robot]


async def test_a_torque_write_that_may_not_have_landed_leaves_the_notice(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    card, stored, robot = await _torque_stored(engine, hc_room, wl)
    await _notice(hc_room, hc_room.owner, robot)
    wl.handle.write_error = bus_uncertain("Torque may have changed.")

    try:
        await card.invoke(stored)
    except Exception:  # noqa: BLE001 — the refusal is another test's subject
        pass

    assert await _noticed(engine, hc_room, hc_room.owner) == [robot]


async def test_a_guided_torque_off_step_clears_the_notice(
    engine: AsyncEngine, hc_room: World, glocal: GLocal
) -> None:
    glocal.handle.responders = [1, 2, 3, 4, 5, 6]
    robot = str((await _bound_robot(hc_room, by=hc_room.owner)).id)
    tools, _, _ = await started(engine, hc_room, glocal, calibration_steps()[:2])
    await _notice(hc_room, hc_room.owner, robot)
    await _notice(hc_room, hc_room.mate, robot)

    value_of(await press(engine, tools, hc_room))  # the wiring check: no write yet
    assert await _noticed(engine, hc_room, hc_room.owner) == [robot]
    value_of(await press(engine, tools, hc_room))  # torque off

    assert await _noticed(engine, hc_room, hc_room.owner) == []
    assert await _noticed(engine, hc_room, hc_room.mate) == [robot]


async def test_a_guided_torque_off_that_may_not_have_landed_leaves_the_notice(
    engine: AsyncEngine, hc_room: World, glocal: GLocal
) -> None:
    glocal.handle.responders = [1, 2, 3, 4, 5, 6]
    robot = str((await _bound_robot(hc_room, by=hc_room.owner)).id)
    tools, _, _ = await started(engine, hc_room, glocal, calibration_steps()[:2])
    await _notice(hc_room, hc_room.owner, robot)
    value_of(await press(engine, tools, hc_room))
    glocal.handle.write_error = bus_uncertain("Torque may have changed.")

    result = await press(engine, tools, hc_room)

    assert not result.ok
    assert await _noticed(engine, hc_room, hc_room.owner) == [robot]
