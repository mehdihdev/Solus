"""What a survey of a robot computer writes (SOLUSDEV-326 P6-T7, Q5 = a).

The connect card said what later reads record on that robot, so a survey writes facts onto the
brain and `ros_node` / `ros_topic` entities owned by that robot, with its visibility (hidden
until the robot is added to the graph). Everything here is robot output, so it is data: names
pass the ROS grammar (`ros_edges.live_names`), text is cut to printable bounded lines, and
a survey deletes nothing: a node not listed now keeps its entity with an older `last_seen_at`
(a person deleting one frees its slot, and a survey that lists it again revives it).

Survey entities have no source, so `ros_edges.infer` (which joins on `(source_id, name)`) would
join two robots' `/cmd_vel`: a node's lists live in `attrs.observed`, ids are per brain, and the
survey writes its own PUBLISHES / SUBSCRIBES edges (origin system, `managed_by` `onboard_survey`,
which a connector sync never retires). The edge direction IS the sensor/actuator reading: a
published topic is listened to, a subscribed one is commanded.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from solus_contracts.relations import EdgeEvidence, EdgeOrigin, EvidenceKind
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.connectors.local_folder import normalize_remote
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.edges import write_edge
from solus_api.graph.inference import ros_edges
from solus_api.graph.read_scope import IN_GRAPH, ONBOARDED_BY, GraphReadScope, flags_of
from solus_api.hardware.ssh_host_facts import MAX_HOST_CODE, HostCode
from solus_api.hardware.ssh_hosts import _brain, _mine, _stored_facts
from solus_api.hardware.topology import MARKER, MEMBERSHIP, BrainClock, BrainFacts
from solus_api.models import (
    Domain,
    GraphEdge,
    GraphEntity,
    Project,
    Source,
    SourceStatus,
    SourceType,
    User,
    utcnow,
)
from solus_api.services.events import emit_event
from solus_api.services.solus_graph import lock_project
from solus_api.software.ros_reader import _MESSAGE_TYPE  # noqa: PLC2701

MANAGED_BY: Final = "onboard_survey"
SURVEY_EVENT: Final = "hardware.host_surveyed"
CLOCK_METHOD: Final = "ssh-relay-rtt8"
SOFTWARE_MAX: Final = 256
_PART_MAX: Final = 80
_CONFIDENCE: Final = 0.9
_CODE_ROW: Final = TypeAdapter(HostCode)
MAX_NODES: Final = ros_edges.MAX_LIVE_NAMES
MAX_TOPICS: Final = ros_edges.MAX_LIVE_NAMES
MAX_LIVE_EDGES: Final = ros_edges.MAX_LIVE_EDGES
#: Live survey entities one brain may own; names past it are left out and counted (`dropped`).
MAX_BRAIN_ENTITIES: Final = 2 * ros_edges.MAX_LIVE_NAMES
#: Live survey edges one brain may hold across all its surveys; re-stamping one it holds is free.
MAX_BRAIN_EDGES: Final = 2 * MAX_LIVE_EDGES
_TYPE_MAX: Final = 128
_OS: Final = r"[A-Za-z0-9][A-Za-z0-9 ._+()/-]{0,79}"
_DISTRO: Final = r"[a-z]{1,16}"
_PYTHON: Final = r"\d{1,2}(?:\.\d{1,3}){1,3}"
_TOKENISH: Final = re.compile(r"ghp_|gho_|ghs_|ghu_|github_pat_|glpat-")
#: ROS names that carry a pid or a hash and change on every launch: each relaunch would fill one
#: more of a brain's entity slots for good. They still reach SOL in the survey answer, and no
#: entity is made for them (matched against the last part of the node's name).
GENERATED_NODE: Final = (
    re.compile(r"launch_ros_\d+"),
    re.compile(r"transform_listener_impl_[0-9a-fA-F]+"),
    re.compile(r"static_transform_publisher_[A-Za-z0-9]{16}"),
    re.compile(r"rqt_gui_(?:py|cpp)_node_\d+"),
)
#: The fields of a code row that may be left out when the robot words them badly; a bad path or
#: kind (and any field the record has none for) drops the whole row.
_OPTIONAL_CODE_FIELDS: Final = frozenset({"remote", "branch", "commit", "dirty"})
#: Code rows tied to a folder: a scan of some roots replaces these under them. Units and
#: processes are not tied to one, so every scan replaces all of them.
_FOLDER_CODE_KINDS: Final = frozenset({"repo", "ros_workspace"})


class SurveyNode(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str
    publishes: list[str] = Field(default=[], max_length=MAX_TOPICS)
    subscribes: list[str] = Field(default=[], max_length=MAX_TOPICS)


class SurveyTopic(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str
    type: str | None = None


class ParsedSurvey(BaseModel):
    """A parsed survey: the robot's words, not yet trusted (every name and line is re-checked)."""

    model_config = ConfigDict(frozen=True)
    os: str | None = None
    ros_distro: str | None = None
    python: str | None = None
    nodes: list[SurveyNode] = Field(default=[], max_length=MAX_NODES)
    topics: list[SurveyTopic] = Field(default=[], max_length=MAX_TOPICS)


