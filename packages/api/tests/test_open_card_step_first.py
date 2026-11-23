"""SOLUSDEV-326 P7-T9: a running guided step shows first, in the slot and in SOL's turn card."""

from __future__ import annotations

import uuid
from datetime import timedelta

from conftest import me
from httpx import AsyncClient
from solus_api.agent.project_card import _open_card_text
from sqlalchemy.ext.asyncio import AsyncSession
from test_sol import _create_conversation, _project
from test_sol_cards import CARD, _open, _parked_card


async def test_a_newer_step_shows_before_an_older_offer(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    _, project = await _project(client, alice_headers)
    conversation = await _create_conversation(client, alice_headers, project["id"])
    await _parked_card(db, conversation["id"], age=timedelta(minutes=10))
    step = await _parked_card(
        db,
        conversation["id"],
        tool="hardware.guided_step",
        card={**CARD, "title": "Step 2"},
        age=timedelta(minutes=1),
    )

    shown = await _open(client, project["id"], alice_headers)
    alice = uuid.UUID((await me(client, alice_headers))["id"])
    told = await _open_card_text(db, uuid.UUID(project["id"]), alice)

    assert shown["card"]["confirmation_id"] == str(step) and shown["queued"] == 1
    assert told == "Step 2 (hardware.guided_step, offer); 1 more waiting"


async def test_without_a_step_the_oldest_still_shows_first(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    _, project = await _project(client, alice_headers)
    conversation = await _create_conversation(client, alice_headers, project["id"])
    older = await _parked_card(db, conversation["id"], age=timedelta(minutes=10))
    await _parked_card(db, conversation["id"], age=timedelta(minutes=1))

    shown = await _open(client, project["id"], alice_headers)

    assert shown["card"]["confirmation_id"] == str(older)
