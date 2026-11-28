"""What the laptop asks a robot computer for (SOLUSDEV-330 P10-13; P10 spec 1.9 and 1.7).

`offer_line`: the project's ROS domain and middleware when set, the workspace only from the
install card's stored args. `plan_offer` maps each offered topic, under the session owner's bound
scope, to the session robot's parts (by `external_ref` or P6's `ros2` alias, per joint, confirmed
by P6's `resolve_channels`). `choose_channels` builds `open`: mapped topics, cameras, the library
and CAN, then unmapped numeric topics in name order while the room, `MAX_TOPICS` and the agreed
load last. `landing_set`: every live part the session robot holds, hidden ones included: the
only parts a link's packet may land on.
No topic is chosen by SOL or a config field; no ROS type is named; robot names are never logged.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ValidationError
from sqlalchemy import ColumnElement, Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.graph.read_scope import current_scope
from solus_api.graph.resolver import ALIASES
from solus_api.hardware.config import EntityHardwareConfig, TransportKind
from solus_api.hardware.store import PART_KINDS, config_of, configuration_entries
from solus_api.livebench.recordings.recording_mapping import ROS2_ALIAS_TAG, resolve_channels
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link.link_control import LinkAsk
from solus_api.livebench.robot_link.link_receive import ChannelPayload, ReceiveChannel
from solus_api.livebench.session_stream_types import StreamKind
from solus_api.models import GraphEdge, GraphEntity, Project
from solus_api.schemas import ProjectSettings
from solus_api.services.physical_robots import ownership_edge

logger = logging.getLogger(__name__)

OFFER_NUMBERS_HZ: Final = 20  # a numeric topic's asked rate (at most NUMBERS_MAX_HZ)
OFFER_VIDEO: Final = (1280, 720, 30)  # width, height, fps asked of a camera or image topic
OFFER_DEVICE_ID_MAX: Final = 256  # the bench lists a part's device keys up to this (6.A13)
OFFER_PARTS_MAX: Final = 4096  # the session robot's parts one plan reads
LIB_ROOT: Final = "/solus/lib"  # the telemetry library's device ids are `/solus/lib/<id>`
TopicKind = Literal["numbers", "scan", "points", "image"]
_LO_DECODE_MAX: Final = 2 * lt.MAX_TOPICS  # unmapped topics put to the decoder at most
_LO_CAM_C, _LO_LIB_C, _LO_CAN_C = 600, 700, 710  # channel indexes; a topic's is its plan index
#: a unit's bytes as the robot sends it: a numbers message; a scan and a cloud zlib-packed (a
#: cloud may fill a whole unit); the agreed bytes are the agreed rate times these
_LO_UNIT_BYTES: Final[dict[str, int]] = {
    "numbers": 8192, "scan": 64 * 1024, "points": lt.UNIT_MAX_BYTES,
}  # fmt: skip
_LO_RATES: Final = {"numbers": OFFER_NUMBERS_HZ, "scan": lt.SCAN_MAX_HZ, "points": lt.POINTS_MAX_HZ}
_LO_VIDEO_BYTES: Final = 1024 * 1024  # one video stream's agreed bytes a second, stills included
_LO_VIDEO_UNITS: Final = 2 * OFFER_VIDEO[2] + lt.STILL_HZ
_LO_VIDEO_AGREED: Final = (_LO_VIDEO_UNITS, _LO_VIDEO_BYTES)  # units and bytes a second
#: the two lidar types, never offered as numbers when unmapped (a scan or cloud is not a number)
_LO_NOT_NUMBERS: Final = frozenset({"sensor_msgs/msg/LaserScan", "sensor_msgs/msg/PointCloud2"})
_LO_DISPLAYS: Final[tuple[tuple[str, TopicKind], ...]] = (
    ("video", "image"), ("scan", "scan"), ("points", "points"),
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class OfferSettings:
    """The project's ROS domain and middleware, and the card's workspace and library port."""

    domain: int | None = None
    rmw: lt.RmwWord | None = None
    workspace: str | None = None
    telemetry_port: int | None = None


@dataclass(frozen=True, slots=True)
class OfferInputs:
    """A session's facts: project, robot, the computer's ref, the room for unresolved device
    ids it has left, and the topics another brain of it already asked for."""

    project_id: UUID
    robot_id: UUID
    brain_ref: str
    room: int = 64
    taken: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class OfferTopic:
    topic: str
    type: str
    kind: TopicKind
    part_id: UUID | None = None
    device_key: str | None = None
    keys: tuple[str, ...] = ()  # the mapped device ids (the topic, or its joints)


@dataclass(frozen=True, slots=True)
class OfferCamera:
    dev: str
    part_id: UUID
    device_key: str


@dataclass(frozen=True, slots=True)
class OfferPlan:
    brain_ref: str
    room: int
    topics: tuple[OfferTopic, ...] = ()  # mapped in name order, then unmapped in name order
    cameras: tuple[OfferCamera, ...] = ()
    can: tuple[str, ...] = ()  # the interfaces the robot has
    notes: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class DecodeAsk:
    c: int
    topic: str
    type: str
    view: Literal["numbers", "scan", "points"]


@dataclass(frozen=True, slots=True)
class LinkChannel:
    """One channel of `open`: what its payload is and where its data lands."""

    c: int
    payload: ChannelPayload
    stream: StreamKind | None = None
    topic: str | None = None
    part_id: UUID | None = None
    device_key: str | None = None
    iface: str | None = None


@dataclass(frozen=True, slots=True)
class LinkChoice:
    ask: LinkAsk
    channels: Mapping[int, LinkChannel]
    receive: Mapping[int, ReceiveChannel]
    notes: tuple[tuple[str, str], ...]
    folds: Mapping[str, str]
    roots: tuple[str, ...]  # the asked topics, the library's root
    agreed: tuple[int, int]  # datagrams and bytes a second


@dataclass(frozen=True, slots=True)
class _LoPart:
    id: UUID
    ref: str | None
    keys: frozenset[str]
    displays: frozenset[str] = frozenset()
    cameras: frozenset[str] = frozenset()


def _lo_arg(model: type[BaseModel], body: dict[str, object], name: str) -> Any:
    """`body` through a strict line model of `link_types`; its `name`, or None when refused."""
    try:
        return getattr(model.model_validate(body), name)
    except ValidationError:
        return None


def offer_settings(project: object, stored: Mapping[str, object] | None) -> OfferSettings:
    """The project's stored settings (unset or invalid: the robot's own environment) and the
    install card's stored args (a workspace or port that fails its grammar is not used)."""
    try:
        ros = ProjectSettings.model_validate(project if isinstance(project, dict) else {})
    except ValidationError:
        ros = ProjectSettings()
    args = stored or {}
    ws = {"distro": "jazzy", "domain": None, "rmw": None, "workspace": args.get("ros_workspace")}
    port = _lo_arg(lt.WantLib, {"c": 0, "port": args.get("telemetry_port")}, "port")
    workspace = _lo_arg(lt.OfferRos, ws, "workspace")
    return OfferSettings(ros.ros_domain_id, ros.ros_middleware, workspace, port)