def _line(text: str | None, limit: int) -> str:
    return "".join(c for c in (text or "") if c.isprintable()).strip()[:limit]


def _part(text: str | None, grammar: str) -> str:
    """`text` when it is exactly in `grammar` (ASCII, one short token run), else nothing."""
    return text if text is not None and re.fullmatch(grammar, text) else ""


def software_line(parsed: ParsedSurvey) -> str | None:
    """OS, ROS distro and Python as one ASCII line of at most 256 characters, or None; a part
    the robot words outside its grammar is left out."""
    distro, python = _part(parsed.ros_distro, _DISTRO), _part(parsed.python, _PYTHON)
    parts = [
        _part(parsed.os, _OS),
        f"ROS {distro}" if distro else "",
        f"Python {python}" if python else "",
    ]
    return ", ".join(p for p in parts if p)[:SOFTWARE_MAX] or None


def _is_generated(name: str) -> bool:
    last = name.rsplit("/", 1)[-1]
    return any(pattern.fullmatch(last) for pattern in GENERATED_NODE)


def _message_type(text: str | None) -> str | None:
    return text if text and len(text) <= _TYPE_MAX and re.fullmatch(_MESSAGE_TYPE, text) else None


async def _own_brain(
    session: AsyncSession, project_id: uuid.UUID, user: User, brain_id: uuid.UUID
) -> GraphEntity:
    """A brain the caller may see and connected themselves, else the 404 / 409 of `target`."""
    await lock_project(session, project_id)
    brain = await _brain(session, project_id, user.id, brain_id)
    _mine(_stored_facts(project_id, brain)[0], user.id)
    return brain


def _merge(brain: GraphEntity, facts: BrainFacts) -> None:
    brain.attrs = {**brain.attrs, **facts.model_dump(mode="json", exclude_none=True)}


async def _robot(
    session: AsyncSession, project_id: uuid.UUID, user: User, brain: GraphEntity
) -> GraphEntity:
    """The robot this brain belongs to that the caller sees."""
    scope = GraphReadScope(project_id, viewer_id=user.id)
    robots = await session.scalars(
        select(GraphEntity)
        .join(GraphEdge, GraphEdge.src_id == GraphEntity.id)
        .where(
            GraphEdge.project_id == project_id,
            GraphEdge.dst_id == brain.id,
            GraphEdge.relation_type == MEMBERSHIP,
            GraphEdge.attrs["managed_by"].astext == MARKER,
            GraphEdge.origin == "manual",
            GraphEdge.source_id.is_(None),
            GraphEdge.deleted_at.is_(None),
            GraphEntity.deleted_at.is_(None),
        )
        .order_by(GraphEntity.id)
        .execution_options(populate_existing=True)
    )
    seen = [robot for robot in robots if not scope.hides(robot.attrs)]
    if len(seen) > 1:  # which robot owns the survey would be arbitrary
        raise APIError(409, "topology_conflict", "This computer belongs to more than one robot")
    if not seen:
        raise APIError(404, "not_found", "Robot computer not found")
    return seen[0]


async def _upsert(
    session: AsyncSession,
    project_id: uuid.UUID,
    kind: str,
    entity_id: uuid.UUID,
    name: str,
    attrs: dict[str, Any],
    flags: dict[str, Any],
) -> GraphEntity:
    """The survey entity `entity_id` with `attrs` and `flags`; one a person (or a release) deleted
    is revived: the robot still names it, and a deleted row held no slot."""
    row = await session.get(GraphEntity, entity_id, populate_existing=True)
    if row is None:
        row = GraphEntity(
            id=entity_id,
            project_id=project_id,
            kind=kind,
            domain=Domain.CODE,
            origin="manual",
            name=name,
            attrs={},
        )
        session.add(row)
    elif row.project_id != project_id or row.attrs.get("managed_by") != MANAGED_BY:
        raise APIError(409, "topology_conflict", "Survey identity conflicts")
    # a revive is a fresh record: nothing written under the previous tenure carries over
    old = {} if row.deleted_at is not None else row.attrs
    row.deleted_at = None
    kept = {k: v for k, v in old.items() if k not in (IN_GRAPH, ONBOARDED_BY)}
    row.attrs = {**kept, **attrs, **flags}
    return row


