"""SOLUSDEV-330 P10-13: what the laptop asks a robot computer for (P10 spec 1.9, 1.7).

Mapped topics first (by `external_ref`, by the `ros2` alias, per joint), then unmapped numeric
topics in name order while the session's room and `MAX_TOPICS` last; images only for a mapped
camera part, `/dev/video<N>` only for a camera part whose identity names it, scans and clouds
only for a mapped lidar part; the library's channel only when the card named a port; the
agreed load within the link's bounds; the ROS settings from the project and the workspace from
the card only; the landing set is every live part the session robot holds, hidden ones too
(ingest resolves them), in one capped statement; mapping reads only what the session's owner
may see (decision 17).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from pydantic import ValidationError
from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.hardware.config import (
    BrainIdentity,
    EntityHardwareConfig,
    FieldProvenance,
    PartConfig,
    PortableTransportBinding,
    ProvenanceRecord,
    TelemetryChannel,
    TransportKind,
)
from solus_api.hardware.store import put_entity_config
from solus_api.livebench.recordings.import_types import POINTS_MAX_HZ, SCAN_MAX_HZ
from solus_api.livebench.robot_link import link_offer
from solus_api.livebench.robot_link.link_offer import (
    OFFER_NUMBERS_HZ,
    OfferInputs,
    OfferPlan,
    OfferSettings,
    choose_channels,
    decode_asks,
    offer_line,
    offer_settings,
    plan_offer,
    read_offer_settings,
)
from solus_api.livebench.robot_link.link_types import (
    LINK_AGREED_BYTES,
    LINK_AGREED_DATAGRAMS,
    MAX_CAMERAS,
    MAX_TOPICS,
    PAYLOAD_MAX,
    UNIT_MAX_BYTES,
    StreamerHello,
    StreamerOffered,
    WantCamera,
    WantImage,
    WantTopic,
)
from solus_api.models import Domain, GraphEdge, GraphEntity, Project, Team, User, utcnow
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

BRAIN = "ssh:" + "A" * 43
JOINTS, JOINT = "/arm/joints", "/arm/joints/elbow"
_TLO_PROV = {"component": ProvenanceRecord(by=FieldProvenance.USER)}


def _tlo_user() -> User:
    return User(supabase_user_id=str(uuid.uuid4()), email=f"{uuid.uuid4()}@example.test")


class _Tlo:
    """Alice's project; Bob is her teammate."""

    def __init__(self, db: AsyncSession, project: Project, alice: User, bob: User) -> None:
        self.db, self.project, self.alice, self.bob = db, project, alice, bob
        self.pid = project.id

    async def part(
        self, name: str, *, ref: str | None = None, alias: str | None = None, **attrs: Any
    ) -> GraphEntity:
        if alias is not None:
            attrs["sim_aliases"] = [{"provider": "ros2", "device_id": alias}]
        row = GraphEntity(
            project_id=self.pid, domain=Domain.PROJECT, kind="part", origin="manual", name=name,
            external_ref=ref, attrs=attrs,
        )  # fmt: skip
        self.db.add(row)
        await self.db.flush()
        return row

    async def config(
        self, part: GraphEntity, display: str = "plot", binding: str | None = None
    ) -> None:
        identity = []
        if binding is not None:
            bound = PortableTransportBinding(kind=TransportKind.USB_VIDEO, binding=binding)
            identity = [BrainIdentity(binding=bound)]
        prov = {**_TLO_PROV, **({"identity": _TLO_PROV["component"]} if identity else {})}
        channel = TelemetryChannel(name="frame", display=display)  # type: ignore[arg-type]
        config = EntityHardwareConfig(
            entity_id=part.id, component=PartConfig(telemetry=[channel]), identity=identity,
            provenance=prov,
        )  # fmt: skip
        await put_entity_config(
            self.db, self.pid, part, config, expected_version=0, created_by=self.alice.id
        )

    async def robot(self, name: str, *parts: GraphEntity, **attrs: Any) -> GraphEntity:
        robot = GraphEntity(
            project_id=self.pid, domain=Domain.PROJECT, kind="physical_robot", origin="manual",
            name=name, attrs=attrs,
        )  # fmt: skip
        self.db.add(robot)
        await self.db.flush()
        for part in parts:
            self.db.add(
                GraphEdge(
                    project_id=self.pid,
                    src_id=robot.id,
                    dst_id=part.id,
                    relation_type="contains",
                    domain_pair="project<->project",
                    origin="manual",
                )  # fmt: skip
            )
        await self.db.flush()
        return robot

    @contextmanager
    def as_(self, user: User) -> Iterator[None]:
        with bind_scope(GraphReadScope(self.pid, viewer_id=user.id)):
            yield

    async def plan(
        self, robot: GraphEntity, topics: list[str], *, room: int = 64, **changes: Any
    ) -> OfferPlan:
        inputs = OfferInputs(
            project_id=self.pid, robot_id=robot.id, brain_ref=BRAIN, room=room,
            taken=frozenset(changes.pop("taken", ())),
        )  # fmt: skip
        with self.as_(changes.pop("viewer", self.alice)):
            return await plan_offer(self.db, inputs, _tlo_hello(**changes), _tlo_offered(topics))


