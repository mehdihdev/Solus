"""SOLUSDEV-326 P7 gap: a Stop press after a torque-off write tells the person the arm is limp.

`on_declined` reports what it ended (steps that wrote, whether torque went off). The decided step
row's summary and the decision turn both carry the line; no torque-off write, no line.
"""
# ruff: noqa: F401, F811 — the rigs' fixtures are imported into this namespace for pytest to find

from __future__ import annotations

from typing import Any

from hardware_host_rig import hc_identity, hc_room
from solus_api.agent.tools.hardware_guided_step import GuidedStepTool
from solus_api.agent.tools.shapes import ToolError, ToolErrorCode, ToolResult
from solus_api.hardware.guided import LIMP_LINE
from solus_api.models import ToolConfirmation
from solus_api.routers.sol_confirmations import _decision_summary
from sqlalchemy import select
from test_hardware_cards import _factory
from test_hardware_guided_card import (  # noqa: F401
    GLocal,
    _no_operations,
    calibration_steps,
    glocal,
    guided_tools,
    id_steps,
    started,
)
from test_hardware_guided_step import press, the_pending, value_of
from test_ssh_hosts import World

STEP = "hardware.guided_step"
REJECTED = ToolResult.failure(
    "c",
    ToolError(
        code=ToolErrorCode.UNAUTHORIZED, message="You rejected this action.", retryable=False
    ),
)


async def _stop(engine: Any, w: World) -> tuple[Any, str]:
    pending = await the_pending(engine)
    note = await GuidedStepTool(_factory(engine), w.project.id, w.owner.id).on_declined(
        pending.args
    )
    async with _factory(engine)() as session:
        row = await session.scalar(
            select(ToolConfirmation).where(ToolConfirmation.id == pending.id)
        )
    assert row is not None
    return note, row.summary


async def test_a_stop_after_torque_off_says_the_arm_is_limp(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    glocal.handle.responders = [1, 2, 3, 4, 5, 6]
    tools, _, _ = await started(engine, hc_room, glocal, calibration_steps())
    value_of(await press(engine, tools, hc_room))  # a check
    value_of(await press(engine, tools, hc_room))  # torque off
    note, summary = await _stop(engine, hc_room)
    assert note == {"wrote_steps": 1, "limp": True}
    assert summary.endswith(LIMP_LINE)
    assert _decision_summary("reject", REJECTED, STEP, note) == (
        f"stopped by you after 1 steps that wrote to the motors. {LIMP_LINE}"
    )


async def test_a_stop_before_any_write_says_nothing_about_limp(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    await started(engine, hc_room, glocal, id_steps())
    note, summary = await _stop(engine, hc_room)
    assert note == {"wrote_steps": 0, "limp": False}
    assert LIMP_LINE not in summary
    assert "limp" not in _decision_summary("reject", REJECTED, STEP, note)


def test_a_stop_summary_names_the_steps_that_wrote_and_never_says_nothing_applied() -> None:
    three = {"wrote_steps": 3, "limp": False}
    assert _decision_summary("reject", REJECTED, STEP, three) == (
        "stopped by you after 3 steps that wrote to the motors"
    )
    none = {"wrote_steps": 0, "limp": False}
    assert _decision_summary("reject", REJECTED, STEP, none) == (
        "stopped by you before any step wrote to the motors"
    )
    assert _decision_summary("reject", REJECTED, STEP, None) == "guided steps stopped by you"
    other = _decision_summary("reject", REJECTED, "code.exec")
    assert other == "rejected by you; nothing was applied"
