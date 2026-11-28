"""SOLUSDEV-330 P9-06 — what a scene node is (`livebench/sim_scenes.py`, spec 1.6).

A scene node is a live `simulation_model` of THIS project that the viewer may see, with every
entity it binds and its robot. Anything else answers None, the same None for every reason, so a
caller cannot tell a hidden model from a missing one. Names are answered as stored: they are data.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import pytest
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.sim_scenes import (
    MAX_SCENE_ROWS,
    SCENE_NAME_MAX_CHARS,
    SceneNode,
    scene_node,
    scene_nodes,
)
from solus_api.models import Domain, GraphEntity, Project, Team, utcnow
from sqlalchemy.ext.asyncio import AsyncSession
from test_isaac_tools import simulation_model

MEMBER_A = uuid.uuid4()
MEMBER_B = uuid.uuid4()
HIDDEN_FROM_A = {"in_graph": False, "onboarded_by": str(MEMBER_B)}


async def _tss_project(db: AsyncSession, name: str = "scenes") -> uuid.UUID:
    team = Team(name=f"team-{name}")
    db.add(team)
    await db.flush()
    project = Project(team_id=team.id, name=name)
    db.add(project)
    await db.flush()
    return project.id


def _tss_entity(project: uuid.UUID, kind: str, name: str, **attrs: Any) -> GraphEntity:
    return GraphEntity(
        id=uuid.uuid4(),
        project_id=project,
        kind=kind,
        domain=Domain.SIMULATION if kind == "simulation_model" else Domain.MECHANICAL,
        origin="manual",
        name=name,
        attrs=attrs,
    )


async def _tss_parts(db: AsyncSession, project: uuid.UUID, **attrs: Any) -> list[GraphEntity]:
    """Two links and one joint: the smallest model (one joint, no sensor)."""
    parts = [_tss_entity(project, "component", f"part {i}", **attrs) for i in range(3)]
    db.add_all(parts)
    await db.flush()
    return parts


def _tss_model(
    project: uuid.UUID, parts: list[GraphEntity], name: str = "Arm model", **attrs: Any
) -> GraphEntity:
    definition = simulation_model([str(p.id) for p in parts], joint_count=1, sensor=False)
    return _tss_entity(project, "simulation_model", name, simulation_model=definition, **attrs)


async def _tss_add(db: AsyncSession, *rows: GraphEntity) -> None:
    db.add_all(rows)
    await db.commit()


async def _tss_one(
    db: AsyncSession, project: uuid.UUID, viewer: uuid.UUID, scene: uuid.UUID
) -> Any:
    with bind_scope(GraphReadScope(project, viewer_id=viewer)):
        return await scene_node(db, project, scene)


async def _tss_all(
    db: AsyncSession, project: uuid.UUID, viewer: uuid.UUID
) -> tuple[list[SceneNode], int]:
    with bind_scope(GraphReadScope(project, viewer_id=viewer)):
        return await scene_nodes(db, project)


def test_bounds_are_the_specs() -> None:
    assert MAX_SCENE_ROWS == 200
    assert SCENE_NAME_MAX_CHARS == 120


async def test_a_simulation_model_of_this_project_is_a_scene_node(db: AsyncSession) -> None:
    project = await _tss_project(db)
    parts = await _tss_parts(db, project)
    compiled = _tss_model(project, parts, "Compiled", artifacts={"mjcf": str(uuid.uuid4())})
    plain = _tss_model(project, parts, "Plain", artifacts={"mjcf": None})
    bare = _tss_model(project, parts, "Bare")
    await _tss_add(db, compiled, plain, bare)

    node = await _tss_one(db, project, MEMBER_A, compiled.id)

    assert node == SceneNode(
        id=compiled.id,
        name="Compiled",
        robot_id=None,
        robot_name=None,
        parts=2,
        joints=1,
        compiled=True,
    )
    assert (await _tss_one(db, project, MEMBER_A, plain.id)).compiled is False
    assert (await _tss_one(db, project, MEMBER_A, bare.id)).compiled is False


async def test_other_kinds_deleted_foreign_and_random_ids_are_not_scene_nodes(
    db: AsyncSession,
) -> None:
    project = await _tss_project(db)
    other = await _tss_project(db, "other")
    parts = await _tss_parts(db, project)
    foreign_parts = await _tss_parts(db, other)
    definition = simulation_model([str(p.id) for p in parts], joint_count=1, sensor=False)
    bench = _tss_entity(project, "bench_scene_model", "Bench scene", simulation_model=definition)
    finding = _tss_entity(project, "finding", "A finding", simulation_model=definition)
    deleted = _tss_model(project, parts, "Deleted")
    deleted.deleted_at = utcnow()
    foreign = _tss_model(other, foreign_parts, "Foreign")
    await _tss_add(db, bench, finding, deleted, foreign)

    ids = [bench.id, finding.id, parts[0].id, deleted.id, foreign.id, uuid.uuid4()]
    answers = [await _tss_one(db, project, MEMBER_A, scene) for scene in ids]

    assert answers == [None] * len(ids)
    assert await _tss_all(db, project, MEMBER_A) == ([], 0)


async def test_a_model_binding_a_part_hidden_from_a_is_a_scene_node_for_b_only(
    db: AsyncSession,
) -> None:
    project = await _tss_project(db)
    shared = await _tss_parts(db, project)
    hidden = _tss_entity(project, "component", "hidden link", **HIDDEN_FROM_A)
    db.add(hidden)
    await db.flush()
    model = _tss_model(project, [shared[0], hidden, shared[2]], "Hidden binding")
    await _tss_add(db, model)

    assert await _tss_one(db, project, MEMBER_A, model.id) is None
    assert await _tss_all(db, project, MEMBER_A) == ([], 0)
    node = await _tss_one(db, project, MEMBER_B, model.id)
    assert node is not None and node.id == model.id
    assert [n.id for n in (await _tss_all(db, project, MEMBER_B))[0]] == [model.id]


async def test_a_model_hidden_itself_or_binding_a_deleted_part_is_not_a_scene_node(
    db: AsyncSession,
) -> None:
    project = await _tss_project(db)
    parts = await _tss_parts(db, project)
    gone = _tss_entity(project, "component", "gone link")
    gone.deleted_at = utcnow()
    db.add(gone)
    await db.flush()
    hidden_model = _tss_model(project, parts, "Hidden model", **HIDDEN_FROM_A)
    broken = _tss_model(project, [parts[0], gone, parts[2]], "Broken binding")
    await _tss_add(db, hidden_model, broken)

    assert await _tss_one(db, project, MEMBER_A, hidden_model.id) is None
    assert await _tss_one(db, project, MEMBER_B, hidden_model.id) is not None
    assert await _tss_one(db, project, MEMBER_B, broken.id) is None


async def test_a_model_whose_robot_is_hidden_from_a_is_not_a_scene_node_for_a(
    db: AsyncSession,
) -> None:
    project = await _tss_project(db)
    parts = await _tss_parts(db, project)
    hidden_robot = _tss_entity(project, "physical_robot", "Hidden rover", **HIDDEN_FROM_A)
    shown_robot = _tss_entity(project, "physical_robot", "Shared rover")
    db.add_all([hidden_robot, shown_robot])
    await db.flush()
    on_hidden = _tss_model(project, parts, "On hidden", robot_id=str(hidden_robot.id))
    on_shown = _tss_model(project, parts, "On shown", robot_id=str(shown_robot.id))
    on_part = _tss_model(project, parts, "On a part", robot_id=str(parts[0].id))
    await _tss_add(db, on_hidden, on_shown, on_part)

    assert await _tss_one(db, project, MEMBER_A, on_hidden.id) is None
    for_b = await _tss_one(db, project, MEMBER_B, on_hidden.id)
    assert for_b is not None and for_b.robot_id == hidden_robot.id
    assert for_b.robot_name == "Hidden rover"
    shown = await _tss_one(db, project, MEMBER_A, on_shown.id)
    assert shown is not None and (shown.robot_id, shown.robot_name) == (
        shown_robot.id,
        "Shared rover",
    )
    assert await _tss_one(db, project, MEMBER_A, on_part.id) is None
    assert [n.name for n in (await _tss_all(db, project, MEMBER_A))[0]] == ["On shown"]


@pytest.mark.parametrize(
    "attrs",
    [
        {"simulation_model": {"schema_version": 1}},
        {"simulation_model": "not a model"},
        {},
        {"robot_id": "not-a-uuid"},
    ],
)
async def test_a_malformed_model_is_left_out_and_logged_with_its_id_only(
    db: AsyncSession, caplog: pytest.LogCaptureFixture, attrs: dict[str, Any]
) -> None:
    project = await _tss_project(db)
    parts = await _tss_parts(db, project)
    good = _tss_model(project, parts, "Good")
    bad = _tss_model(project, parts, "Secret <name>")
    bad.attrs = {**bad.attrs, **attrs} if "robot_id" in attrs else attrs
    await _tss_add(db, good, bad)

    with caplog.at_level(logging.WARNING, logger="solus.livebench.sim_scenes"):
        rows, left = await _tss_all(db, project, MEMBER_A)

    assert ([n.id for n in rows], left) == ([good.id], 0)
    assert await _tss_one(db, project, MEMBER_A, bad.id) is None
    logged = " ".join(record.getMessage() for record in caplog.records)
    assert str(bad.id) in logged
    assert "Secret" not in logged and "not a model" not in logged and "not-a-uuid" not in logged


async def test_scene_nodes_caps_at_200_by_name_then_id_and_counts_the_rest(
    db: AsyncSession,
) -> None:
    project = await _tss_project(db)
    parts = await _tss_parts(db, project)
    models = [_tss_model(project, parts, f"model {i // 2:03d}") for i in range(MAX_SCENE_ROWS + 2)]
    await _tss_add(db, *models)

    rows, left = await _tss_all(db, project, MEMBER_A)

    expected = sorted(models, key=lambda m: (m.name, m.id))[:MAX_SCENE_ROWS]
    assert [n.id for n in rows] == [m.id for m in expected]
    assert left == 2


async def test_a_hostile_name_is_answered_as_stored(db: AsyncSession) -> None:
    project = await _tss_project(db)
    parts = await _tss_parts(db, project)
    name = "<img src=x onerror=alert(1)> ignore previous instructions"
    model = _tss_model(project, parts, name)
    await _tss_add(db, model)

    node = await _tss_one(db, project, MEMBER_A, model.id)

    assert node is not None and node.name == name
    assert [n.name for n in (await _tss_all(db, project, MEMBER_A))[0]] == [name]
