"""SOLUSDEV-330 P8-10: run pins (spec 1.14; docs/api/bench-runs.md "The run's twin").

While one of the person's own runs is `running`, the bench PUTs its twin's roots and parts; the
server builds the twin itself (`assemble_twin`, in the recorder's scope) and stores it whole in
`bench_run_twin_pins`, at most `PIN_PUTS_PER_RUN` times and `PIN_MAX_BYTES` bytes. A recorded run
keeps drawing that version after a re-sync. Every read answers the stored pin filtered for its
reader (decision 17): the bodies, roots and groups they may read, and part facts only for a part
of their visible manifest of the run on a CAD node they may read. A pinned mesh is served only
through a body the reader keeps. No connector call; every query filtered by project and team.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Final
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope, resolve_scope
from solus_api.livebench.cad_links import cad_links_of
from solus_api.livebench.runs import store
from solus_api.livebench.runs.capture import LOST_AFTER_SECONDS
from solus_api.livebench.runs.run_visibility import load_visible
from solus_api.livebench.twin import twin_types as tt
from solus_api.livebench.twin.twin_service import assemble_twin
from solus_api.models import BenchRunTwinPin, CadTwinMesh, GraphEntity, utcnow

if TYPE_CHECKING:
    from solus_api.deps import ProjectContext
    from solus_api.storage import ArtifactStore

logger = logging.getLogger("solus.livebench.twin.pins")

_TP_NOT_FOUND: Final = "Run not found"  # = store.record's: a run that is not the caller's to pin
_TP_NO_PIN: Final = "This run has no pinned twin"


def _tp_where(run_id: UUID, project_id: UUID, team_id: UUID) -> tuple[ColumnElement[bool], ...]:
    return (
        BenchRunTwinPin.run_id == run_id,
        BenchRunTwinPin.project_id == project_id,
        BenchRunTwinPin.team_id == team_id,
    )


async def _tp_run(session: AsyncSession, scope: GraphReadScope, run_id: UUID) -> GraphEntity:
    """The run as `scope`'s viewer may read it (`store.record`: 404 otherwise)."""
    with bind_scope(scope):
        return await store.record(session, scope.project_id, run_id)


def _tp_running(entity: GraphEntity, held: bool) -> bool:
    """`running`, and not lost: a capture of this process holds it, or its last save is younger
    than `LOST_AFTER_SECONDS` (the run routes' heartbeat rule, which reads a lost run
    `interrupted`)."""
    fresh = utcnow() - entity.updated_at <= timedelta(seconds=LOST_AFTER_SECONDS)
    return store.summary(entity).status == "running" and (held or fresh)


async def _tp_store(
    session: AsyncSession, ctx: ProjectContext, run_id: UUID, twin: tt.TwinOut
) -> int | None:
    """The pin stored (a first one, or a replacement counted in `puts`); its `puts`, or None when
    the run already holds `PIN_PUTS_PER_RUN` (decided in the statement, so two PUTs cannot both
    take the last one)."""
    who = {"run_id": run_id, "project_id": ctx.project.id, "team_id": ctx.team.id}
    pin = twin.model_dump(mode="json")
    row = insert(BenchRunTwinPin).values(**who, pinned_by=ctx.user.id, pin=pin)
    again = {"pin": row.excluded.pin, "pinned_by": row.excluded.pinned_by}
    upsert = row.on_conflict_do_update(
        index_elements=[BenchRunTwinPin.run_id],
        set_={**again, "puts": BenchRunTwinPin.puts + 1, "updated_at": func.now()},
        where=and_(BenchRunTwinPin.puts < tt.PIN_PUTS_PER_RUN, *_tp_where(**who)),
    ).returning(BenchRunTwinPin.puts)
    puts: int | None = await session.scalar(upsert)
    return puts


async def pin_twin(
    session: AsyncSession, ctx: ProjectContext, run_id: UUID, body: tt.TwinPinIn, *, held: bool
) -> tuple[tt.TwinOut, int] | None:
    """Pin the twin of `body`'s roots and parts to the caller's running run: the stored pin and
    its `puts`, or None past `PIN_PUTS_PER_RUN` (the route's 429). 404 for a run that is not
    the caller's to read or that they did not record, 409 `run_not_running`, 413
    `pin_too_large` (counted in bytes). `held`: a capture of this process holds the run."""
    project_id, team_id = ctx.project.id, ctx.team.id
    scope = await resolve_scope(session, project_id, ctx.user.id)
    entity = await _tp_run(session, scope, run_id)
    if entity.attrs.get(store.RECORDED_BY) != str(ctx.user.id):
        raise APIError(404, "not_found", _TP_NOT_FOUND)
    if not _tp_running(entity, held):
        raise APIError(409, "run_not_running", "The run is not recording")
    done = select(BenchRunTwinPin.puts).where(*_tp_where(run_id, project_id, team_id))
    if (await session.scalar(done) or 0) >= tt.PIN_PUTS_PER_RUN:
        return None  # before the twin is built: a refusal costs no read
    built = await assemble_twin(session, scope, team_id, body.roots, body.parts)
    twin = built.model_copy(update={"pinned": True})
    size = len(twin.model_dump_json().encode())
    if size > tt.PIN_MAX_BYTES:
        logger.warning("run twin pin too large run=%s bytes=%s", run_id, size)
        raise APIError(413, "pin_too_large", "The twin is too large to pin to this run")
    puts = await _tp_store(session, ctx, run_id, twin)
    return None if puts is None else (twin, puts)


