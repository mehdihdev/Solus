"""SOLUSDEV-330 P2-04: the part views, what the bench draws for each hardware part a member can
see (`GET /bench/part-views`, docs/api/bench-sessions.md section 13).

One bounded, read-only projection per viewer. The add menu, the picker and the windows all read
it, so the Hardware page's rule runs once, here, and the bench has no second status source.

- **Which rows.** A live part-like entity the viewer can see that a manual Physical Robot holds,
  or whose origin is manual: one statement, oldest first, capped after the filter. Its owners
  come from one more statement over the same ownership edges, and the robots that hold no part
  (plain connections) from a third. No per-row read.
- **What a row carries.** Its device keys (the ids the resolver answers for it), its config's
  channels and what a session the viewer sees streams for it, its envelopes as limits and
  bands, its one status, its CAD node and sub-assembly (`bench_subassembly.py`).
- **Visibility.** Every read is the viewer's: `part_views` binds the viewer onto the scope it
  is called under. Hardware, a robot, a CAD node and a session hidden from the viewer
  contribute nothing, and a machine's memory is read by its owner alone.

Nothing is detected here. A status says what Solus already knows (a session, a robot's
connection, the caller's own device memory); it compares no value and raises no finding. Every
string that reaches the wire is one printable line (`single_line`).
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final, Literal
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import Select, or_, select
from sqlalchemy.sql.elements import ColumnElement

from solus_api.agent.cards import single_line
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.read_scope import IN_GRAPH, bind_scope, current_scope, owns_machine, visible_to
from solus_api.graph.resolver import ALIASES, REF_ALIASES
from solus_api.hardware.device_memory import device_context
from solus_api.hardware.store import PART_KINDS, ROBOT_KIND
from solus_api.livebench.bench_part_view_computers import ready_robot_computers
from solus_api.livebench.bench_part_view_types import (
    MAX_DEVICE_KEY_CHARS,
    MAX_DEVICE_KEYS,
    MAX_VIEW_BOUNDS,
    MAX_VIEW_CHANNELS,
    MAX_VIEW_PARTS,
    PartViewBound,
    PartViewChannel,
    PartViewGroup,
    PartViewRow,
    PartViewsOut,
    PartViewStatus,
)
from solus_api.livebench.bench_session_service import visible_sessions
from solus_api.livebench.bench_subassembly import subassemblies_of
from solus_api.livebench.cad_links import cad_links_of
from solus_api.livebench.findings.envelopes import (
    QUANTITIES,
    Envelope,
    EnvelopeInputs,
    load_envelope_inputs,
    part_envelopes,
)
from solus_api.livebench.findings.measure_limits import MEASURES
from solus_api.livebench.findings.session_check_types import PartCheck, SessionChecks
from solus_api.livebench.findings.session_checks import visible_checks
from solus_api.livebench.scene.part_bindings import channel_for_quantity
from solus_api.livebench.sessions import SessionNotFoundError
from solus_api.livebench.twin.twin_types import CadLinkOut
from solus_api.models import GraphEdge, GraphEntity
from solus_api.orchestration.gateway import default_orchestration_config
from solus_api.services.physical_robots import ownership_edge

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from solus_api.hardware.config import PartConfig
    from solus_api.livebench.bench_subject_types import BenchDeps
    from solus_api.livebench.findings.measured_bands import MeasuredBand

logger = logging.getLogger("solus.livebench.bench_part_views")

#: The value SOL's envelope read uses (`agent/tools/finding_tools.py`): one warn fraction.
_BPV_ENVELOPES: Final = default_orchestration_config().envelopes
_BPV_TOLD: Final = (*QUANTITIES, *MEASURES)  # what a row's envelopes tell: six and the measures
_BPV_MANUAL: Final = "manual"
_BPV_NAME_CHARS: Final = 160
_BPV_MODEL_CHARS: Final = 128
_BPV_CHANNEL_CHARS: Final = 128
_BPV_SHORT_CHARS: Final = 32
#: Machines of one member in one project whose memory is read (each remembers 64 devices).
_BPV_MACHINES: Final = 8
_BPV_PART_NAME: Final = "part"
_BPV_ROBOT_NAME: Final = "robot"
_BPV_ENVELOPE_SLOTS: Final = ("limit", "warn", "nominal")

_BpvRole = Literal["primary", "diagnostic"]
_BpvGroups = Mapping[UUID, tuple[UUID | None, PartViewGroup | None]]


@dataclass(frozen=True)
class _BpvRows:
    """The entities one read lists: the parts in wire order, each part's visible robot, the
    robots that hold no part, and whether nothing was cut."""

    parts: Sequence[GraphEntity]
    owners: Mapping[UUID, GraphEntity]
    plain: Sequence[GraphEntity]
    complete: bool


@dataclass(frozen=True)
class _BpvLive:
    """What the active sessions the viewer sees carry: part → session, the root a real session
    was started on → session, and part → the channels its session's checks list (name → unit)."""

    sessions: Mapping[UUID, UUID] = field(default_factory=dict)
    roots: Mapping[UUID, UUID] = field(default_factory=dict)
    channels: Mapping[UUID, Mapping[str, str | None]] = field(default_factory=dict)


