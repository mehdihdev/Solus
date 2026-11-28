"""SOLUSDEV-330 P8-10: who may pin and read a run's twin (spec 1.14, decision 17;
docs/api/bench-runs.md "What a viewer reads of a pin").

No token is 401 and a viewer is 403 on the two pin routes and the pinned mesh read; another team
gets 404 for the project, the run and the pin; a teammate's PUT is 404. A teammate reads the
recorder's pin filtered for them: only the bodies whose CAD node they may read (a dropped body's
joints with it, a parent they cannot read cut), only the roots whose node and robot they may read
(no id of a hidden robot or its scene model), only the groups a kept body names, and part facts
only for a part in their visible manifest of that run whose CAD node they may read.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Final

from conftest import create_project, create_team, me
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph.read_scope import visibility_attrs
from solus_api.models import GraphEntity
from solus_api.services.artifacts import TWIN_MESH_TOOL, create_artifact
from sqlalchemy.ext.asyncio import AsyncSession
from test_twin_pins import _ttp_mesh, _ttp_put, _ttp_row, _ttp_run, _ttp_url
from test_twin_routes import _TTR_MESH, _ttr_ready, _ttr_world, _TtrWorld
from test_twin_routes_access import _ttra_teammate
from test_twin_service import _tts_leaf, _tts_mesh
from test_twin_walk import (
    _ttw_hardware,
    _ttw_link,
    _ttw_mate,
    _ttw_node,
    _ttw_robot,
    _ttw_scene_model,
)

_TTPA_GONE: Final = datetime(2026, 11, 20, tzinfo=UTC)


def _ttpa_hidden(world: _TtrWorld) -> dict[str, Any]:
    """Onboarded by Alice and kept out of the graph: hers alone (decision 17)."""
    return visibility_attrs(in_graph=False, onboarded_by=world.alice)


async def _ttpa_mesh(
    app: FastAPI, db: AsyncSession, world: _TtrWorld, element: str, key: str
) -> uuid.UUID:
    """A ready mesh row of `element` (key `key`) whose bytes are in the store."""
    artifact = await create_artifact(
        db,
        app.state.artifact_store,
        project_id=world.source.project_id,
        created_by=world.alice,
        data=_TTR_MESH,
        media_type="application/json",
        source_tool=TWIN_MESH_TOOL,
        tool_call_id=None,
    )
    row = await _tts_mesh(db, world.source, element, [key], 1, artifact_id=artifact.id)
    await db.commit()
    return row.id


async def _ttpa_pinned(
    app: FastAPI,
    client: AsyncClient,
    db: AsyncSession,
    world: _TtrWorld,
    headers: dict[str, str],
    *,
    roots: list[GraphEntity],
    parts: list[GraphEntity],
    manifest: list[GraphEntity],
) -> uuid.UUID:
    """A running run of `manifest`'s parts, pinned by Alice with `roots` and `parts`."""
    await db.commit()
    run_id = await _ttp_run(app, db, world, manifest)
    pinned = await _ttp_put(client, world, run_id, headers, roots, parts)
    assert pinned.status_code == 200, pinned.text
    return run_id


# ----------------------------------------------------------------------- who may call