# ------------------------------------------------------------------ the reader's view of a pin


@dataclass(frozen=True)
class _TpSight:
    """What the reader may read of the rows a pin names: `readable` (live or tombstoned, in
    their scope) and `gone` (no row any more: hard-deleted)."""

    readable: frozenset[UUID]
    gone: frozenset[UUID]

    def node_kept(self, node_id: UUID) -> bool:
        """A CAD node's body or root stays: readable, or gone (drawn with no name)."""
        return node_id in self.readable or node_id in self.gone


async def _tp_load(
    session: AsyncSession, project_id: UUID, team_id: UUID, run_id: UUID
) -> tt.TwinOut | None:
    query = select(BenchRunTwinPin.pin).where(*_tp_where(run_id, project_id, team_id))
    if (stored := await session.scalar(query)) is None:
        return None
    try:
        return tt.TwinOut.model_validate(stored)
    except ValidationError:
        logger.error("run twin pin unreadable project=%s run=%s", project_id, run_id)
        return None


async def _tp_sight(session: AsyncSession, scope: GraphReadScope, pin: tt.TwinOut) -> _TpSight:
    named = {body.cad_node_id for body in pin.bodies} | {root.id for root in pin.roots}
    named |= {root.robot_id for root in pin.roots if root.robot_id is not None}
    named |= {link.cad_node_id for link in pin.links} | {group.id for group in pin.groups}
    ids = select(GraphEntity.id).where(GraphEntity.id.in_(named))
    present = set(await session.scalars(ids.where(GraphEntity.project_id == scope.project_id)))
    readable = frozenset(await session.scalars(ids.where(scope.entity_predicate())))
    return _TpSight(readable, frozenset(named - present))


def _tp_root(root: tt.TwinRootOut, sight: _TpSight) -> tt.TwinRootOut | None:
    """A `cad` root by its node; an `auto` or `scene_model` root also by its robot (which must be
    a row the reader may read: a robot's id is never answered otherwise)."""
    robots = [root.robot_id] if root.robot_id is not None else []
    if root.kind == "scene_model":
        robots.append(root.id)
    elif not sight.node_kept(root.id):
        return None
    if any(robot not in sight.readable for robot in robots):
        return None
    return root.model_copy(update={"name": ""}) if root.id in sight.gone else root


def _tp_body(body: tt.TwinBody, sight: _TpSight, ids: set[UUID], moved: set[UUID]) -> tt.TwinBody:
    """A kept body: a parent, joint or group that went is cut; one whose node row is gone keeps
    its matrix and box, with no name and no mesh."""
    gone = {"name": "", "mesh": None, "reason": "not_in_workspace"}
    group = body.group_id
    cut = {
        "parent_body": body.parent_body if body.parent_body in ids else None,
        "joint_id": body.joint_id if body.joint_id in moved else None,
        "group_id": group if group is not None and sight.node_kept(group) else None,
    }
    return body.model_copy(update=cut | (gone if body.cad_node_id in sight.gone else {}))


def _tp_geometry(pin: tt.TwinOut, sight: _TpSight) -> tt.TwinOut:
    """The roots, bodies, joints and groups the reader keeps; every id a kept row names is
    itself kept."""
    roots = [kept for root in pin.roots if (kept := _tp_root(root, sight)) is not None]
    rooted = {root.id for root in roots}
    shown = [b for b in pin.bodies if b.root_id in rooted and sight.node_kept(b.cad_node_id)]
    ids = {body.cad_node_id for body in shown}
    joints = [j for j in pin.joints if j.parent_body in ids and j.child_body in ids]
    moved = {joint.id for joint in joints}
    bodies = [_tp_body(body, sight, ids, moved) for body in shown]
    named = {body.group_id for body in bodies}
    unnamed = {"name": ""}  # a group whose node row is gone, as a gone body
    groups = [g.model_copy(update=unnamed if g.id in sight.gone else {}) for g in pin.groups]
    groups = [group for group in groups if group.id in named]
    update = {"roots": roots, "bodies": bodies, "joints": joints, "groups": groups}
    return pin.model_copy(update=update)


