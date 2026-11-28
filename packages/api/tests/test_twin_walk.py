"""SOLUSDEV-330 P8-06: the twin's roots, its walk, the mate tree, groups and the scene-model root
(docs/api/bench-scene.md "The twin", "Roots, the walk, the tree, groups"; spec 1.11).

The walk is the twin's own scoped read of the synced copy: it never calls `cad_refresh.eligible`
or `cad_import.selection`, yet places every leaf exactly as `selection` does (millimetres composed,
the translation turned into metres once, at the end).
"""

from __future__ import annotations

import math
import uuid
from typing import Any, Final

from solus_api.graph import kinds
from solus_api.graph.edges import write_edge
from solus_api.graph.read_scope import resolve_scope
from solus_api.linking.linker import RELATION_SAME_AS
from solus_api.livebench.bench_subassembly import _bsa_ancestry, _bsa_group
from solus_api.livebench.scene.cad_import import placed_frame, selection
from solus_api.livebench.scene.service import KIND as SCENE_KIND
from solus_api.livebench.scene.service import SceneService
from solus_api.livebench.twin.twin_types import TWIN_MAX_BODIES, TWIN_MAX_ROOTS, TwinRootOut
from solus_api.livebench.twin.twin_walk import TwinWalk, walk_twin
from solus_api.models import (
    Domain,
    GraphEdge,
    GraphEntity,
    Project,
    Source,
    SourceStatus,
    SourceType,
    Team,
)
from solus_contracts.relations import EdgeEvidence, EvidenceKind
from sqlalchemy.ext.asyncio import AsyncSession

_TTW_USER: Final = uuid.uuid4()
_TTW_REVISION: Final = {
    "document_id": "doc",
    "element_id": "element",
    "observed_microversion": "r1",
}
_TTW_FRAME: Final = {
    "origin_m": [0.01, 0.002, 0.0],
    "x_axis": [1.0, 0.0, 0.0],
    "y_axis": [0.0, 1.0, 0.0],
    "z_axis": [0.0, 0.0, 1.0],
}
_TTW_BOX: Final = {"bbox_min": [-10.0, -20.0, -5.0], "bbox_max": [10.0, 20.0, 5.0]}
_TTW_IDENTITY: Final = [
    1.0,
    0.0,
    0.0,
    0.0,
    0.0,
    1.0,
    0.0,
    0.0,
    0.0,
    0.0,
    1.0,
    0.0,
    0.0,
    0.0,
    0.0,
    1.0,
]
#: The arm fixture: three sub-assemblies under the robot assembly, and two loose leaves.
_TTW_LAYOUT: Final = {
    "Base": ("base plate", "base motor", "base bolt", "base cover"),
    "Arm assembly": ("upper arm", "elbow", "forearm", "wrist", "hand"),
    "Head": ("camera", "camera mount", "lid"),
}
_TTW_LOOSE: Final = ("frame A", "frame B")
#: Five revolute mates with frames, then one fastened: (parent, child, type).
_TTW_MATES: Final = (
    ("base plate", "base motor", "REVOLUTE"),
    ("base motor", "upper arm", "REVOLUTE"),
    ("upper arm", "elbow", "REVOLUTE"),
    ("elbow", "forearm", "REVOLUTE"),
    ("forearm", "wrist", "REVOLUTE"),
    ("wrist", "hand", "FASTENED"),
)


def _ttw_tf(
    x: float = 0.0, y: float = 0.0, z: float = 0.0, *, turn: bool = False
) -> dict[str, Any]:
    """A rigid transform in millimetres; `turn` is a quarter turn about z."""
    rotation = [0.0, -1.0, 0.0, 1.0, 0.0, 0.0] if turn else [1.0, 0.0, 0.0, 0.0, 1.0, 0.0]
    matrix = [*rotation[:3], x, *rotation[3:], y, 0.0, 0.0, 1.0, z, 0.0, 0.0, 0.0, 1.0]
    return {"length_unit": "mm", "matrix": matrix}