async def read_offer_settings(
    db: AsyncSession, project_id: UUID, team_id: UUID, stored: Mapping[str, object] | None
) -> OfferSettings:
    """`offer_settings` of the project read under its team (as `ros_live._ros_settings`)."""
    live = (Project.id == project_id, Project.team_id == team_id, Project.deleted_at.is_(None))
    return offer_settings(await db.scalar(select(Project.settings).where(*live)), stored)


def offer_line(settings: OfferSettings, hello: lt.StreamerHello) -> lt.LinkOffer | None:
    """The `offer`, on the newest distro the robot has; None when it has none."""
    if not hello.distros:
        return None
    distro = max(hello.distros, key=lt.DISTROS.index)
    s = settings
    return lt.LinkOffer(
        ros=lt.OfferRos(distro=distro, domain=s.domain, rmw=s.rmw, workspace=s.workspace)
    )


def _lo_owned(project_id: UUID, robot_id: UUID) -> Select[tuple[UUID]]:
    """The parts the robot holds (`hardware/runtime._owned_parts`' rule)."""
    return select(GraphEdge.dst_id).where(ownership_edge(project_id), GraphEdge.src_id == robot_id)


def _lo_under(key: str, topic: str) -> bool:
    """`key` is the topic's own device id or one of its joints' (`<topic>/<joint>`)."""
    return key == topic or key.startswith(topic + "/")