async def _tlo_world(db: AsyncSession) -> _Tlo:
    alice, bob, team = _tlo_user(), _tlo_user(), Team(name="Link offer")
    db.add_all([alice, bob, team])
    await db.flush()
    project = Project(team_id=team.id, name="Link offer", created_by=alice.id)
    db.add(project)
    await db.flush()
    return _Tlo(db, project, alice, bob)


def _tlo_hello(**changes: Any) -> StreamerHello:
    body: dict[str, Any] = {
        "v": 1, "sha": "5e" * 32, "mode": "link", "py": (3, 10, 12), "time_ns": 1, "mono_ns": 1,
        "cipher": "chacha20poly1305", "distros": ["jazzy"],
        "encoders": {"h264": "x264", "vp8": True, "jpeg": True}, "cams": [], "can": [],
        "disk_free": 1, "rec_used": 0, "leftovers": [],
    }  # fmt: skip
    return StreamerHello.model_validate({**body, **changes}, strict=False)


def _tlo_offered(topics: list[str]) -> StreamerOffered:
    listed = [{"topic": t, "type": "demo_msgs/msg/Reading", "pubs": 1} for t in topics]
    return StreamerOffered.model_validate(
        {"op": "offered", "topics": listed, "refused": [], "workspace_used": False}
    )


def _tlo_all(plan: OfferPlan, **refused: str) -> dict[int, str | None]:
    """Every decode ask accepted but the topics named (by their name without the slash)."""
    return {a.c: refused.get(a.topic.strip("/").replace("/", "_")) for a in decode_asks(plan)}


def _tlo_wanted(plan: OfferPlan, **kw: Any) -> list[tuple[str, str]]:
    choice = choose_channels(plan, _tlo_all(plan), **kw)
    return [(w.topic, w.kind) for w in choice.ask.want]


async def test_mapped_topics_come_first_then_unmapped_numerics_in_name_order(
    db: AsyncSession,
) -> None:
    w = await _tlo_world(db)
    imu, odom = await w.part("Imu", ref="/imu"), await w.part("Odom", alias="/odom")
    elbow = await w.part("Elbow", ref=JOINT)
    robot = await w.robot("Arm", imu, odom, elbow)
    topics = ["/zeta", "/alpha", "/odom", JOINTS, "/beta", "/imu"]
    plan = await w.plan(robot, topics, room=2)
    choice = choose_channels(plan, _tlo_all(plan))
    assert [(x.topic, x.kind) for x in choice.ask.want] == [
        (JOINTS, "numbers"), ("/imu", "numbers"), ("/odom", "numbers"),
        ("/alpha", "numbers"), ("/beta", "numbers"),
    ]  # fmt: skip
    assert all(x.rate_hz == OFFER_NUMBERS_HZ for x in choice.ask.want)
    parts = {ch.topic: ch.part_id for ch in choice.channels.values()}
    assert parts[JOINTS] == elbow.id and parts["/odom"] == odom.id and parts["/alpha"] is None
    assert ("/zeta", "no_room") in choice.notes
    assert {("/alpha", "unmapped"), ("/beta", "unmapped"), ("/zeta", "unmapped")} <= set(
        choice.notes
    )
    assert ("/imu", "unmapped") not in choice.notes


