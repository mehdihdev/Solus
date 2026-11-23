"""SOLUSDEV-326 P9-T4 — `GET /hardware/boards/{part_id}`: B4's data from the board service, for
any project member as themselves (docs/api/hardware.md §1a); sections without data are null."""

from __future__ import annotations

import uuid
from typing import Any

from conftest import create_project, create_team, me
from httpx import AsyncClient
from solus_api.models import Domain, GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_boards import add_board_part, seed_board
from test_in_graph import _Team, _team

SECTIONS = {"board", "why", "pins", "expected", "limits", "firmware_check", "hardware"}


def _url(team: _Team, part: uuid.UUID) -> str:
    return team.url("hardware", "boards", str(part))


async def test_the_board_panel_data_has_every_section_a_design_gives(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    part = await add_board_part(db, await seed_board(db, team))

    response = await client.get(_url(team, part.id), headers=alice_headers)

    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()["data"]
    assert set(data) == SECTIONS
    assert data["board"] == {
        "part_id": str(part.id),
        "name": "motor_driver",
        "source": "kicad:motor_driver",
        "components": 16,
        "nets": 19,
    }
    assert data["why"] == "U1 is a STM32G431CBTx, a programmable chip."
    assert {row["net"] for row in data["pins"]} >= {"ISENSE", "ENC_A"}
    assert {row["role"] for row in data["expected"]} >= {"motor", "current_sense"}
    assert any(x["quantity"] == "current_a" for x in data["limits"])
    assert data["firmware_check"] is None
    assert data["hardware"] == {"state": "not_seen"}


async def test_a_stored_firmware_check_is_shown(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    stored = {
        "checked_at": "2026-11-22T10:00:00+00:00",
        "checked": 2,
        "mismatches": [],
        "unknown": 1,
    }
    part = await add_board_part(db, await seed_board(db, team), firmware_check=stored)

    data = (await client.get(_url(team, part.id), headers=alice_headers)).json()["data"]

    assert data["firmware_check"] == stored


async def test_sections_are_null_when_the_schematic_is_gone(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    seeded = await seed_board(db, team)
    part = await add_board_part(db, seeded)
    chip = await db.get(GraphEntity, seeded.mcu)
    assert chip is not None
    await db.delete(chip)
    await db.commit()

    data = (await client.get(_url(team, part.id), headers=alice_headers)).json()["data"]

    assert [data[k] for k in ("why", "pins", "expected", "limits")] == [None] * 4
    assert data["board"]["name"] == "motor_driver"


async def test_no_login_is_401_and_a_part_without_a_design_or_unknown_is_404(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    seeded = await seed_board(db, team)
    plain = GraphEntity(
        project_id=team.project_id,
        kind="part",
        domain=Domain.ELECTRICAL,
        origin="manual",
        name="servo",
        attrs={},
    )
    db.add(plain)
    await db.commit()

    assert (await client.get(_url(team, plain.id))).status_code == 401
    for missing in (plain.id, uuid.uuid4(), seeded.mcu):
        refused = await client.get(_url(team, missing), headers=alice_headers)
        assert refused.status_code == 404
        assert refused.json()["error"]["message"] == "No such board."


async def test_a_teammate_does_not_see_a_board_kept_out_of_the_graph(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    stamp = {"in_graph": False, "onboarded_by": str(team.alice_id)}
    part = await add_board_part(db, await seed_board(db, team), **stamp)

    theirs = await client.get(_url(team, part.id), headers=bob_headers)
    mine = await client.get(_url(team, part.id), headers=alice_headers)

    assert theirs.status_code == 404
    assert theirs.json()["error"]["message"] == "No such board."
    assert mine.status_code == 200


async def test_another_teams_member_cannot_read_the_board(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    alice = await me(client, alice_headers)
    await me(client, bob_headers)
    private = await create_team(client, alice_headers)
    project = await create_project(client, alice_headers, private["id"])
    mine = _Team(project["id"], private["id"], alice, {})
    part = await add_board_part(db, await seed_board(db, mine))

    assert (await client.get(_url(mine, part.id), headers=alice_headers)).status_code == 200
    outsider = await client.get(_url(mine, part.id), headers=bob_headers)

    assert outsider.status_code == 404  # Bob belongs to no team of that project