def _lo_live_parts(*clauses: ColumnElement[bool]) -> tuple[ColumnElement[bool], ...]:
    return (*clauses, GraphEntity.kind.in_(PART_KINDS), GraphEntity.deleted_at.is_(None))


def _lo_keys(ref: str | None, attrs: object) -> frozenset[str]:
    """A part's device ids: its `external_ref` and its `ros2` alias rows."""
    rows = attrs.get(ALIASES) if isinstance(attrs, dict) else None
    aliases = [r for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)]
    keys = {r["device_id"] for r in aliases if r.get("provider") == ROS2_ALIAS_TAG
            and isinstance(r.get("device_id"), str)}  # fmt: skip
    return frozenset(keys | ({ref} if ref else set()))


def _lo_config_facts(config: object) -> tuple[frozenset[str], frozenset[str]]:
    """A config's channel displays and its camera bindings."""
    if not isinstance(config, EntityHardwareConfig):
        return frozenset(), frozenset()
    component = config.component
    displays = frozenset(ch.display for ch in component.telemetry) if component else frozenset()
    bindings = [brain.binding for brain in config.identity]
    cams = frozenset(b.binding for b in bindings if b and b.kind is TransportKind.USB_VIDEO)
    return displays, cams


async def _lo_configs(
    db: AsyncSession, project_id: UUID, ids: list[UUID]
) -> dict[UUID, tuple[frozenset[str], frozenset[str]]]:
    try:
        entries = await configuration_entries(db, project_id, ids)
    except APIError:  # a conflicting config reads as none: its part maps as plain numbers
        logger.warning("robot link offer config conflict: project=%s", project_id)
        return {}
    pairs = [(e.configured_entity_id, e) for e in entries if e.configured_entity_id is not None]
    return {part_id: _lo_config_facts(config_of(entry)) for part_id, entry in pairs}


async def _lo_robot_parts(db: AsyncSession, inputs: OfferInputs) -> list[_LoPart]:
    """WHERE: the bound viewer's entity predicate, a live part kind, owned by the robot."""
    pid = inputs.project_id
    owned = GraphEntity.id.in_(_lo_owned(pid, inputs.robot_id))
    stmt = select(GraphEntity.id, GraphEntity.external_ref, GraphEntity.attrs).where(
        *_lo_live_parts(current_scope(pid).entity_predicate(), owned)
    )
    rows = (await db.execute(stmt.order_by(GraphEntity.id).limit(OFFER_PARTS_MAX))).all()
    configs = await _lo_configs(db, pid, [row.id for row in rows])
    return [
        _LoPart(r.id, r.external_ref, _lo_keys(r.external_ref, r.attrs), *configs.get(r.id, ()))
        for r in rows
    ]