async def _ttw_project(
    db: AsyncSession, *, team: Team | None = None, status: SourceStatus = SourceStatus.CONNECTED
) -> Source:
    """A project with one CAD source tracking `doc`, as the scene import's tests build it."""
    if team is None:
        team = Team(name="twin walk")
        db.add(team)
        await db.flush()
    project = Project(team_id=team.id, name="twin walk")
    db.add(project)
    await db.flush()
    source = Source(
        project_id=project.id,
        team_id=team.id,
        name="CAD",
        type=SourceType.ONSHAPE,
        status=status,
        secret_ref="test-reference",
        config={"documents": ["doc"]},
    )
    db.add(source)
    await db.flush()
    return source


async def _ttw_node(
    db: AsyncSession,
    source: Source,
    name: str,
    ref: str,
    *,
    parent: GraphEntity | None = None,
    assembly: bool = False,
    tf: dict[str, Any] | None = None,
    **attrs: Any,
) -> GraphEntity:
    """One CAD occurrence as a connector writes it, `part_of` its parent."""
    leaf = {} if assembly else {"geometry": dict(_TTW_BOX)}
    node = GraphEntity(
        project_id=source.project_id,
        source_id=source.id,
        kind=kinds.PART,
        domain=Domain.MECHANICAL,
        origin="connector",
        name=name,
        external_ref=f"doc:element:{ref}",
        attrs={**_TTW_REVISION, "is_assembly": assembly, "parent_transform": tf or _ttw_tf()}
        | leaf
        | attrs,
    )
    db.add(node)
    await db.flush()
    if parent is not None:
        await _ttw_edge(db, node, parent, "part_of")
    return node


async def _ttw_edge(
    db: AsyncSession, src: GraphEntity, dst: GraphEntity, relation: str, **attrs: Any
) -> GraphEdge:
    edge = GraphEdge(
        project_id=src.project_id,
        source_id=src.source_id,
        src_id=src.id,
        dst_id=dst.id,
        relation_type=relation,
        domain_pair="mechanical<->mechanical",
        origin="connector",
        attrs=attrs,
    )
    db.add(edge)
    await db.flush()
    return edge


async def _ttw_mate(
    db: AsyncSession,
    src: GraphEntity,
    dst: GraphEntity,
    mate_type: str,
    feature: str,
    *,
    frame: bool = True,
) -> GraphEdge:
    extra = {"mate_frame": dict(_TTW_FRAME)} if frame else {}
    return await _ttw_edge(
        db, src, dst, "mates_with", mate_type=mate_type, feature_id=feature, **extra
    )


async def _ttw_arm(db: AsyncSession, source: Source) -> tuple[GraphEntity, dict[str, GraphEntity]]:
    """The robot assembly: 3 sub-assemblies, 14 leaves, 5 revolute mates with frames, 1 fastened."""
    root = await _ttw_node(db, source, "Robot assembly", "R", assembly=True, tf=_ttw_tf(5, 6, 7))
    nodes: dict[str, GraphEntity] = {"Robot assembly": root}
    for index, (sub, leaves) in enumerate(_TTW_LAYOUT.items()):
        ref = f"R/{index}"
        tf = _ttw_tf(100.0 * index, 10, 0, turn=index == 1)
        group = await _ttw_node(db, source, sub, ref, parent=root, assembly=True, tf=tf)
        nodes[sub] = group
        for leaf_index, leaf in enumerate(leaves):
            leaf_tf = _ttw_tf(0, 25.0 * leaf_index, 3, turn=leaf_index % 2 == 1)
            nodes[leaf] = await _ttw_node(
                db, source, leaf, f"{ref}/{leaf_index}", parent=group, tf=leaf_tf
            )
    for index, leaf in enumerate(_TTW_LOOSE):
        nodes[leaf] = await _ttw_node(db, source, leaf, f"R/loose{index}", parent=root)
    for index, (parent, child, mate_type) in enumerate(_TTW_MATES):
        await _ttw_mate(db, nodes[parent], nodes[child], mate_type, f"f{index}")
    return root, nodes


async def _ttw_walk(
    db: AsyncSession,
    source: Source,
    roots: list[uuid.UUID],
    parts: list[uuid.UUID] | None = None,
    viewer: uuid.UUID = _TTW_USER,
) -> TwinWalk:
    scope = await resolve_scope(db, source.project_id, viewer)
    return await walk_twin(db, scope, roots, parts or [])


