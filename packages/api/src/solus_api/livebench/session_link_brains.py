"""SOLUSDEV-330 P3: the brain names on a presented session's link rows (docs/api/bench-sessions.md
section 7, `links`).

A row's `brain_id` is the live endpoint brain its `device_ref` names
(`hardware.topology.endpoint_id`), where the bound viewer may see it. A host-stamped row (its
`clock.stamped_by` is `host`) is labelled with the name of the one reviewed host computer above
that endpoint: the host edges `host_topology` writes run host -> its USB bus -> endpoint. Every
read is the caller's: `current_scope` is whatever the route bound, so a teammate never reads a
brain or a host another member keeps out of the graph. At most four statements a call, whatever
the number of rows; none for rows that name no device.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from types import MappingProxyType
from typing import Any, Final, NamedTuple
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import ColumnElement, and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import single_line
from solus_api.graph import kinds
from solus_api.graph.read_scope import GraphReadScope, current_scope
from solus_api.hardware.ssh_host_facts import SshFacts
from solus_api.hardware.topology import HOST_MARKER, MARKER, RELATION, endpoint_id
from solus_api.models import GraphEdge, GraphEntity

#: `SessionLinkOut.label`'s cap.
_LABEL_CHARS: Final = 160
_HOST_KIND: Final = "host"
#: a robot computer's device ref prefix and its brain's channel (`hardware.ssh_hosts.PREFIX`)
_SSH_PREFIX: Final = "ssh"


class LinkBrain(NamedTuple):
    """What a link row of one device ref reads of the graph. `via_brain_id` (P10): the robot
    computer a brain is reached through."""

    brain_id: UUID | None
    label: str | None
    via_brain_id: UUID | None = None

    def fields(self) -> dict[str, str | None]:
        """The keys of a dumped row this sets, as the wire holds them: `via_brain_id` only for
        a brain reached through a robot computer (any other row dumps as before P10)."""
        brain = None if self.brain_id is None else str(self.brain_id)
        if self.via_brain_id is None:
            return {"brain_id": brain, "label": self.label}
        return {"brain_id": brain, "label": self.label, "via_brain_id": str(self.via_brain_id)}


class _LkbSeen(NamedTuple):
    """A live brain the viewer may see: its name, and its SSH facts as stored (or None)."""

    name: str
    ssh: object


#: P10: the statements a call makes at most: the brains, the host labels' three, the computers
LINK_BRAIN_STATEMENTS: Final = 6


#: No brain read: `present_session`'s default.
NO_LINK_BRAINS: Final[Mapping[str, LinkBrain]] = MappingProxyType({})


async def link_brains(
    db: AsyncSession, project_id: UUID, rows: Sequence[Mapping[str, Any]]
) -> dict[str, LinkBrain]:
    """Each row's device ref -> its brain and its host's name, under `current_scope`. A row with
    no `device_ref` gets no key and, with no such row at all, nothing is read."""
    refs = {str(row["device_ref"]) for row in rows if row.get("device_ref")}
    if not refs:
        return {}
    scope = current_scope(project_id)
    endpoints = {ref: endpoint_id(project_id, ref) for ref in refs}
    found = await db.execute(
        select(GraphEntity.id, GraphEntity.name, GraphEntity.attrs[_SSH_PREFIX]).where(
            _lkb_brains(scope, endpoints.values())
        )
    )
    seen = {brain: _LkbSeen(name, ssh) for brain, name, ssh in found.tuples()}
    stamped = {endpoints[ref] for ref in _lkb_host_stamped(rows)} & set(seen)
    labels: dict[UUID, str | None] = {
        **await _lkb_host_labels(db, scope, stamped),
        **_lkb_ssh_labels(endpoints, seen),
    }
    # a brain a host or a computer already names is reached through no computer
    behind = {brain for brain in endpoints.values() if brain in seen and brain not in labels}
    vias = await _lkb_computers(db, scope, behind)
    return {ref: _lkb_brain(brain, seen, labels, vias) for ref, brain in endpoints.items()}


def _lkb_ssh_labels(
    endpoints: Mapping[str, UUID], seen: Mapping[UUID, _LkbSeen]
) -> dict[UUID, str | None]:
    """Each robot computer's (`ssh:<fp>`) brain the viewer sees -> its `ssh.host` label."""
    computers = (brain for ref, brain in endpoints.items() if ref.startswith(f"{_SSH_PREFIX}:"))
    return {brain: _lkb_ssh_label(seen[brain].ssh) for brain in computers if brain in seen}


def _lkb_ssh_label(ssh: object) -> str | None:
    """A robot computer's `ssh.host` label on one capped line; None for malformed facts."""
    try:
        facts = SshFacts.model_validate(ssh)
    except ValidationError:
        return None
    return single_line(facts.host, _LABEL_CHARS) or None


