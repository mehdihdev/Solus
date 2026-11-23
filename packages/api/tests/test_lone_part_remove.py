"""SOLUSDEV-326 FU-B — Remove on a lone part in the graph follows a robot's Remove rules: only
its onboarder, never while another member's config names it, and a member of another team
cannot reach it."""

from __future__ import annotations

import uuid

from conftest import create_project, create_team
from httpx import AsyncClient
from solus_api.graph.read_scope import IN_GRAPH
from solus_api.models import GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _bobs_robot, _loose, _onboarded, _out, _Team, _team, _wire


async def _lone(client: AsyncClient, db: AsyncSession, team: _Team, headers: dict[str, str]) -> str:
    part = await _loose(client, team, headers, "Lone encoder")
    await _onboarded(db, part, team.alice_id)
    return part


async def test_the_onboarder_removes_a_lone_part_and_it_leaves_the_graph(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    part = await _lone(client, db, team, alice_headers)
    response = await _out(client, team, alice_headers, part)
    assert response.status_code == 200, response.text
    row = await db.get(GraphEntity, uuid.UUID(part), populate_existing=True)
    assert row is not None and row.attrs[IN_GRAPH] is False


async def test_a_teammate_cannot_remove_a_lone_part_they_did_not_onboard(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    part = await _lone(client, db, team, alice_headers)
    refused = await _out(client, team, bob_headers, part)
    assert refused.status_code == 403, refused.text
    assert "Only the person who onboarded" in refused.json()["error"]["message"]


async def test_a_teammates_config_naming_the_part_refuses_its_removal_with_the_reason(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    part = await _lone(client, db, team, alice_headers)
    robot = await _bobs_robot(client, team, bob_headers)
    await _wire(client, team, bob_headers, robot, part, "CCC")
    refused = await _out(client, team, alice_headers, part)
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["message"] == (
        "Lone encoder is wired into B, which is in the graph, so it has to stay in the graph. "
        "Remove it from B's wiring first."
    )


async def test_another_teams_member_gets_404_removing_a_lone_part(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    part = await _lone(client, db, team, alice_headers)
    other_team = await create_team(client, bob_headers, name="Bob's team")
    other = await create_project(client, bob_headers, other_team["id"])
    url = f"/api/v1/projects/{other['id']}/hardware/entities/{part}/graph"
    response = await client.put(url, json={"in_graph": False}, headers=bob_headers)
    assert response.status_code == 404, response.text
