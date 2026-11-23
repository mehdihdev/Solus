"""SOLUSDEV-326 P8-T7: a pending running-routine row leads the slot, before a guided step."""

from __future__ import annotations

from datetime import timedelta

from httpx import AsyncClient
from solus_api.models import ConfirmationStatus
from sqlalchemy.ext.asyncio import AsyncSession
from test_sol import _create_conversation, _project
from test_sol_cards import CARD, _open, _parked_card


async def test_a_running_routine_shows_before_a_guided_step_and_an_older_offer(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    _, project = await _project(client, alice_headers)
    conversation = await _create_conversation(client, alice_headers, project["id"])
    await _parked_card(db, conversation["id"], age=timedelta(minutes=10))
    await _parked_card(
        db, conversation["id"], tool="hardware.guided_step", age=timedelta(minutes=5)
    )
    running = await _parked_card(
        db,
        conversation["id"],
        tool="hardware.routine_running",
        card={**CARD, "title": "Moving shoulder_pan"},
        age=timedelta(minutes=1),
    )

    shown = await _open(client, project["id"], alice_headers)

    assert shown["card"]["confirmation_id"] == str(running) and shown["queued"] == 2


async def test_a_decided_routine_row_no_longer_leads(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    _, project = await _project(client, alice_headers)
    conversation = await _create_conversation(client, alice_headers, project["id"])
    older = await _parked_card(db, conversation["id"], age=timedelta(minutes=10))
    await _parked_card(
        db,
        conversation["id"],
        tool="hardware.routine_running",
        status=ConfirmationStatus.EXPIRED,
    )

    shown = await _open(client, project["id"], alice_headers)

    assert shown["card"]["confirmation_id"] == str(older)
