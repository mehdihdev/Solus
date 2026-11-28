"""SOLUSDEV-330 P8-06: who sees what in the twin's walk (decision 17; docs/api/bench-scene.md
"The twin": part ids are filtered first).

A root the viewer may not read, another team's or another project's node and a non-CAD entity are
dropped with no name; a revoked source still walks (no `eligible`); a hidden part is never named
and, when its id is sent anyway, changes nothing in the answer.
"""

from __future__ import annotations

import json
import uuid

from solus_api.graph import kinds
from solus_api.graph.read_scope import visibility_attrs
from solus_api.livebench.twin.twin_walk import TwinWalk
from solus_api.models import Domain, GraphEntity, Source, SourceStatus, Team
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_twin_walk import (
    _ttw_arm,
    _ttw_hardware,
    _ttw_link,
    _ttw_node,
    _ttw_project,
    _ttw_robot,
    _ttw_scene_model,
    _ttw_walk,
)

_TTWS_ALICE, _TTWS_BOB = uuid.uuid4(), uuid.uuid4()
_TTWS_HIDDEN = visibility_attrs(in_graph=False, onboarded_by=_TTWS_ALICE)


def _ttws_answer(walk: TwinWalk) -> str:
    """The whole walk as text: what a byte-for-byte comparison compares."""
    return json.dumps(
        {
            "roots": [root.model_dump(mode="json") for root in walk.roots],
            "bodies": [body.model_dump(mode="json") for body in walk.bodies],
            "joints": [joint.model_dump(mode="json") for joint in walk.joints],
            "groups": [group.model_dump(mode="json") for group in walk.groups],
            "cut": walk.cut,
            "parts": [str(part) for part in walk.parts],
            "links": {str(k): [str(n) for n in v] for k, v in walk.links.items()},
            "leaves": [str(leaf) for leaf in walk.leaves],
        },
        sort_keys=True,
    )


async def test_a_revoked_sources_nodes_still_walk(db: AsyncSession) -> None:
    source = await _ttws_revoked(db)
    root, _ = await _ttw_arm(db, source)

    walk = await _ttw_walk(db, source, [root.id], viewer=_TTWS_BOB)

    assert [r.id for r in walk.roots] == [root.id]
    assert len(walk.bodies) == 14 and len(walk.joints) == 5


async def _ttws_revoked(db: AsyncSession) -> Source:
    source = await _ttw_project(db, status=SourceStatus.DISCONNECTED)
    source.secret_ref = None
    await db.flush()
    return source


async def test_roots_the_viewer_may_not_read_are_dropped_with_no_name(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    hidden = await _ttw_node(db, source, "secret arm", "H", **_TTWS_HIDDEN)
    team = await db.get(Team, source.team_id)
    assert team is not None
    other_project = await _ttw_project(db, team=team)
    elsewhere = await _ttw_node(db, other_project, "other project arm", "E")
    other_team = await _ttw_node(db, await _ttw_project(db), "other team arm", "T")
    electrical = await _ttw_hardware(db, source, "board")
    manual = GraphEntity(
        project_id=source.project_id,
        kind=kinds.PART,
        domain=Domain.MECHANICAL,
        origin="manual",
        name="kept by hand",
        attrs={"is_assembly": False},
    )
    db.add(manual)
    await db.flush()
    asked = [hidden.id, elsewhere.id, other_team.id, electrical.id, manual.id, uuid.uuid4()]

    walk = await _ttw_walk(db, source, asked, viewer=_TTWS_BOB)

    assert walk.roots == () and walk.bodies == () and walk.cut == 0
    assert "secret" not in _ttws_answer(walk) and "other" not in _ttws_answer(walk)
    owner = await _ttw_walk(db, source, [hidden.id], viewer=_TTWS_ALICE)
    assert [r.name for r in owner.roots] == ["secret arm"]


async def test_a_robot_root_hidden_by_onboarding_gives_nothing(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    _, nodes = await _ttw_arm(db, source)
    part = await _ttw_hardware(db, source, **_TTWS_HIDDEN)
    await _ttw_link(db, part, nodes["elbow"])
    robot = await _ttw_robot(db, source, part, **_TTWS_HIDDEN)

    walk = await _ttw_walk(db, source, [robot.id], viewer=_TTWS_BOB)

    assert walk.roots == () and walk.bodies == () and walk.parts == ()
    owner = await _ttw_walk(db, source, [robot.id], viewer=_TTWS_ALICE)
    assert [r.kind for r in owner.roots] == ["auto"]


async def test_a_linked_part_hidden_from_the_viewer_leaves_its_body_unlinked(
    db: AsyncSession,
) -> None:
    source = await _ttw_project(db)
    root, nodes = await _ttw_arm(db, source)
    hidden = await _ttw_hardware(db, source, "hidden servo", **_TTWS_HIDDEN)
    shown = await _ttw_hardware(db, source, "shown servo")
    await _ttw_link(db, hidden, nodes["elbow"])
    await _ttw_link(db, shown, nodes["wrist"])

    bob = await _ttw_walk(db, source, [root.id], viewer=_TTWS_BOB)
    alice = await _ttw_walk(db, source, [root.id], viewer=_TTWS_ALICE)

    def linked(walk: TwinWalk) -> dict[uuid.UUID, uuid.UUID | None]:
        return {body.cad_node_id: body.linked_part_id for body in walk.bodies}

    assert linked(bob)[nodes["elbow"].id] is None
    assert linked(bob)[nodes["wrist"].id] == shown.id  # visible, though not sent
    assert linked(alice)[nodes["elbow"].id] == hidden.id
    assert str(hidden.id) not in _ttws_answer(bob)


async def test_a_hidden_parts_id_sent_anyway_changes_nothing(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    _, nodes = await _ttw_arm(db, source)
    upper, fore = await _ttw_hardware(db, source, "upper"), await _ttw_hardware(db, source, "fore")
    hidden = await _ttw_hardware(db, source, "hidden camera", **_TTWS_HIDDEN)
    await _ttw_link(db, upper, nodes["upper arm"])
    await _ttw_link(db, fore, nodes["forearm"])
    await _ttw_link(db, hidden, nodes["camera"])  # would widen the auto root to the robot

    without = await _ttw_walk(db, source, [], [upper.id, fore.id], viewer=_TTWS_BOB)
    sent = await _ttw_walk(db, source, [], [upper.id, hidden.id, fore.id], viewer=_TTWS_BOB)

    assert _ttws_answer(sent) == _ttws_answer(without)
    assert [r.name for r in sent.roots] == ["Arm assembly"]
    assert hidden.id not in sent.parts and hidden.id not in sent.links
    owner = await _ttw_walk(db, source, [], [upper.id, hidden.id], viewer=_TTWS_ALICE)
    assert [r.name for r in owner.roots] == ["Robot assembly"]


async def test_a_teammate_never_gets_a_hidden_robots_scene_model_root(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    robot = await _ttw_robot(db, source, **_TTWS_HIDDEN)
    model = await _ttw_scene_model(db, source, robot)

    bob = await _ttw_walk(db, source, [robot.id], viewer=_TTWS_BOB)
    alice = await _ttw_walk(db, source, [robot.id], viewer=_TTWS_ALICE)

    assert bob.roots == ()
    assert [(r.kind, r.scene_model_id) for r in alice.roots] == [("scene_model", model.id)]
    assert await db.scalar(select(GraphEntity.version).where(GraphEntity.id == model.id)) == 1