async def test_max_topics_holds_and_each_channel_is_unique(db: AsyncSession) -> None:
    w = await _tlo_world(db)
    robot = await w.robot("Arm")
    plan = await w.plan(robot, [f"/t{i:02d}" for i in range(40)])
    choice = choose_channels(plan, _tlo_all(plan))
    assert len(choice.ask.want) == MAX_TOPICS
    assert [x.topic for x in choice.ask.want] == [f"/t{i:02d}" for i in range(MAX_TOPICS)]
    assert ("/t39", "no_room") in choice.notes
    assert len({x.c for x in choice.ask.want}) == MAX_TOPICS == len(choice.receive)


async def test_a_topic_the_decoder_refuses_or_with_no_definition_is_not_asked(
    db: AsyncSession,
) -> None:
    w = await _tlo_world(db)
    robot = await w.robot("Arm")
    plan = await w.plan(robot, ["/a", "/b", "/c"])
    choice = choose_channels(plan, _tlo_all(plan, a="no_definition", b="view"))
    assert [x.topic for x in choice.ask.want] == ["/c"]
    assert {("/a", "no_definition"), ("/b", "view")} <= set(choice.notes)


async def test_images_only_for_a_mapped_camera_part(db: AsyncSession) -> None:
    w = await _tlo_world(db)
    cam = await w.part("Cam", ref="/cam/image")
    await w.config(cam, "video")
    robot = await w.robot("Arm", cam)
    plan = await w.plan(robot, ["/cam/image", "/other/image"])
    assert [a.topic for a in decode_asks(plan)] == ["/other/image"]  # an image is never decoded
    choice = choose_channels(plan, _tlo_all(plan, other_image="view"))
    assert [(i.topic, i.width, i.height) for i in choice.ask.images] == [("/cam/image", 1280, 720)]
    assert choice.ask.want == () and ("/other/image", "unmapped") in choice.notes
    (channel,) = choice.channels.values()
    assert (channel.payload, channel.stream, channel.device_key) == ("video", "video", "/cam/image")


async def test_a_camera_device_only_for_a_camera_part_whose_identity_names_it(
    db: AsyncSession,
) -> None:
    w = await _tlo_world(db)
    ours, plain = await w.part("Cam", ref="cam-front"), await w.part("Plain", ref="p")
    await w.config(ours, "video", binding="video0")
    await w.config(plain, "video", binding="SERIAL123")
    theirs = await w.part("Their cam", ref="cam-other")
    await w.config(theirs, "video", binding="video2")
    robot = await w.robot("Arm", ours, plain)
    await w.robot("Other", theirs)
    plan = await w.plan(robot, [], cams=["/dev/video0", "/dev/video2", "/dev/video4"])
    choice = choose_channels(plan, {})
    assert [c.dev for c in choice.ask.cams] == ["/dev/video0"]
    channel = choice.channels[choice.ask.cams[0].c]
    assert (channel.part_id, channel.device_key, channel.stream) == (ours.id, "cam-front", "video")


async def test_scans_and_clouds_only_for_a_mapped_lidar_part_at_p6_rates(db: AsyncSession) -> None:
    w = await _tlo_world(db)
    scan, cloud = await w.part("Lidar", ref="/scan"), await w.part("Depth", alias="/cloud")
    await w.config(scan, "scan")
    await w.config(cloud, "points")
    robot = await w.robot("Arm", scan, cloud)
    plan = await w.plan(robot, ["/scan", "/cloud", "/scan_rear"])
    views = {a.topic: a.view for a in decode_asks(plan)}
    assert views == {"/scan": "scan", "/cloud": "points", "/scan_rear": "numbers"}
    choice = choose_channels(plan, _tlo_all(plan))
    wanted = {x.topic: (x.kind, x.rate_hz) for x in choice.ask.want}
    assert wanted == {
        "/cloud": ("points", POINTS_MAX_HZ), "/scan": ("scan", SCAN_MAX_HZ),
        "/scan_rear": ("numbers", OFFER_NUMBERS_HZ),
    }  # fmt: skip
    streams = {ch.topic: ch.stream for ch in choice.channels.values()}
    assert streams == {"/cloud": "points", "/scan": "scan", "/scan_rear": None}
    assert ("/scan_rear", "unmapped") in choice.notes
    none_left = choose_channels(await w.plan(robot, ["/scan_rear"], room=0), {0: None})
    assert none_left.ask.want == ()


