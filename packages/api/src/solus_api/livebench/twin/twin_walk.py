"""SOLUSDEV-330 P8-06: the twin's roots, its walk, the mate tree, groups and the scene-model root
(docs/api/bench-scene.md "The twin", "Roots, the walk, the tree, groups").

`walk_twin` reads the synced copy in the viewer's scope, with no connector call and no question
whether a source is connected (a revoked source's twin still draws). Part ids pass the viewer's
scope first: a part the viewer may not read adds nothing and is named nowhere. No mesh here."""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final
from uuid import UUID

from solus_contracts.relations import RelationType
from sqlalchemy import ColumnElement, and_, case, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import single_line
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope
from solus_api.hardware.store import PART_KINDS
from solus_api.livebench.cad_links import live_cad_links
from solus_api.livebench.scene import cad_import
from solus_api.livebench.scene.part_bindings import finite_number
from solus_api.livebench.scene.service import KIND as SCENE_KIND
from solus_api.livebench.scene.service import SceneService
from solus_api.livebench.twin import twin_types as tt
from solus_api.models import Domain, GraphEdge, GraphEntity
from solus_api.services.physical_robots import ownership_edge

logger = logging.getLogger("solus.livebench.twin.walk")

_TW_IDENTITY: Final = tuple(float(index % 5 == 0) for index in range(16))
_TW_PART_OF: Final = "part_of"
_TW_UNNAMED_GROUP: Final = "Sub-assembly"
_TW_MM_PER_M: Final = 1000.0
_TW_XYZ: Final = 3
_TW_LINK_ROWS: Final = 2048  # rows of the reverse link read (bodies to the parts linked to them)
_TW_SCENE_MODELS: Final = 8  # scene models of one robot looked at, newest first
_TwMatrix = list[float] | None


@dataclass(frozen=True)
class TwinWalk:
    """`bodies` in walk order, no mesh yet; `parts` the part ids that passed the viewer's scope
    (sent, then the robot roots'); `links` their live CAD nodes; `leaves` each body's row."""

    roots: tuple[tt.TwinRootOut, ...] = ()
    bodies: tuple[tt.TwinBody, ...] = ()
    joints: tuple[tt.TwinJoint, ...] = ()
    groups: tuple[tt.TwinGroup, ...] = ()
    cut: int = 0
    parts: tuple[UUID, ...] = ()
    links: Mapping[UUID, tuple[UUID, ...]] = field(default_factory=dict)
    leaves: Mapping[UUID, GraphEntity] = field(default_factory=dict)


@dataclass
class _TwAcc:
    """One `walk_twin` call's state; `root_id` and `kids` are the root being walked."""

    pool: tuple[UUID, ...] = ()
    links: Mapping[UUID, tuple[UUID, ...]] = field(default_factory=dict)
    robot_of: Mapping[UUID, UUID] = field(default_factory=dict)
    bodies: list[tt.TwinBody] = field(default_factory=list)
    leaves: dict[UUID, GraphEntity] = field(default_factory=dict)
    placed: dict[UUID, _TwMatrix] = field(default_factory=dict)
    groups: dict[UUID, tt.TwinGroup] = field(default_factory=dict)
    reached: set[UUID] = field(default_factory=set)
    cut: int = 0
    root_id: UUID = UUID(int=0)
    kids: Mapping[UUID, list[GraphEntity]] = field(default_factory=dict)


def _tw_name(value: object) -> str:
    return single_line(value, tt.TWIN_NAME_MAX_CHARS)


def _tw_is_cad(node: GraphEntity) -> bool:
    """A root of kind `cad`: a connector-origin mechanical node with a source."""
    mechanical = node.kind == "part" and node.domain == Domain.MECHANICAL
    return mechanical and node.origin == "connector" and node.source_id is not None


def _tw_live_edge(scope: GraphReadScope) -> ColumnElement[bool]:
    return and_(GraphEdge.project_id == scope.project_id, GraphEdge.deleted_at.is_(None))


async def _tw_entities(
    db: AsyncSession, scope: GraphReadScope, ids: Collection[UUID]
) -> dict[UUID, GraphEntity]:
    """The live rows of `ids` the viewer may read."""
    live = and_(GraphEntity.id.in_(ids), GraphEntity.deleted_at.is_(None))
    rows = await db.scalars(select(GraphEntity).where(live, scope.entity_predicate()))
    return {row.id: row for row in rows}


