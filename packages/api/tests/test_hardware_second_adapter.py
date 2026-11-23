"""SOLUSDEV-326 P7.6: a second servo adapter is a second brain of the same robot, or its own robot.

No new tool: `hardware.add_parts` already takes `target: {kind: existing, robot_id}` and SOL asks
which with ask_user. Two inspected adapters (distinct device refs and bus maps, as the add_parts
tests build them); no device is ever opened.
"""

from __future__ import annotations

import uuid
from typing import Any

from httpx import AsyncClient
from solus_api.agent.tools.hardware_cards import ADD_PARTS
from solus_api.hardware.local_runtime import plan_session
from solus_api.hardware.runtime import resolve_runtime_config
from solus_api.hardware.store import read_entity_config
from solus_api.models import GraphEdge, GraphEntity
from solus_api.services.physical_robots import ownership_edge
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_hardware_cards import (
    SECOND,
    _approve,
    _cards,
    _consent,
    _inspected,
    _on,
    _park,
    _ran,
    _Runner,
)
from test_hardware_detect import DEVICE_REF, _wire_device, _wire_proposal
from test_in_graph import _Team, _team


async def _add(
    engine: AsyncEngine, team: _Team, runner: _Runner, ref: str, target: dict[str, Any]
) -> dict[str, Any]:
    alice = _cards(engine, team.project_id, team.alice_id, runner)
    proposal = _wire_proposal() if ref == DEVICE_REF else _on(ref, _wire_proposal())
    args = {"inspection_id": _inspected(team, proposal), "target": target}
    parked = await _park(engine, alice, team.team, team.project_id, team.alice_id, ADD_PARTS, args)
    return _ran(await _approve(engine, alice, parked, team.project_id, team.alice_id))


async def _setup(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> tuple[_Team, _Runner]:
    team = await _team(client, alice_headers, bob_headers)
    await _consent(db)
    runner = _Runner()
    runner.devices = [_wire_device(), _wire_device(SECOND)]
    return team, runner


async def test_second_adapter_onto_the_robot_is_a_second_brain(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
) -> None:
    team, runner = await _setup(client, alice_headers, bob_headers, db)
    first = await _add(engine, team, runner, DEVICE_REF, {"kind": "new", "name": "Dual arm"})
    second = await _add(
        engine, team, runner, SECOND, {"kind": "existing", "robot_id": first["robot_id"]}
    )

    assert second["created_robot"] is False and second["robot_id"] == first["robot_id"]
    robot_id = uuid.UUID(first["robot_id"])
    _, owner = await read_entity_config(db, team.project_id, robot_id)
    assert owner is not None
    assert [b.binding.device_ref for b in owner.identity if b.binding] == [DEVICE_REF, SECOND]
    assert {row.brain for row in owner.bus_map} == {DEVICE_REF, SECOND}
    assert sum(row.brain == SECOND for row in owner.bus_map) == 2

    owned = set(
        await db.scalars(
            select(GraphEdge.dst_id).where(
                ownership_edge(team.project_id), GraphEdge.src_id == robot_id
            )
        )
    )
    assert owned == {uuid.UUID(p) for p in [*first["part_ids"], *second["part_ids"]]}
    assert len(owned) == 4

    config = await resolve_runtime_config(db, team.project_id, robot_id)
    assert [d.identity.device_ref for d in config.per_brain() if d.identity] == [DEVICE_REF, SECOND]
    robot = await db.get(GraphEntity, robot_id)
    assert robot is not None
    plan = await plan_session(None, db, team.project_id, robot)
    refs = [b.identity.device_ref for b in plan.config.per_brain() if b.identity]
    assert refs == [DEVICE_REF, SECOND] and len(plan.owner.identity) == 2


async def test_second_adapter_as_its_own_robot_is_two_robots_with_one_brain_each(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
) -> None:
    team, runner = await _setup(client, alice_headers, bob_headers, db)
    first = await _add(engine, team, runner, DEVICE_REF, {"kind": "new", "name": "Arm A"})
    second = await _add(engine, team, runner, SECOND, {"kind": "new", "name": "Arm B"})

    assert first["robot_id"] != second["robot_id"] and second["created_robot"] is True
    for added, ref in ((first, DEVICE_REF), (second, SECOND)):
        _, owner = await read_entity_config(db, team.project_id, uuid.UUID(added["robot_id"]))
        assert owner is not None
        assert [b.binding.device_ref for b in owner.identity if b.binding] == [ref]
        assert len(added["part_ids"]) == 2
