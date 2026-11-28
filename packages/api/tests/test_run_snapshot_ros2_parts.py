"""SOLUSDEV-330 P10 (record defect 6): a robot run lists the parts its robot computer's link maps.

A robot computer's parts are mapped on the live bench by P6's `ros2` alias rows (`link_offer`),
not by an `external_ref`. The run's snapshot must list them with the device id the live session
and the robot's pulled copy both use, so the merged run's channels land on those parts. A part
with an `external_ref` keeps it as its device id; an alias two parts claim maps neither."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.livebench.runs.models import RunSubject
from solus_api.livebench.runs.snapshot import snapshot_subject, validate_references
from solus_api.livebench.sessions import BenchSessionOut
from solus_api.models import Domain, GraphEdge, GraphEntity, Project, Team, User
from sqlalchemy.ext.asyncio import AsyncSession

_TRS_BRAIN = "ssh:" + "B" * 43
_TRS_ARM, _TRS_WHEEL = "/joint_states/arm", "/joint_states/wheel_left_joint"


async def _trs_world(db: AsyncSession) -> tuple[uuid.UUID, uuid.UUID]:
    alice = User(supabase_user_id=str(uuid.uuid4()), email=f"{uuid.uuid4()}@example.test")
    team = Team(name="Run snapshot ros2")
    db.add_all([alice, team])
    await db.flush()
    project = Project(team_id=team.id, name="Run snapshot ros2", created_by=alice.id)
    db.add(project)
    await db.flush()
    return project.id, alice.id


async def _trs_entity(
    db: AsyncSession, project: uuid.UUID, kind: str, name: str, *, ref: str | None = None,
    alias: str | None = None,
) -> GraphEntity:  # fmt: skip
    attrs: dict[str, Any] = {}
    if alias is not None:
        attrs["sim_aliases"] = [{"provider": "ros2", "device_id": alias}]
    row = GraphEntity(
        project_id=project, domain=Domain.PROJECT, kind=kind, origin="manual", name=name,
        external_ref=ref, attrs=attrs,
    )  # fmt: skip
    db.add(row)
    await db.flush()
    return row


async def _trs_robot(db: AsyncSession, project: uuid.UUID, *parts: GraphEntity) -> GraphEntity:
    robot = await _trs_entity(db, project, "physical_robot", "robot computer", ref=_TRS_BRAIN)
    for part in parts:
        db.add(
            GraphEdge(
                project_id=project,
                src_id=robot.id,
                dst_id=part.id,
                relation_type="contains",
                domain_pair="project<->project",
                origin="manual",
            )  # fmt: skip
        )
    await db.flush()
    return robot


def _trs_bench(robot: GraphEntity) -> BenchSessionOut:
    return BenchSessionOut(
        id=uuid.uuid4(), mode="real", provider="robot", status="active", link="connected",
        label="a session", created_at=datetime(2026, 11, 25, 12, 55, tzinfo=UTC), ended_at=None,
        device={"device_ref": _TRS_BRAIN}, device_ids=[_TRS_ARM, _TRS_WHEEL],
        counts={"ingested": 0, "unresolved": 0}, last_summary=None, robot_entity_id=robot.id,
    )  # fmt: skip


async def _trs_parts(
    db: AsyncSession, project: uuid.UUID, alice: uuid.UUID, robot: GraphEntity
) -> dict[uuid.UUID, str]:
    subject = RunSubject(kind="robot", root_id=robot.id)
    with bind_scope(GraphReadScope(project, viewer_id=alice)):
        manifest = await snapshot_subject(db, project, subject, [_trs_bench(robot)])
    assert manifest.subject is not None
    assert sorted(manifest.subject.part_ids) == sorted(p.entity_id for p in manifest.parts)
    return {part.entity_id: part.device_id for part in manifest.parts}


async def test_a_robot_snapshot_lists_parts_mapped_by_their_ros2_alias(db: AsyncSession) -> None:
    project, alice = await _trs_world(db)
    arm = await _trs_entity(db, project, "part", "arm", alias=_TRS_ARM)
    wheel = await _trs_entity(db, project, "part", "wheel left joint", alias=_TRS_WHEEL)
    camera = await _trs_entity(db, project, "part", "camera", ref="usb:CAM-1", alias="/image")
    loose = await _trs_entity(db, project, "part", "no device at all")
    robot = await _trs_robot(db, project, arm, wheel, camera, loose)

    parts = await _trs_parts(db, project, alice, robot)

    assert parts == {arm.id: _TRS_ARM, wheel.id: _TRS_WHEEL, camera.id: "usb:CAM-1"}


async def test_an_alias_two_parts_claim_maps_neither(db: AsyncSession) -> None:
    project, alice = await _trs_world(db)
    one = await _trs_entity(db, project, "part", "one", alias=_TRS_ARM)
    two = await _trs_entity(db, project, "part", "two", alias=_TRS_ARM)
    wheel = await _trs_entity(db, project, "part", "wheel left joint", alias=_TRS_WHEEL)
    robot = await _trs_robot(db, project, one, two, wheel)

    parts = await _trs_parts(db, project, alice, robot)

    assert parts == {wheel.id: _TRS_WHEEL}


async def test_another_robots_alias_part_is_not_listed(db: AsyncSession) -> None:
    project, alice = await _trs_world(db)
    arm = await _trs_entity(db, project, "part", "arm", alias=_TRS_ARM)
    other_arm = await _trs_entity(db, project, "part", "other arm", alias=_TRS_WHEEL)
    robot = await _trs_robot(db, project, arm)
    await _trs_robot(db, project, other_arm)

    parts = await _trs_parts(db, project, alice, robot)

    assert parts == {arm.id: _TRS_ARM}


async def test_a_part_with_two_ros2_aliases_maps_by_the_first_in_name_order(
    db: AsyncSession,
) -> None:
    project, alice = await _trs_world(db)
    arm = await _trs_entity(db, project, "part", "arm", alias=_TRS_WHEEL)
    arm.attrs = {
        "sim_aliases": [{"provider": "ros2", "device_id": d} for d in (_TRS_WHEEL, _TRS_ARM)]
    }
    await db.flush()
    robot = await _trs_robot(db, project, arm)

    parts = await _trs_parts(db, project, alice, robot)

    assert parts == {arm.id: _TRS_ARM}  # "/joint_states/arm" < "/joint_states/wheel_left_joint"


async def test_a_kept_out_part_bob_onboarded_is_not_in_alices_robot_run(db: AsyncSession) -> None:
    project, alice = await _trs_world(db)
    arm = await _trs_entity(db, project, "part", "arm", alias=_TRS_ARM)
    bobs = await _trs_entity(db, project, "part", "bob's wheel", alias=_TRS_WHEEL)
    bobs.attrs = {**bobs.attrs, **visibility_attrs(in_graph=False, onboarded_by=uuid.uuid4())}
    await db.flush()
    robot = await _trs_robot(db, project, arm, bobs)
    subject = RunSubject(kind="robot", root_id=robot.id)

    with bind_scope(GraphReadScope(project, viewer_id=alice)):
        manifest = await snapshot_subject(db, project, subject, [_trs_bench(robot)])

    assert [part.entity_id for part in manifest.parts] == [arm.id]
    assert bobs.id not in {row.entity_id for row in manifest.snapshots}
    assert manifest.subject is not None and bobs.id not in manifest.subject.part_ids


async def test_a_robot_computer_run_validates_on_re_import(db: AsyncSession) -> None:
    """L5: parts held only by ownership edges are listed by `snapshot` and accepted on import."""
    project, alice = await _trs_world(db)
    arm = await _trs_entity(db, project, "part", "arm", alias=_TRS_ARM)
    robot = await _trs_robot(db, project, arm)
    subject = RunSubject(kind="robot", root_id=robot.id)

    with bind_scope(GraphReadScope(project, viewer_id=alice)):
        manifest = await snapshot_subject(db, project, subject, [_trs_bench(robot)])
        await validate_references(db, project, manifest)

    assert [part.entity_id for part in manifest.parts] == [arm.id]