class _Room:
    """The live survey entity ids a brain owns and how many more it may add (or revive)."""

    def __init__(self, known: set[uuid.UUID]) -> None:
        self.known = known
        self.free = MAX_BRAIN_ENTITIES - len(known)
        self.dropped = 0


async def _room(session: AsyncSession, project_id: uuid.UUID, brain_id: uuid.UUID) -> _Room:
    ids = await session.scalars(
        select(GraphEntity.id).where(
            GraphEntity.project_id == project_id,
            GraphEntity.kind.in_([kinds.ROS_NODE, kinds.ROS_TOPIC]),
            GraphEntity.attrs["managed_by"].astext == MANAGED_BY,
            GraphEntity.attrs["brain_id"].astext == str(brain_id),
            GraphEntity.deleted_at.is_(None),
        )
    )
    return _Room(set(ids))


async def record_survey(
    session: AsyncSession,
    project_id: uuid.UUID,
    user: User,
    brain_id: uuid.UUID,
    parsed: ParsedSurvey,
) -> int:
    """Record `parsed` for the caller's own brain: its software line, one entity per listed
    ROS name (ids per brain, visibility the robot's; a generated name gets none), the node →
    topic edges, and a live confirmation of the edges the survey saw running that this
    computer's own code declares (`_confirm_declared`). Returns how many names and edges were
    left out at a cap. The caller commits."""
    brain = await _own_brain(session, project_id, user, brain_id)
    robot = await _robot(session, project_id, user, brain)
    stamp = {
        "managed_by": MANAGED_BY,
        "robot_id": str(robot.id),
        "brain_id": str(brain.id),
        "last_seen_at": utcnow().isoformat(),
    }
    flags = flags_of(robot.attrs)
    lines = software_line(parsed)
    if lines is not None:
        _merge(brain, BrainFacts(software=lines))

    nodes = {
        n.name: n
        for n in parsed.nodes
        if n.name in ros_edges.live_names([n.name]) and not _is_generated(n.name)
    }
    observed = {
        name: {
            "publishes": ros_edges.live_names(node.publishes),
            "subscribes": ros_edges.live_names(node.subscribes),
        }
        for name, node in nodes.items()
    }
    types = {t.name: _message_type(t.type) for t in parsed.topics}
    topic_names = ros_edges.live_names(
        sorted(
            {
                *ros_edges.live_names(types),
                *(t for seen in observed.values() for lst in seen.values() for t in lst),
            }
        )
    )
    room = await _room(session, project_id, brain.id)
    wanted = [(kinds.ROS_NODE, n) for n in nodes] + [(kinds.ROS_TOPIC, n) for n in topic_names]
    rows: dict[tuple[str, str], GraphEntity] = {}
    for kind, name in wanted:
        entity_id = uuid.uuid5(brain.id, f"{kind}:{name}")
        if entity_id not in room.known:
            if room.free <= 0:
                room.dropped += 1  # past the per-brain cap: a new name is left out, and counted
                continue
            room.free -= 1
        extra: dict[str, Any] = {}
        if kind == kinds.ROS_NODE:
            extra = {"observed": observed[name]}
        elif types.get(name):
            extra = {"type": types[name]}
        rows[(kind, name)] = await _upsert(
            session, project_id, kind, entity_id, name, {**stamp, **extra}, flags
        )
    await session.flush()
    edges, cut = await _write_edges(session, project_id, brain.id, stamp, observed, rows)
    live_types = {name: types.get(name) for name in topic_names}
    await _confirm_declared(session, project_id, brain, robot, list(nodes), live_types)
    await session.flush()
    await _emit(
        session,
        project_id,
        user,
        brain.id,
        len(rows) + edges,
        len(nodes),
        len(topic_names),
        room.dropped + cut,
    )
    return room.dropped + cut


def _source_repo(source: Source) -> str | None:
    """`owner/name` of the repository a code source holds, case-folded: a code host's `repo`, or
    the remote a linked folder's last scan found."""
    held = source.cursor if source.type is SourceType.LOCAL else source.config
    repo = (held or {}).get("remote" if source.type is SourceType.LOCAL else "repo")
    return repo.casefold() if isinstance(repo, str) and repo else None


