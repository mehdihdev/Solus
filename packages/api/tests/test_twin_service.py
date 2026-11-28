"""SOLUSDEV-330 P8-09: the twin read's assembly (spec 1.4, 1.12, 1.13; docs/api/bench-scene.md
"The twin").

`assemble_twin` turns the walk (P8-06) into a `TwinOut`: each body's mesh or why it has none,
the triangle cap, a binding per linked bench part, the broken links, and the newest sync time of
the bodies' sources. Part ids pass the viewer's scope first: a hidden part adds nothing.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Final

from solus_api.graph import kinds
from solus_api.graph.read_scope import resolve_scope, visibility_attrs
from solus_api.hardware.config import (
    EntityHardwareConfig,
    FieldProvenance,
    PartConfig,
    PartLimits,
    ProvenanceRecord,
    TelemetryChannel,
)
from solus_api.hardware.store import put_entity_config
from solus_api.livebench.twin.twin_service import assemble_twin
from solus_api.livebench.twin.twin_types import TWIN_MAX_BODIES, TWIN_MAX_TRIANGLES, TwinOut
from solus_api.models import CadTwinMesh, Domain, GraphEntity, Source, SourceStatus
from sqlalchemy.ext.asyncio import AsyncSession
from test_twin_walk import (
    _ttw_arm,
    _ttw_hardware,
    _ttw_link,
    _ttw_node,
    _ttw_project,
    _ttw_robot,
    _ttw_scene_model,
)

_TTS_VIEWER: Final = uuid.uuid4()
_TTS_FP: Final = "e" * 64
_TTS_EXPORT: Final[dict[str, Any]] = {"export_revision": "r1", "export_fingerprint": _TTS_FP}
_TTS_USER_SET: Final = ProvenanceRecord(by=FieldProvenance.USER)


async def _tts_twin(
    db: AsyncSession,
    source: Source,
    roots: list[uuid.UUID],
    parts: list[uuid.UUID] | None = None,
    viewer: uuid.UUID = _TTS_VIEWER,
) -> TwinOut:
    scope = await resolve_scope(db, source.project_id, viewer)
    return await assemble_twin(db, scope, source.team_id, roots, parts or [])


async def _tts_channels(
    db: AsyncSession, part: GraphEntity, *names: str, limits: dict[str, float] | None = None
) -> None:
    """The part's own config: its telemetry channels and its limits."""
    config = EntityHardwareConfig(
        entity_id=part.id,
        component=PartConfig(
            telemetry=[TelemetryChannel(name=name, unit="deg") for name in names],
            limits=PartLimits(values=limits) if limits else None,
        ),
        provenance={"component": _TTS_USER_SET},
    )
    await put_entity_config(db, part.project_id, part, config, expected_version=0, created_by=None)


async def _tts_linked(
    db: AsyncSession, source: Source, node: GraphEntity, name: str, *channels: str
) -> GraphEntity:
    part = await _ttw_hardware(db, source, name)
    await _ttw_link(db, part, node)
    if channels:
        await _tts_channels(db, part, *channels)
    return part


async def _tts_leaf(
    db: AsyncSession, source: Source, root: GraphEntity, name: str, element: str, key: str
) -> GraphEntity:
    """A leaf of `element` that carries the two export attrs (its occurrence key is `key`)."""
    node = await _ttw_node(db, source, name, key, parent=root, element_id=element, **_TTS_EXPORT)
    node.external_ref = f"doc:{element}:{key}"
    await db.flush()
    return node


async def _tts_mesh(
    db: AsyncSession, source: Source, element: str, keys: list[str], each: int | None, **values: Any
) -> CadTwinMesh:
    row = CadTwinMesh(
        project_id=source.project_id,
        team_id=source.team_id,
        source_id=source.id,
        document_key="doc",
        element_key=element,
        export_revision="r1",
        export_fingerprint=_TTS_FP,
        keys=[{"key": key, "triangles": each} for key in keys],
        status=values.pop("status", "ready"),
        triangles=None if each is None else each * len(keys),
        **values,
    )
    db.add(row)
    await db.flush()
    return row


def _tts_body(twin: TwinOut, node: GraphEntity) -> Any:
    (body,) = [body for body in twin.bodies if body.cad_node_id == node.id]
    return body


# --------------------------------------------------------------------- bodies and bindings


