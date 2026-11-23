"""SOLUSDEV-326 P7 fix C (ADR-043 point d): Stop is never rate-limited.

A reject of a PENDING guided step lands with the shared write bucket exhausted; an approve does
not; repeated rejects of a finished row are capped and grow no history; the middleware reads only
a small body on exactly the decide path and hands it on intact.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from conftest import TEST_AUDIENCE, TEST_DATABASE_URL, TEST_JWT_SECRET
from httpx import AsyncClient
from solus_api.core.config import Settings
from solus_api.models import (
    ConfirmationStatus,
    Conversation,
    ConversationTurn,
    Project,
    ToolConfirmation,
)
from solus_api.orchestration.gates import FrequencyCapExceededError
from solus_api.routers import sol_confirmations
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from test_guided_gate_surfaces import _decide, _Declinable, _parked, _setup, _status, _tool

WRITES = 14
DECIDE = "/api/v1/projects/{}/sol/confirmations/{}"


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        supabase_jwt_secret=TEST_JWT_SECRET,
        supabase_jwt_audience=TEST_AUDIENCE,
        database_url=TEST_DATABASE_URL,
        rate_limit_per_minute=100_000,
        write_rate_limit_per_minute=WRITES,
        sync_inline=True,
        public_api_base_url="http://testserver",
    )


async def _exhaust_writes(client: AsyncClient, headers: dict[str, str]) -> None:
    for _ in range(WRITES + 2):
        if (
            await client.post("/api/v1/teams", headers=headers, json={"name": "x"})
        ).status_code == 429:
            return
    raise AssertionError("write bucket never filled")


async def _with_conversation(db: AsyncSession, project: str, row: uuid.UUID) -> uuid.UUID:
    found = await db.get(Project, uuid.UUID(project))
    confirmation = await db.get(ToolConfirmation, row)
    assert found is not None and confirmation is not None
    conversation = Conversation(
        project_id=found.id, team_id=found.team_id, created_by=confirmation.user_id
    )
    db.add(conversation)
    await db.flush()
    confirmation.conversation_id = conversation.id
    await db.commit()
    return conversation.id


async def _turns(db: AsyncSession, conversation: uuid.UUID) -> int:
    return int(
        await db.scalar(
            select(func.count())
            .select_from(ConversationTurn)
            .where(ConversationTurn.conversation_id == conversation)
        )
        or 0
    )


async def test_a_pending_reject_lands_with_the_write_bucket_exhausted(
    client: AsyncClient,
    alice_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, alice = await _setup(client, alice_headers)
    _tool(monkeypatch, _Declinable())
    row = await _parked(db, project, alice)
    await _exhaust_writes(client, alice_headers)

    response = await _decide(client, project, row, alice_headers, "reject")

    assert response.status_code == 200, response.text
    assert await _status(db, row) is ConfirmationStatus.REJECTED


async def test_an_approve_with_the_write_bucket_exhausted_is_429(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    project, alice = await _setup(client, alice_headers)
    row = await _parked(db, project, alice)
    await _exhaust_writes(client, alice_headers)

    response = await _decide(client, project, row, alice_headers, "approve")

    assert response.status_code == 429
    assert await _status(db, row) is ConfirmationStatus.PENDING


async def test_repeated_rejects_of_a_finished_row_are_capped_and_add_no_turns(
    client: AsyncClient,
    alice_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, alice = await _setup(client, alice_headers)
    _tool(monkeypatch, _Declinable())
    row = await _parked(db, project, alice)
    conversation = await _with_conversation(db, project, row)
    assert (await _decide(client, project, row, alice_headers, "reject")).status_code == 200
    assert await _turns(db, conversation) == 1

    async def capped(*_a: Any, **_k: Any) -> None:
        raise FrequencyCapExceededError(30)

    monkeypatch.setattr(sol_confirmations, "check_frequency_cap", capped)
    again = await _decide(client, project, row, alice_headers, "reject")

    assert again.status_code == 429
    assert await _turns(db, conversation) == 1


async def test_a_finished_rows_reject_that_passes_the_cap_still_adds_no_turn(
    client: AsyncClient,
    alice_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, alice = await _setup(client, alice_headers)
    _tool(monkeypatch, _Declinable())
    row = await _parked(db, project, alice)
    conversation = await _with_conversation(db, project, row)
    for _ in range(3):
        assert (await _decide(client, project, row, alice_headers, "reject")).status_code == 200
    assert await _turns(db, conversation) == 1


async def test_only_a_small_decide_body_on_the_exact_path_is_exempt(
    client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    await _exhaust_writes(client, alice_headers)
    rid = uuid.uuid4()
    url = DECIDE.format(rid, rid)
    padded = {"decision": "reject", "pad": "x" * 4096}
    assert (await client.post(url, headers=alice_headers, json=padded)).status_code == 429
    junk = await client.post(url, headers=alice_headers, content=b"{nope")
    assert junk.status_code == 429
    elsewhere = await client.post(
        "/api/v1/teams", headers=alice_headers, json={"decision": "reject"}
    )
    assert elsewhere.status_code == 429
