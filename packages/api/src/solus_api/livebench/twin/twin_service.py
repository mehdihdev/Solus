"""SOLUSDEV-330 P8-09: the twin read's assembly, the add menu's CAD rows, and the check a mesh
read passes (spec 1.4, 1.5, 1.13; docs/api/bench-scene.md "The twin").

Reads only, in the viewer's scope (`graph/read_scope.py`), from the synced copy and the mesh
rows Solus already made: no connector call, no row written. `assemble_twin` takes the walk
(`twin_walk.walk_twin`, which filters the part ids first: a hidden part adds nothing), then
gives each body its mesh or why it has none (at most `TWIN_MAX_TRIANGLES` in walk order, the
rest `over_twin_cap`), each linked bench part its binding (`twin_bindings.derive_binding`),
the broken links, and the newest sync time of the bodies' sources. Names are one bounded line.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Final, cast
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import single_line
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.cad_links import cad_links_of
from solus_api.livebench.findings.envelopes import (
    EnvelopeInputs,
    build_envelope,
    load_envelope_inputs,
)
from solus_api.livebench.scene.part_bindings import finite_number
from solus_api.livebench.twin import twin_types as tt
from solus_api.livebench.twin.twin_bindings import BindingJointFacts, BindingPart, derive_binding
from solus_api.livebench.twin.twin_meshes import BodyMesh, body_meshes
from solus_api.livebench.twin.twin_walk import TwinWalk, walk_twin
from solus_api.models import CadTwinMesh, Domain, GraphEntity, Source
from solus_api.orchestration.gateway import default_orchestration_config

logger = logging.getLogger("solus.livebench.twin.service")

_TS_POSITION: Final = "position"
_TS_ENVELOPES: Final = default_orchestration_config().envelopes  # = the part views' read
_TS_JOINT_ROWS: Final = 256  # generated joint rows read for one twin (one per moving body)
_TS_JOINT_KINDS: Final = ("revolute", "prismatic")
_TS_XYZ: Final = 3
_TS_CAD_ORIGIN: Final = "connector"
_TsGenerated = dict[UUID, BindingJointFacts]  # child body -> the generated joint that moves it


async def assemble_twin(
    db: AsyncSession,
    scope: GraphReadScope,
    team_id: UUID,
    root_ids: Sequence[UUID],
    part_ids: Sequence[UUID],
) -> tt.TwinOut:
    """The twin of `root_ids` and the bench's `part_ids`, read in `scope` (1.4's rules)."""
    walk = await walk_twin(db, scope, root_ids, part_ids)
    leaves = [walk.leaves[body.cad_node_id] for body in walk.bodies]
    meshes = await body_meshes(db, project_id=scope.project_id, team_id=team_id, leaves=leaves)
    generated = await _ts_generated(db, scope, walk.bodies)
    bodies = [
        b.model_copy(update={"joint_id": generated[b.cad_node_id].joint_id})
        if b.cad_node_id in generated
        else b
        for b in _ts_meshed(walk.bodies, meshes)
    ]
    joints = _ts_joints(walk, generated)
    return tt.TwinOut(
        roots=list(walk.roots),
        bodies=bodies,
        joints=joints,
        groups=list(walk.groups),
        bindings=await _ts_bindings(db, scope.project_id, walk, joints, generated),
        links=await _ts_broken(db, scope, walk.parts),
        synced_at=await _ts_synced_at(db, scope.project_id, team_id, walk),
        cut=walk.cut,
    )


def _ts_meshed(bodies: Sequence[tt.TwinBody], meshes: Mapping[UUID, BodyMesh]) -> list[tt.TwinBody]:
    """Each body with its mesh or its reason; ready meshes count against `TWIN_MAX_TRIANGLES`
    in walk order, and one that would pass it is `over_twin_cap` (drawn as its box). A body
    with no size keeps `no_size`: it has nowhere to be drawn."""
    drawn, out = 0, []
    for body in bodies:
        found = meshes.get(body.cad_node_id)
        if found is None or body.reason == "no_size":
            out.append(body)
            continue
        mesh, reason = found.mesh, found.reason
        count = (mesh.triangles or 0) if mesh is not None and mesh.status == "ready" else 0
        if drawn + count > tt.TWIN_MAX_TRIANGLES:
            mesh, reason = None, "over_twin_cap"
        else:
            drawn += count
        out.append(body.model_copy(update={"mesh": mesh, "reason": reason}))
    return out


async def _ts_synced_at(
    db: AsyncSession, project_id: UUID, team_id: UUID, walk: TwinWalk
) -> datetime | None:
    """The newest `last_synced_at` among the bodies' sources (this project and team)."""
    ids = {node.source_id for node in walk.leaves.values() if node.source_id is not None}
    newest = select(func.max(Source.last_synced_at)).where(
        Source.id.in_(ids), Source.project_id == project_id, Source.team_id == team_id
    )
    return cast(datetime | None, await db.scalar(newest))


