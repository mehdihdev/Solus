"""SOLUSDEV-330 P8-09: who may read the twin (spec 1.13, decision 17; docs/api/bench-scene.md
"The routes").

Every twin route: no token is 401; a viewer is 403; another team gets 404 for the project, the
mesh, the node and the CAD rows (and a list of its own never names A's nodes); a teammate who
may not see an onboarded-only part reads its body as design only, never its name, even when
sending its id; a teammate who may not read a CAD node gets 404 on its mesh. Names from CAD come
back as one bounded line of data.
"""

from __future__ import annotations

import uuid
from typing import Any, Final

from conftest import BOB, add_member, create_project, create_team, me
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph.read_scope import visibility_attrs
from solus_api.models import GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_twin_routes import _ttr_ready, _ttr_world, _TtrWorld
from test_twin_service import _tts_leaf
from test_twin_walk import _ttw_hardware, _ttw_link, _ttw_node

#: The longest name the graph stores is 512 characters (`graph_entity.name`): a 10 KiB name never
#: reaches a row, so the bound is shown on the longest one that does.
_TTRA_ADVERSARIAL: Final = ("<img src=x onerror=alert(1)>", "A" * 512, "line one\nline two")


def _ttra_routes(world: _TtrWorld, mesh_id: uuid.UUID, node_id: uuid.UUID) -> list[Any]:
    """(method, url, query or body) for each of the four routes."""
    return [
        ("GET", world.url("twin"), {"root": str(world.root.id)}),
        ("POST", world.url("twin", "meshes"), {"cad_node_ids": [str(node_id)]}),
        ("GET", world.url("twin", "meshes", str(mesh_id)), {"node": str(node_id)}),
        ("GET", world.url("cad-nodes"), {"q": ""}),
    ]


async def _ttra_call(
    client: AsyncClient, route: Any, headers: dict[str, str], url: str | None = None
) -> Any:
    method, path, data = route
    if method == "POST":
        return await client.post(url or path, json=data, headers=headers)
    return await client.get(url or path, params=data, headers=headers)


async def _ttra_teammate(
    client: AsyncClient, alice: dict[str, str], bob: dict[str, str], world: _TtrWorld, role: str
) -> None:
    await me(client, bob)
    await add_member(client, alice, bob, BOB, world.team, role=role)


async def test_no_token_is_401_and_a_viewer_is_403_on_every_route(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    leaf, row = await _ttr_ready(app, db, world)
    await _ttra_teammate(client, alice_headers, bob_headers, world, "viewer")

    for route in _ttra_routes(world, row.id, leaf.id):
        assert (await _ttra_call(client, route, {})).status_code == 401, route
        viewer = await _ttra_call(client, route, bob_headers)
        assert viewer.status_code == 403, (route, viewer.text)


async def test_another_team_gets_404_for_the_project_and_reads_nothing_of_it(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    leaf, row = await _ttr_ready(app, db, world)
    await me(client, bob_headers)
    bob_team = await create_team(client, bob_headers, name="Bob's team")
    bob_project = (await create_project(client, bob_headers, bob_team["id"]))["id"]

    for route in _ttra_routes(world, row.id, leaf.id):
        foreign = await _ttra_call(client, route, bob_headers)
        assert foreign.status_code == 404, (route, foreign.text)
        own = route[1].replace(world.project, bob_project)
        answer = await _ttra_call(client, route, bob_headers, own)
        assert answer.status_code in (200, 202, 404), (route, answer.text)
        assert str(leaf.id) not in answer.text and "plate" not in answer.text
        assert str(world.root.id) not in answer.text
    mesh = await client.get(
        f"/api/v1/projects/{bob_project}/bench/twin/meshes/{row.id}",
        params={"node": str(leaf.id)},
        headers=bob_headers,
    )
    assert mesh.status_code == 404
    rows = await client.get(f"/api/v1/projects/{bob_project}/bench/cad-nodes", headers=bob_headers)
    assert rows.json()["data"] == {"nodes": [], "more": False}


async def test_a_teammate_reads_an_onboarded_only_part_as_design_only_and_never_its_name(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    await _ttra_teammate(client, alice_headers, bob_headers, world, "member")
    leaf = await _tts_leaf(db, world.source, world.root, "plate", "el", "k1")
    hidden = await _ttw_hardware(
        db,
        world.source,
        "Secret gripper servo",
        **visibility_attrs(in_graph=False, onboarded_by=world.alice),
    )
    await _ttw_link(db, hidden, leaf)
    await db.commit()
    params = {"root": str(world.root.id), "part": str(hidden.id)}
    sent = {"part": str(hidden.id)}

    hers = await client.get(world.url("twin"), params=params, headers=alice_headers)
    his = await client.get(world.url("twin"), params=params, headers=bob_headers)
    only_part = await client.get(world.url("twin"), params=sent, headers=bob_headers)

    assert hers.json()["data"]["bodies"][0]["linked_part_id"] == str(hidden.id)
    (body,) = his.json()["data"]["bodies"]
    assert body["cad_node_id"] == str(leaf.id) and body["linked_part_id"] is None
    assert his.json()["data"]["bindings"] == [] and his.json()["data"]["links"] == []
    for answer in (his, only_part):
        assert str(hidden.id) not in answer.text and "Secret gripper" not in answer.text
    assert only_part.json()["data"]["roots"] == []


async def test_a_teammate_who_may_not_read_the_cad_node_gets_404_on_its_mesh_and_node(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    await _ttra_teammate(client, alice_headers, bob_headers, world, "member")
    leaf, row = await _ttr_ready(app, db, world)
    leaf.attrs = {**leaf.attrs, **visibility_attrs(in_graph=False, onboarded_by=world.alice)}
    await db.commit()
    url = world.url("twin", "meshes", str(row.id))

    assert (await client.get(url, params={"node": str(leaf.id)}, headers=alice_headers)).is_success
    denied = await client.get(url, params={"node": str(leaf.id)}, headers=bob_headers)
    assert denied.status_code == 404 and denied.json()["error"]["code"] == "not_found"
    twin = await client.get(world.url("twin"), params={"root": str(leaf.id)}, headers=bob_headers)
    assert twin.json()["data"]["bodies"] == []
    rows = await client.get(world.url("cad-nodes"), params={"q": "plate"}, headers=bob_headers)
    assert rows.json()["data"]["nodes"] == []


async def test_adversarial_names_come_back_as_one_bounded_line_of_data(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    nodes: list[GraphEntity] = []
    for index, name in enumerate(_TTRA_ADVERSARIAL):
        nodes.append(await _ttw_node(db, world.source, name, f"X{index}", parent=world.root))
    await db.commit()

    twin = await client.get(
        world.url("twin"), params={"root": str(world.root.id)}, headers=alice_headers
    )
    rows = await client.get(world.url("cad-nodes"), headers=alice_headers)

    named = {body["cad_node_id"]: body["name"] for body in twin.json()["data"]["bodies"]}
    listed = {row["id"]: row["name"] for row in rows.json()["data"]["nodes"]}
    for answer in (named, listed):
        got = [answer[str(node.id)] for node in nodes]
        assert got[0] == "<img src=x onerror=alert(1)>"
        assert got[1] == "A" * 160
        assert got[2] == "line one line two"
        assert all(len(name) <= 160 and "\n" not in name for name in got)