async def _tw_hops(
    db: AsyncSession, scope: GraphReadScope, ids: Collection[UUID], *, down: bool
) -> list[tuple[UUID, GraphEntity]]:
    """(node, neighbour) for each live mechanical part the viewer may read one step below (`down`)
    or above `ids`: `part_of` runs child to parent, `contains` parent to child."""
    near, far = (GraphEdge.dst_id, GraphEdge.src_id)[:: 1 if down else -1]
    part_of = GraphEdge.relation_type == _TW_PART_OF
    neighbour = or_(
        and_(part_of, near.in_(ids), GraphEntity.id == far),
        and_(GraphEdge.relation_type == "contains", far.in_(ids), GraphEntity.id == near),
    )
    found = await db.execute(
        select(case((part_of, near), else_=far), GraphEntity)
        .select_from(GraphEdge)
        .join(GraphEntity, neighbour)
        .where(_tw_live_edge(scope), scope.entity_predicate(), GraphEntity.deleted_at.is_(None))
        .where(GraphEntity.kind == "part", GraphEntity.domain == Domain.MECHANICAL)
        .order_by(GraphEdge.id)
        .limit(tt.TWIN_WALK_MAX_NODES + 1)
    )
    return [(node_id, other) for node_id, other in found.tuples().all()]


async def _tw_tree(
    db: AsyncSession, scope: GraphReadScope, root: GraphEntity
) -> dict[UUID, list[GraphEntity]]:
    """Each node's children under `root` (its source), level by level: a node is taken once (a
    cycle stops that branch), at most `TWIN_WALK_MAX_NODES` in all."""
    kids: dict[UUID, list[GraphEntity]] = {}
    seen, frontier, depth = {root.id}, [root.id], 0
    while frontier and depth < tt.TWIN_WALK_MAX_DEPTH:
        taken: list[UUID] = []
        for parent_id, child in await _tw_hops(db, scope, frontier, down=True):
            if len(seen) >= tt.TWIN_WALK_MAX_NODES:
                logger.info("twin walk stopped at the node cap project=%s", scope.project_id)
                break
            if child.id not in seen and child.source_id == root.source_id:
                seen.add(child.id)
                kids.setdefault(parent_id, []).append(child)
                taken.append(child.id)
        frontier, depth = taken, depth + 1
    return {key: sorted(rows, key=lambda row: (row.name, row.id)) for key, rows in kids.items()}


def _tw_place(parent: _TwMatrix, node: GraphEntity) -> _TwMatrix:
    """The node's millimetre matrix in its root's frame; None when it or one above it has none."""
    try:
        own = cad_import.rigid_matrix(node.attrs.get("parent_transform"))
    except ValueError:
        return None
    return None if parent is None else cad_import.compose(parent, own)


def _tw_metres(value: object) -> list[float] | None:
    """Three finite millimetre numbers as metres, else None."""
    numbers = [finite_number(v) for v in value] if isinstance(value, list) else []
    if len(numbers) != _TW_XYZ or None in numbers:
        return None
    return [v / _TW_MM_PER_M for v in numbers if v is not None]


def _tw_box(attrs: Mapping[str, Any]) -> tuple[list[float], list[float]] | None:
    """`attrs.geometry`'s box (part-local millimetres) in metres, min below max, else None."""
    geometry = attrs.get("geometry")
    ends: Mapping[str, Any] = geometry if isinstance(geometry, Mapping) else {}
    low, high = (_tw_metres(ends.get(key)) for key in ("bbox_min", "bbox_max"))
    if low is None or high is None or not all(a < b for a, b in zip(low, high, strict=True)):
        return None
    return low, high


def _tw_group(acc: _TwAcc, group: GraphEntity | None) -> UUID | None:
    """The group's id, listed once; None past `TWIN_MAX_GROUPS`."""
    if group is None or (group.id not in acc.groups and len(acc.groups) >= tt.TWIN_MAX_GROUPS):
        return None
    name = _tw_name(group.name) or _TW_UNNAMED_GROUP
    acc.groups.setdefault(group.id, tt.TwinGroup(id=group.id, name=name))
    return group.id