# ------------------------------------------------------------------------ generated joints


def _ts_vector(value: object) -> tuple[float, float, float] | None:
    numbers = [finite_number(v) for v in value] if isinstance(value, list) else []
    if len(numbers) != _TS_XYZ or None in numbers:
        return None
    return cast(tuple[float, float, float], tuple(numbers))


def _ts_joint_facts(
    row: GraphEntity, parents: Mapping[UUID, UUID | None]
) -> BindingJointFacts | None:
    """A generated joint whose child is a body of this twin with a parent in the mate tree, and
    whose parent is that one; its type, frame and limits validated. None otherwise."""
    attrs = row.attrs or {}
    axis, origin = _ts_vector(attrs.get("axis")), _ts_vector(attrs.get("origin_m"))
    lower, upper = finite_number(attrs.get("lower")), finite_number(attrs.get("upper"))
    tree = {str(body): str(up) for body, up in parents.items() if up is not None}
    agrees = tree.get(str(attrs.get("child_part_id"))) == str(attrs.get("parent_part_id"))
    if not agrees or axis is None or origin is None or lower is None or upper is None:
        return None
    kind = attrs.get("type")
    if kind not in _TS_JOINT_KINDS:
        return None
    return BindingJointFacts(row.id, cast(tt.JointKind, kind), axis, origin, lower, upper)


async def _ts_generated(
    db: AsyncSession, scope: GraphReadScope, bodies: Sequence[tt.TwinBody]
) -> _TsGenerated:
    """The generated `joint` entities (`simulation/model_job.py`) that move a body of this twin,
    read in the viewer's scope; the first by id per body."""
    parents = {body.cad_node_id: body.parent_body for body in bodies}
    if not parents:
        return {}
    rows = await db.scalars(
        select(GraphEntity)
        .where(GraphEntity.kind == kinds.JOINT, GraphEntity.deleted_at.is_(None))
        .where(scope.entity_predicate())
        .where(GraphEntity.attrs["child_part_id"].as_string().in_([str(b) for b in parents]))
        .order_by(GraphEntity.id)
        .limit(_TS_JOINT_ROWS)
    )
    found: _TsGenerated = {}
    for row in rows:
        facts = _ts_joint_facts(row, parents)
        if facts is not None:
            found.setdefault(UUID(str(row.attrs["child_part_id"])), facts)
    return found


def _ts_joints(walk: TwinWalk, generated: _TsGenerated) -> list[tt.TwinJoint]:
    """The mate tree's joints, each body's generated joint in place of its mate (it wins,
    `from_mate_order` False), in the walk's order."""
    parents = {body.cad_node_id: body.parent_body for body in walk.bodies}
    made = {
        child: tt.TwinJoint(
            id=facts.joint_id,
            kind=facts.kind,
            parent_body=cast(UUID, parents[child]),
            child_body=child,
            axis=list(facts.axis),
            origin_m=list(facts.origin_m),
            from_mate_order=False,
        )
        for child, facts in generated.items()
    }
    kept = [made.get(joint.child_body, joint) for joint in walk.joints]
    told = {joint.child_body for joint in walk.joints}
    return kept + [joint for child, joint in made.items() if child not in told]