def _lo_mapped(
    offered: lt.OfferedTopic, keys: list[str], resolved: Mapping[str, UUID],
    parts: Mapping[UUID, _LoPart],
) -> OfferTopic | str:  # fmt: skip
    """The topic mapped to a part of the robot, or the note word why it is not."""
    hits = sorted(key for key in keys if key in resolved)
    if not hits:
        return "unmapped"
    if any(len(key) > OFFER_DEVICE_ID_MAX for key in hits):
        return "name_too_long"
    part = parts[resolved[hits[0]]]
    kind: TopicKind = next((k for word, k in _LO_DISPLAYS if word in part.displays), "numbers")
    key = part.ref if kind == "image" and part.ref else hits[0]
    return OfferTopic(offered.topic, offered.type, kind, part.id, key, tuple(hits))


def _lo_cameras(hello: lt.StreamerHello, parts: Sequence[_LoPart]) -> tuple[OfferCamera, ...]:
    """A `/dev/video<N>` the robot has, for a camera part of it whose identity names it."""
    found: dict[UUID, OfferCamera] = {}
    for dev in hello.cams:
        name = dev.removeprefix("/dev/")
        part = next((p for p in parts if name in p.cameras and p.ref and p.id not in found), None)
        if part is not None and part.ref is not None:
            found = {**found, part.id: OfferCamera(dev, part.id, part.ref)}
    return tuple(found.values())


async def plan_offer(
    db: AsyncSession, inputs: OfferInputs, hello: lt.StreamerHello,
    offered: lt.StreamerOffered | None,
) -> OfferPlan:  # fmt: skip
    """The offered topics mapped to the session robot's parts, under the bound scope (the
    session's owner), and its cameras; a topic not mapped, taken or refused is noted."""
    parts = await _lo_robot_parts(db, inputs)
    listed = sorted(offered.topics if offered else [], key=lambda t: t.topic)
    notes = [(r.topic, r.reason) for r in (offered.refused if offered else [])]
    taken = {  # W4: a topic another brain asked for, or one under or over it
        t.topic
        for t in listed
        for k in inputs.taken
        if _lo_under(t.topic, k) or _lo_under(k, t.topic)
    }
    notes += [(t.topic, "taken") for t in listed if t.topic in taken]
    fresh = [t for t in listed if t.topic not in taken]
    keys = {t.topic: [k for p in parts for k in p.keys if _lo_under(k, t.topic)] for t in fresh}
    wanted = sorted({k for found in keys.values() for k in found})
    resolved = await resolve_channels(db, inputs.project_id, wanted, robot_id=inputs.robot_id)
    by_id = {part.id: part for part in parts}
    mapped, unmapped = [], []
    for item in fresh:
        got = _lo_mapped(item, keys[item.topic], resolved, by_id)
        if isinstance(got, OfferTopic):
            mapped.append(got)
            continue
        notes.append((item.topic, got))
        numbers = got == "unmapped" and item.type not in _LO_NOT_NUMBERS
        unmapped += [OfferTopic(item.topic, item.type, "numbers")] if numbers else []
    return OfferPlan(inputs.brain_ref, max(0, inputs.room), (*mapped, *unmapped),
                     _lo_cameras(hello, parts), tuple(hello.can), tuple(notes))  # fmt: skip


def decode_asks(plan: OfferPlan) -> tuple[DecodeAsk, ...]:
    """The topics the decoder child defines before `open`, `c` their plan index: every mapped
    one but images, then unmapped ones up to `_LO_DECODE_MAX`, within `MAX_TYPES` types."""
    asks: list[DecodeAsk] = []
    types: set[str] = set()
    unmapped = 0
    for c, topic in enumerate(plan.topics):
        if topic.kind == "image":
            continue
        unmapped += topic.part_id is None
        if unmapped > _LO_DECODE_MAX or (topic.type not in types and len(types) >= lt.MAX_TYPES):
            continue
        types.add(topic.type)
        asks.append(DecodeAsk(c, topic.topic, topic.type, topic.kind))
    return tuple(asks)