async def _ttw_hardware(
    db: AsyncSession, source: Source, name: str = "servo", **attrs: Any
) -> GraphEntity:
    """One hardware part as onboarding writes it: manual, electrical, no source."""
    part = GraphEntity(
        project_id=source.project_id,
        kind=kinds.PART,
        domain=Domain.ELECTRICAL,
        origin="manual",
        name=name,
        attrs=attrs,
    )
    db.add(part)
    await db.flush()
    return part


async def _ttw_link(db: AsyncSession, part: GraphEntity, cad: GraphEntity) -> None:
    """The confirmed manual link `hardware.link_part` writes."""
    await write_edge(
        db,
        project_id=part.project_id,
        src_id=part.id,
        dst_id=cad.id,
        relation_type=RELATION_SAME_AS,
        origin="manual",
        confidence=1.0,
        evidence=[EdgeEvidence(kind=EvidenceKind.USER_CONFIRMED, ref=str(_TTW_USER))],
        created_by=_TTW_USER,
    )


async def _ttw_robot(
    db: AsyncSession, source: Source, *parts: GraphEntity, **attrs: Any
) -> GraphEntity:
    """A physical robot that holds `parts` (the ownership edge every reader uses)."""
    robot = GraphEntity(
        project_id=source.project_id,
        kind=kinds.PHYSICAL_ROBOT,
        domain=Domain.RUNTIME,
        origin="manual",
        name="Rover",
        attrs=attrs,
    )
    db.add(robot)
    await db.flush()
    for part in parts:
        await write_edge(
            db,
            project_id=source.project_id,
            src_id=robot.id,
            dst_id=part.id,
            relation_type="contains",
            origin="manual",
            confidence=1.0,
            evidence=[],
            created_by=None,
        )
    return robot


async def _ttw_scene_model(
    db: AsyncSession, source: Source, robot: GraphEntity, *, current: bool = True
) -> GraphEntity:
    """A stored scene model of `robot`; a stale configuration digest makes it not current."""
    model = GraphEntity(
        project_id=source.project_id,
        kind=SCENE_KIND,
        domain=Domain.RUNTIME,
        origin="manual",
        name="rover.urdf",
        attrs={"robot_id": str(robot.id)} | ({} if current else {"config_digest": "stale"}),
    )
    db.add(model)
    await db.flush()
    return model


def _ttw_dfs(nodes: dict[str, GraphEntity], name: str) -> list[str]:
    """The leaves under `name`, depth first, children by (name, id)."""
    node = nodes[name]
    if node.attrs["is_assembly"] is False:
        return [name]
    children = [*_TTW_LAYOUT.get(name, ())]
    if name == "Robot assembly":
        children = [*_TTW_LAYOUT, *_TTW_LOOSE]
    ordered = sorted(children, key=lambda child: (child, nodes[child].id))
    return [leaf for child in ordered for leaf in _ttw_dfs(nodes, child)]


# ------------------------------------------------------------------------------ the walk


async def test_the_arm_walks_to_fourteen_bodies_placed_as_the_scene_import_places_them(
    db: AsyncSession,
) -> None:
    source = await _ttw_project(db)
    root, nodes = await _ttw_arm(db, source)

    walk = await _ttw_walk(db, source, [root.id])
    _, leaves = await selection(SceneService(db, source.project_id, _TTW_USER), root.id, "r1")

    by_id = {node.id: name for name, node in nodes.items()}
    assert [by_id[body.cad_node_id] for body in walk.bodies] == _ttw_dfs(nodes, "Robot assembly")
    assert len(walk.bodies) == 14 and walk.cut == 0
    assert walk.roots == (TwinRootOut(id=root.id, name="Robot assembly", kind="cad"),)
    expected = {leaf.id: matrix for leaf, matrix in leaves}
    for body in walk.bodies:
        mm = expected[body.cad_node_id]
        metres = [mm[i] / 1000 if i in (3, 7, 11) else mm[i] for i in range(16)]
        assert body.matrix == metres
        assert body.root_id == root.id and body.reason is None
        assert body.bbox_min_m == [-0.01, -0.02, -0.005]
        assert body.bbox_max_m == [0.01, 0.02, 0.005]
    assert set(walk.leaves) == set(expected)