async def test_a_cad_root_and_three_linked_parts_give_bodies_joints_groups_and_three_bindings(
    db: AsyncSession,
) -> None:
    source = await _ttw_project(db)
    root, nodes = await _ttw_arm(db, source)
    parts = [
        await _tts_linked(db, source, nodes[name], name, "arm.position", "arm.velocity")
        for name in ("base motor", "upper arm", "elbow")
    ]

    twin = await _tts_twin(db, source, [root.id], [part.id for part in parts])

    assert [r.kind for r in twin.roots] == ["cad"] and len(twin.bodies) == 14
    assert len(twin.joints) == 5 and {g.name for g in twin.groups} == {
        "Base",
        "Arm assembly",
        "Head",
    }
    child_joint = {joint.child_body: joint.id for joint in twin.joints}
    assert [(b.part_id, b.status, b.channel) for b in twin.bindings] == [
        (part.id, "bound", "arm.position") for part in parts
    ]
    for part, name in zip(parts, ("base motor", "upper arm", "elbow"), strict=True):
        (binding,) = [b for b in twin.bindings if b.part_id == part.id]
        assert binding.cad_node_id == nodes[name].id
        assert binding.joint_id == child_joint[nodes[name].id]
        assert (binding.zero, binding.zero_state, binding.direction) == (0.0, "not_confirmed", 1)
        assert _tts_body(twin, nodes[name]).linked_part_id == part.id
    assert twin.links == [] and twin.cut == 0 and twin.pinned is False


async def test_position_channels_are_told_by_their_last_segment_and_two_bind_nothing(
    db: AsyncSession,
) -> None:
    source = await _ttw_project(db)
    root, nodes = await _ttw_arm(db, source)
    one = await _tts_linked(db, source, nodes["elbow"], "one", "arm.position", "arm.velocity")
    two = await _tts_linked(db, source, nodes["forearm"], "two", "a.position", "b.position")
    none = await _tts_linked(db, source, nodes["wrist"], "none", "a.positions", "position.x")

    twin = await _tts_twin(db, source, [root.id], [one.id, two.id, none.id])

    told = {b.part_id: (b.status, b.reason, b.channel) for b in twin.bindings}
    assert told == {
        one.id: ("bound", None, "arm.position"),
        two.id: ("not_moved", "two_position_channels", None),
        none.id: ("not_moved", "no_position_channel", None),
    }


