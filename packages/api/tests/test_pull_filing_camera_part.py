"""SOLUSDEV-330 P10 (record defect 6, the camera): the robot copy's camera lands on its part.

The live link keys a camera part's image topic by the part's `external_ref` (`link_offer`: an
image channel's device key is the part's ref); the robot's own recording names the video channel
by its topic, which the part answers by its `ros2` alias. Filed as is, the copy's camera row
names a device no run part has, so the timeline shows no camera. The merge files that row under
the run part's device id; a topic no part of the run answers stays as recorded.

The robot is untrusted (M1): the map is the run's own parts' aliases, read in one query; only
camera rows are considered, at most `MAX_CAMERAS` of them in name order; the target is a run part
its robot held that the recorder sees; one part takes one row of the copy."""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import os
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

from livebench.stream.robot import recorder as robot_recorder
from livebench.stream.robot import ros_reader
from solus_api.graph.read_scope import visibility_attrs
from solus_api.livebench.robot_link.pull_client import PulledSegment
from solus_api.livebench.runs.models import PartEvidence
from solus_api.models import Domain, GraphEdge, GraphEntity
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_import_filing import _TifStore
from test_pull_filing import (
    T0,
    Confirms,
    World,
    tpf_filing,
    tpf_project,
    tpf_robot,
    tpf_run,
    tpf_video_segment,
)

_TPC_TOPIC, _TPC_REF = "/cam/image/compressed", "usb:CAM-0001"
_TPC_SECOND = "/cam2/image/compressed"  # after `_TPC_TOPIC` in name order


def _tpc_entity(project_id: uuid.UUID, kind: str, name: str, **fields: Any) -> GraphEntity:
    return GraphEntity(project_id=project_id, domain=Domain.PROJECT, kind=kind, origin="manual",
                       name=name, **fields)  # fmt: skip


def _tpc_holds(project_id: uuid.UUID, robot: GraphEntity, part: GraphEntity) -> GraphEdge:
    return GraphEdge(
        project_id=project_id, src_id=robot.id, dst_id=part.id, relation_type="contains",
        domain_pair="project<->project", origin="manual", created_at=T0 - timedelta(days=1),
    )  # fmt: skip


async def _tpc_world(
    db: AsyncSession, engine: AsyncEngine, tmp_path: Path, *aliases: str,
    hidden: bool = False, another_robot: bool = False, device: str = _TPC_REF,
) -> World:  # fmt: skip
    """A run of a robot whose camera part answers `aliases`; `hidden`: the camera is kept out of
    the graph by someone else; `another_robot`: another robot holds the camera; `device`: the
    device id the run keys the camera by."""
    project_id, user_id = await tpf_project(db)
    robot, other = (_tpc_entity(project_id, "physical_robot", n) for n in ("Robot", "Other"))
    attrs: dict[str, Any] = {"sim_aliases": [{"provider": "ros2", "device_id": a} for a in aliases]}
    if hidden:
        attrs |= visibility_attrs(in_graph=False, onboarded_by=uuid.uuid4())
    camera = _tpc_entity(project_id, "part", "Camera", external_ref=_TPC_REF, attrs=attrs)
    db.add_all([robot, other, camera])
    await db.flush()
    db.add(_tpc_holds(project_id, other if another_robot else robot, camera))
    await db.commit()
    maker = async_sessionmaker(engine, expire_on_commit=False)
    store = _TifStore(tmp_path / "artifacts")
    parts = [PartEvidence(entity_id=camera.id, name="Camera", device_id=device)]
    run_id = await tpf_run(maker, store, project_id, user_id, parts, {}, robot_id=robot.id)
    spool = tmp_path / "spool"
    spool.mkdir(mode=0o700)
    return World(maker, store, project_id, user_id, run_id, uuid.uuid4(), spool)