def _tw_leaf(acc: _TwAcc, node: GraphEntity, mm: _TwMatrix, group: GraphEntity | None) -> None:
    """A body, or one more `cut` past `TWIN_MAX_BODIES`."""
    if len(acc.bodies) >= tt.TWIN_MAX_BODIES:
        acc.cut += 1
        return
    box = _tw_box(node.attrs) if mm is not None else None
    matrix = [v / _TW_MM_PER_M if i in (3, 7, 11) else v for i, v in enumerate(mm or _TW_IDENTITY)]
    body = tt.TwinBody(
        cad_node_id=node.id,
        name=_tw_name(node.name),
        root_id=acc.root_id,
        group_id=_tw_group(acc, group),
        matrix=matrix,
        bbox_min_m=None if box is None else box[0],
        bbox_max_m=None if box is None else box[1],
        reason="no_size" if box is None else None,
    )
    acc.bodies.append(body)
    acc.leaves[node.id], acc.placed[node.id] = node, mm


def _tw_visit(acc: _TwAcc, node: GraphEntity, parent: _TwMatrix, group: GraphEntity | None) -> None:
    """Depth first, children by (name, id), a node once; a leaf's group is the nearest assembly
    above it that has a parent of its own in the walk (`bench_subassembly._bsa_group`'s rule)."""
    if node.id in acc.reached:
        return
    acc.reached.add(node.id)
    mm = _tw_place(parent, node)
    if node.attrs.get("is_assembly") is False:
        _tw_leaf(acc, node, mm, group)
        return
    inner = node if node.id != acc.root_id and node.attrs.get("is_assembly") is True else group
    for child in acc.kids.get(node.id, ()):
        _tw_visit(acc, child, mm, inner)


async def _tw_walk(db: AsyncSession, scope: GraphReadScope, acc: _TwAcc, node: GraphEntity) -> None:
    acc.root_id, acc.kids = node.id, await _tw_tree(db, scope, node)
    _tw_visit(acc, node, list(_TW_IDENTITY), None)


def _tw_closes(parent_of: Mapping[UUID, UUID], parent: UUID, child: UUID) -> bool:
    """Whether `parent` → `child` would close a loop (`model_job._mate_tree`'s rule)."""
    ancestor, seen = parent, {child}
    while ancestor in parent_of and ancestor not in seen:
        seen.add(ancestor)
        ancestor = parent_of[ancestor]
    return ancestor == child


def _tw_joint(edge: GraphEdge, mm: _TwMatrix) -> tt.TwinJoint | None:
    """A moving mate with a frame placed by its parent leaf's millimetre matrix, else None."""
    kind = cad_import.MOVING_MATES.get(str((edge.attrs or {}).get("mate_type", "")).upper())
    frame = None if mm is None else cad_import.placed_frame(edge.attrs.get("mate_frame"), mm)
    if kind not in ("revolute", "prismatic") or frame is None:
        return None
    return tt.TwinJoint(
        id=edge.id,
        kind="revolute" if kind == "revolute" else "prismatic",
        parent_body=edge.src_id,
        child_body=edge.dst_id,
        axis=frame[0],
        origin_m=frame[1],
        from_mate_order=True,
    )


async def _tw_mates(
    db: AsyncSession, scope: GraphReadScope, acc: _TwAcc
) -> tuple[tt.TwinJoint, ...]:
    """`mates_with` facts between bodies of one root, `src` the parent, one per child, no cycle."""
    ids, roots = list(acc.leaves), {body.cad_node_id: body.root_id for body in acc.bodies}
    edges = await db.scalars(
        select(GraphEdge)
        .where(_tw_live_edge(scope), GraphEdge.relation_type == RelationType.MATES_WITH.value)
        .where(GraphEdge.src_id.in_(ids), GraphEdge.dst_id.in_(ids), cad_import._fact_edges())
        .order_by(GraphEdge.attrs["feature_id"].as_string(), GraphEdge.id)
        .limit(tt.TWIN_MAX_MATES)
    )
    parent_of: dict[UUID, UUID] = {}
    joints: dict[UUID, tt.TwinJoint] = {}
    for edge in edges:
        parent, child = edge.src_id, edge.dst_id
        if child in parent_of or roots[parent] != roots[child]:
            continue
        if not _tw_closes(parent_of, parent, child):
            parent_of[child] = parent
            joint = _tw_joint(edge, acc.placed.get(parent))
            joints.update({} if joint is None else {child: joint})
    for index, body in enumerate(acc.bodies):
        joint_id = joints[body.cad_node_id].id if body.cad_node_id in joints else None
        hang = {"parent_body": parent_of.get(body.cad_node_id), "joint_id": joint_id}
        acc.bodies[index] = body.model_copy(update=hang)
    return tuple(joints.values())