async def _ts_limits(
    db: AsyncSession, project_id: UUID, part_id: UUID, inputs: EnvelopeInputs
) -> tuple[float | None, float | None]:
    """The part's own position limits: its config, then its definition (no scene, no sim)."""
    envelope = await build_envelope(
        db,
        project_id,
        part_id,
        _TS_POSITION,
        config=inputs.config,
        definition=inputs.definition,
        scene_joint=None,
        expected=None,
        baseline_run=None,
        envelopes=_TS_ENVELOPES,
    )
    limit = envelope.limit if envelope is not None else None
    return (limit.lo, limit.hi) if limit is not None else (None, None)


async def _ts_part(
    db: AsyncSession, project_id: UUID, part_id: UUID, inputs: EnvelopeInputs | None, links: int
) -> BindingPart:
    """What a binding reads of one part: every channel whose last segment is `position` (two
    told from none), its own limits, its zero and direction (its calibration's two twin keys)."""
    config = inputs.config if inputs is not None else None
    channels = config.telemetry if config is not None else ()
    named = tuple(c.name for c in channels if c.name.rsplit(".", 1)[-1] == _TS_POSITION)
    lower, upper = (
        await _ts_limits(db, project_id, part_id, inputs) if inputs is not None else (None, None)
    )
    values = config.calibration.values if config and config.calibration else None
    return BindingPart.from_calibration(part_id, named, lower, upper, values, links)


async def _ts_parts(
    db: AsyncSession, project_id: UUID, walk: TwinWalk, part_ids: Sequence[UUID]
) -> dict[UUID, BindingPart]:
    try:
        loaded = await load_envelope_inputs(db, project_id, part_ids)
    except APIError as exc:  # an inconsistent config costs the channels, never the twin
        logger.warning("twin part inputs unreadable project=%s code=%s", project_id, exc.code)
        loaded = {}
    return {
        part: await _ts_part(db, project_id, part, loaded.get(part), len(walk.links.get(part, ())))
        for part in part_ids
    }


async def _ts_bindings(
    db: AsyncSession,
    project_id: UUID,
    walk: TwinWalk,
    joints: Sequence[tt.TwinJoint],
    generated: _TsGenerated,
) -> list[tt.TwinBinding]:
    """One binding per readable part linked to a body of this twin, in the parts' order; two
    parts that derive onto one joint bind neither (`shared_joint`)."""
    bodies = {body.cad_node_id for body in walk.bodies}
    targets = {
        part: node
        for part in walk.parts
        if (node := next((n for n in walk.links.get(part, ()) if n in bodies), None)) is not None
    }
    parts = await _ts_parts(db, project_id, walk, list(targets))

    def derive(shared: frozenset[UUID]) -> list[tt.TwinBinding]:
        return [
            derive_binding(parts[part], node, joints, generated.get(node), shared)
            for part, node in targets.items()
        ]

    first = derive(frozenset())
    counts = Counter(binding.joint_id for binding in first if binding.joint_id is not None)
    shared = frozenset(joint for joint, count in counts.items() if count > 1)
    return derive(shared) if shared else first


async def _ts_broken(
    db: AsyncSession, scope: GraphReadScope, parts: Sequence[UUID]
) -> list[tt.CadLinkOut]:
    """The readable parts' links that broke after a sync (flagged, not dropped)."""
    with bind_scope(scope):
        found = await cad_links_of(db, scope.project_id, parts)
    return [found[part] for part in parts if part in found and found[part].state == "broken"]


# ------------------------------------------------------------------ the add menu's CAD rows