async def test_a_bindings_limits_are_the_parts_own_config_limits(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    root, nodes = await _ttw_arm(db, source)
    part = await _ttw_hardware(db, source, "servo")
    await _ttw_link(db, part, nodes["elbow"])
    await _tts_channels(
        db, part, "arm.position", limits={"position_min_deg": -90.0, "position_max_deg": 45.0}
    )

    twin = await _tts_twin(db, source, [root.id], [part.id])

    (binding,) = twin.bindings
    assert (binding.lower, binding.upper) == (-90.0, 45.0)


async def test_a_visible_linked_part_not_sent_still_names_its_body(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    root, nodes = await _ttw_arm(db, source)
    sent = await _tts_linked(db, source, nodes["elbow"], "sent", "arm.position")
    away = await _tts_linked(db, source, nodes["forearm"], "not on the bench", "arm.position")

    twin = await _tts_twin(db, source, [root.id], [sent.id])

    # The desktop decides `not on the bench`: the body names the part, no binding is derived.
    assert _tts_body(twin, nodes["forearm"]).linked_part_id == away.id
    assert [binding.part_id for binding in twin.bindings] == [sent.id]


async def test_a_part_the_viewer_may_not_read_is_dropped_before_anything_is_computed(
    db: AsyncSession,
) -> None:
    source = await _ttw_project(db)
    root, nodes = await _ttw_arm(db, source)
    alice = uuid.uuid4()
    hidden = await _ttw_hardware(
        db, source, "secret servo", **visibility_attrs(in_graph=False, onboarded_by=alice)
    )
    await _ttw_link(db, hidden, nodes["elbow"])
    await _tts_channels(db, hidden, "arm.position")

    seen = await _tts_twin(db, source, [], [hidden.id], viewer=alice)
    blind = await _tts_twin(db, source, [], [hidden.id])
    with_root = await _tts_twin(db, source, [root.id], [hidden.id])

    assert [r.kind for r in seen.roots] == ["auto"] and len(seen.bindings) == 1
    assert blind == TwinOut()
    assert with_root.bindings == [] and with_root.links == []
    assert _tts_body(with_root, nodes["elbow"]).linked_part_id is None
    assert str(hidden.id) not in with_root.model_dump_json()


async def test_a_generated_joint_naming_the_part_wins_over_the_mate(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    root, nodes = await _ttw_arm(db, source)
    part = await _tts_linked(db, source, nodes["elbow"], "servo", "arm.position")
    joint = GraphEntity(
        project_id=source.project_id,
        kind=kinds.JOINT,
        domain=Domain.SIMULATION,
        origin="system",
        name="elbow joint",
        attrs={
            "type": "prismatic",
            "parent_part_id": str(nodes["upper arm"].id),
            "child_part_id": str(nodes["elbow"].id),
            "actuator_part_id": str(part.id),
            "axis": [0.0, 0.0, 1.0],
            "origin_m": [0.1, 0.0, 0.0],
            "lower": 0.0,
            "upper": 0.2,
        },
    )
    db.add(joint)
    await db.flush()

    twin = await _tts_twin(db, source, [root.id], [part.id])

    (binding,) = twin.bindings
    assert (binding.joint_id, binding.status) == (joint.id, "bound")
    (made,) = [j for j in twin.joints if j.child_body == nodes["elbow"].id]
    assert (made.id, made.kind, made.from_mate_order) == (joint.id, "prismatic", False)
    assert (made.parent_body, made.axis, made.origin_m) == (
        nodes["upper arm"].id,
        [0.0, 0.0, 1.0],
        [0.1, 0.0, 0.0],
    )
    assert _tts_body(twin, nodes["elbow"]).joint_id == joint.id
    assert len(twin.joints) == 5


# ------------------------------------------------------------------- meshes and sync time


async def test_synced_at_is_the_newest_of_the_bodies_sources(db: AsyncSession) -> None:
    older = await _ttw_project(db)
    newer = Source(
        project_id=older.project_id,
        team_id=older.team_id,
        name="CAD 2",
        type=older.type,
        status=SourceStatus.CONNECTED,
        secret_ref="test-reference",
        config={"documents": ["doc"]},
        last_synced_at=datetime(2026, 11, 20, 9, 0, tzinfo=UTC),
    )
    unrelated = Source(
        project_id=older.project_id,
        team_id=older.team_id,
        name="CAD 3",
        type=older.type,
        status=SourceStatus.CONNECTED,
        secret_ref="test-reference",
        config={"documents": ["doc"]},
        last_synced_at=datetime(2026, 11, 22, 9, 0, tzinfo=UTC),
    )
    older.last_synced_at = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)
    db.add_all([newer, unrelated])
    await db.flush()
    first = await _ttw_node(db, older, "plate", "P")
    second = await _ttw_node(db, newer, "bolt", "B")
    await _ttw_node(db, unrelated, "elsewhere", "E")

    twin = await _tts_twin(db, older, [first.id, second.id])
    alone = await _tts_twin(db, older, [first.id])

    assert twin.synced_at == datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
    assert alone.synced_at == datetime(2026, 11, 19, 9, 0, tzinfo=UTC)
    assert (await _tts_twin(db, older, [])).synced_at is None


async def test_a_body_whose_mesh_is_ready_carries_its_mesh(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    root = await _ttw_node(db, source, "Assembly", "R", assembly=True)
    ready = await _tts_leaf(db, source, root, "plate", "el", "k1")
    waiting = await _tts_leaf(db, source, root, "bolt", "el2", "k2")
    row = await _tts_mesh(db, source, "el", ["k1"], 120)
    queued = await _tts_mesh(db, source, "el2", ["k2"], None, status="queued")

    twin = await _tts_twin(db, source, [root.id])

    body = _tts_body(twin, ready)
    assert body.mesh is not None and body.reason is None
    assert (body.mesh.mesh_id, body.mesh.key, body.mesh.status, body.mesh.triangles) == (
        row.id,
        "k1",
        "ready",
        120,
    )
    other = _tts_body(twin, waiting)
    assert other.mesh is not None and other.mesh.mesh_id == queued.id
    assert (other.mesh.status, other.reason) == ("queued", "preparing")


async def test_a_revoked_sources_twin_answers_its_ready_meshes_and_connection_revoked(
    db: AsyncSession,
) -> None:
    source = await _ttw_project(db, status=SourceStatus.DISCONNECTED)
    root = await _ttw_node(db, source, "Assembly", "R", assembly=True)
    kept = await _tts_leaf(db, source, root, "plate", "el", "k1")
    lost = await _tts_leaf(db, source, root, "bolt", "el2", "k2")
    await _tts_mesh(db, source, "el", ["k1"], 10)

    twin = await _tts_twin(db, source, [root.id])

    assert _tts_body(twin, kept).mesh is not None and _tts_body(twin, kept).reason is None
    assert (_tts_body(twin, lost).mesh, _tts_body(twin, lost).reason) == (
        None,
        "connection_revoked",
    )


async def test_meshes_past_50000_triangles_in_walk_order_are_over_the_twin_cap(
    db: AsyncSession,
) -> None:
    source = await _ttw_project(db)
    root = await _ttw_node(db, source, "Assembly", "R", assembly=True)
    keys = [f"k{index:03d}" for index in range(TWIN_MAX_BODIES)]
    for key in keys:
        await _tts_leaf(db, source, root, key, "el", key)
    await _tts_mesh(db, source, "el", keys, 500)

    twin = await _tts_twin(db, source, [root.id])

    drawn = [body for body in twin.bodies if body.mesh is not None]
    assert len(twin.bodies) == TWIN_MAX_BODIES
    assert len(drawn) == TWIN_MAX_TRIANGLES // 500 == 100
    assert twin.bodies[:100] == drawn
    assert {(body.mesh, body.reason) for body in twin.bodies[100:]} == {(None, "over_twin_cap")}


async def test_a_robot_with_no_cad_links_draws_its_scene_model(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    part = await _ttw_hardware(db, source, "servo")
    robot = await _ttw_robot(db, source, part)
    model = await _ttw_scene_model(db, source, robot)

    twin = await _tts_twin(db, source, [robot.id])

    (root,) = twin.roots
    assert (root.kind, root.id, root.robot_id, root.scene_model_id) == (
        "scene_model",
        robot.id,
        robot.id,
        model.id,
    )
    assert twin.bodies == [] and twin.bindings == []