async def _tw_pool(
    db: AsyncSession, scope: GraphReadScope, sent: Sequence[UUID], robots: Sequence[UUID]
) -> tuple[tuple[UUID, ...], dict[UUID, UUID]]:
    """The readable part ids (sent, then the robots'), capped, and each one's readable robot."""
    owned = await db.execute(
        select(GraphEdge.src_id, GraphEdge.dst_id).where(
            ownership_edge(scope.project_id),
            or_(GraphEdge.src_id.in_(robots), GraphEdge.dst_id.in_(sent)),
        )
    )
    owner = {part: robot for robot, part in owned.tuples().all()}
    asked = list(dict.fromkeys([*sent, *sorted(p for p, r in owner.items() if r in robots)]))
    readable = await _tw_entities(db, scope, {*asked, *owner.values()})
    parts = [part for part in asked if part in readable and readable[part].kind in PART_KINDS]
    pool = tuple(parts[: tt.TWIN_MAX_PARTS])
    return pool, {part: owner[part] for part in pool if owner.get(part) in readable}


async def _tw_linked_parts(db: AsyncSession, scope: GraphReadScope, acc: _TwAcc) -> None:
    """Each body's visible part (its one live link leads to that body), a pooled part first."""
    bodies = list(acc.leaves)
    found = await db.scalars(
        select(case((GraphEdge.src_id.in_(bodies), GraphEdge.dst_id), else_=GraphEdge.src_id))
        .where(_tw_live_edge(scope), GraphEdge.relation_type == RelationType.SAME_AS.value)
        .where(or_(GraphEdge.src_id.in_(bodies), GraphEdge.dst_id.in_(bodies)))
        .limit(_TW_LINK_ROWS)
    )
    links = await live_cad_links(db, scope, set(found) - set(bodies))
    rank = {part: index for index, part in enumerate(acc.pool)}
    linked: dict[UUID, UUID] = {}
    for part in sorted(links, key=lambda part: (rank.get(part, len(rank)), part)):
        if len(links[part]) == 1:
            linked.setdefault(links[part][0], part)
    for index, body in enumerate(acc.bodies):
        acc.bodies[index] = body.model_copy(update={"linked_part_id": linked.get(body.cad_node_id)})


async def _tw_chains(
    db: AsyncSession, scope: GraphReadScope, nodes: Mapping[UUID, GraphEntity]
) -> tuple[dict[UUID, list[UUID]], dict[UUID, GraphEntity]]:
    """Each node's chain of single CAD parents of its source, itself first; and the rows."""
    known, parent_of, frontier = dict(nodes), {}, dict(nodes)
    for _ in range(tt.TWIN_WALK_MAX_DEPTH):
        above: dict[UUID, list[GraphEntity]] = {}
        for child, parent in await _tw_hops(db, scope, frontier, down=False) if frontier else []:
            above.setdefault(child, []).append(parent)
        one = {child: rows[0] for child, rows in above.items() if len(rows) == 1}
        found = {
            c: p for c, p in one.items() if _tw_is_cad(p) and p.source_id == known[c].source_id
        }
        parent_of.update({child: parent.id for child, parent in found.items()})
        frontier = {p.id: p for p in found.values() if p.id not in known}
        known.update(frontier)
    chains = {start: [start] for start in nodes}
    for chain in chains.values():
        while chain[-1] in parent_of and parent_of[chain[-1]] not in chain:
            chain.append(parent_of[chain[-1]])
    return chains, known


