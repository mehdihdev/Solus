"""SOLUSDEV-326 P7-T9: the decide route's gate surfaces for a guided step (ADR-043 point 4).

A reject is never frequency-capped (it runs no tool; Stop must always land); an approve still is.
A rejected row's tool may say what its decline means (`on_declined`): best effort, logged, never
changing the decision, never run on an approve.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import pytest
from conftest import me
from httpx import AsyncClient
from solus_api.agent.confirmations import CONFIRMATION_TTL
from solus_api.hardware.guided import LIMP_LINE
from solus_api.models import (
    ConfirmationStatus,
    Conversation,
    ConversationTurn,
    Project,
    ToolConfirmation,
    utcnow,
)
from solus_api.orchestration.gates import FrequencyCapExceededError
from solus_api.routers import sol_confirmations
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_sol import _project

STEP = "hardware.guided_step"


class _Declinable:
    def __init__(self, *, fails: bool = False) -> None:
        self.fails = fails
        self.seen: list[dict[str, Any]] = []

    async def on_declined(self, args: Any) -> dict[str, Any]:
        self.seen.append(dict(args))
        if self.fails:
            raise RuntimeError("boom")
        return {"wrote_steps": 2, "limp": True}


@pytest.fixture
def at_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    async def capped(*_a: Any, **_k: Any) -> None:
        raise FrequencyCapExceededError(30)

    monkeypatch.setattr(sol_confirmations, "check_frequency_cap", capped)


def _tool(monkeypatch: pytest.MonkeyPatch, tool: _Declinable) -> None:
    monkeypatch.setattr(sol_confirmations, "registered_tool", lambda _r, _n: tool)


async def _parked(db: AsyncSession, project: str, user: uuid.UUID) -> uuid.UUID:
    row_project = await db.get(Project, uuid.UUID(project))
    assert row_project is not None
    row = ToolConfirmation(
        project_id=row_project.id,
        team_id=row_project.team_id,
        user_id=user,
        tool=STEP,
        args={"operation_id": "op1", "step": 0},
        summary="A step",
        expires_at=utcnow() + CONFIRMATION_TTL,
    )
    db.add(row)
    await db.commit()
    return row.id


async def _decide(
    client: AsyncClient, project: str, row: uuid.UUID, headers: dict[str, str], decision: str
) -> Any:
    return await client.post(
        f"/api/v1/projects/{project}/sol/confirmations/{row}",
        headers=headers,
        json={"decision": decision},
    )


async def _setup(client: AsyncClient, headers: dict[str, str]) -> tuple[str, uuid.UUID]:
    _, project = await _project(client, headers)
    return project["id"], uuid.UUID((await me(client, headers))["id"])


async def _status(db: AsyncSession, row: uuid.UUID) -> ConfirmationStatus:
    db.expire_all()
    found = await db.get(ToolConfirmation, row)
    assert found is not None
    return found.status


async def test_a_reject_at_the_cap_succeeds_and_declines_once(
    client: AsyncClient,
    alice_headers: dict[str, str],
    db: AsyncSession,
    at_the_cap: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, alice = await _setup(client, alice_headers)
    tool = _Declinable()
    _tool(monkeypatch, tool)
    row = await _parked(db, project, alice)

    response = await _decide(client, project, row, alice_headers, "reject")

    assert response.status_code == 200, response.text
    assert await _status(db, row) is ConfirmationStatus.REJECTED
    assert tool.seen == [{"operation_id": "op1", "step": 0}]


async def test_an_approve_at_the_cap_is_429_and_declines_nothing(
    client: AsyncClient,
    alice_headers: dict[str, str],
    db: AsyncSession,
    at_the_cap: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, alice = await _setup(client, alice_headers)
    tool = _Declinable()
    _tool(monkeypatch, tool)
    row = await _parked(db, project, alice)

    response = await _decide(client, project, row, alice_headers, "approve")

    assert response.status_code == 429
    assert await _status(db, row) is ConfirmationStatus.PENDING
    assert tool.seen == []


async def test_a_raising_hook_leaves_the_decision_and_is_logged(
    client: AsyncClient,
    alice_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    project, alice = await _setup(client, alice_headers)
    _tool(monkeypatch, _Declinable(fails=True))
    row = await _parked(db, project, alice)

    with caplog.at_level(logging.INFO):
        response = await _decide(client, project, row, alice_headers, "reject")

    assert response.status_code == 200, response.text
    assert await _status(db, row) is ConfirmationStatus.REJECTED
    assert "RuntimeError" in caplog.text and str(row) in caplog.text


async def test_the_hook_never_runs_on_an_approve_or_a_second_reject(
    client: AsyncClient,
    alice_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, alice = await _setup(client, alice_headers)
    tool = _Declinable()
    _tool(monkeypatch, tool)
    approved = await _parked(db, project, alice)
    await _decide(client, project, approved, alice_headers, "approve")
    assert tool.seen == []

    rejected = await _parked(db, project, alice)
    await _decide(client, project, rejected, alice_headers, "reject")
    await _decide(client, project, rejected, alice_headers, "reject")
    assert len(tool.seen) == 1


async def test_a_tool_without_the_hook_still_rejects(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    project, alice = await _setup(client, alice_headers)
    row = await _parked(db, project, alice)

    response = await _decide(client, project, row, alice_headers, "reject")

    assert response.status_code == 200 and await _status(db, row) is ConfirmationStatus.REJECTED


async def test_a_stop_turn_names_the_writes_and_the_limp_arm(
    client: AsyncClient,
    alice_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, alice = await _setup(client, alice_headers)
    _tool(monkeypatch, _Declinable())
    row = await _parked(db, project, alice)
    found = await db.get(ToolConfirmation, row)
    assert found is not None
    conversation = Conversation(
        project_id=found.project_id, team_id=found.team_id, created_by=alice
    )
    db.add(conversation)
    await db.commit()
    found.conversation_id = conversation.id
    await db.commit()

    response = await _decide(client, project, row, alice_headers, "reject")

    assert response.status_code == 200, response.text
    turns = list(await db.scalars(select(ConversationTurn.content)))
    assert turns == [
        f"{STEP} \u2192 stopped by you after 2 steps that wrote to the motors. {LIMP_LINE}"
    ]
