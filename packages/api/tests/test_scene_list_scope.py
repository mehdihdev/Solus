"""SOLUSDEV-330 P8-09: scene models are scoped by their robot (spec 1.13, 6.A14; docs/api
bench-scene.md "The twin").

A scene model carries no visibility attrs of its own, so it is read through its robot: the list
leaves out a model whose robot the viewer may not read, and every single-model route (replace,
mapping, CAD bindings) answers the same 404 as an unknown id, writing nothing. The owner keeps
every read and write; the 32-model cap holds.
"""

from __future__ import annotations

import uuid
from typing import Any, Final

from conftest import BOB, add_member, create_project, create_team, me
from httpx import AsyncClient
from solus_api.graph.read_scope import IN_GRAPH, ONBOARDED_BY
from solus_api.livebench.scene.service import KIND, SceneService
from solus_api.models import Domain, GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession

_TSLS_URDF: Final = b'<robot name="r"><link name="base"/></robot>'


async def _tsls_robot(db: AsyncSession, project: str, name: str, **attrs: Any) -> GraphEntity:
    robot = GraphEntity(
        project_id=uuid.UUID(project),
        kind="physical_robot",
        domain=Domain.RUNTIME,
        origin="manual",
        name=name,
        attrs=attrs,
    )
    db.add(robot)
    await db.commit()
    return robot


async def _tsls_upload(client: AsyncClient, headers: dict[str, str], project: str) -> str:
    response = await client.post(
        f"/api/v1/projects/{project}/artifacts",
        headers=headers,
        files={"file": ("model.xml", _TSLS_URDF, "application/xml")},
        data={"media_type": "application/xml"},
    )
    assert response.status_code == 201, response.text
    return str(response.json()["data"]["artifact_id"])


class _TslsWorld:
    """Alice's hidden robot (onboarded, not in the graph) with one scene model, a robot every
    member sees, and Bob, a member of the same team."""

    def __init__(self, project: str, hidden: GraphEntity, shared: GraphEntity) -> None:
        self.project, self.hidden, self.shared = project, hidden, shared

    @property
    def base(self) -> str:
        return f"/api/v1/projects/{self.project}/bench/scene/models"


async def _tsls_world(
    client: AsyncClient, alice: dict[str, str], bob: dict[str, str], db: AsyncSession
) -> _TslsWorld:
    alice_id = (await me(client, alice))["id"]
    await me(client, bob)
    team = await create_team(client, alice)
    project = (await create_project(client, alice, team["id"]))["id"]
    await add_member(client, alice, bob, BOB, team["id"])
    hidden = await _tsls_robot(
        db, project, "Private arm", **{IN_GRAPH: False, ONBOARDED_BY: alice_id}
    )
    shared = await _tsls_robot(db, project, "Shared rover")
    return _TslsWorld(project, hidden, shared)


async def _tsls_model(
    client: AsyncClient, headers: dict[str, str], world: _TslsWorld, robot: GraphEntity
) -> dict[str, Any]:
    artifact = await _tsls_upload(client, headers, world.project)
    body = {"robot_id": str(robot.id), "artifact_id": artifact, "name": "arm", "format": "urdf"}
    response = await client.post(world.base, headers=headers, json=body)
    assert response.status_code == 201, response.text
    model: dict[str, Any] = response.json()["data"]
    return model


async def _tsls_listed(client: AsyncClient, headers: dict[str, str], world: _TslsWorld) -> set[str]:
    response = await client.get(world.base, headers=headers)
    assert response.status_code == 200, response.text
    return {model["id"] for model in response.json()["data"]["models"]}


async def _tsls_version(db: AsyncSession, model_id: str) -> int:
    row = await db.get(GraphEntity, uuid.UUID(model_id), populate_existing=True)
    assert row is not None
    return row.version