def _ts_escape(query: str) -> str:
    """`query` for ILIKE: the escape character, `%` and `_` taken literally."""
    return query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def cad_node_rows(
    db: AsyncSession, scope: GraphReadScope, team_id: UUID, query: str
) -> tt.CadNodesOut:
    """Visible connector-origin mechanical `part` nodes, live, whose name contains `query`
    (a bound parameter); assemblies first, then by name and id; `more` past `CAD_NODES_MAX`."""
    team_sources = (Source.project_id == scope.project_id, Source.team_id == team_id)
    assembly = GraphEntity.attrs.contains({"is_assembly": True})
    rows = list(
        await db.scalars(
            select(GraphEntity)
            .where(GraphEntity.kind == kinds.PART, GraphEntity.domain == Domain.MECHANICAL)
            .where(GraphEntity.origin == _TS_CAD_ORIGIN, GraphEntity.deleted_at.is_(None))
            .where(GraphEntity.source_id.in_(select(Source.id).where(*team_sources)))
            .where(scope.entity_predicate())
            .where(GraphEntity.name.ilike(f"%{_ts_escape(query)}%", escape="\\"))
            .order_by(case((assembly, 0), else_=1), GraphEntity.name, GraphEntity.id)
            .limit(tt.CAD_NODES_MAX + 1)
        )
    )
    shown = rows[: tt.CAD_NODES_MAX]
    found = select(Source.id, Source.name).where(*team_sources)
    names = await db.execute(found.where(Source.id.in_({row.source_id for row in shown})))
    source_of: dict[UUID | None, str] = dict(names.tuples().all())
    nodes = [
        tt.CadNodeRow(
            id=row.id,
            name=single_line(row.name, tt.TWIN_NAME_MAX_CHARS),
            kind="assembly" if row.attrs.get("is_assembly") is True else "part",
            source_name=single_line(source_of.get(row.source_id), tt.TWIN_NAME_MAX_CHARS),
        )
        for row in shown
    ]
    return tt.CadNodesOut(nodes=nodes, more=len(rows) > tt.CAD_NODES_MAX)


# --------------------------------------------------------------------------- the mesh read


def _ts_drawn_by(row: CadTwinMesh, node: GraphEntity) -> bool:
    """The live rule: `node` is a connector CAD leaf of this row's source, document and element,
    at its export revision and fingerprint, and its occurrence key is among the row's keys."""
    attrs = node.attrs or {}
    names = ("document_id", "element_id", "export_revision", "export_fingerprint")
    mine = (node.source_id, *(attrs.get(name) for name in names))
    keyed = ("source_id", "document_key", "element_key", "export_revision", "export_fingerprint")
    theirs = tuple(getattr(row, name) for name in keyed)
    cad = (node.kind, node.domain, node.origin) == (kinds.PART, Domain.MECHANICAL, _TS_CAD_ORIGIN)
    prefix, ref = f"{row.document_key}:{row.element_key}:", node.external_ref or ""
    keys = {entry.get("key") for entry in row.keys if isinstance(entry, dict)}
    return cad and mine == theirs and ref.startswith(prefix) and ref.removeprefix(prefix) in keys


async def servable_mesh(
    db: AsyncSession, scope: GraphReadScope, team_id: UUID, mesh_id: UUID, node_id: UUID
) -> UUID | None:
    """The artifact to serve for `mesh_id` drawn for `node_id` on the live twin, or None (the
    route's 404): unknown, another project or team, not ready, an older revision, a node the
    viewer may not read or that this mesh does not draw."""
    row = await db.scalar(
        select(CadTwinMesh).where(
            CadTwinMesh.id == mesh_id,
            CadTwinMesh.project_id == scope.project_id,
            CadTwinMesh.team_id == team_id,
            CadTwinMesh.status == "ready",
            CadTwinMesh.artifact_id.is_not(None),
        )
    )
    node = await db.scalar(
        select(GraphEntity).where(
            GraphEntity.id == node_id, GraphEntity.deleted_at.is_(None), scope.entity_predicate()
        )
    )
    if row is None or node is None or not _ts_drawn_by(row, node):
        return None
    return row.artifact_id