@dataclass(frozen=True)
class _BpvMemory:
    """What the viewer's own machines remember: device ref → its row, the refs the viewer said
    "Not now" to, and device ref → the entities that hold it."""

    devices: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    dismissed: frozenset[str] = frozenset()
    holders: Mapping[str, frozenset[UUID]] = field(default_factory=dict)


@dataclass(frozen=True)
class _BpvFacts:
    """Everything the rows of one read are built from, read once for all of them."""

    project_id: UUID
    deps: BenchDeps
    loaded: Mapping[UUID, EnvelopeInputs]
    envelopes: Mapping[UUID, Sequence[Envelope]]
    groups: _BpvGroups
    links: Mapping[UUID, CadLinkOut]  # P8-05: each part's `cad_link`, live or broken
    live: _BpvLive
    memory: _BpvMemory
    #: Robots whose robot computer the viewer may open now (`bench_part_view_computers`).
    computers: frozenset[UUID] = frozenset()


# ------------------------------------------------------------------------------ which rows


def _bpv_seen_by(project_id: UUID, viewer_id: UUID) -> tuple[ColumnElement[bool], ...]:
    """A live entity of the project the viewer may see."""
    return (
        GraphEntity.project_id == project_id,
        GraphEntity.deleted_at.is_(None),
        visible_to(viewer_id),
    )


def _bpv_part_stmt(
    project_id: UUID, viewer_id: UUID, roots: Sequence[UUID]
) -> Select[tuple[GraphEntity]]:
    """The hardware parts, oldest first, one past the cap. `roots` narrow it here, before the
    cap: the part itself, or a part of a robot the viewer may see."""
    held = select(GraphEdge.dst_id).where(ownership_edge(project_id))
    stmt = select(GraphEntity).where(
        *_bpv_seen_by(project_id, viewer_id),
        GraphEntity.kind.in_(PART_KINDS),
        or_(GraphEntity.origin == _BPV_MANUAL, GraphEntity.id.in_(held)),
    )
    if roots:
        seen_roots = select(GraphEntity.id).where(
            *_bpv_seen_by(project_id, viewer_id), GraphEntity.id.in_(roots)
        )
        of_roots = select(GraphEdge.dst_id).where(
            ownership_edge(project_id), GraphEdge.src_id.in_(seen_roots)
        )
        stmt = stmt.where(or_(GraphEntity.id.in_(roots), GraphEntity.id.in_(of_roots)))
    return (
        stmt.order_by(GraphEntity.created_at, GraphEntity.id)
        .limit(MAX_VIEW_PARTS + 1)
        .execution_options(populate_existing=True)
    )