def _lo_receive(
    kind: ChannelPayload, units: int, size: int, packed: int | None = None
) -> ReceiveChannel:
    """A channel judged by the budget the robot is told: its units and bytes a second, and the
    datagrams a robot keeping both can send (each unit's fragments, `PAYLOAD_MAX` bytes each);
    `packed` the most a zlib-packed unit inflates to (scans, clouds only)."""
    datagrams = units + -(-size // lt.PAYLOAD_MAX)
    return ReceiveChannel(kind, datagrams, size, units_per_s=units, packed_max=packed)


@dataclass(slots=True)
class _LoBuilder:
    """`open`'s channels as they are added, the room and the agreed load left."""

    plan: OfferPlan
    room: int
    want: list[lt.WantTopic] = field(default_factory=list)
    videos: list[lt.WantCamera | lt.WantImage] = field(default_factory=list)
    can: list[lt.WantCan] = field(default_factory=list)
    lib: lt.WantLib | None = None
    channels: dict[int, LinkChannel] = field(default_factory=dict)
    receive: dict[int, ReceiveChannel] = field(default_factory=dict)
    notes: list[tuple[str, str]] = field(default_factory=list)
    folds: dict[str, str] = field(default_factory=dict)
    load: tuple[int, int] = (0, 0)

    def take(self, channel: LinkChannel, receive: ReceiveChannel, agreed: tuple[int, int]) -> bool:
        datagrams, size = self.load[0] + agreed[0], self.load[1] + agreed[1]
        if datagrams > lt.LINK_AGREED_DATAGRAMS or size > lt.LINK_AGREED_BYTES:
            return False
        self.load = (datagrams, size)
        self.channels[channel.c], self.receive[channel.c] = channel, receive
        return True

    def video(self, channel: LinkChannel, dev: str | None) -> str | None:
        """A camera (`dev`) or an image topic, within `MAX_CAMERAS` and the load."""
        receive = _lo_receive("video", *_LO_VIDEO_AGREED)
        if len(self.videos) >= lt.MAX_CAMERAS or not self.take(channel, receive, _LO_VIDEO_AGREED):
            return "no_room"
        (w, h, fps), (units, size) = OFFER_VIDEO, _LO_VIDEO_AGREED
        self.videos.append(
            lt.WantCamera(c=channel.c, dev=dev, width=w, height=h, fps=fps, units_per_s=units,
                          bytes_per_s=size) if dev else
            lt.WantImage(c=channel.c, topic=str(channel.topic), width=w, height=h, fps=fps,
                         units_per_s=units, bytes_per_s=size)
        )  # fmt: skip
        return None

    def topic(self, c: int, topic: OfferTopic, decoded: Mapping[int, str | None]) -> str | None:
        """Adds a decoded topic (or an image); the note word when it is not added."""
        if topic.kind == "image":
            channel = LinkChannel(c, "video", "video", topic.topic, topic.part_id, topic.device_key)
            return self.video(channel, None)
        if c not in decoded or decoded[c] is not None:
            return decoded.get(c) or "no_room"
        lidars = sum(w.kind in ("scan", "points") for w in self.want)
        full = len(self.want) >= lt.MAX_TOPICS or (topic.part_id is None and self.room <= 0)
        hz, kind = _LO_RATES[topic.kind], topic.kind
        stream: StreamKind | None = None if kind == "numbers" else kind
        channel = LinkChannel(c, "ros", stream, topic.topic, topic.part_id, topic.device_key)
        agreed = (hz, hz * _LO_UNIT_BYTES[kind])  # messages and bytes a second
        receive = _lo_receive("ros", *agreed, _LO_UNIT_BYTES[kind] if stream else None)
        if full or (stream and lidars >= lt.MAX_LIDARS):
            return "no_room"
        if not self.take(channel, receive, agreed):
            return "no_room"
        self.want.append(lt.WantTopic(
            c=c, topic=topic.topic, type=topic.type, kind=kind, rate_hz=hz, units_per_s=hz,
            bytes_per_s=agreed[1],
        ))  # fmt: skip
        self.room -= topic.part_id is None
        self.folds |= {device_id: self.plan.brain_ref for device_id in (topic.topic, *topic.keys)}
        return None

    def add_lib(self, port: int) -> None:
        size = lt.LIB_BYTES_PER_S
        receive = ReceiveChannel("line", lt.LIB_LINES_PER_S + size // lt.PAYLOAD_MAX, size)
        if self.take(LinkChannel(_LO_LIB_C, "line"), receive, (lt.LIB_LINES_PER_S, size)):
            self.lib = lt.WantLib(c=_LO_LIB_C, port=port)

    def add_can(self, c: int, iface: str) -> None:
        agreed = (lt.CAN_DATAGRAMS_PER_S, lt.CAN_BYTES_PER_S)
        if self.take(LinkChannel(c, "can", iface=iface), ReceiveChannel("can", *agreed), agreed):
            self.can.append(lt.WantCan(c=c, iface=iface))


def _lo_topics(builder: _LoBuilder, decoded: Mapping[int, str | None], *, mapped: bool) -> None:
    for c, topic in enumerate(builder.plan.topics):
        word = builder.topic(c, topic, decoded) if (topic.part_id is not None) == mapped else None
        builder.notes += [(topic.topic, word)] if word is not None else []


def choose_channels(
    plan: OfferPlan, decoded: Mapping[int, str | None], *, lib_port: int | None = None,
    can_ifaces: Sequence[str] = (),
) -> LinkChoice:  # fmt: skip
    """`open`'s channels. `decoded`: each decode ask's `c` → None (the decoder defined it) or
    its refusal word; a topic with no entry is not asked. Mapped topics, cameras, the library,
    CAN, then unmapped numeric topics; whatever does not fit is noted `no_room`."""
    builder = _LoBuilder(plan, plan.room, notes=list(plan.notes))
    _lo_topics(builder, decoded, mapped=True)
    for index, cam in enumerate(plan.cameras):
        channel = LinkChannel(
            _LO_CAM_C + index, "video", "video", None, cam.part_id, cam.device_key
        )
        builder.notes += [(cam.dev, "no_room")] if builder.video(channel, cam.dev) else []
    if lib_port is not None:
        builder.add_lib(lib_port)
    ifaces = [iface for iface in dict.fromkeys(can_ifaces) if iface in plan.can]
    for index, iface in enumerate(ifaces[: lt.MAX_CAN]):
        builder.add_can(_LO_CAN_C + index, iface)
    _lo_topics(builder, decoded, mapped=False)
    cams = tuple(v for v in builder.videos if isinstance(v, lt.WantCamera))
    images = tuple(v for v in builder.videos if isinstance(v, lt.WantImage))
    ask = LinkAsk(tuple(builder.want), cams, images, tuple(builder.can), builder.lib)
    roots = (*(w.topic for w in builder.want), *([LIB_ROOT] if builder.lib else []))
    return LinkChoice(ask, builder.channels, builder.receive, tuple(builder.notes),
                      builder.folds, roots, builder.load)  # fmt: skip


async def landing_set(db: AsyncSession, project_id: UUID, robot_id: UUID) -> frozenset[UUID]:
    """Every live part the robot holds, hidden ones included (ingest resolves them; this only
    decides where a link's packet may land and shows nothing), in one statement of at most
    `OFFER_PARTS_MAX` rows by id: a part past the cap is not in it, so the cap fails closed.
    WHERE: the entity predicate with `include_hidden`, a live part kind, owned by the robot."""
    hidden_too = current_scope(project_id).entity_predicate(include_hidden=True)
    owned = GraphEntity.id.in_(_lo_owned(project_id, robot_id))
    stmt = select(GraphEntity.id).where(*_lo_live_parts(hidden_too, owned))
    return frozenset(await db.scalars(stmt.order_by(GraphEntity.id).limit(OFFER_PARTS_MAX)))
