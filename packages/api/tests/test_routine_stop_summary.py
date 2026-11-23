"""SOLUSDEV-326 P8-T10: what the decide route says about a routine Stop, and the confirmation id it
binds for the approve path (the card's recorded `RoutineRecord.confirmation_id`)."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient
from solus_api.agent.tools.hardware_bus_names import DECIDING_CONFIRMATION, RUN_ROUTINE
from solus_api.agent.tools.shapes import ToolError, ToolErrorCode, ToolResult
from solus_api.models import ConfirmationStatus
from solus_api.routers import sol_confirmations
from solus_api.routers.sol_confirmations import _decision_summary
from sqlalchemy.ext.asyncio import AsyncSession
from test_sol_resume import _seed, _setup

RUNNING = "hardware.routine_running"
REFUSED = ToolResult.failure("c", ToolError(code=ToolErrorCode.INVALID_ARGS, message="no"))


def test_a_routine_stop_says_the_arm_holds_and_never_that_nothing_was_applied() -> None:
    words = _decision_summary("reject", REFUSED, RUNNING)
    assert "stopped by you" in words
    assert "holds where it is" in words
    assert "nothing was applied" not in words


def test_any_other_reject_is_unchanged() -> None:
    assert (
        _decision_summary("reject", REFUSED, RUN_ROUTINE) == "rejected by you; nothing was applied"
    )


async def test_the_approve_path_binds_the_approved_rows_id(
    client: AsyncClient,
    alice_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, convo = await _setup(client, alice_headers)
    row = await _seed(
        db,
        project_id=project,
        conversation_id=convo,
        tool=RUN_ROUTINE,
        status=ConfirmationStatus.PENDING,
        with_decision_turn=False,
    )
    seen: list[str | None] = []

    async def deciding(*args: Any, **kwargs: Any) -> ToolResult:
        seen.append(DECIDING_CONFIRMATION.get())
        return ToolResult.success("c", {})

    monkeypatch.setattr(sol_confirmations, "decide_confirmation", deciding)

    response = await client.post(
        f"/api/v1/projects/{project}/sol/confirmations/{row}",
        headers=alice_headers,
        json={"decision": "approve"},
    )

    assert response.status_code == 200, response.text
    assert seen == [str(row)]
    assert DECIDING_CONFIRMATION.get() is None  # never leaks past the decision