def _bpv_plain_stmt(
    project_id: UUID, viewer_id: UUID, roots: Sequence[UUID], room: int
) -> Select[tuple[GraphEntity]]:
    """The manual robots the viewer may see that hold no part they may see, oldest first, one
    past the room left under the cap."""
    seen_parts = select(GraphEntity.id).where(
        *_bpv_seen_by(project_id, viewer_id), GraphEntity.kind.in_(PART_KINDS)
    )
    holding = select(GraphEdge.src_id).where(
        ownership_edge(project_id), GraphEdge.dst_id.in_(seen_parts)
    )
    stmt = select(GraphEntity).where(
        *_bpv_seen_by(project_id, viewer_id),
        GraphEntity.kind == ROBOT_KIND,
        GraphEntity.origin == _BPV_MANUAL,
        GraphEntity.source_id.is_(None),
        GraphEntity.id.not_in(holding),
    )
    if roots:
        stmt = stmt.where(GraphEntity.id.in_(roots))
    return (
        stmt.order_by(GraphEntity.created_at, GraphEntity.id)
        .limit(room + 1)
        .execution_options(populate_existing=True)
    )


async def _bpv_owners(
    db: AsyncSession, project_id: UUID, viewer_id: UUID, part_ids: Collection[UUID]
) -> dict[UUID, GraphEntity]:
    """Each part's robot, when the viewer may see it: one statement over the ownership edges.
    A part two robots claim is told under the older one."""
    if not part_ids:
        return {}
    found = await db.execute(
        select(GraphEdge.dst_id, GraphEntity)
        .select_from(GraphEdge)
        .join(GraphEntity, GraphEntity.id == GraphEdge.src_id)
        .where(
            ownership_edge(project_id),
            GraphEdge.dst_id.in_(part_ids),
            *_bpv_seen_by(project_id, viewer_id),
        )
        .order_by(GraphEntity.created_at, GraphEntity.id)
        .limit(2 * MAX_VIEW_PARTS)
        .execution_options(populate_existing=True)
    )
    owners: dict[UUID, GraphEntity] = {}
    for part_id, robot in found.tuples():
        owners.setdefault(part_id, robot)
    return owners


def _bpv_ordered(
    parts: Sequence[GraphEntity], owners: Mapping[UUID, GraphEntity]
) -> list[GraphEntity]:
    """Wire order: robots oldest first with their parts oldest first, then the lone parts."""
    by_robot: dict[UUID, list[GraphEntity]] = {}
    lone: list[GraphEntity] = []
    for part in parts:
        owner = owners.get(part.id)
        (lone if owner is None else by_robot.setdefault(owner.id, [])).append(part)
    robots = sorted(
        {owner.id: owner for owner in owners.values()}.values(),
        key=lambda robot: (robot.created_at, robot.id),
    )
    return [part for robot in robots for part in by_robot.get(robot.id, [])] + lone


async def _bpv_rows(
    db: AsyncSession, project_id: UUID, viewer_id: UUID, roots: Sequence[UUID]
) -> _BpvRows:
    found = list(await db.scalars(_bpv_part_stmt(project_id, viewer_id, roots)))
    parts = found[:MAX_VIEW_PARTS]
    owners = await _bpv_owners(db, project_id, viewer_id, [part.id for part in parts])
    room = MAX_VIEW_PARTS - len(parts)
    plain = list(await db.scalars(_bpv_plain_stmt(project_id, viewer_id, roots, room)))
    return _BpvRows(
        parts=_bpv_ordered(parts, owners),
        owners=owners,
        plain=plain[:room],
        complete=len(found) <= MAX_VIEW_PARTS and len(plain) <= room,
    )


# ------------------------------------------------------------------ sessions and the memory


def _bpv_checks(
    deps: BenchDeps, project_id: UUID, session_id: UUID, hidden: Collection[UUID]
) -> Sequence[PartCheck]:
    """The session's part checks the viewer may read. A session that ended since it was listed,
    and one not assessed yet, have none."""
    try:
        stored = deps.manager.checks(project_id, session_id)
    except SessionNotFoundError:
        return ()
    return visible_checks(stored, hidden).parts if isinstance(stored, SessionChecks) else ()