async def test_no_token_is_401_and_a_viewer_is_403_on_the_pin_routes_and_the_pinned_mesh(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    leaf, mesh = await _ttr_ready(app, db, world)
    part = await _ttw_hardware(db, world.source)
    run_id = await _ttpa_pinned(
        app, client, db, world, alice_headers, roots=[world.root], parts=[], manifest=[part]
    )
    await _ttra_teammate(client, alice_headers, bob_headers, world, "viewer")

    for headers, status in (({}, 401), (bob_headers, 403)):
        put = await _ttp_put(client, world, run_id, headers, [world.root])
        get = await client.get(_ttp_url(world, run_id), headers=headers)
        read = await _ttp_mesh(client, world, mesh.id, leaf, headers, run_id)
        assert [put.status_code, get.status_code, read.status_code] == [status] * 3
    row = await _ttp_row(db, run_id)
    assert row is not None and row.puts == 1


async def test_another_team_gets_404_for_the_project_the_run_and_the_pin(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    leaf, mesh = await _ttr_ready(app, db, world)
    part = await _ttw_hardware(db, world.source)
    run_id = await _ttpa_pinned(
        app, client, db, world, alice_headers, roots=[world.root], parts=[], manifest=[part]
    )
    await me(client, bob_headers)
    bob_team = await create_team(client, bob_headers, name="Bob's team")
    bob_project = (await create_project(client, bob_headers, bob_team["id"]))["id"]
    theirs = _TtrWorld(bob_project, bob_team["id"], world.alice, world.source, world.root)

    for where in (world, theirs):
        put = await _ttp_put(client, where, run_id, bob_headers, [world.root])
        get = await client.get(_ttp_url(where, run_id), headers=bob_headers)
        read = await _ttp_mesh(client, where, mesh.id, leaf, bob_headers, run_id)
        for answer in (put, get, read):
            assert answer.status_code == 404, answer.text
            assert str(leaf.id) not in answer.text and "plate" not in answer.text
    row = await _ttp_row(db, run_id)
    assert row is not None and row.puts == 1


async def test_a_teammates_put_is_404_and_changes_nothing(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    await _tts_leaf(db, world.source, world.root, "plate", "el", "k1")
    part = await _ttw_hardware(db, world.source)
    run_id = await _ttpa_pinned(
        app, client, db, world, alice_headers, roots=[world.root], parts=[], manifest=[part]
    )
    await _ttra_teammate(client, alice_headers, bob_headers, world, "member")

    his = await _ttp_put(client, world, run_id, bob_headers)

    assert his.status_code == 404 and his.json()["error"]["code"] == "not_found"
    row = await _ttp_row(db, run_id)
    assert row is not None and row.puts == 1 and len(row.pin["bodies"]) == 1
    assert row.pinned_by == world.alice
    assert (await client.get(_ttp_url(world, run_id), headers=bob_headers)).status_code == 200


# ------------------------------------------------------------------- what a teammate reads


async def test_a_teammate_reads_only_the_bodies_joints_groups_and_meshes_they_may_read(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    await _ttra_teammate(client, alice_headers, bob_headers, world, "member")
    plate, plate_mesh = await _ttr_ready(app, db, world)
    group = await _ttw_node(db, world.source, "Lid group", "G", parent=world.root, assembly=True)
    lid = await _tts_leaf(db, world.source, group, "lid", "el2", "k2")
    lid.attrs = {**lid.attrs, **_ttpa_hidden(world)}
    await _ttw_mate(db, lid, plate, "REVOLUTE", "f0")  # the lid is the plate's parent
    lid_mesh = await _ttpa_mesh(app, db, world, "el2", "k2")
    part = await _ttw_hardware(db, world.source)
    run_id = await _ttpa_pinned(
        app, client, db, world, alice_headers, roots=[world.root], parts=[], manifest=[part]
    )

    hers = (await client.get(_ttp_url(world, run_id), headers=alice_headers)).json()["data"]
    his = await client.get(_ttp_url(world, run_id), headers=bob_headers)

    assert [body["cad_node_id"] for body in hers["bodies"]] == [str(lid.id), str(plate.id)]
    assert hers["bodies"][1]["parent_body"] == str(lid.id) and len(hers["joints"]) == 1
    assert [g["id"] for g in hers["groups"]] == [str(group.id)]
    assert his.status_code == 200, his.text
    data = his.json()["data"]
    (body,) = data["bodies"]
    assert body["cad_node_id"] == str(plate.id) and body["name"] == "plate"
    assert (body["parent_body"], body["joint_id"], body["group_id"]) == (None, None, None)
    assert (data["joints"], data["groups"]) == ([], [])
    assert data["pinned"] is True and data["roots"] == hers["roots"]
    for secret in (str(lid.id), str(group.id), "Lid group", str(lid_mesh)):
        assert secret not in his.text
    mine = await _ttp_mesh(client, world, lid_mesh, lid, alice_headers, run_id)
    denied = await _ttp_mesh(client, world, lid_mesh, lid, bob_headers, run_id)
    kept = await _ttp_mesh(client, world, plate_mesh.id, plate, bob_headers, run_id)
    assert (mine.status_code, denied.status_code, kept.status_code) == (200, 404, 200)
    assert denied.json()["error"]["code"] == "not_found"


async def test_a_root_whose_node_or_robot_the_teammate_may_not_read_goes_with_its_bodies(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    await _ttra_teammate(client, alice_headers, bob_headers, world, "member")
    plate = await _tts_leaf(db, world.source, world.root, "plate", "el", "k1")
    arm = await _ttw_node(db, world.source, "Arm", "A", assembly=True)
    elbow = await _tts_leaf(db, world.source, arm, "elbow", "el3", "k3")
    linked, alone = await _ttw_hardware(db, world.source), await _ttw_hardware(db, world.source)
    await _ttw_link(db, linked, elbow)
    robot = await _ttw_robot(db, world.source, linked, **_ttpa_hidden(world))
    modelled = await _ttw_robot(db, world.source, alone, **_ttpa_hidden(world))
    model = await _ttw_scene_model(db, world.source, modelled)
    secret = await _ttw_node(db, world.source, "Secret", "S", assembly=True, **_ttpa_hidden(world))
    vault = await _tts_leaf(db, world.source, secret, "vault", "el4", "k4")
    run_id = await _ttpa_pinned(
        app,
        client,
        db,
        world,
        alice_headers,
        roots=[world.root, robot, modelled, secret],
        parts=[linked],
        manifest=[linked, alone],
    )

    hers = (await client.get(_ttp_url(world, run_id), headers=alice_headers)).json()["data"]
    his = await client.get(_ttp_url(world, run_id), headers=bob_headers)

    assert sorted(root["kind"] for root in hers["roots"]) == ["auto", "cad", "cad", "scene_model"]
    assert {b["cad_node_id"] for b in hers["bodies"]} == {
        str(plate.id),
        str(elbow.id),
        str(vault.id),
    }
    assert his.status_code == 200, his.text
    data = his.json()["data"]
    assert [(r["id"], r["kind"]) for r in data["roots"]] == [(str(world.root.id), "cad")]
    assert [body["cad_node_id"] for body in data["bodies"]] == [str(plate.id)]
    hidden = (robot.id, modelled.id, model.id, secret.id, vault.id, elbow.id, arm.id)
    for value in (*map(str, hidden), "Secret", "vault", "Rover"):
        assert value not in his.text


async def test_part_facts_need_the_visible_manifest_and_a_readable_cad_node(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    await _ttra_teammate(client, alice_headers, bob_headers, world, "member")
    leaves = {
        name: await _tts_leaf(db, world.source, world.root, name, "el", f"k{index}")
        for index, name in enumerate(("plate", "bracket", "lid", "old", "older"))
    }
    leaves["lid"].attrs = {**leaves["lid"].attrs, **_ttpa_hidden(world)}
    parts: dict[str, GraphEntity] = {}
    for name, leaf in leaves.items():
        parts[name] = await _ttw_hardware(db, world.source, f"servo on {name}")
        await _ttw_link(db, parts[name], leaf)
    for name in ("old", "older"):  # removed from CAD after the link: a broken link
        leaves[name].deleted_at = _TTPA_GONE
    in_manifest = [parts[name] for name in ("plate", "lid", "old")]
    run_id = await _ttpa_pinned(
        app,
        client,
        db,
        world,
        alice_headers,
        roots=[world.root],
        parts=list(parts.values()),
        manifest=in_manifest,
    )
    row = await _ttp_row(db, run_id)
    assert row is not None
    stored = row.pin
    assert {b["part_id"] for b in stored["bindings"]} == {
        str(parts[name].id) for name in ("plate", "bracket", "lid")
    }
    assert {link["cad_node_id"] for link in stored["links"]} == {
        str(leaves[name].id) for name in ("old", "older")
    }

    hers = (await client.get(_ttp_url(world, run_id), headers=alice_headers)).json()["data"]
    his = await client.get(_ttp_url(world, run_id), headers=bob_headers)

    assert {b["part_id"] for b in hers["bindings"]} == {str(parts[n].id) for n in ("plate", "lid")}
    data = his.json()["data"]
    assert [b["part_id"] for b in data["bindings"]] == [str(parts["plate"].id)]
    assert [link["cad_node_id"] for link in data["links"]] == [str(leaves["old"].id)]
    linked = {body["cad_node_id"]: body["linked_part_id"] for body in data["bodies"]}
    assert linked == {
        str(leaves["plate"].id): str(parts["plate"].id),
        str(leaves["bracket"].id): None,
    }
    for name in ("bracket", "lid", "older"):
        assert str(parts[name].id) not in his.text
    assert str(leaves["lid"].id) not in his.text and str(leaves["older"].id) not in his.text