async def _code_sources(
    session: AsyncSession, project_id: uuid.UUID, brain: GraphEntity
) -> set[uuid.UUID]:
    """The project's code sources this robot computer runs: those whose repository one of the
    checkouts it reported names (`record_code`). No reported checkout, no source.

    ponytail: matched by `owner/name` alone, as `local_links` does; the same owner/name on two
    code hosts in one project would both match. Add the host when that ever happens."""
    reported = brain.attrs.get("code")
    repos: set[str] = set()
    for row in reported if isinstance(reported, list) else []:
        remote = row.get("remote") if isinstance(row, dict) else None
        ref = normalize_remote(remote, gitlab_host=None) if isinstance(remote, str) else None
        if ref is not None:
            repos.add(ref.repo.casefold())
    if not repos:
        return set()
    sources = await session.scalars(
        select(Source).where(
            Source.project_id == project_id,
            Source.type.in_([SourceType.GITHUB, SourceType.GITLAB, SourceType.LOCAL]),
            Source.status != SourceStatus.DISCONNECTED,
        )
    )
    return {source.id for source in sources if _source_repo(source) in repos}


async def _confirm_declared(
    session: AsyncSession,
    project_id: uuid.UUID,
    brain: GraphEntity,
    robot: GraphEntity,
    nodes: Sequence[str],
    topics: dict[str, str | None],
) -> None:
    """Raise the code-declared edges these live names confirm, for the code THIS computer runs
    only: another robot's code may declare the same names, and a project-wide match would mark
    its edges as seen here. A hidden robot touches nothing the team can see."""
    if flags_of(robot.attrs).get(IN_GRAPH) is False:
        return
    sources = await _code_sources(session, project_id, brain)
    if sources:
        await ros_edges.confirm_live(
            session,
            project_id,
            ref=f"survey:{brain.id}",
            nodes=nodes,
            topics=topics,
            sources=sources,
        )


async def _surveyed(
    session: AsyncSession, project_id: uuid.UUID, brain_id: uuid.UUID
) -> tuple[list[str], dict[str, str | None]]:
    """The node names and the topics (with their types) this brain's surveys have recorded."""
    rows = await session.execute(
        select(GraphEntity.kind, GraphEntity.name, GraphEntity.attrs["type"].astext).where(
            GraphEntity.project_id == project_id,
            GraphEntity.kind.in_([kinds.ROS_NODE, kinds.ROS_TOPIC]),
            GraphEntity.attrs["managed_by"].astext == MANAGED_BY,
            GraphEntity.attrs["brain_id"].astext == str(brain_id),
            GraphEntity.deleted_at.is_(None),
        )
    )
    nodes: list[str] = []
    topics: dict[str, str | None] = {}
    for kind, name, declared in rows.all():
        if kind == kinds.ROS_NODE:
            nodes.append(name)
        else:
            topics[name] = declared
    return nodes, topics


async def _write_edges(
    session: AsyncSession,
    project_id: uuid.UUID,
    brain_id: uuid.UUID,
    stamp: dict[str, Any],
    observed: dict[str, dict[str, list[str]]],
    rows: dict[tuple[str, str], GraphEntity],
) -> tuple[int, int]:
    """`(written, left out at a cap)`. Only live edges hold a slot: a retired one is revived by
    the write (the same identity) and takes one."""
    written = cut = 0
    known = set(
        await session.scalars(
            select(GraphEdge.id).where(
                GraphEdge.project_id == project_id,
                GraphEdge.attrs["managed_by"].astext == MANAGED_BY,
                GraphEdge.attrs["brain_id"].astext == str(brain_id),
                GraphEdge.deleted_at.is_(None),
            )
        )
    )
    free = MAX_BRAIN_EDGES - len(known)
    evidence = [EdgeEvidence(kind=EvidenceKind.CONFIG, ref=f"survey:{brain_id}")]
    for name, lists in observed.items():
        node = rows.get((kinds.ROS_NODE, name))
        for attr, relation in ros_edges.DIRECTIONS.items():
            for topic_name in lists[attr]:
                topic = rows.get((kinds.ROS_TOPIC, topic_name))
                if node is None or topic is None:
                    continue  # an end left out at the entity cap: already counted
                edge_id = uuid.uuid5(brain_id, f"{relation}:{node.id}:{topic.id}")
                if written >= MAX_LIVE_EDGES or (edge_id not in known and free <= 0):
                    cut += 1
                    continue
                if edge_id not in known:
                    free -= 1
                await write_edge(
                    session,
                    project_id=project_id,
                    src_id=node.id,
                    dst_id=topic.id,
                    relation_type=relation,
                    origin=EdgeOrigin.SYSTEM.value,
                    confidence=_CONFIDENCE,
                    evidence=evidence,
                    created_by=None,
                    attrs={k: stamp[k] for k in ("managed_by", "robot_id", "brain_id")},
                    edge_id=edge_id,
                    managed_by=MANAGED_BY,
                )
                written += 1
    return written, cut