async def _bpv_live(
    db: AsyncSession, deps: BenchDeps, project_id: UUID, viewer_id: UUID
) -> _BpvLive:
    """What the active sessions the viewer may see carry. A real session is named before a
    simulated one that resolved the same part; among each, the older first."""
    shown = await visible_sessions(deps, db, project_id, viewer_id, status="active")
    active = sorted(
        (record for record in shown if record.status == "active"),
        key=lambda record: record.mode != "real",
    )
    if not active:
        return _BpvLive()
    hidden = await current_scope(project_id).hidden_ids(db)
    sessions: dict[UUID, UUID] = {}
    roots: dict[UUID, UUID] = {}
    channels: dict[UUID, dict[str, str | None]] = {}
    for record in active:
        for part_id in record.part_ids:
            sessions.setdefault(part_id, record.id)
        if record.mode == "real" and record.robot_entity_id is not None:
            roots.setdefault(record.robot_entity_id, record.id)
        for check in _bpv_checks(deps, project_id, record.id, hidden):
            names = channels.setdefault(check.part_id, {})
            for channel in check.channels:
                names.setdefault(channel.name, channel.unit)
    return _BpvLive(sessions=sessions, roots=roots, channels=channels)


def _bpv_fresher(row: Mapping[str, Any], than: Mapping[str, Any] | None) -> bool:
    """Whether `row` says more of a device than `than`: plugged in now, else seen later."""
    if than is None:
        return True
    rank = (row.get("present") is True, str(row.get("last_seen") or ""))
    return rank > (than.get("present") is True, str(than.get("last_seen") or ""))