async def test_each_topic_and_video_channel_is_budgeted_in_its_agreed_bytes_and_messages(
    db: AsyncSession,
) -> None:
    w = await _tlo_world(db)
    scan, cloud = await w.part("Lidar", ref="/scan"), await w.part("Depth", alias="/cloud")
    await w.config(scan, "scan")
    await w.config(cloud, "points")
    cam = await w.part("Cam", ref="cam-front")
    await w.config(cam, "video", binding="video0")
    robot = await w.robot("Arm", scan, cloud, cam)
    plan = await w.plan(robot, ["/scan", "/cloud", "/scan_rear"], cams=["/dev/video0"])
    choice = choose_channels(plan, _tlo_all(plan))

    budgets = {
        choice.channels[c].topic or "camera": (r.kind, r.bytes_per_s, r.units_per_s)
        for c, r in choice.receive.items()
    }
    unit_bytes, hz = link_offer._LO_UNIT_BYTES, OFFER_NUMBERS_HZ
    assert budgets == {
        "/scan": ("ros", SCAN_MAX_HZ * unit_bytes["scan"], SCAN_MAX_HZ),
        "/cloud": ("ros", POINTS_MAX_HZ * unit_bytes["points"], POINTS_MAX_HZ),
        "/scan_rear": ("ros", hz * unit_bytes["numbers"], hz),
        "camera": ("video", link_offer._LO_VIDEO_BYTES, link_offer._LO_VIDEO_UNITS),
    }


async def test_only_a_scan_or_a_cloud_channel_may_carry_packed_units_up_to_its_kinds_bound(
    db: AsyncSession,
) -> None:
    """Finding r3-0: a numbers topic, a video, the library line and CAN are never inflated."""
    w = await _tlo_world(db)
    scan, cloud = await w.part("Lidar", ref="/scan"), await w.part("Depth", alias="/cloud")
    await w.config(scan, "scan")
    await w.config(cloud, "points")
    cam = await w.part("Cam", ref="cam-front")
    await w.config(cam, "video", binding="video0")
    robot = await w.robot("Arm", scan, cloud, cam)
    plan = await w.plan(robot, ["/scan", "/cloud", "/rear"], cams=["/dev/video0"], can=["can0"])
    choice = choose_channels(plan, _tlo_all(plan), lib_port=5005, can_ifaces=["can0"])
    packed = {
        choice.channels[c].topic or choice.channels[c].payload: r.packed_max
        for c, r in choice.receive.items()
    }
    unit_bytes = link_offer._LO_UNIT_BYTES
    assert packed == {
        "/scan": unit_bytes["scan"], "/cloud": unit_bytes["points"], "/rear": None,
        "video": None, "line": None, "can": None,
    }  # fmt: skip