async def test_joints_sit_where_the_mate_frame_places_them_and_the_fastened_mate_fixes_its_child(
    db: AsyncSession,
) -> None:
    source = await _ttw_project(db)
    root, nodes = await _ttw_arm(db, source)

    walk = await _ttw_walk(db, source, [root.id])
    _, leaves = await selection(SceneService(db, source.project_id, _TTW_USER), root.id, "r1")

    mm = {leaf.id: matrix for leaf, matrix in leaves}
    assert len(walk.joints) == 5
    for joint in walk.joints:
        frame = placed_frame(_TTW_FRAME, mm[joint.parent_body])
        assert frame is not None
        assert (joint.axis, joint.origin_m) == (frame[0], frame[1])
        assert math.isclose(math.sqrt(sum(v * v for v in joint.axis)), 1.0)
        assert joint.kind == "revolute" and joint.from_mate_order is True
    bodies = {body.cad_node_id: body for body in walk.bodies}
    for parent, child, mate_type in _TTW_MATES:
        body = bodies[nodes[child].id]
        assert body.parent_body == nodes[parent].id
        assert (body.joint_id is None) is (mate_type == "FASTENED")
    assert bodies[nodes["base plate"].id].parent_body is None
    assert bodies[nodes["camera"].id].parent_body is None


async def test_a_transform_that_is_not_in_millimetres_reads_no_size_and_the_identity(
    db: AsyncSession,
) -> None:
    source = await _ttw_project(db)
    root = await _ttw_node(db, source, "R", "R", assembly=True)
    metres = {"length_unit": "m", "matrix": _ttw_tf(1, 2, 3)["matrix"]}
    bad = await _ttw_node(db, source, "bad", "R/0", parent=root, tf=metres)
    good = await _ttw_node(db, source, "good", "R/1", parent=root, tf=_ttw_tf(1000, 0, 0))

    walk = await _ttw_walk(db, source, [root.id])

    bodies = {body.cad_node_id: body for body in walk.bodies}
    assert bodies[bad.id].reason == "no_size" and bodies[bad.id].matrix == _TTW_IDENTITY
    assert bodies[bad.id].bbox_min_m is None
    assert bodies[good.id].reason is None and bodies[good.id].matrix[3] == 1.0