async def _tp_parts(
    session: AsyncSession, entity: GraphEntity, viewer_id: UUID, artifacts: ArtifactStore, ttl: int
) -> frozenset[UUID]:
    """The parts of the reader's visible manifest of the run (`run_visibility.load_visible`);
    none when it cannot be read (no checkpoint yet, its bytes gone): part facts fail closed."""
    try:
        manifest = await load_visible(session, artifacts, entity, viewer_id, ttl)
    except APIError as refused:
        logger.info("run twin pin manifest unread run=%s code=%s", entity.id, refused.code)
        return frozenset()
    return frozenset(part.entity_id for part in manifest.parts)


async def _tp_links(
    session: AsyncSession,
    scope: GraphReadScope,
    links: Sequence[tt.CadLinkOut],
    parts: Collection[UUID],
) -> list[tt.CadLinkOut]:
    """The pinned broken `links` whose CAD end is the link of one of `parts` (a link row names
    no part: its part is found through the graph's link, read in the reader's scope)."""
    if not links or not parts:
        return []
    with bind_scope(scope):
        found = await cad_links_of(session, scope.project_id, parts)
    ends = {link.cad_node_id for link in found.values()}
    return [link for link in links if link.cad_node_id in ends]


async def _tp_part_facts(
    session: AsyncSession,
    scope: GraphReadScope,
    pin: tt.TwinOut,
    sight: _TpSight,
    parts: frozenset[UUID],
) -> tt.TwinOut:
    """`linked_part_id`, bindings and broken links only for a part of `parts` on a CAD node the
    reader may read (a body drawn as gone names no part)."""
    nodes = sight.readable & {body.cad_node_id for body in pin.bodies}  # kept and named
    moved = {None} | {joint.id for joint in pin.joints}
    bodies = [
        body.model_copy(update={"linked_part_id": None})
        if body.linked_part_id not in parts or body.cad_node_id not in nodes
        else body
        for body in pin.bodies
    ]
    bindings = [
        b
        for b in pin.bindings
        if b.part_id in parts and b.cad_node_id in nodes and b.joint_id in moved
    ]
    readable = [link for link in pin.links if link.cad_node_id in sight.readable]
    links = await _tp_links(session, scope, readable, parts)
    return pin.model_copy(update={"bodies": bodies, "bindings": bindings, "links": links})


async def read_pinned_twin(
    session: AsyncSession,
    ctx: ProjectContext,
    run_id: UUID,
    *,
    artifacts: ArtifactStore,
    ttl_seconds: int,
) -> tt.TwinOut:
    """The run's pin as the caller may read it; 404 for a run they may not read or with no pin."""
    scope = await resolve_scope(session, ctx.project.id, ctx.user.id)
    entity = await _tp_run(session, scope, run_id)
    pin = await _tp_load(session, scope.project_id, ctx.team.id, run_id)
    if pin is None:
        raise APIError(404, "not_found", _TP_NO_PIN)
    sight = await _tp_sight(session, scope, pin)
    with bind_scope(scope):
        parts = await _tp_parts(session, entity, ctx.user.id, artifacts, ttl_seconds)
    return await _tp_part_facts(session, scope, _tp_geometry(pin, sight), sight, parts)


async def pinned_mesh(
    session: AsyncSession,
    scope: GraphReadScope,
    team_id: UUID,
    run_id: UUID,
    mesh_id: UUID,
    node_id: UUID,
) -> UUID | None:
    """The artifact of `mesh_id` drawn for `node_id` on the pinned twin of `run_id`, or None (the
    route's 404): a run the reader may not read or with no pin, a body they do not keep or whose
    pinned mesh is another, a mesh not ready. No revision match: the pin names the mesh."""
    try:
        await _tp_run(session, scope, run_id)
    except APIError:
        return None
    pin = await _tp_load(session, scope.project_id, team_id, run_id)
    if pin is None:
        return None
    kept = _tp_geometry(pin, await _tp_sight(session, scope, pin))
    meshes = {body.cad_node_id: body.mesh for body in kept.bodies if body.mesh is not None}
    if node_id not in meshes or meshes[node_id].mesh_id != mesh_id:
        return None
    artifact: UUID | None = await session.scalar(
        select(CadTwinMesh.artifact_id).where(
            CadTwinMesh.id == mesh_id,
            CadTwinMesh.project_id == scope.project_id,
            CadTwinMesh.team_id == team_id,
            CadTwinMesh.status == "ready",
        )
    )
    return artifact
