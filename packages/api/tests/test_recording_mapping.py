"""SOLUSDEV-330 P6-12: a recording's channels resolve to parts that already exist (P6 spec 1.13).

R1 the rungs (`external_ref`, the `ros2` alias; never `ref_aliases`, never a non-part kind),
R2 the robot scope and the one-device-a-part rule, R3 SOL's candidates, R4 the survey hint and
R5 `map_target`'s checks. Every read here runs with no bound viewer (what is in the graph)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from solus_api.core.errors import APIError
from solus_api.graph.kinds import ROS_TOPIC
from solus_api.hardware.config import (
    EntityHardwareConfig,
    FieldProvenance,
    PartConfig,
    ProvenanceRecord,
    TelemetryChannel,
)
from solus_api.hardware.ssh_host_survey import MANAGED_BY
from solus_api.hardware.store import put_entity_config
from solus_api.livebench.recordings.import_types import RecordingChannel
from solus_api.livebench.recordings.recording_mapping import (
    ROS2_ALIAS_TAG,
    channel_candidates,
    map_target,
    resolve_channels,
    survey_robot_hint,
)
from solus_api.models import Domain, GraphEdge, GraphEntity, Project, Source, SourceType, Team, User
from sqlalchemy.ext.asyncio import AsyncSession

JOINT = "/joint_states/elbow"
SCAN, IMU, CMD = "/scan", "/imu/data", "/cmd_vel"
SCAN_TYPE, IMU_TYPE, CMD_TYPE = (
    "sensor_msgs/msg/LaserScan",
    "sensor_msgs/msg/Imu",
    "geometry_msgs/msg/Twist",
)


class _TrmWorld:
    """One project and its maker."""

    def __init__(self, db: AsyncSession, project: Project, user: User) -> None:
        self.db, self.project, self.user = db, project, user
        self.pid = project.id

    async def entity(self, name: str, *, kind: str = "part", **extra: Any) -> GraphEntity:
        row = GraphEntity(
            project_id=self.pid,
            domain=extra.pop("domain", Domain.PROJECT),
            kind=kind,
            origin=extra.pop("origin", "manual"),
            name=name,
            **extra,
        )
        self.db.add(row)
        await self.db.flush()
        return row

    async def robot(self, name: str, *parts: GraphEntity) -> GraphEntity:
        robot = await self.entity(name, kind="physical_robot")
        for part in parts:
            self.db.add(
                GraphEdge(
                    project_id=self.pid,
                    src_id=robot.id,
                    dst_id=part.id,
                    relation_type="contains",
                    domain_pair="project<->project",
                    origin="manual",
                )
            )
        await self.db.flush()
        return robot

    async def topic(
        self, robot: GraphEntity, name: str, type_: str | None, **extra: Any
    ) -> GraphEntity:
        attrs: dict[str, Any] = {"managed_by": MANAGED_BY, "robot_id": str(robot.id)}
        if type_ is not None:
            attrs["type"] = type_
        return await self.entity(name, kind=ROS_TOPIC, domain=Domain.CODE, attrs=attrs, **extra)


async def _trm_world(db: AsyncSession, name: str = "Mapping") -> _TrmWorld:
    user = User(supabase_user_id=str(uuid.uuid4()), email=f"{uuid.uuid4()}@example.test")
    team = Team(name=name)
    db.add_all([user, team])
    await db.flush()
    project = Project(team_id=team.id, name=name, created_by=user.id)
    db.add(project)
    await db.flush()
    return _TrmWorld(db, project, user)


def _trm_alias(device: str, provider: str = ROS2_ALIAS_TAG) -> dict[str, Any]:
    return {"sim_aliases": [{"provider": provider, "device_id": device}]}


def _trm_channel(device: str, *, part_id: uuid.UUID | None = None) -> RecordingChannel:
    return RecordingChannel(
        device_id=device,
        topic=device.rsplit("/", 1)[0] or device,
        type="sensor_msgs/msg/JointState",
        kind="scalar",
        count=10,
        part_id=part_id,
    )


async def _trm_resolve(
    world: _TrmWorld, *devices: str, robot_id: uuid.UUID | None = None
) -> dict[str, uuid.UUID]:
    return await resolve_channels(world.db, world.pid, list(devices), robot_id=robot_id)


# ── R1 the rungs ─────────────────────────────────────────────────────────────────────────────


async def test_external_ref_resolves(db: AsyncSession) -> None:
    world = await _trm_world(db)
    part = await world.entity("Elbow servo", external_ref=JOINT)
    assert await _trm_resolve(world, JOINT, "/other") == {JOINT: part.id}


async def test_the_ros2_alias_resolves_and_another_provider_does_not(db: AsyncSession) -> None:
    world = await _trm_world(db)
    camera = await world.entity("Camera", attrs=_trm_alias("/camera/image_raw"))
    await world.entity("Lidar", attrs=_trm_alias(SCAN, provider="gazebo"))
    found = await _trm_resolve(world, "/camera/image_raw", SCAN)
    assert found == {"/camera/image_raw": camera.id}


async def test_ref_aliases_are_not_read(db: AsyncSession) -> None:
    world = await _trm_world(db)
    await world.entity("Shared servo", attrs={"ref_aliases": [JOINT]})
    assert await _trm_resolve(world, JOINT) == {}


@pytest.mark.parametrize("kind", ["physical_robot", ROS_TOPIC])
async def test_a_non_part_kind_never_resolves(db: AsyncSession, kind: str) -> None:
    world = await _trm_world(db)
    await world.entity(JOINT, kind=kind, external_ref=JOINT, attrs=_trm_alias(JOINT))
    assert await _trm_resolve(world, JOINT) == {}


async def test_a_soft_deleted_part_does_not_resolve(db: AsyncSession) -> None:
    world = await _trm_world(db)
    await world.entity("Gone", external_ref=JOINT, deleted_at=datetime.now(UTC))
    assert await _trm_resolve(world, JOINT) == {}


# ── R2 ambiguity and the robot scope ─────────────────────────────────────────────────────────


async def test_two_parts_answering_one_device_leave_it_raw(db: AsyncSession) -> None:
    world = await _trm_world(db)
    await world.entity("Elbow A", external_ref=JOINT)
    await world.entity("Elbow B", attrs=_trm_alias(JOINT))
    assert await _trm_resolve(world, JOINT) == {}


async def test_one_part_two_devices_keeps_the_first_in_channel_order(db: AsyncSession) -> None:
    world = await _trm_world(db)
    part = await world.entity("Elbow", external_ref=JOINT, attrs=_trm_alias("/elbow/state"))
    assert await _trm_resolve(world, "/elbow/state", JOINT) == {"/elbow/state": part.id}
    assert await _trm_resolve(world, JOINT, "/elbow/state") == {JOINT: part.id}


async def test_with_a_run_robot_another_robots_part_is_no_match(db: AsyncSession) -> None:
    world = await _trm_world(db)
    ours = await world.entity("Our elbow", external_ref=JOINT)
    theirs = await world.entity("Their elbow", external_ref=JOINT)
    lone = await world.entity("Lone lidar", external_ref=SCAN)
    robot = await world.robot("Arm", ours)
    await world.robot("Other arm", theirs)
    assert await _trm_resolve(world, JOINT, SCAN, robot_id=robot.id) == {JOINT: ours.id}
    assert await _trm_resolve(world, JOINT, SCAN) == {SCAN: lone.id}


# ── R3 candidates ────────────────────────────────────────────────────────────────────────────


async def _trm_telemetry(world: _TrmWorld, part: GraphEntity, channel: str) -> None:
    await put_entity_config(
        world.db,
        world.pid,
        part,
        EntityHardwareConfig(
            entity_id=part.id,
            component=PartConfig(telemetry=[TelemetryChannel(name=channel)]),
            provenance={"component": ProvenanceRecord(by=FieldProvenance.USER)},
        ),
        expected_version=0,
        created_by=world.user.id,
    )


async def test_candidates_by_normalised_name_and_by_telemetry_prefix(db: AsyncSession) -> None:
    world = await _trm_world(db)
    named = await world.entity("Elbow")
    declared = await world.entity("Servo 3")
    await world.entity("Elbow servo")
    await world.entity("Elbow", kind="physical_robot")
    await _trm_telemetry(world, declared, "elbow.position")
    found = await channel_candidates(world.db, world.pid, [_trm_channel(JOINT)], robot_id=None)
    assert found == {JOINT: [named.id, declared.id]}


async def test_candidates_are_at_most_three_by_name(db: AsyncSession) -> None:
    world = await _trm_world(db)
    rows = [await world.entity(name) for name in ("elbow---", "Elbow-", "Elbow", "Elbow--")]
    found = await channel_candidates(world.db, world.pid, [_trm_channel(JOINT)], robot_id=None)
    assert found == {JOINT: [rows[2].id, rows[1].id, rows[3].id]}
    one = await channel_candidates(
        world.db, world.pid, [_trm_channel(JOINT)], robot_id=None, limit=1
    )
    assert one == {JOINT: [rows[2].id]}


async def test_no_candidates_for_a_mapped_channel(db: AsyncSession) -> None:
    world = await _trm_world(db)
    part = await world.entity("Elbow")
    channels = [_trm_channel(JOINT, part_id=part.id), _trm_channel("/joint_states/wrist")]
    assert await channel_candidates(world.db, world.pid, channels, robot_id=None) == {}


async def test_candidates_narrow_to_the_hint_robot(db: AsyncSession) -> None:
    world = await _trm_world(db)
    ours = await world.entity("Elbow")
    theirs = await world.entity("elbow")
    robot = await world.robot("Arm", ours)
    await world.robot("Other arm", theirs)
    found = await channel_candidates(world.db, world.pid, [_trm_channel(JOINT)], robot_id=robot.id)
    assert found == {JOINT: [ours.id]}


# ── R4 the survey hint ───────────────────────────────────────────────────────────────────────

_TRM_TOPICS = {SCAN: SCAN_TYPE, IMU: IMU_TYPE, CMD: CMD_TYPE}


async def test_the_hint_is_the_robot_with_the_most_matching_topics(db: AsyncSession) -> None:
    world = await _trm_world(db)
    one, two = await world.robot("One"), await world.robot("Two")
    await world.topic(one, SCAN, SCAN_TYPE)
    await world.topic(one, IMU, IMU_TYPE)
    await world.topic(two, SCAN, SCAN_TYPE)
    await world.topic(two, "/odom", "nav_msgs/msg/Odometry")
    assert await survey_robot_hint(world.db, world.pid, _TRM_TOPICS) == (one.id, 2)


async def test_a_tie_or_no_overlap_gives_no_hint(db: AsyncSession) -> None:
    world = await _trm_world(db)
    assert await survey_robot_hint(world.db, world.pid, _TRM_TOPICS) == (None, 0)
    one, two = await world.robot("One"), await world.robot("Two")
    await world.topic(one, SCAN, SCAN_TYPE)
    await world.topic(two, IMU, IMU_TYPE)
    assert await survey_robot_hint(world.db, world.pid, _TRM_TOPICS) == (None, 0)
    assert await survey_robot_hint(world.db, world.pid, {"/odom": "x/msg/Y"}) == (None, 0)
    assert await survey_robot_hint(world.db, world.pid, {}) == (None, 0)


async def test_a_type_mismatch_does_not_count_and_no_type_does(db: AsyncSession) -> None:
    world = await _trm_world(db)
    one, two = await world.robot("One"), await world.robot("Two")
    await world.topic(one, SCAN, "sensor_msgs/msg/PointCloud2")
    await world.topic(one, IMU, IMU_TYPE)
    await world.topic(two, SCAN, None)
    await world.topic(two, CMD, CMD_TYPE)
    assert await survey_robot_hint(world.db, world.pid, _TRM_TOPICS) == (two.id, 2)


async def test_a_released_computers_rows_and_foreign_rows_do_not_count(db: AsyncSession) -> None:
    world = await _trm_world(db)
    one, two = await world.robot("One"), await world.robot("Two")
    await world.topic(one, SCAN, SCAN_TYPE)
    await world.topic(two, SCAN, SCAN_TYPE)
    await world.topic(two, IMU, IMU_TYPE, deleted_at=datetime.now(UTC))
    await world.entity(
        CMD,
        kind=ROS_TOPIC,
        attrs={"managed_by": "someone_else", "robot_id": str(two.id), "type": CMD_TYPE},
    )
    assert await survey_robot_hint(world.db, world.pid, _TRM_TOPICS) == (None, 0)


# ── R5 map_target ────────────────────────────────────────────────────────────────────────────


async def _trm_refused(world: _TrmWorld, part_id: uuid.UUID, run_robot: uuid.UUID | None) -> None:
    with pytest.raises(APIError) as caught:
        await map_target(world.db, world.pid, run_robot=run_robot, part_id=part_id)
    error = caught.value
    assert (error.status_code, error.code, error.message) == (404, "not_found", "Part not found")


async def test_map_target_takes_a_manual_part_of_the_run_robot(db: AsyncSession) -> None:
    world = await _trm_world(db)
    part = await world.entity("Elbow")
    robot = await world.robot("Arm", part)
    for run_robot in (None, robot.id):
        found = await map_target(world.db, world.pid, run_robot=run_robot, part_id=part.id)
        assert found.id == part.id


async def test_map_target_refuses_everything_else_with_one_404(db: AsyncSession) -> None:
    world = await _trm_world(db)
    source = Source(
        project_id=world.pid, team_id=world.project.team_id, type=SourceType.GITHUB, name="cad"
    )
    db.add(source)
    await db.flush()
    connector = await world.entity("Bracket", origin="connector", source_id=source.id)
    stray = await world.entity("Stray", origin="connector")
    theirs = await world.entity("Their elbow")
    ours = await world.entity("Our elbow")
    robot = await world.robot("Arm", ours)
    await world.robot("Other arm", theirs)
    gone = await world.entity("Gone", deleted_at=datetime.now(UTC))
    for part_id in (connector.id, stray.id, robot.id, gone.id, uuid.uuid4()):
        await _trm_refused(world, part_id, None)
    await _trm_refused(world, theirs.id, robot.id)