def _lkb_brain(
    brain: UUID,
    seen: Mapping[UUID, _LkbSeen],
    labels: Mapping[UUID, str | None],
    vias: Mapping[UUID, tuple[UUID, str | None]],
) -> LinkBrain:
    """A row's brain as the viewer reads it: none for a brain they may not see; a brain reached
    through a computer the viewer sees reads `<name> (through <label>)` and that computer."""
    if brain not in seen:
        return LinkBrain(None, None)
    if brain not in vias:
        return LinkBrain(brain, labels.get(brain))
    computer, through = vias[brain]
    named = f"{seen[brain].name} (through {through})" if through else None
    return LinkBrain(brain, single_line(named, _LABEL_CHARS) if named else None, computer)


async def _lkb_computers(
    db: AsyncSession, scope: GraphReadScope, brains: set[UUID]
) -> dict[UUID, tuple[UUID, str | None]]:
    """Each of `brains` reached through exactly one robot computer the viewer sees (the edge the
    topology writes for an identity item's `via`) -> that computer and its label. One
    statement, none with no brain."""
    if not brains:
        return {}
    found = await db.execute(
        select(GraphEdge.dst_id, GraphEntity.id, GraphEntity.attrs["ssh"])
        .join(GraphEntity, GraphEntity.id == GraphEdge.src_id)
        .where(
            GraphEdge.project_id == scope.project_id,
            GraphEdge.dst_id.in_(list(brains)),
            GraphEdge.relation_type == RELATION,
            GraphEdge.attrs["managed_by"].astext == MARKER,
            GraphEdge.deleted_at.is_(None),
            scope.entity_predicate(),
            GraphEntity.kind == kinds.HARDWARE_BRAIN,
            GraphEntity.deleted_at.is_(None),
            GraphEntity.attrs["channel"].astext == _SSH_PREFIX,
        )
    )
    computers: defaultdict[UUID, dict[UUID, object]] = defaultdict(dict)
    for brain, computer, ssh in found.tuples():
        computers[brain][computer] = ssh
    return {
        brain: (computer, _lkb_ssh_label(ssh))
        for brain, above in computers.items()
        if len(above) == 1
        for computer, ssh in above.items()
    }


def _lkb_brains(scope: GraphReadScope, ids: Collection[UUID]) -> ColumnElement[bool]:
    """The live brains among `ids` this scope's viewer may see."""
    return and_(
        scope.entity_predicate(),
        GraphEntity.id.in_(list(ids)),
        GraphEntity.kind == kinds.HARDWARE_BRAIN,
        GraphEntity.deleted_at.is_(None),
    )


def _lkb_host_stamped(rows: Sequence[Mapping[str, Any]]) -> set[str]:
    """The device refs of the rows whose packets the host stamped."""
    return {
        str(row["device_ref"])
        for row in rows
        if row.get("device_ref") and (row.get("clock") or {}).get("stamped_by") == "host"
    }


async def _lkb_host_labels(
    db: AsyncSession, scope: GraphReadScope, endpoints: set[UUID]
) -> dict[UUID, str]:
    """Each of `endpoints` with exactly one visible reviewed host above it -> that host's name
    on one line. Three statements, none with no endpoint."""
    if not endpoints:
        return {}
    buses = await _lkb_parents(db, scope.project_id, endpoints)
    hosts = await _lkb_parents(
        db, scope.project_id, {bus for found in buses.values() for bus in found}
    )
    names = await _lkb_host_names(db, scope, {host for found in hosts.values() for host in found})
    labels: dict[UUID, str] = {}
    for endpoint in endpoints:
        above = {host for bus in buses[endpoint] for host in hosts[bus] if host in names}
        label = single_line(names[next(iter(above))], _LABEL_CHARS) if len(above) == 1 else ""
        if label:
            labels[endpoint] = label
    return labels


async def _lkb_parents(
    db: AsyncSession, project_id: UUID, children: set[UUID]
) -> defaultdict[UUID, set[UUID]]:
    """Each of `children` -> the sources of the live reviewed host edges into it."""
    parents: defaultdict[UUID, set[UUID]] = defaultdict(set)
    if not children:
        return parents
    found = await db.execute(
        select(GraphEdge.src_id, GraphEdge.dst_id).where(
            GraphEdge.project_id == project_id,
            GraphEdge.dst_id.in_(list(children)),
            GraphEdge.attrs["managed_by"].astext == HOST_MARKER,
            GraphEdge.origin == "manual",
            GraphEdge.source_id.is_(None),
            GraphEdge.deleted_at.is_(None),
        )
    )
    for src, dst in found.tuples():
        parents[dst].add(src)
    return parents


async def _lkb_host_names(
    db: AsyncSession, scope: GraphReadScope, candidates: set[UUID]
) -> dict[UUID, str]:
    """The visible host computers among `candidates`, by id, with their names."""
    if not candidates:
        return {}
    found = await db.execute(
        select(GraphEntity.id, GraphEntity.name).where(
            _lkb_brains(scope, candidates), GraphEntity.attrs["brain_kind"].astext == _HOST_KIND
        )
    )
    return dict(found.tuples().all())
