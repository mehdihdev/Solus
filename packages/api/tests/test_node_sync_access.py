"""SOLUSDEV-330 P8-29: who may read and change sync per node (spec 1.20 and 1.22).

401 with no token; another team's caller 404 on every route; a viewer 403 on PUT and POST; a
teammate cannot spend another person's connection (403, 0 calls, `connector_budget.refused`) but
may Sync now a free source and set the two policies that spend nothing; decision 17: a teammate
never reads the section of a node hidden from them, nor a hidden part in Used by.
"""

from __future__ import annotations

import uuid
from typing import Any, Final
from unittest.mock import AsyncMock

import pytest
import respx
from conftest import add_member, bearer, create_project, create_team, me
from httpx import AsyncClient
from solus_api.graph.read_scope import visibility_attrs
from solus_api.models import GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_node_sync_routes import (
    _tnsr_dispatch,
    _tnsr_events,
    _tnsr_jobs,
    _tnsr_no_calls,
    _tnsr_world,
    _TnsrWorld,
)

_tnsa_fixtures: Final = (_tnsr_dispatch, _tnsr_events, _tnsr_no_calls)  # imported fixtures
_TNSA_CAROL: Final = {"sub": "00000000-0000-0000-0000-0000000ca201", "email": "carol@example.com"}


def _tnsa_routes(world: _TnsrWorld, entity: uuid.UUID) -> list[tuple[str, str, Any]]:
    """Every route of this card, as (method, path, body)."""
    unit = f"{world.base}/sources/{world.cad}/sync-units/dA/policy"
    return [
        ("GET", f"{world.base}/entities/{entity}/sync", None),
        ("GET", f"{world.base}/sources/sync-marks", None),
        ("PUT", unit, {"policy": "tell_me"}),
        ("POST", f"{world.base}/entities/{entity}/sync", {"scope": "unit"}),
    ]


async def _tnsa_call(
    client: AsyncClient, method: str, path: str, body: Any, headers: dict[str, str]
) -> Any:
    return await client.request(method, path, headers=headers, json=body)


@pytest.fixture
def _tnsa_carol() -> dict[str, str]:
    return bearer(_TNSA_CAROL["sub"], _TNSA_CAROL["email"])


