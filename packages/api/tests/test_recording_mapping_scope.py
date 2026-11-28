"""SOLUSDEV-330 P6-12: mapping reads only what the caller may see (P6 spec 1.13, decision 17).

A teammate's hardware kept out of the graph never resolves, is never a candidate, and its survey
rows give no hint, for anyone but its onboarder; another team's project never answers at all."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from solus_api.core.errors import APIError
from solus_api.graph.kinds import ROS_TOPIC
from solus_api.graph.read_scope import GraphReadScope, bind_scope, flags_of, visibility_attrs
from solus_api.hardware.ssh_host_survey import MANAGED_BY
from solus_api.livebench.recordings.import_types import RecordingChannel
from solus_api.livebench.recordings.recording_mapping import (
    channel_candidates,
    map_target,
    resolve_channels,
    survey_robot_hint,
)
from solus_api.models import Domain, GraphEdge, GraphEntity, Project, Team, User
from sqlalchemy.ext.asyncio import AsyncSession

JOINT = "/joint_states/elbow"
SCAN, SCAN_TYPE = "/scan", "sensor_msgs/msg/LaserScan"


def _trms_user() -> User:
    return User(supabase_user_id=str(uuid.uuid4()), email=f"{uuid.uuid4()}@example.test")


async def _trms_project(db: AsyncSession, owner: User, name: str) -> Project:
    team = Team(name=name)
    db.add(team)
    await db.flush()
    project = Project(team_id=team.id, name=name, created_by=owner.id)
    db.add(project)
    await db.flush()
    return project


def _trms_entity(pid: uuid.UUID, name: str, kind: str, attrs: dict[str, Any]) -> GraphEntity:
    return GraphEntity(
        project_id=pid, domain=Domain.PROJECT, kind=kind, origin="manual", name=name, attrs=attrs
    )


class _TrmsWorld:
    """Alice and Bob in one project; Bob onboarded an arm he has not added to the graph."""

    def __init__(self, alice: User, bob: User, project: Project) -> None:
        self.alice, self.bob, self.project = alice, bob, project
        self.pid = project.id


async def _trms_hidden_arm(db: AsyncSession, pid: uuid.UUID, onboarder: uuid.UUID) -> GraphEntity:
    """A hidden robot, its hidden elbow (external_ref = the joint) and its survey row."""
    flags = visibility_attrs(in_graph=False, onboarded_by=onboarder)
    robot = _trms_entity(pid, "Private arm", "physical_robot", flags)
    elbow = _trms_entity(pid, "Elbow", "part", flags)
    elbow.external_ref = JOINT
    db.add_all([robot, elbow])
    await db.flush()
    db.add(
        GraphEdge(
            project_id=pid,
            src_id=robot.id,
            dst_id=elbow.id,
            relation_type="contains",
            domain_pair="project<->project",
            origin="manual",
        )
    )
    survey = {"managed_by": MANAGED_BY, "robot_id": str(robot.id), "type": SCAN_TYPE}
    db.add(_trms_entity(pid, SCAN, ROS_TOPIC, {**survey, **flags_of(robot.attrs)}))
    await db.flush()
    return elbow


async def _trms_world(db: AsyncSession) -> tuple[_TrmsWorld, GraphEntity]:
    alice, bob = _trms_user(), _trms_user()
    db.add_all([alice, bob])
    await db.flush()
    project = await _trms_project(db, alice, "Shared")
    elbow = await _trms_hidden_arm(db, project.id, bob.id)
    await db.commit()
    return _TrmsWorld(alice, bob, project), elbow


@contextmanager
def _trms_as(pid: uuid.UUID, user: User) -> Iterator[None]:
    with bind_scope(GraphReadScope(pid, viewer_id=user.id)):
        yield


def _trms_channel() -> RecordingChannel:
    return RecordingChannel(
        device_id=JOINT,
        topic="/joint_states",
        type="sensor_msgs/msg/JointState",
        kind="scalar",
        count=3,
    )


async def test_a_teammates_hidden_part_never_answers_for_another(db: AsyncSession) -> None:
    world, elbow = await _trms_world(db)
    with _trms_as(world.pid, world.alice):
        assert await resolve_channels(db, world.pid, [JOINT], robot_id=None) == {}
        found = await channel_candidates(db, world.pid, [_trms_channel()], robot_id=None)
        assert found == {}
        assert await survey_robot_hint(db, world.pid, {SCAN: SCAN_TYPE}) == (None, 0)
        with pytest.raises(APIError) as caught:
            await map_target(db, world.pid, run_robot=None, part_id=elbow.id)
        assert caught.value.status_code == 404


async def test_the_onboarder_resolves_their_own_hidden_part(db: AsyncSession) -> None:
    world, elbow = await _trms_world(db)
    with _trms_as(world.pid, world.bob):
        assert await resolve_channels(db, world.pid, [JOINT], robot_id=None) == {JOINT: elbow.id}
        found = await channel_candidates(db, world.pid, [_trms_channel()], robot_id=None)
        assert found == {JOINT: [elbow.id]}
        robot, overlap = await survey_robot_hint(db, world.pid, {SCAN: SCAN_TYPE})
        assert robot is not None and overlap == 1
        target = await map_target(db, world.pid, run_robot=robot, part_id=elbow.id)
        assert target.id == elbow.id


async def test_another_teams_identical_part_never_answers(db: AsyncSession) -> None:
    alice, carol = _trms_user(), _trms_user()
    db.add_all([alice, carol])
    await db.flush()
    ours = await _trms_project(db, alice, "Ours")
    theirs = await _trms_project(db, carol, "Theirs")
    part = _trms_entity(theirs.id, "Elbow", "part", {})
    part.external_ref = JOINT
    db.add(part)
    await db.commit()
    with _trms_as(ours.id, alice):
        assert await resolve_channels(db, ours.id, [JOINT], robot_id=None) == {}
        assert await channel_candidates(db, ours.id, [_trms_channel()], robot_id=None) == {}
        with pytest.raises(APIError):
            await map_target(db, ours.id, run_robot=None, part_id=part.id)
    assert await resolve_channels(db, theirs.id, [JOINT], robot_id=None) == {JOINT: part.id}