async def test_every_channel_carries_its_agreed_units_and_bytes_to_the_robot(
    db: AsyncSession,
) -> None:
    """K34 (a): the robot is told each budget the laptop judges it by; datagrams follow."""
    w = await _tlo_world(db)
    scan, cloud = await w.part("Lidar", ref="/scan"), await w.part("Depth", alias="/cloud")
    await w.config(scan, "scan")
    await w.config(cloud, "points")
    cam, eye = await w.part("Cam", ref="cam-front"), await w.part("Eye", ref="/eye/image")
    await w.config(cam, "video", binding="video0")
    await w.config(eye, "video")
    robot = await w.robot("Arm", scan, cloud, cam, eye)
    topics = ["/scan", "/cloud", "/eye/image", "/rear"]
    plan = await w.plan(robot, topics, cams=["/dev/video0"])
    choice = choose_channels(plan, _tlo_all(plan))
    asks: list[WantTopic | WantCamera | WantImage] = [
        *choice.ask.want, *choice.ask.cams, *choice.ask.images
    ]  # fmt: skip
    assert len(asks) == 5
    for ask in asks:
        spec = choice.receive[ask.c]
        assert (ask.units_per_s, ask.bytes_per_s) == (spec.units_per_s, spec.bytes_per_s)
        assert ask.bytes_per_s is not None and ask.units_per_s is not None
        assert spec.datagrams_per_s == ask.units_per_s + -(-ask.bytes_per_s // PAYLOAD_MAX)
        line = json.loads(ask.model_dump_json())
        assert (line["units_per_s"], line["bytes_per_s"]) == (ask.units_per_s, ask.bytes_per_s)


async def test_a_scan_and_a_cloud_are_budgeted_at_what_a_robot_really_sends(
    db: AsyncSession,
) -> None:
    w = await _tlo_world(db)
    scan, cloud = await w.part("Lidar", ref="/scan"), await w.part("Depth", alias="/cloud")
    await w.config(scan, "scan")
    await w.config(cloud, "points")
    robot = await w.robot("Arm", scan, cloud)
    choice = choose_channels(await w.plan(robot, ["/scan", "/cloud"]), {0: None, 1: None})
    budget = {w.topic: w.bytes_per_s or 0 for w in choice.ask.want}
    assert budget["/scan"] >= SCAN_MAX_HZ * 52_000  # a 52 KB scan at its rate fits
    assert budget["/cloud"] == POINTS_MAX_HZ * UNIT_MAX_BYTES  # a cloud may fill a whole unit


async def test_an_unmapped_laser_scan_or_point_cloud_is_not_offered_as_numbers(
    db: AsyncSession,
) -> None:
    w = await _tlo_world(db)
    robot = await w.robot("Arm")
    listed = [("/a_scan", "sensor_msgs/msg/LaserScan"), ("/b_cloud", "sensor_msgs/msg/PointCloud2"),
              ("/c_reading", "demo_msgs/msg/Reading")]  # fmt: skip
    offered = StreamerOffered.model_validate({
        "op": "offered", "topics": [{"topic": t, "type": k, "pubs": 1} for t, k in listed],
        "refused": [], "workspace_used": False,
    })  # fmt: skip
    inputs = OfferInputs(project_id=w.pid, robot_id=robot.id, brain_ref=BRAIN)
    with w.as_(w.alice):
        plan = await plan_offer(db, inputs, _tlo_hello(), offered)
    assert [t.topic for t in plan.topics] == ["/c_reading"]
    assert [a.topic for a in decode_asks(plan)] == ["/c_reading"]
    assert {("/a_scan", "unmapped"), ("/b_cloud", "unmapped")} <= set(plan.notes)


@pytest.mark.parametrize("field", ["units_per_s", "bytes_per_s"])
def test_an_agreed_budget_outside_its_bounds_is_refused(field: str) -> None:
    base = {"c": 1, "topic": "/a", "type": "a/b", "kind": "numbers", "rate_hz": 20}
    assert WantTopic.model_validate(base).bytes_per_s is None  # additive: absent is allowed
    most = LINK_AGREED_BYTES if field == "bytes_per_s" else LINK_AGREED_DATAGRAMS
    assert getattr(WantTopic.model_validate({**base, field: most}), field) == most
    for bad in (0, most + 1):
        with pytest.raises(ValidationError):
            WantTopic.model_validate({**base, field: bad})


async def test_the_library_channel_only_when_the_card_named_a_port(db: AsyncSession) -> None:
    w = await _tlo_world(db)
    plan = await w.plan(await w.robot("Arm"), [], can=["can0", "vcan1"])
    assert choose_channels(plan, {}).ask.lib is None
    choice = choose_channels(plan, {}, lib_port=5005, can_ifaces=["can0", "can9"])
    assert choice.ask.lib is not None and choice.ask.lib.port == 5005
    assert choice.channels[choice.ask.lib.c].payload == "line"
    assert [c.iface for c in choice.ask.can] == ["can0"]  # only an interface the robot has
    assert {ch.payload for ch in choice.channels.values()} == {"line", "can"}


async def test_the_agreed_load_stays_within_the_links_bounds(db: AsyncSession) -> None:
    w = await _tlo_world(db)
    cams = []
    for n in range(6):
        cam = await w.part(f"Cam {n}", ref=f"cam-{n}")
        await w.config(cam, "video", binding=f"video{n}")
        cams.append(cam)
    robot = await w.robot("Arm", *cams)
    devices = [f"/dev/video{n}" for n in range(6)]
    plan = await w.plan(
        robot, [f"/t{i:02d}" for i in range(40)], cams=devices, can=["can0", "can1"]
    )
    choice = choose_channels(plan, _tlo_all(plan), lib_port=5005, can_ifaces=["can0", "can1"])
    datagrams, size = choice.agreed
    assert 0 < datagrams <= LINK_AGREED_DATAGRAMS and 0 < size <= LINK_AGREED_BYTES
    assert len(choice.ask.cams) == MAX_CAMERAS and choice.ask.lib is not None
    assert len(choice.ask.want) < MAX_TOPICS  # the laptop asked for less
    assert any(word == "no_room" for _, word in choice.notes)


async def test_the_projects_ros_settings_are_sent_when_set_and_the_workspace_only_from_the_card(
    db: AsyncSession,
) -> None:
    w = await _tlo_world(db)
    w.project.settings = {"ros_domain_id": 7, "ros_middleware": "rmw_cyclonedds_cpp"}
    await db.flush()
    stored = {"ros_workspace": "/home/u/ws", "telemetry_port": 5005, "carrier": "udp"}
    team = w.project.team_id
    settings = await read_offer_settings(db, w.pid, team, stored)
    assert settings == OfferSettings(7, "rmw_cyclonedds_cpp", "/home/u/ws", 5005)
    line = offer_line(settings, _tlo_hello(distros=["humble", "jazzy"]))
    assert line is not None
    assert (line.ros.domain, line.ros.rmw, line.ros.workspace) == (
        7,
        "rmw_cyclonedds_cpp",
        "/home/u/ws",
    )
    assert line.ros.distro == "jazzy"
    assert await read_offer_settings(db, w.pid, uuid.uuid4(), None) == OfferSettings()
    unset = offer_line(offer_settings({}, None), _tlo_hello())
    assert unset is not None and (unset.ros.domain, unset.ros.rmw, unset.ros.workspace) == (
        None, None, None,
    )  # fmt: skip
    assert offer_settings({"ros_workspace": "/x"}, None).workspace is None
    assert offer_settings(None, {"ros_workspace": "/a b", "telemetry_port": 80}) == OfferSettings()
    assert offer_line(settings, _tlo_hello(distros=[])) is None


@contextmanager
def _tlo_statements(engine: AsyncEngine) -> Iterator[list[str]]:
    """Every SQL statement the engine runs inside the block."""
    seen: list[str] = []

    def note(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        seen.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", note)


async def _tlo_landing(w: _Tlo, engine: AsyncEngine, robot: GraphEntity) -> frozenset[uuid.UUID]:
    """The robot's landing set as Alice's session reads it, in exactly one statement."""
    with _tlo_statements(engine) as seen, w.as_(w.alice):
        landing: frozenset[uuid.UUID] = await link_offer.landing_set(w.db, w.pid, robot.id)
    assert len(seen) == 1
    return landing


async def test_the_landing_set_is_each_robots_own_parts_only(
    db: AsyncSession, engine: AsyncEngine
) -> None:
    w = await _tlo_world(db)
    ours, theirs = await w.part("A imu", alias="/imu"), await w.part("B imu", alias="/imu")
    robot_a, robot_b = await w.robot("A", ours), await w.robot("B", theirs)
    assert await _tlo_landing(w, engine, robot_a) == {ours.id}
    assert await _tlo_landing(w, engine, robot_b) == {theirs.id}


async def test_the_landing_set_holds_a_part_hidden_from_the_caller(
    db: AsyncSession, engine: AsyncEngine
) -> None:
    w = await _tlo_world(db)
    flags = visibility_attrs(in_graph=False, onboarded_by=w.bob.id)
    ours, hidden = await w.part("A imu", ref="/imu"), await w.part("Elbow", ref=JOINT, **flags)
    robot = await w.robot("A", ours, hidden)
    assert await _tlo_landing(w, engine, robot) == {ours.id, hidden.id}


async def test_the_landing_set_leaves_out_deleted_non_part_and_other_project_rows(
    db: AsyncSession, engine: AsyncEngine
) -> None:
    w = await _tlo_world(db)
    ours, gone = await w.part("A imu", ref="/imu"), await w.part("Gone", ref="/gone")
    gone.deleted_at = utcnow()
    node = GraphEntity(
        project_id=w.pid, domain=Domain.PROJECT, kind="ros_node", origin="manual", name="Node"
    )
    other = Project(team_id=w.project.team_id, name="Elsewhere", created_by=w.alice.id)
    db.add_all([node, other])
    await db.flush()
    elsewhere = GraphEntity(
        project_id=other.id, domain=Domain.PROJECT, kind="part", origin="manual", name="Far"
    )
    db.add(elsewhere)
    await db.flush()
    robot = await w.robot("A", ours, gone, node, elsewhere)
    assert await _tlo_landing(w, engine, robot) == {ours.id}


async def test_the_landing_set_past_its_cap_keeps_the_lowest_ids(
    db: AsyncSession, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = await _tlo_world(db)
    parts = [await w.part(f"Joint {n}", ref=f"{JOINTS}/j{n}") for n in range(3)]
    robot = await w.robot("A", *parts)
    monkeypatch.setattr(link_offer, "OFFER_PARTS_MAX", 2)
    assert await _tlo_landing(w, engine, robot) == set(sorted(p.id for p in parts)[:2])


async def test_folds_name_the_brain_and_device_ids_are_p6s(db: AsyncSession) -> None:
    w = await _tlo_world(db)
    elbow = await w.part("Elbow", ref=JOINT)
    robot = await w.robot("Arm", elbow)
    plan = await w.plan(robot, [JOINTS, "/imu"])
    choice = choose_channels(plan, _tlo_all(plan), lib_port=5005)
    assert choice.folds == {JOINTS: BRAIN, JOINT: BRAIN, "/imu": BRAIN}
    assert choice.roots == (JOINTS, "/imu", "/solus/lib")


async def test_a_mapped_device_id_over_256_characters_is_not_asked(db: AsyncSession) -> None:
    w = await _tlo_world(db)
    long = await w.part("Long", ref=f"{JOINTS}/{'j' * 260}")
    robot = await w.robot("Arm", long)
    plan = await w.plan(robot, [JOINTS, "/imu"])
    choice = choose_channels(plan, _tlo_all(plan))
    assert [x.topic for x in choice.ask.want] == ["/imu"]
    assert (JOINTS, "name_too_long") in choice.notes


async def test_a_topic_another_brain_of_the_session_asked_for_is_taken(db: AsyncSession) -> None:
    w = await _tlo_world(db)
    plan = await w.plan(await w.robot("Arm"), ["/imu", "/odom"], taken={"/imu"})
    choice = choose_channels(plan, _tlo_all(plan))
    assert [x.topic for x in choice.ask.want] == ["/odom"]
    assert ("/imu", "taken") in choice.notes


async def test_mapping_reads_only_what_the_sessions_owner_may_see(db: AsyncSession) -> None:
    w = await _tlo_world(db)
    flags = visibility_attrs(in_graph=False, onboarded_by=w.bob.id)
    secret = await w.part("Bob's imu", ref="/imu", **flags)
    robot = await w.robot("Bob's arm", secret, **flags)
    seen_by_bob = choose_channels(p := await w.plan(robot, ["/imu"], viewer=w.bob), _tlo_all(p))
    assert seen_by_bob.channels[seen_by_bob.ask.want[0].c].part_id == secret.id
    seen_by_alice = choose_channels(p := await w.plan(robot, ["/imu"]), _tlo_all(p))
    assert seen_by_alice.channels[seen_by_alice.ask.want[0].c].part_id is None
    assert ("/imu", "unmapped") in seen_by_alice.notes


@pytest.mark.parametrize("port", [None, 1023, 65536, "5005", True])
def test_a_bad_telemetry_port_is_never_used(port: object) -> None:
    assert offer_settings(None, {"telemetry_port": port}).telemetry_port is None