async def _tw_auto_roots(
    db: AsyncSession, scope: GraphReadScope, acc: _TwAcc
) -> list[tuple[tt.TwinRootOut, GraphEntity]]:
    """Per top of the linked nodes no root reached, their lowest common ancestor (parts' order)."""
    linked: dict[UUID, set[UUID]] = {}
    for part in acc.pool:
        for node_id in acc.links.get(part, ()):
            if node_id not in acc.reached:
                linked.setdefault(node_id, set()).add(part)
    chains, known = await _tw_chains(db, scope, await _tw_entities(db, scope, linked))
    by_top: dict[UUID, list[list[UUID]]] = {}
    for start in (node_id for node_id in linked if node_id in chains):
        by_top.setdefault(chains[start][-1], []).append(chains[start])
    roots = []
    for group in by_top.values():
        common = known[next(n for n in group[0] if all(n in chain for chain in group[1:]))]
        robots = {acc.robot_of.get(part) for chain in group for part in linked[chain[0]]}
        robot = next(iter(robots)) if len(robots) == 1 else None
        roots.append((_tw_root(common, "auto", robot_id=robot), common))
    return roots


def _tw_root(node: GraphEntity, kind: tt.TwinRootKind, **extra: UUID | None) -> tt.TwinRootOut:
    return tt.TwinRootOut(id=node.id, name=_tw_name(node.name), kind=kind, **extra)


async def _tw_scene_root(
    db: AsyncSession, scope: GraphReadScope, robot: GraphEntity
) -> tt.TwinRootOut | None:
    """The robot's newest scene model the viewer may read whose source is current."""
    if scope.viewer_id is None:
        return None
    service = SceneService(db, scope.project_id, scope.viewer_id)
    ids = await db.scalars(
        select(GraphEntity.id)
        .where(GraphEntity.project_id == scope.project_id, GraphEntity.kind == SCENE_KIND)
        .where(GraphEntity.attrs["robot_id"].as_string() == str(robot.id))
        .order_by(GraphEntity.id.desc())
        .limit(_TW_SCENE_MODELS)
    )
    for model_id in list(ids):
        try:
            model = await service.entity(model_id, SCENE_KIND)
        except APIError:
            continue
        if (await service.output(model)).get("source_current") is True:
            return _tw_root(robot, "scene_model", robot_id=robot.id, scene_model_id=model.id)
    return None


async def _tw_robot_roots(
    db: AsyncSession, scope: GraphReadScope, acc: _TwAcc, robots: Sequence[GraphEntity]
) -> list[tt.TwinRootOut]:
    """The scene-model root of each robot none of whose parts has a live link."""
    roots = []
    for robot in robots:
        if not any(p in acc.links for p, owner in acc.robot_of.items() if owner == robot.id):
            scene = await _tw_scene_root(db, scope, robot)
            roots.extend([] if scene is None else [scene])
    return roots


async def walk_twin(
    db: AsyncSession, scope: GraphReadScope, root_ids: Sequence[UUID], part_ids: Sequence[UUID]
) -> TwinWalk:
    """The twin for `root_ids` and the bench's `part_ids`, read in `scope`: `cad` roots first
    (request order), then scene-model roots, then auto roots; at most `TWIN_MAX_ROOTS`."""
    asked = await _tw_entities(db, scope, set(root_ids))
    ordered = [asked[i] for i in dict.fromkeys(root_ids) if i in asked]
    robots = [node for node in ordered if node.kind == "physical_robot"]
    pool, robot_of = await _tw_pool(db, scope, part_ids, [robot.id for robot in robots])
    acc = _TwAcc(pool=pool, links=await live_cad_links(db, scope, pool), robot_of=robot_of)
    roots = [_tw_root(node, "cad") for node in ordered if _tw_is_cad(node)][: tt.TWIN_MAX_ROOTS]
    for root in roots:
        await _tw_walk(db, scope, acc, asked[root.id])
    roots += (await _tw_robot_roots(db, scope, acc, robots))[: tt.TWIN_MAX_ROOTS - len(roots)]
    for root, node in await _tw_auto_roots(db, scope, acc):
        if len(roots) < tt.TWIN_MAX_ROOTS and node.id not in acc.reached:
            roots.append(root)
            await _tw_walk(db, scope, acc, node)
    joints = await _tw_mates(db, scope, acc)
    await _tw_linked_parts(db, scope, acc)
    bodies, groups = tuple(acc.bodies), tuple(acc.groups.values())
    return TwinWalk(tuple(roots), bodies, joints, groups, acc.cut, pool, acc.links, acc.leaves)
