"""SOLUSDEV-326 P7-T9: `GET .../hardware/guided/{confirmation_id}/status` (docs/api/hardware.md).

The caller's own `hardware.guided_step` row in this project, else 404; `{line, ok, done, total}`
while its operation runs and the row is the current step, else null. Memory only: no bus call.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from conftest import BOB, add_member, me
from httpx import AsyncClient
from solus_api.hardware.guided import OPERATIONS, GuidedOperation
from solus_api.models import utcnow
from sqlalchemy.ext.asyncio import AsyncSession
from test_sol import _create_conversation, _project
from test_sol_cards import CARD, _parked_card

STEP = "hardware.guided_step"
LINE = {"line": "1 of 2 motors answer.", "ok": False, "done": 1, "total": 2}


class _NoBus:
    """Any bus call fails the test."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the status route touched the bus: {name}")


def _url(project: str, row: uuid.UUID) -> str:
    return f"/api/v1/projects/{project}/hardware/guided/{row}/status"


@pytest.fixture(autouse=True)
def _clean_operations() -> Iterator[None]:
    OPERATIONS._ops.clear()  # noqa: SLF001
    yield
    OPERATIONS._ops.clear()  # noqa: SLF001


def _start_op(
    project: str,
    user: uuid.UUID,
    row: uuid.UUID,
    *,
    step: int = 0,
    current: int = 0,
    status: dict[str, Any] | None = LINE,
) -> GuidedOperation:
    op = GuidedOperation(
        plan=None,  # type: ignore[arg-type]
        handle=_NoBus(),
        project_id=project,
        user_id=user,
        conversation_id="c",
        device_ref="dev",
        callbacks=None,  # type: ignore[arg-type]
        approved_at=utcnow(),
        current=current,
        status=status,
    )
    op.row = (step, str(row), utcnow() + timedelta(minutes=30))
    OPERATIONS._ops[op.id] = op  # noqa: SLF001
    return op


async def _step_row(
    client: AsyncClient, headers: dict[str, str], db: AsyncSession
) -> tuple[str, uuid.UUID, uuid.UUID]:
    _, project = await _project(client, headers)
    conversation = await _create_conversation(client, headers, project["id"])
    row = await _parked_card(db, conversation["id"], tool=STEP, card=CARD)
    return project["id"], row, uuid.UUID((await me(client, headers))["id"])


async def test_the_owner_sees_the_live_line(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    project, row, alice = await _step_row(client, alice_headers, db)
    _start_op(project, alice, row)

    response = await client.get(_url(project, row), headers=alice_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"data": LINE}


async def test_a_step_with_no_line_yet_is_null(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    project, row, alice = await _step_row(client, alice_headers, db)
    _start_op(project, alice, row, status=None)

    response = await client.get(_url(project, row), headers=alice_headers)

    assert response.json() == {"data": None}


async def test_null_when_no_operation_runs_or_the_row_is_not_the_current_step(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    project, row, alice = await _step_row(client, alice_headers, db)
    assert (await client.get(_url(project, row), headers=alice_headers)).json() == {"data": None}

    op = _start_op(project, alice, row, step=0, current=1)
    assert (await client.get(_url(project, row), headers=alice_headers)).json() == {"data": None}

    OPERATIONS._ops.pop(op.id)  # noqa: SLF001 — ended
    assert (await client.get(_url(project, row), headers=alice_headers)).json() == {"data": None}


async def test_another_member_and_another_team_get_404(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team, project = await _project(client, alice_headers)
    conversation = await _create_conversation(client, alice_headers, project["id"])
    row = await _parked_card(db, conversation["id"], tool=STEP, card=CARD)
    alice = uuid.UUID((await me(client, alice_headers))["id"])
    _start_op(project["id"], alice, row)

    _, bobs = await _project(client, bob_headers)
    elsewhere = await client.get(_url(bobs["id"], row), headers=bob_headers)
    await add_member(client, alice_headers, bob_headers, BOB, team["id"])
    teammate = await client.get(_url(project["id"], row), headers=bob_headers)

    assert teammate.status_code == 404 and elsewhere.status_code == 404


async def test_anything_but_a_step_row_is_404(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    _, project = await _project(client, alice_headers)
    conversation = await _create_conversation(client, alice_headers, project["id"])
    other_tool = await _parked_card(db, conversation["id"])

    assert (
        await client.get(_url(project["id"], other_tool), headers=alice_headers)
    ).status_code == 404
    assert (
        await client.get(_url(project["id"], uuid.uuid4()), headers=alice_headers)
    ).status_code == 404