async def test_the_list_leaves_out_a_model_whose_robot_the_teammate_may_not_read(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _tsls_world(client, alice_headers, bob_headers, db)
    hidden = await _tsls_model(client, alice_headers, world, world.hidden)
    shared = await _tsls_model(client, alice_headers, world, world.shared)

    assert await _tsls_listed(client, alice_headers, world) == {hidden["id"], shared["id"]}
    assert await _tsls_listed(client, bob_headers, world) == {shared["id"]}


async def test_a_model_with_no_readable_robot_attr_is_listed_for_nobody(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _tsls_world(client, alice_headers, bob_headers, db)
    kept = await _tsls_model(client, alice_headers, world, world.shared)
    for attrs in ({}, {"robot_id": "not-a-uuid"}, {"robot_id": str(uuid.uuid4())}):
        db.add(
            GraphEntity(
                project_id=uuid.UUID(world.project),
                kind=KIND,
                domain=Domain.SIMULATION,
                origin="manual",
                name="orphan",
                attrs=attrs,
            )
        )
    await db.commit()

    assert await _tsls_listed(client, alice_headers, world) == {kept["id"]}


async def test_the_32_model_cap_holds_for_the_owner_and_counts_hidden_models(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _tsls_world(client, alice_headers, bob_headers, db)
    model = await _tsls_model(client, alice_headers, world, world.hidden)
    row = await db.get(GraphEntity, uuid.UUID(model["id"]))
    assert row is not None
    for index in range(31):
        db.add(
            GraphEntity(
                project_id=row.project_id,
                kind=KIND,
                domain=Domain.SIMULATION,
                origin="manual",
                name=f"copy {index}",
                attrs=dict(row.attrs),
            )
        )
    await db.commit()

    assert len(await _tsls_listed(client, alice_headers, world)) == 32
    assert await _tsls_listed(client, bob_headers, world) == set()
    # Bob sees none of the 32, yet the project holds 32: his import is refused all the same.
    artifact = await _tsls_upload(client, bob_headers, world.project)
    body = {
        "robot_id": str(world.shared.id),
        "artifact_id": artifact,
        "name": "x",
        "format": "urdf",
    }
    refused = await client.post(world.base, headers=bob_headers, json=body)
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "scene_full"


async def test_the_teammate_holding_the_id_gets_404_on_every_write_and_nothing_is_written(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _tsls_world(client, alice_headers, bob_headers, db)
    model = await _tsls_model(client, alice_headers, world, world.hidden)
    version = model["version"]
    artifact = await _tsls_upload(client, bob_headers, world.project)
    url = f"{world.base}/{model['id']}"
    replace = {
        "robot_id": str(world.shared.id),
        "artifact_id": artifact,
        "name": "taken over",
        "format": "urdf",
        "expected_version": version,
    }
    writes = [
        (url, replace),
        (f"{url}/mapping", {"expected_version": version, "bindings": []}),
        (f"{url}/cad-bindings", {"expected_version": version, "bindings": []}),
    ]

    for target, body in writes:
        denied = await client.put(target, headers=bob_headers, json=body)
        assert denied.status_code == 404, denied.text
        assert denied.json()["error"]["code"] == "not_found"
    assert await _tsls_version(db, model["id"]) == version

    # The owner's three writes still pass.
    owner_replace = {**replace, "robot_id": str(world.hidden.id), "name": "arm"}
    owner_replace["artifact_id"] = await _tsls_upload(client, alice_headers, world.project)
    for step, (target, body) in enumerate(
        [
            (url, owner_replace),
            (f"{url}/mapping", writes[1][1]),
            (f"{url}/cad-bindings", writes[2][1]),
        ]
    ):
        passed = await client.put(
            target, headers=alice_headers, json={**body, "expected_version": version + step}
        )
        assert passed.status_code in (200, 202), passed.text
    assert await _tsls_version(db, model["id"]) == version + 3


async def test_the_service_entity_answers_404_for_a_scene_model_of_a_hidden_robot(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _tsls_world(client, alice_headers, bob_headers, db)
    model = await _tsls_model(client, alice_headers, world, world.hidden)
    bob_id = uuid.UUID((await me(client, bob_headers))["id"])
    alice_id = uuid.UUID((await me(client, alice_headers))["id"])
    project_id = uuid.UUID(world.project)
    from solus_api.core.errors import APIError

    seen = await SceneService(db, project_id, alice_id).entity(uuid.UUID(model["id"]), KIND)
    assert str(seen.id) == model["id"]
    try:
        await SceneService(db, project_id, bob_id).entity(uuid.UUID(model["id"]), KIND)
    except APIError as exc:
        assert (exc.status_code, exc.code) == (404, "not_found")
    else:
        raise AssertionError("a hidden robot's scene model was read by a teammate")