async def test_no_token_is_401_on_every_route(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    for method, path, body in _tnsa_routes(world, world.nodes["dA:e1:p1"]):
        response = await client.request(method, path, json=body)
        assert response.status_code == 401, (method, path)


async def test_another_team_is_404_on_every_route(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnsa_carol: dict[str, str],
    _tnsr_no_calls: respx.Router,
    _tnsr_dispatch: AsyncMock,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    await me(client, _tnsa_carol)
    own = await create_team(client, _tnsa_carol, "B team")
    theirs = await create_project(client, _tnsa_carol, own["id"])
    for method, path, body in _tnsa_routes(world, world.nodes["dA:e1:p1"]):
        response = await _tnsa_call(client, method, path, body, _tnsa_carol)
        assert response.status_code == 404, (method, path, response.text)
        crossed = path.replace(str(world.project), theirs["id"])
        if crossed.endswith("/sync-marks"):
            continue  # her own project's marks: an empty read of her own team
        response = await _tnsa_call(client, method, crossed, body, _tnsa_carol)
        assert response.status_code == 404, (method, crossed, response.text)
    _tnsr_dispatch.assert_not_awaited()


async def test_a_viewer_reads_but_is_403_on_put_and_post(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnsa_carol: dict[str, str],
    _tnsr_dispatch: AsyncMock,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    await me(client, _tnsa_carol)
    await add_member(client, alice_headers, _tnsa_carol, _TNSA_CAROL, world.team, role="viewer")
    for method, path, body in _tnsa_routes(world, world.nodes["src/main.py"]):
        response = await _tnsa_call(client, method, path, body, _tnsa_carol)
        assert response.status_code == (200 if method == "GET" else 403), (method, path)
    section = await client.get(
        f"{world.base}/entities/{world.nodes['src/main.py']}/sync", headers=_tnsa_carol
    )
    assert (section.json()["data"]["can_spend"], section.json()["data"]["spend_refusal"]) == (
        False, "role",
    )  # fmt: skip
    _tnsr_dispatch.assert_not_awaited()


async def test_a_teammate_cannot_spend_another_persons_connection(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnsr_no_calls: respx.Router,
    _tnsr_dispatch: AsyncMock,
    _tnsr_events: list[tuple[str, dict[str, Any]]],
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    path = f"{world.base}/entities/{world.nodes['dA:e1:p1']}/sync"
    response = await client.post(path, headers=bob_headers, json={"scope": "unit"})
    assert (response.status_code, response.json()["error"]["code"]) == (403, "not_connection_owner")
    assert "another person's account" in response.json()["error"]["message"]
    assert await _tnsr_jobs(db, world.project) == 0
    _tnsr_dispatch.assert_not_awaited()
    assert _tnsr_events == [
        ("connector_budget.refused", {"source_id": str(world.cad), "reason": "not_owner"})
    ]
    section = (await client.get(path, headers=bob_headers)).json()["data"]
    assert (section["can_spend"], section["spend_refusal"]) == (False, "not_owner")
    assert section["owner_name"] is None or isinstance(section["owner_name"], str)


async def test_a_teammate_may_sync_now_a_free_source(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnsr_no_calls: respx.Router,
    _tnsr_dispatch: AsyncMock,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    path = f"{world.base}/entities/{world.nodes['src/main.py']}/sync"
    response = await client.post(path, headers=bob_headers, json={"scope": "unit"})
    assert response.status_code == 202, response.text
    assert response.json()["data"]["unit_key"] == ""
    _tnsr_dispatch.assert_awaited_once()


async def test_a_teammate_sets_tell_me_and_nothing_but_not_automatic_on_a_metered_source(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnsr_no_calls: respx.Router,
    _tnsr_events: list[tuple[str, dict[str, Any]]],
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    path = f"{world.base}/sources/{world.cad}/sync-units/dA/policy"
    for policy in ("tell_me", "nothing"):
        response = await client.put(path, headers=bob_headers, json={"policy": policy})
        assert response.status_code == 200, response.text
    refused = await client.put(path, headers=bob_headers, json={"policy": "automatic"})
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "not_connection_owner")
    assert _tnsr_events[-1] == (
        "connector_budget.refused", {"source_id": str(world.cad), "reason": "not_owner"},
    )  # fmt: skip
    section = await client.get(
        f"{world.base}/entities/{world.nodes['dA:e1:p1']}/sync", headers=bob_headers
    )
    assert section.json()["data"]["sync_policy"] == "nothing"
    free = f"{world.base}/sources/{world.git}/sync-units/-/policy"
    assert (
        await client.put(free, headers=bob_headers, json={"policy": "automatic"})
    ).status_code == 200


async def test_a_teammate_never_reads_a_hidden_node_or_a_hidden_part(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnsr_no_calls: respx.Router,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    hidden = f"{world.base}/entities/{world.nodes['dB:e2:p2']}/sync"
    assert (await client.get(hidden, headers=bob_headers)).status_code == 404
    assert (await client.get(hidden, headers=alice_headers)).status_code == 200
    unknown = f"{world.base}/entities/{uuid.uuid4()}/sync"
    refusal = await client.get(unknown, headers=bob_headers)
    assert (await client.get(hidden, headers=bob_headers)).json() == refusal.json()
    visible = f"{world.base}/entities/{world.nodes['dA:e1:p1']}/sync"
    parts = (await client.get(visible, headers=bob_headers)).json()["data"]["used_by"]["parts"]
    assert [(p["id"], p["name"]) for p in parts] == [(str(world.part), "elbow servo")]


async def test_a_teammate_never_reads_a_hidden_roots_name_as_the_unit_label(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnsr_no_calls: respx.Router,
) -> None:
    """Decision 17: the unit's label is its root node's name only for a viewer who may see the
    root; with the root hidden from Bob (dA's part still visible) his label is the unit key."""
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    root = await db.get(GraphEntity, world.nodes["dA:document"])
    assert root is not None and root.name == "Arm document"
    root.attrs = {**root.attrs, **visibility_attrs(in_graph=False, onboarded_by=world.alice)}
    await db.commit()
    visible = f"{world.base}/entities/{world.nodes['dA:e1:p1']}/sync"
    bobs = await client.get(visible, headers=bob_headers)
    assert bobs.status_code == 200 and bobs.json()["data"]["unit"]["label"] == "dA"
    assert "Arm document" not in bobs.text
    alices = await client.get(visible, headers=alice_headers)
    assert alices.json()["data"]["unit"]["label"] == "Arm document"  # the owner still reads it