def _tpc_segment(path: Path, topics: tuple[str, ...]) -> PulledSegment:
    """One robot segment holding the same camera units on each of `topics`."""
    units = json.loads((Path(__file__).parent / "fixtures/looks/camera_units.json").read_text())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    segment = robot_recorder.RobotMcapSegment(fd, 0.0)
    start_us = int(T0.timestamp() * 1_000_000)
    for n, unit in enumerate(units["units"]):
        at_us = start_us + n * 66_667
        payload = base64.b64decode(unit["payload_b64"])
        packed = ros_reader.pack_compressed_image(at_us, "h264", payload)
        for topic in topics:
            schema, encoding = robot_recorder.VIDEO_SCHEMA, ros_reader.MESSAGE_ENCODING
            assert segment.add(schema, topic, encoding, at_us * 1000, packed)
    segment.close()
    os.close(fd)
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    return PulledSegment(uuid.uuid4(), path.name, path, len(data), digest, 0)


async def _tpc_devices(world: World, pulled: PulledSegment) -> list[str]:
    pulled = dataclasses.replace(pulled, run_id=world.run_id)
    await tpf_filing(world).file(world.target(), pulled, Confirms(world)(), tpf_robot(world))
    return sorted(row.device_id for row in (await world.manifest()).sensors)


async def _tpc_camera_device(world: World, tmp_path: Path) -> str:
    (device,) = await _tpc_devices(world, tpf_video_segment(tmp_path / "000000.mcap", _TPC_TOPIC))
    return device


async def test_the_copy_s_camera_row_lands_on_the_run_s_camera_part(
    db: AsyncSession, engine: AsyncEngine, tmp_path: Path
) -> None:
    world = await _tpc_world(db, engine, tmp_path, _TPC_TOPIC)
    assert await _tpc_camera_device(world, tmp_path) == _TPC_REF


async def test_a_camera_topic_no_run_part_answers_stays_as_recorded(
    db: AsyncSession, engine: AsyncEngine, tmp_path: Path
) -> None:
    world = await _tpc_world(db, engine, tmp_path, "/another/topic")
    assert await _tpc_camera_device(world, tmp_path) == _TPC_TOPIC


async def test_a_topic_of_a_run_part_another_robot_holds_stays_raw(
    db: AsyncSession, engine: AsyncEngine, tmp_path: Path
) -> None:
    world = await _tpc_world(db, engine, tmp_path, _TPC_TOPIC, another_robot=True)
    assert await _tpc_camera_device(world, tmp_path) == _TPC_TOPIC


async def test_a_topic_of_a_part_hidden_from_the_recorder_stays_raw(
    db: AsyncSession, engine: AsyncEngine, tmp_path: Path
) -> None:
    world = await _tpc_world(db, engine, tmp_path, _TPC_TOPIC, hidden=True)
    assert await _tpc_camera_device(world, tmp_path) == _TPC_TOPIC


async def test_two_topics_of_one_part_rename_the_first_in_name_order_only(
    db: AsyncSession, engine: AsyncEngine, tmp_path: Path
) -> None:
    world = await _tpc_world(db, engine, tmp_path, _TPC_SECOND, _TPC_TOPIC)
    pulled = _tpc_segment(tmp_path / "000000.mcap", (_TPC_SECOND, _TPC_TOPIC))
    assert await _tpc_devices(world, pulled) == sorted([_TPC_REF, _TPC_SECOND])


async def test_a_row_keyed_by_the_part_keeps_a_topic_to_it_raw(
    db: AsyncSession, engine: AsyncEngine, tmp_path: Path
) -> None:
    keyed = "/cam/keyed/image"
    world = await _tpc_world(db, engine, tmp_path, _TPC_TOPIC, device=keyed)
    pulled = _tpc_segment(tmp_path / "000000.mcap", (keyed, _TPC_TOPIC))
    assert await _tpc_devices(world, pulled) == sorted([keyed, _TPC_TOPIC])


async def test_camera_rows_past_the_cap_stay_as_recorded(
    db: AsyncSession, engine: AsyncEngine, tmp_path: Path
) -> None:
    """`MAX_CAMERAS` (4) camera rows are considered, in name order; the fifth stays raw."""
    world = await _tpc_world(db, engine, tmp_path, "/z/image")
    junk = tuple(f"/a{n}/image" for n in range(4))
    pulled = _tpc_segment(tmp_path / "000000.mcap", (*junk, "/z/image"))
    assert await _tpc_devices(world, pulled) == sorted([*junk, "/z/image"])