def _bpv_remembered(machines: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """One row per device ref over the viewer's machines. The attr is data: a row that is no
    mapping, or names no device, is skipped."""
    kept: dict[str, Mapping[str, Any]] = {}
    for attrs in machines:
        rows = attrs.get("devices")
        for row in rows if isinstance(rows, list) else ():
            ref = row.get("device_ref") if isinstance(row, Mapping) else None
            if isinstance(ref, str) and ref and _bpv_fresher(row, kept.get(ref)):
                kept[ref] = row
    return kept


def _bpv_dismissed(machines: Iterable[Mapping[str, Any]], viewer_id: UUID) -> frozenset[str]:
    """The device refs the viewer said "Not now" to, on any of their machines."""
    said: set[str] = set()
    for attrs in machines:
        dismissed = attrs.get("dismissed")
        refs = dismissed.get(str(viewer_id)) if isinstance(dismissed, Mapping) else None
        said.update(ref for ref in (refs if isinstance(refs, list) else ()) if isinstance(ref, str))
    return frozenset(said)


async def _bpv_holders(
    db: AsyncSession, project_id: UUID, refs: Iterable[str]
) -> dict[str, frozenset[UUID]]:
    """Device ref → the entities that hold it (`device_memory.device_context`). A config that
    does not resolve costs the holders, not the read: a part that names its device still
    reads its status."""
    try:
        context = await device_context(db, project_id, [{"device_ref": ref} for ref in refs], None)
    except APIError as exc:
        logger.warning(
            "device holders unreadable, statuses fall back to named devices project=%s code=%s",
            project_id,
            exc.code,
        )
        return {}
    return {
        ref: frozenset(entity_id for entity_id, _ in rows) for ref, rows in context.holders.items()
    }


async def _bpv_memory(db: AsyncSession, project_id: UUID, viewer_id: UUID) -> _BpvMemory:
    """The device memory of the viewer's own machines in this project; a teammate's machine is
    never read (`owns_machine`)."""
    found = await db.scalars(
        select(GraphEntity.attrs)
        .where(
            GraphEntity.project_id == project_id,
            GraphEntity.kind == kinds.MACHINE,
            GraphEntity.deleted_at.is_(None),
            GraphEntity.attrs["owner_user_id"].astext == str(viewer_id),
        )
        .order_by(GraphEntity.id)
        .limit(_BPV_MACHINES)
    )
    machines = [
        attrs for attrs in found if isinstance(attrs, Mapping) and owns_machine(attrs, viewer_id)
    ]
    devices = _bpv_remembered(machines)
    if not devices:
        return _BpvMemory()
    return _BpvMemory(
        devices=devices,
        dismissed=_bpv_dismissed(machines, viewer_id),
        holders=await _bpv_holders(db, project_id, devices),
    )


# ----------------------------------------------------------------------------------- status


def _bpv_devices(
    entity: GraphEntity, robot: GraphEntity | None, memory: _BpvMemory, *, plain: bool
) -> list[Mapping[str, Any]]:
    """The remembered rows of the entity's device. A part that names its device
    (`attrs.device_ref`) is on that one alone; else it is on a device its holders include it
    or its robot in. A plain row is on the device its robot is keyed by, or holds."""
    named = entity.external_ref if plain else entity.attrs.get("device_ref")
    if not plain and isinstance(named, str) and named:
        row = memory.devices.get(named)
        return [] if row is None else [row]
    holders = {entity.id} if robot is None else {entity.id, robot.id}
    return [
        row
        for ref, row in memory.devices.items()
        if ref == named or not holders.isdisjoint(memory.holders.get(ref, ()))
    ]


def _bpv_seen_at(value: object) -> datetime | None:
    """When a memory row says its device was last seen; a time that does not parse, or names
    no zone, is no memory at all."""
    if not isinstance(value, str):
        return None
    try:
        seen = datetime.fromisoformat(value)
    except ValueError:
        return None
    return seen if seen.tzinfo is not None else None


def _bpv_connected(holder: GraphEntity | None, computers: frozenset[UUID] = frozenset()) -> bool:
    """Whether the robot's own connection is live (`attrs.connection.status`), or its robot
    computer is one the viewer may open now (P10: an SSH brain sets no connection status)."""
    if holder is not None and holder.id in computers:
        return True
    connection = holder.attrs.get("connection") if holder is not None else None
    return isinstance(connection, Mapping) and connection.get("status") == "connected"


def _bpv_status(
    devices: Sequence[Mapping[str, Any]],
    dismissed: Collection[str],
    *,
    plain: bool,
    session_id: UUID | None,
    linked: bool,
) -> PartViewStatus:
    """The one status rule (the Hardware page's `deriveStatus`), from what is already known:
    the device's remembered rows, a visible session that carries the part, its robot's
    connection (`linked`)."""
    present = [row for row in devices if row.get("present") is True]
    if any(
        row.get("state") == "inspecting" and row.get("device_ref") not in dismissed
        for row in present
    ):
        return PartViewStatus(kind="identifying", session_id=session_id)
    if session_id is not None or linked or present:
        return PartViewStatus(kind="streaming" if plain else "connected", session_id=session_id)
    times = [seen for row in devices if (seen := _bpv_seen_at(row.get("last_seen"))) is not None]
    if times:
        return PartViewStatus(kind="last_seen", at=max(times))
    return PartViewStatus(kind="not_connected")


# ------------------------------------------------------------------- what a row is built from


def _bpv_text(value: object, cap: int) -> str | None:
    """`value` as one printable line of at most `cap` characters; None when it is no string or
    nothing printable is left."""
    return (single_line(value, cap) or None) if isinstance(value, str) else None


def _bpv_key(value: object) -> bool:
    """Whether `value` can be a device key: a string of 1 to 256 characters that is already one
    printable line (a key is matched exactly, so it is never rewritten)."""
    if not isinstance(value, str) or not 0 < len(value) <= MAX_DEVICE_KEY_CHARS:
        return False
    return single_line(value, MAX_DEVICE_KEY_CHARS) == value


def _bpv_device_keys(entity: GraphEntity) -> tuple[list[str], bool]:
    """The ids the resolver answers for the entity (`graph/resolver.py`): its `external_ref`,
    its `ref_aliases`, the device ids of its `sim_aliases`. Duplicates dropped; the first eight
    and whether more were cut."""
    aliases, sims = entity.attrs.get(REF_ALIASES), entity.attrs.get(ALIASES)
    named: list[object] = [entity.external_ref]
    named += aliases if isinstance(aliases, list) else []
    named += [
        row.get("device_id")
        for row in (sims if isinstance(sims, list) else [])
        if isinstance(row, Mapping)
    ]
    keys = list(dict.fromkeys(key for key in named if isinstance(key, str) and _bpv_key(key)))
    return keys[:MAX_DEVICE_KEYS], len(keys) > MAX_DEVICE_KEYS


def _bpv_role(value: object) -> _BpvRole | None:
    if value == "primary":
        return "primary"
    return "diagnostic" if value == "diagnostic" else None


def _bpv_roles(facts: _BpvFacts, keys: Iterable[str]) -> dict[str, str]:
    """The live driver's word for each channel of the part's devices; the first key that names
    a channel wins."""
    roles: dict[str, str] = {}
    for key in keys:
        for name, role in facts.deps.manager.channel_roles(facts.project_id, key).items():
            roles.setdefault(name, role)
    return roles


def _bpv_channels(
    config: PartConfig | None, live: Mapping[str, str | None], roles: Mapping[str, str]
) -> tuple[list[PartViewChannel], bool]:
    """The part's declared channels, then the ones seen live that its config does not declare;
    the first 64 and whether more were cut."""
    channels: dict[str, PartViewChannel] = {}
    for declared in config.telemetry if config is not None else ():
        name = single_line(declared.name, _BPV_CHANNEL_CHARS)
        if name and name not in channels:
            channels[name] = PartViewChannel(
                name=name,
                unit=_bpv_text(declared.unit, _BPV_SHORT_CHARS),
                display=declared.display,
                range=declared.range,
                role=_bpv_role(roles.get(declared.name)),
                live=declared.name in live,
            )
    for seen, unit in live.items():
        name = single_line(seen, _BPV_CHANNEL_CHARS)
        if name and name not in channels:
            channels[name] = PartViewChannel(
                name=name,
                unit=_bpv_text(unit, _BPV_SHORT_CHARS),
                role=_bpv_role(roles.get(seen)),
                declared=False,
                live=True,
            )
    rows = list(channels.values())
    return rows[:MAX_VIEW_CHANNELS], len(rows) > MAX_VIEW_CHANNELS


def _bpv_bound(part_id: UUID, **fields: Any) -> PartViewBound | None:
    """One bound row; None, logged, for values that do not make one (a source nobody named, a
    number that is not finite)."""
    source = _bpv_text(fields.pop("source", None), _BPV_SHORT_CHARS)
    try:
        return PartViewBound(**fields, source=source or "")
    except ValidationError:
        logger.warning(
            "bound left out, it does not read part=%s slot=%s", part_id, fields.get("slot")
        )
        return None


def _bpv_envelope_rows(part_id: UUID, envelope: Envelope) -> list[tuple[str, PartViewBound | None]]:
    """One envelope as (slot, row) pairs: its limit, warn and nominal bands, then its rate."""
    quantity = _bpv_text(envelope.quantity, _BPV_SHORT_CHARS)
    unit = _bpv_text(envelope.unit, _BPV_SHORT_CHARS)
    rows: list[tuple[str, PartViewBound | None]] = []
    for slot in _BPV_ENVELOPE_SLOTS:
        band = getattr(envelope, slot)
        if band is not None:
            row = _bpv_bound(
                part_id,
                slot=slot,
                quantity=quantity,
                lo=band.lo,
                hi=band.hi,
                unit=unit,
                source=envelope.bounds_source.get(slot),
            )
            rows.append((slot, row))
    if envelope.expected_hz is not None:
        source = envelope.bounds_source.get("expected_hz")
        row = _bpv_bound(
            part_id, slot="rate", quantity=quantity, hz=envelope.expected_hz, source=source
        )
        rows.append(("rate", row))
    return rows


def _bpv_channel_bands(
    part_id: UUID, measured: Mapping[str, MeasuredBand], config: PartConfig | None
) -> list[PartViewBound | None]:
    """A nominal row (and a rate row when it has one) for each measured channel no envelope
    tells: one that is not the part's declared channel of a quantity of `_BPV_TOLD`."""
    rows: list[PartViewBound | None] = []
    declared = config.telemetry if config is not None else ()
    for name, band in measured.items():
        channel, quantity = _bpv_text(name, _BPV_CHANNEL_CHARS), name.rsplit(".", 1)[-1]
        told = channel_for_quantity(declared, quantity) if quantity in _BPV_TOLD else None
        if channel is None or (told is not None and told.name == name):
            continue
        unit = _bpv_text(band.unit, _BPV_SHORT_CHARS)
        rows.append(
            _bpv_bound(
                part_id,
                slot="nominal",
                channel=channel,
                lo=band.lo,
                hi=band.hi,
                unit=unit,
                source="measured",
            )
        )
        if band.hz is not None:
            rows.append(
                _bpv_bound(part_id, slot="rate", channel=channel, hz=band.hz, source="measured")
            )
    return rows


def _bpv_bounds(
    part_id: UUID, envelopes: Sequence[Envelope], inputs: EnvelopeInputs | None
) -> tuple[list[PartViewBound], list[PartViewBound], bool]:
    """(limits, bands, whether either was cut): `limit` and `warn` bounds are limits, `nominal`
    bands and rates are bands, each with where it came from."""
    told = [pair for envelope in envelopes for pair in _bpv_envelope_rows(part_id, envelope)]
    limits = [row for slot, row in told if row is not None and slot in ("limit", "warn")]
    bands = [row for slot, row in told if row is not None and slot in ("nominal", "rate")]
    measured, config = (inputs.measured, inputs.config) if inputs is not None else ({}, None)
    bands += [row for row in _bpv_channel_bands(part_id, measured, config) if row is not None]
    cut = len(limits) > MAX_VIEW_BOUNDS or len(bands) > MAX_VIEW_BOUNDS
    return limits[:MAX_VIEW_BOUNDS], bands[:MAX_VIEW_BOUNDS], cut


def _bpv_in_graph(entity: GraphEntity) -> bool:
    return entity.attrs.get(IN_GRAPH) is not False


def _bpv_name(entity: GraphEntity, fallback: str) -> str:
    """The entity's name as one printable line; `fallback` where nothing printable is left."""
    return single_line(entity.name, _BPV_NAME_CHARS) or fallback


def _bpv_part_view(part: GraphEntity, robot: GraphEntity | None, facts: _BpvFacts) -> PartViewRow:
    """One hardware part's row. `robot` is its robot when the viewer may see it."""
    keys, cut_keys = _bpv_device_keys(part)
    session_id = facts.live.sessions.get(part.id)
    inputs = facts.loaded.get(part.id)
    channels, cut_channels = _bpv_channels(
        inputs.config if inputs is not None else None,
        facts.live.channels.get(part.id, {}),
        _bpv_roles(facts, keys) if session_id is not None else {},
    )
    limits, bands, cut_bounds = _bpv_bounds(part.id, facts.envelopes.get(part.id, ()), inputs)
    cad_node_id, group = facts.groups.get(part.id, (None, None))
    return PartViewRow(
        entity_id=part.id,
        name=_bpv_name(part, _BPV_PART_NAME),
        model=_bpv_text(part.attrs.get("model"), _BPV_MODEL_CHARS),
        root_id=part.id if robot is None else robot.id,
        robot_id=None if robot is None else robot.id,
        robot_name=None if robot is None else _bpv_name(robot, _BPV_ROBOT_NAME),
        robot_in_graph=None if robot is None else _bpv_in_graph(robot),
        in_graph=_bpv_in_graph(part),
        device_keys=keys,
        channels=channels,
        limits=limits,
        bands=bands,
        status=_bpv_status(
            _bpv_devices(part, robot, facts.memory, plain=False),
            facts.memory.dismissed,
            plain=False,
            session_id=session_id,
            linked=_bpv_connected(robot, facts.computers),
        ),
        subassembly=group,
        cad_node_id=cad_node_id,
        truncated=cut_keys or cut_channels or cut_bounds,
        cad_link=facts.links.get(part.id),
    )


def _bpv_plain_view(robot: GraphEntity, facts: _BpvFacts) -> PartViewRow:
    """The row of a Physical Robot that holds no part: a plain connection."""
    keys, cut_keys = _bpv_device_keys(robot)
    return PartViewRow(
        entity_id=robot.id,
        name=_bpv_name(robot, _BPV_ROBOT_NAME),
        model=_bpv_text(robot.attrs.get("model"), _BPV_MODEL_CHARS),
        root_id=robot.id,
        in_graph=_bpv_in_graph(robot),
        plain=True,
        device_keys=keys,
        status=_bpv_status(
            _bpv_devices(robot, None, facts.memory, plain=True),
            facts.memory.dismissed,
            plain=True,
            session_id=facts.live.roots.get(robot.id),
            linked=_bpv_connected(robot, facts.computers),
        ),
        truncated=cut_keys,
    )


async def _bpv_inputs(
    db: AsyncSession, project_id: UUID, part_ids: Sequence[UUID]
) -> dict[UUID, EnvelopeInputs]:
    """Every part's config, definition, scene joint and measured bands, in one read for all of
    them. An inconsistent config entry is a conflict for whoever edits it (409 there); here it
    costs the channels and bounds, never the rows."""
    try:
        return await load_envelope_inputs(db, project_id, part_ids)
    except APIError as exc:
        logger.warning(
            "part inputs unreadable, rows carry no channels or bounds project=%s code=%s",
            project_id,
            exc.code,
        )
        return {}


async def _bpv_facts(
    db: AsyncSession,
    deps: BenchDeps,
    project_id: UUID,
    viewer_id: UUID,
    part_ids: Sequence[UUID],
    robot_ids: Collection[UUID] = (),
) -> _BpvFacts:
    loaded = await _bpv_inputs(db, project_id, part_ids)
    return _BpvFacts(
        project_id=project_id,
        deps=deps,
        loaded=loaded,
        envelopes=await part_envelopes(
            db, project_id, part_ids, envelopes=_BPV_ENVELOPES, loaded=loaded, quantities=_BPV_TOLD
        ),
        groups=await subassemblies_of(db, project_id, part_ids),
        links=await cad_links_of(db, project_id, part_ids),
        live=await _bpv_live(db, deps, project_id, viewer_id),
        memory=await _bpv_memory(db, project_id, viewer_id),
        computers=await ready_robot_computers(db, project_id, viewer_id, robot_ids),
    )


async def part_views(
    db: AsyncSession,
    deps: BenchDeps,
    project_id: UUID,
    viewer_id: UUID,
    *,
    roots: Sequence[UUID] = (),
) -> PartViewsOut:
    """One row per hardware part `viewer_id` can see in the project, in wire order; with
    `roots`, the rows whose `entity_id` or `root_id` is one of them (an unknown, foreign or
    hidden root matches nothing). `complete` is False when more than 256 rows matched.

    Read only. The viewer is bound onto the scope this is called under for every read below,
    so a caller with nothing bound is still read as `viewer_id`."""
    wanted = tuple(dict.fromkeys(roots))
    with bind_scope(replace(current_scope(project_id), viewer_id=viewer_id)):
        rows = await _bpv_rows(db, project_id, viewer_id, wanted)
        robots = {robot.id for robot in [*rows.owners.values(), *rows.plain]}
        part_ids = [part.id for part in rows.parts]
        facts = await _bpv_facts(db, deps, project_id, viewer_id, part_ids, robots)
    views = [_bpv_part_view(part, rows.owners.get(part.id), facts) for part in rows.parts]
    views += [_bpv_plain_view(robot, facts) for robot in rows.plain]
    return PartViewsOut(parts=views, complete=rows.complete)
