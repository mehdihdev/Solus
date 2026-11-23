"""SOLUSDEV-326 P8-T7: the guided status route also answers the caller's own
`hardware.routine_running` row, from `ROUTINES.status` (memory only), else 404 as before.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from conftest import BOB, add_member, me
from guided_rig import FakeClock
from httpx import AsyncClient
from routine_rig import FakeCallbacks, FakeRoutineHandle
from solus_api.hardware.routines import ROUTINES, RoutineOperation
from sqlalchemy.ext.asyncio import AsyncSession
from test_sol import _create_conversation, _project
from test_sol_cards import CARD, _parked_card

ROUTINE_ROW = "hardware.routine_running"


@pytest.fixture(autouse=True)
def _no_routines_left() -> Iterator[None]:
    ROUTINES._ops.clear()  # noqa: SLF001
    yield
    ROUTINES._ops.clear()  # noqa: SLF001


def _url(project: str, row: uuid.UUID) -> str:
    return f"/api/v1/projects/{project}/hardware/guided/{row}/status"


def _running(project: str, user: uuid.UUID, row: uuid.UUID) -> RoutineOperation:
    clock = FakeClock()
    op = RoutineOperation(
        FakeRoutineHandle(), {"duration_s": 4.0}, project, user, "c", "r", "dev", "run",
        FakeCallbacks(clock), clock(), 4.0,
    )  # fmt: skip
    op.row = (str(row), clock() + timedelta(minutes=30))
    op.status = {"line": "Moving: 1.0 s of 4.0 s", "ok": False, "done": 10, "total": 40}
    ROUTINES._ops[op.id] = op  # noqa: SLF001
    return op


async def _routine_row(
    client: AsyncClient, headers: dict[str, str], db: AsyncSession
) -> tuple[str, uuid.UUID, uuid.UUID]:
    _, project = await _project(client, headers)
    conversation = await _create_conversation(client, headers, project["id"])
    row = await _parked_card(db, conversation["id"], tool=ROUTINE_ROW, card=CARD)
    return project["id"], row, uuid.UUID((await me(client, headers))["id"])


async def test_the_owner_sees_the_routine_line(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    project, row, alice = await _routine_row(client, alice_headers, db)
    op = _running(project, alice, row)

    response = await client.get(_url(project, row), headers=alice_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"data": {**op.status, "robot_id": str(op.robot_id)}}


async def test_null_once_the_routine_is_gone(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    project, row, alice = await _routine_row(client, alice_headers, db)
    assert (await client.get(_url(project, row), headers=alice_headers)).json() == {"data": None}

    op = _running(project, alice, row)
    ROUTINES._ops.pop(op.id)  # noqa: SLF001 — ended
    assert (await client.get(_url(project, row), headers=alice_headers)).json() == {"data": None}


async def test_another_member_and_another_team_get_404(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team, project = await _project(client, alice_headers)
    conversation = await _create_conversation(client, alice_headers, project["id"])
    row = await _parked_card(db, conversation["id"], tool=ROUTINE_ROW, card=CARD)
    alice = uuid.UUID((await me(client, alice_headers))["id"])
    _running(project["id"], alice, row)

    _, bobs = await _project(client, bob_headers)
    elsewhere = await client.get(_url(bobs["id"], row), headers=bob_headers)
    await add_member(client, alice_headers, bob_headers, BOB, team["id"])
    teammate = await client.get(_url(project["id"], row), headers=bob_headers)

    assert teammate.status_code == 404 and elsewhere.status_code == 404


async def test_other_rows_are_still_404(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    _, project = await _project(client, alice_headers)
    conversation = await _create_conversation(client, alice_headers, project["id"])
    other: Any = await _parked_card(db, conversation["id"])

    for row in (other, uuid.uuid4()):
        response = await client.get(_url(project["id"], row), headers=alice_headers)
        assert response.status_code == 404