async def _emit(
    session: AsyncSession,
    project_id: uuid.UUID,
    user: User,
    brain_id: uuid.UUID,
    items: int,
    nodes: int,
    topics: int,
    dropped: int,
) -> None:
    project = await session.get(Project, project_id)
    if project is not None:
        emit_event(
            session,
            user=user,
            event_type=SURVEY_EVENT,
            team_id=project.team_id,
            project_id=project_id,
            payload={
                "brain_id": str(brain_id),
                "items": items,
                "nodes": nodes,
                "topics": topics,
                "dropped": dropped,
            },
        )


def _code_item(row: Any) -> HostCode | None:
    """One reported row as a `HostCode`: a bad remote, branch, commit or dirty flag is left out of
    the row; a bad path or kind (or a field the record has none for) drops the row, and so does
    a token-shaped remote (a credential)."""
    if not isinstance(row, Mapping):
        return None
    remote = row.get("remote")
    if isinstance(remote, str) and _TOKENISH.search(remote):
        return None
    try:
        return _CODE_ROW.validate_python(row)
    except ValidationError as exc:
        bad = {error["loc"][0] if error["loc"] else None for error in exc.errors()}
        if not bad <= _OPTIONAL_CODE_FIELDS:
            return None
    try:
        return _CODE_ROW.validate_python({k: v for k, v in row.items() if k not in bad})
    except ValidationError:
        return None


def _under(path: str, roots: Sequence[str]) -> bool:
    return any(path == r.rstrip("/") or path.startswith(r.rstrip("/") + "/") for r in roots)


async def record_code(
    session: AsyncSession,
    project_id: uuid.UUID,
    user: User,
    brain_id: uuid.UUID,
    rows: Sequence[Any],
    *,
    roots: Sequence[str],
    approved: Sequence[str] | None = None,
) -> None:
    """Merge a scan of `roots` into the code recorded as `BrainFacts.code` (at most 64 rows, each
    re-validated: see `_code_item`). The scan's rows replace the stored repository and workspace
    rows under `roots` and every stored unit and process row; stored rows under other roots stay,
    and the scan wins a clash on (kind, path). When the total would pass the cap the kept rows
    give way, the later ones first. With `approved` (the usable approved folders), a kept row
    outside them is dropped too: no scan could ever refresh it. Knowing the code, what this
    computer's surveys saw running then confirms that code's declared edges."""
    brain = await _own_brain(session, project_id, user, brain_id)
    fresh: dict[tuple[str, str], HostCode] = {}
    for row in rows[: 4 * MAX_HOST_CODE]:
        if (item := _code_item(row)) is not None:
            fresh.setdefault((item.kind, item.path), item)
        if len(fresh) == MAX_HOST_CODE:
            break
    kept: list[HostCode] = []
    stored = brain.attrs.get("code")
    for row in stored if isinstance(stored, list) else []:
        old = _code_item(row)  # DB text is never trusted
        if old is None or (old.kind, old.path) in fresh:
            continue
        if old.kind not in _FOLDER_CODE_KINDS or _under(old.path, roots):
            continue
        if approved is None or _under(old.path, approved):
            kept.append(old)
    code = [*fresh.values(), *kept][:MAX_HOST_CODE]
    _merge(brain, BrainFacts(code=code))
    await session.flush()
    try:
        robot = await _robot(session, project_id, user, brain)
    except APIError:
        return  # no one robot to speak for: the code is recorded, nothing is confirmed
    nodes, topics = await _surveyed(session, project_id, brain.id)
    await _confirm_declared(session, project_id, brain, robot, nodes, topics)
    await session.flush()


async def record_clock(
    session: AsyncSession,
    project_id: uuid.UUID,
    user: User,
    brain_id: uuid.UUID,
    *,
    offset_ms: float,
    jitter_ms: float,
) -> None:
    """The brain's clock against this host, as measured over the relay."""
    brain = await _own_brain(session, project_id, user, brain_id)
    try:
        clock = BrainClock(
            offset_ms=offset_ms, jitter_ms=jitter_ms, measured_at=utcnow(), method=CLOCK_METHOD
        )
    except ValidationError:
        raise APIError(422, "validation_error", "Not a usable clock measurement") from None
    _merge(brain, BrainFacts(clock=clock))
    await session.flush()