async def test_a_leaf_without_a_usable_box_reads_no_size(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    root = await _ttw_node(db, source, "R", "R", assembly=True)
    none = await _ttw_node(db, source, "a", "R/0", parent=root, geometry={})
    flat = await _ttw_node(
        db, source, "b", "R/1", parent=root, geometry={"bbox_min": [0, 0, 0], "bbox_max": [1, 1, 0]}
    )
    nan = await _ttw_node(
        db,
        source,
        "c",
        "R/2",
        parent=root,
        geometry={"bbox_min": [0, 0, "x"], "bbox_max": [1, 1, 1]},
    )

    walk = await _ttw_walk(db, source, [root.id])

    for body in walk.bodies:
        assert body.cad_node_id in (none.id, flat.id, nan.id)
        assert body.reason == "no_size" and body.bbox_min_m is None and body.bbox_max_m is None


async def test_a_cycle_in_part_of_stops_the_branch(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    root = await _ttw_node(db, source, "R", "R", assembly=True)
    middle = await _ttw_node(db, source, "A", "R/0", parent=root, assembly=True)
    leaf = await _ttw_node(db, source, "leaf", "R/0/0", parent=middle)
    await _ttw_edge(db, root, middle, "part_of")  # R is also a child of A: a cycle

    walk = await _ttw_walk(db, source, [root.id])

    assert [body.cad_node_id for body in walk.bodies] == [leaf.id]


async def _ttw_wide(db: AsyncSession, source: Source, leaves: int) -> GraphEntity:
    """One assembly holding `leaves` leaves, written in bulk."""
    root = await _ttw_node(db, source, "R", "R", assembly=True)
    rows = [
        GraphEntity(
            project_id=source.project_id,
            source_id=source.id,
            kind=kinds.PART,
            domain=Domain.MECHANICAL,
            origin="connector",
            name=f"leaf {index:04d}",
            external_ref=f"doc:element:R/{index}",
            attrs={**_TTW_REVISION, "is_assembly": False, "parent_transform": _ttw_tf()},
        )
        for index in range(leaves)
    ]
    db.add_all(rows)
    await db.flush()
    db.add_all(
        GraphEdge(
            project_id=source.project_id,
            source_id=source.id,
            src_id=row.id,
            dst_id=root.id,
            relation_type="part_of",
            domain_pair="mechanical<->mechanical",
            origin="connector",
        )
        for row in rows
    )
    await db.flush()
    return root


async def test_the_walk_visits_at_most_512_nodes(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    root = await _ttw_wide(db, source, 512)  # 513 nodes with the root

    walk = await _ttw_walk(db, source, [root.id])

    assert len(walk.bodies) == TWIN_MAX_BODIES
    assert len(walk.bodies) + walk.cut == 511


async def test_leaves_past_128_are_cut_and_counted(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    root = await _ttw_wide(db, source, 140)

    walk = await _ttw_walk(db, source, [root.id])

    assert len(walk.bodies) == 128 and walk.cut == 12
    assert [body.name for body in walk.bodies] == [f"leaf {i:04d}" for i in range(128)]
    assert len(walk.leaves) == 128


# ------------------------------------------------------------------------------ the tree


async def test_the_tree_keeps_one_parent_per_child_and_no_cycle(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    root = await _ttw_node(db, source, "R", "R", assembly=True)
    a, b, c, d = [
        await _ttw_node(db, source, name, f"R/{i}", parent=root) for i, name in enumerate("abcd")
    ]
    first = await _ttw_mate(db, a, b, "REVOLUTE", "f1")
    await _ttw_mate(db, c, b, "REVOLUTE", "f2")  # a second parent for b: skipped
    await _ttw_mate(db, b, a, "REVOLUTE", "f3")  # a cycle: skipped
    await _ttw_mate(db, c, d, "FASTENED", "f4")

    walk = await _ttw_walk(db, source, [root.id])

    assert [joint.id for joint in walk.joints] == [first.id]
    assert (walk.joints[0].parent_body, walk.joints[0].child_body) == (a.id, b.id)
    bodies = {body.cad_node_id: body for body in walk.bodies}
    assert (bodies[b.id].parent_body, bodies[b.id].joint_id) == (a.id, first.id)
    assert (bodies[d.id].parent_body, bodies[d.id].joint_id) == (c.id, None)
    assert bodies[a.id].parent_body is None and bodies[c.id].parent_body is None


async def test_a_moving_mate_without_a_frame_is_no_joint(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    root = await _ttw_node(db, source, "R", "R", assembly=True)
    a = await _ttw_node(db, source, "a", "R/0", parent=root)
    b = await _ttw_node(db, source, "b", "R/1", parent=root)
    await _ttw_mate(db, a, b, "REVOLUTE", "f1", frame=False)

    walk = await _ttw_walk(db, source, [root.id])

    assert walk.joints == ()
    bodies = {body.cad_node_id: body for body in walk.bodies}
    assert (bodies[b.id].parent_body, bodies[b.id].joint_id) == (a.id, None)


# ------------------------------------------------------------------------------ groups


async def test_groups_follow_the_part_views_sub_assembly_rule(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    root, nodes = await _ttw_arm(db, source)

    walk = await _ttw_walk(db, source, [root.id])

    scope = await resolve_scope(db, source.project_id, _TTW_USER)
    parents = await _bsa_ancestry(db, scope, [body.cad_node_id for body in walk.bodies])
    groups = {group.id: group.name for group in walk.groups}
    for body in walk.bodies:
        expected = _bsa_group(body.cad_node_id, parents)
        named = None if body.group_id is None else (body.group_id, groups[body.group_id])
        assert named == (None if expected is None else (expected.id, expected.name))
    assert sorted(groups.values()) == ["Arm assembly", "Base", "Head"]
    assert groups[nodes["Arm assembly"].id] == "Arm assembly"


# ------------------------------------------------------------------------------ roots


async def test_the_auto_root_is_the_lowest_common_assembly_of_the_linked_nodes(
    db: AsyncSession,
) -> None:
    source = await _ttw_project(db)
    root, nodes = await _ttw_arm(db, source)
    parts = [await _ttw_hardware(db, source, f"servo {i}") for i in range(3)]
    for part, leaf in zip(parts, ("upper arm", "elbow", "forearm"), strict=True):
        await _ttw_link(db, part, nodes[leaf])

    walk = await _ttw_walk(db, source, [], [part.id for part in parts])

    arm = nodes["Arm assembly"]
    assert walk.roots == (TwinRootOut(id=arm.id, name="Arm assembly", kind="auto"),)
    assert [body.cad_node_id for body in walk.bodies] == [
        nodes[name].id for name in _ttw_dfs(nodes, "Arm assembly")
    ]
    linked = {body.cad_node_id: body.linked_part_id for body in walk.bodies}
    assert [linked[nodes[n].id] for n in ("upper arm", "elbow", "forearm")] == [p.id for p in parts]
    assert linked[nodes["hand"].id] is None
    assert walk.parts == tuple(part.id for part in parts)
    assert walk.links == {
        part.id: (nodes[n].id,)
        for part, n in zip(parts, ("upper arm", "elbow", "forearm"), strict=True)
    }


async def test_parts_in_two_sub_assemblies_give_the_whole_robot_assembly_with_its_robot(
    db: AsyncSession,
) -> None:
    source = await _ttw_project(db)
    root, nodes = await _ttw_arm(db, source)
    elbow, camera = await _ttw_hardware(db, source, "elbow"), await _ttw_hardware(db, source, "cam")
    await _ttw_link(db, elbow, nodes["elbow"])
    await _ttw_link(db, camera, nodes["camera"])
    robot = await _ttw_robot(db, source, elbow, camera)

    walk = await _ttw_walk(db, source, [robot.id])

    assert walk.roots == (
        TwinRootOut(id=root.id, name="Robot assembly", kind="auto", robot_id=robot.id),
    )
    assert len(walk.bodies) == 14


async def test_a_cad_root_that_holds_the_linked_nodes_adds_no_auto_root(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    root, nodes = await _ttw_arm(db, source)
    part = await _ttw_hardware(db, source)
    await _ttw_link(db, part, nodes["elbow"])

    walk = await _ttw_walk(db, source, [nodes["Arm assembly"].id], [part.id])

    assert [r.kind for r in walk.roots] == ["cad"]
    assert len(walk.bodies) == 5


async def test_nine_roots_keep_the_first_eight(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    leaves = [await _ttw_node(db, source, f"leaf {i}", f"L{i}") for i in range(9)]

    walk = await _ttw_walk(db, source, [leaf.id for leaf in leaves])

    assert [r.id for r in walk.roots] == [leaf.id for leaf in leaves[:TWIN_MAX_ROOTS]]
    assert [b.cad_node_id for b in walk.bodies] == [leaf.id for leaf in leaves[:8]]


async def test_a_robot_with_no_link_draws_its_newest_current_scene_model(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    part = await _ttw_hardware(db, source)
    robot = await _ttw_robot(db, source, part)
    models = [await _ttw_scene_model(db, source, robot) for _ in range(2)]
    newest = max(models, key=lambda model: model.id)

    walk = await _ttw_walk(db, source, [robot.id])

    assert walk.roots == (
        TwinRootOut(
            id=robot.id,
            name="Rover",
            kind="scene_model",
            robot_id=robot.id,
            scene_model_id=newest.id,
        ),
    )
    assert walk.bodies == () and walk.joints == ()


async def test_a_robot_with_no_current_scene_model_gives_no_root(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    robot = await _ttw_robot(db, source, await _ttw_hardware(db, source))
    await _ttw_scene_model(db, source, robot, current=False)

    walk = await _ttw_walk(db, source, [robot.id])

    assert walk.roots == () and walk.bodies == ()
