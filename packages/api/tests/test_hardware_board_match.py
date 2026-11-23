"""SOLUSDEV-326 P9-T6 — the board match on an inspection: a device whose USB family is a
programmable-chip family, against the board designs the member may see in the project."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from conftest import create_project, create_team
from httpx import AsyncClient
from solus_api.agent.tools.hardware_onboarding import INSPECT_DEVICE
from solus_api.graph import kinds
from solus_api.hardware.inspections import INSPECTIONS, Inspection, inspect_device
from solus_api.hardware.plug_in import inspect_arrival
from solus_api.models import DataEvent, Domain, GraphEntity, User
from solus_api.orchestration import gateway
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_boards import add_board_part, seed_board
from test_hardware_detect import DEVICE_REF, _wire_device, _wire_proposal
from test_hardware_onboarding import _factory, _Local, _tools, _value
from test_hardware_onboarding import private_home as private_home
from test_in_graph import _Team, _team

FAMILY_WORDING = "An STM32 board is plugged in, and this design uses one."


@pytest.fixture(autouse=True)
def fresh_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(INSPECTIONS, "_entries", type(INSPECTIONS._entries)())


@pytest.fixture(autouse=True)
def no_model(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    for name in ("stream", "complete", "computer_use"):
        monkeypatch.setattr(gateway, name, lambda *a, _n=name, **k: calls.append(_n))
    return calls


def _runner_hearing(headline: str = "an STM32", *, devices: int = 1) -> _Local:
    runner = _Local()
    runner.proposal = {**_wire_proposal(), "headline": headline}
    runner.devices = [
        {**_wire_device(), "headline": headline, "device_ref": f"usb:D{i}"} for i in range(devices)
    ]
    runner.devices[0] = {**runner.devices[0], "device_ref": DEVICE_REF}
    return runner


async def _inspected(
    db: AsyncSession, team: _Team, runner: _Local, user: uuid.UUID | None = None
) -> Inspection:
    found = await inspect_device(
        db,
        runner,
        project_id=team.project_id,
        user_id=user or team.alice_id,
        device_ref=DEVICE_REF,
    )
    await db.commit()
    return found


async def test_one_board_design_is_a_match_with_its_part_and_family_wording(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    await db.execute(update(User).values(data_collection_consent=True))
    await db.commit()
    seeded = await seed_board(db, team)
    part = await add_board_part(db, seeded)

    found = await _inspected(db, team, _runner_hearing())

    assert found.board_match == {
        "component_id": str(seeded.mcu),
        "part_id": str(part.id),
        "family": "an STM32",
    }
    assert found.proposal.headline == FAMILY_WORDING
    events = list(
        await db.scalars(select(DataEvent).where(DataEvent.event_type == "hardware.board_matched"))
    )
    assert [e.payload for e in events] == [{"candidate_count": 1, "matched": True}]


async def test_a_chip_with_no_board_yet_is_a_component_match(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    seeded = await seed_board(db, team)

    found = await _inspected(db, team, _runner_hearing())

    assert found.board_match == {
        "component_id": str(seeded.mcu),
        "part_id": None,
        "family": "an STM32",
    }


async def test_two_designs_say_so_and_match_none(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    await seed_board(db, team)
    await seed_board(db, team)

    found = await _inspected(db, team, _runner_hearing())

    assert found.board_match is None and found.board_candidates == 2
    assert found.proposal.headline == "an STM32"


async def test_two_identical_devices_match_none(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    await seed_board(db, team)

    found = await _inspected(db, team, _runner_hearing(devices=2))

    assert found.board_match is None and found.board_candidates == 2


async def test_a_hidden_board_never_matches_a_teammate(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    await seed_board(db, team, hidden=True)

    theirs = await _inspected(db, team, _runner_hearing(), uuid.UUID(team.bob["id"]))
    mine = await _inspected(db, team, _runner_hearing())

    assert (theirs.board_match, theirs.board_candidates) == (None, 0)
    assert mine.board_match is not None


async def test_another_teams_design_never_matches(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    other = await create_team(client, bob_headers)
    project = await create_project(client, bob_headers, other["id"])
    await seed_board(db, _Team(project["id"], other["id"], team.alice, team.bob))

    found = await _inspected(db, team, _runner_hearing())

    assert (found.board_match, found.board_candidates) == (None, 0)


async def test_an_arduino_never_matches_an_stm32_board(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    await seed_board(db, team)

    for headline in ("an Arduino", "Arduino Uno R3", "an ESP32"):
        found = await _inspected(db, team, _runner_hearing(headline))
        assert (found.board_match, found.proposal.headline) == (None, headline)


async def test_the_plug_in_inspection_and_the_tool_carry_it_with_no_model_call(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    app: Any,
    no_model: list[str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    seeded = await seed_board(db, team)
    runner = _runner_hearing()

    await inspect_arrival(
        _factory(app.state.engine),
        runner,
        project_id=team.project_id,
        user_id=team.alice_id,
        device_ref=DEVICE_REF,
    )
    kept = INSPECTIONS.latest(team.project_id, team.alice_id, DEVICE_REF)
    assert kept is not None and kept.board_match is not None
    assert kept.board_match["component_id"] == str(seeded.mcu)

    tools = _tools(app.state.engine, team.project_id, team.alice_id, runner)
    value = await _value(tools, INSPECT_DEVICE, {"device_ref": DEVICE_REF})
    assert value["board_match"]["component_id"] == str(seeded.mcu)
    assert value["headline"] == FAMILY_WORDING
    assert no_model == []


async def test_rows_the_family_filter_rejects_never_crowd_out_real_designs(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    db.add_all(
        GraphEntity(
            project_id=team.project_id,
            kind=kinds.COMPONENT,
            domain=Domain.ELECTRICAL,
            origin="connector",
            name=f"A{i:02d}",
            attrs={"libsource": "MCU_Other:STM32_compat", "value": "x"},
        )
        for i in range(50)
    )
    await db.commit()
    await seed_board(db, team)
    await seed_board(db, team)

    found = await _inspected(db, team, _runner_hearing())

    assert found.board_match is None and found.board_candidates == 2
