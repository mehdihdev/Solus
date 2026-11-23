"""SOLUSDEV-326 P7-T8: `hardware.guided_step`, the server-driven card of one step
(agent/tools/hardware_guided_step.py). The bus is a fake (tests/guided_rig.py); the runtime, the
rows, the confirmations flow and the conversation are real.
"""
# ruff: noqa: F401, F811 — the rigs' fixtures are imported into this namespace for pytest to find

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from guided_rig import NAMES, bus_uncertain
from hardware_host_rig import _hc_logged, hc_identity, hc_room
from solus_api.agent.confirmations import decide_confirmation
from solus_api.agent.tools.hardware_guided_step import (
    GuidedStepTool,
    expire_orphaned_steps,
    step_rows,
)
from solus_api.agent.tools.shapes import ToolCall, ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.contracts.action_gate import Card
from solus_api.hardware.guided import LIMP_LINE, MISMATCH_WORDS, OPERATIONS, OVER_WORDS
from solus_api.models import (
    ConfirmationStatus,
    Conversation,
    ConversationTurn,
    SolMode,
    ToolConfirmation,
    TurnRole,
    User,
    utcnow,
)
from sqlalchemy import select, update
from test_hardware_cards import _approve, _factory
from test_hardware_guided_card import (  # noqa: F401
    GLocal,
    _no_operations,
    calibration_steps,
    glocal,
    guided_tools,
    id_steps,
    plain_steps,
    started,
)
from test_ssh_hosts import World

STEP = "hardware.guided_step"


def _waiting(row: ToolConfirmation) -> Any:
    return SimpleNamespace(confirmation_id=row.id)


async def rows_of(engine: Any, status: ConfirmationStatus | None = None) -> list[ToolConfirmation]:
    async with _factory(engine)() as session:
        query = select(ToolConfirmation).where(ToolConfirmation.tool == STEP)
        if status is not None:
            query = query.where(ToolConfirmation.status == status)
        return list(await session.scalars(query.order_by(ToolConfirmation.created_at)))


async def the_pending(engine: Any) -> ToolConfirmation:
    (row,) = await rows_of(engine, ConfirmationStatus.PENDING)
    return row


async def press(engine: Any, tools: Any, w: World, user: User | None = None) -> Any:
    """Approve the one pending step row through the confirmation flow."""
    row = await the_pending(engine)
    return await _approve(engine, tools, _waiting(row), w.project.id, (user or w.owner).id)


def value_of(result: Any) -> dict[str, Any]:
    assert result.ok, result.error
    value: dict[str, Any] = result.value
    return value


def message_of(result: Any) -> str:
    assert not result.ok and result.error is not None
    return str(result.error.message)


# --- parking -----------------------------------------------------------------------------------


async def test_step_rows_park_one_at_a_time_each_the_callers(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    tools, op_id, conversation = await started(engine, hc_room, glocal, id_steps())
    row = await the_pending(engine)
    assert (row.user_id, row.conversation_id, row.status) == (
        hc_room.owner.id,
        conversation.id,
        ConfirmationStatus.PENDING,
    )
    assert row.args == {"operation_id": op_id, "step": 0} and row.summary == "Set gripper"
    assert [r["label"] for r in row.preview] == ["Step 1 of 6", "Solus checks", "Solus says"]
    assert row.preview[2]["after"] == "Writes ID 6 to this motor's memory."
    assert 29 * 60 < (row.expires_at - utcnow()).total_seconds() <= 30 * 60
    value_of(await press(engine, tools, hc_room))
    assert (await the_pending(engine)).args["step"] == 1
    assert len(await rows_of(engine)) == 2
    assert [r.status for r in await rows_of(engine)] == [
        ConfirmationStatus.APPROVED,
        ConfirmationStatus.PENDING,
    ]


async def test_a_plain_step_card_is_sols_words_and_the_plans_labels(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    glocal.handle.responders = [1, 2, 3, 4, 5, 6]
    await started(engine, hc_room, glocal, calibration_steps())
    card = Card.model_validate((await the_pending(engine)).card)
    assert (card.kind, card.title, card.body) == (
        "step",
        "Check the wiring",
        "All six are plugged in.",
    )
    assert (card.primary, card.secondary, card.receipt, card.resumes) == (
        "Looks right",
        "Stop",
        "",
        True,
    )
    assert card.more  # a Guide user


async def test_a_write_step_card_shows_the_solus_line_and_label_and_always_stops(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    glocal.handle.responders = [1, 2, 3, 4, 5, 6]
    tools, _, _ = await started(engine, hc_room, glocal, calibration_steps())
    value_of(await press(engine, tools, hc_room))
    card = Card.model_validate((await the_pending(engine)).card)
    assert card.body == (
        "Hold the arm up. Turns torque off on 6 motors: the arm goes limp and can fall; hold it."
    )
    assert (card.primary, card.secondary) == ("Turn torque off", "Stop")


async def test_the_plans_alternative_is_the_second_button(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    await started(engine, hc_room, glocal, plain_steps(alternative="Skip it"))
    assert ((await the_pending(engine)).card or {})["secondary"] == "Skip it"


async def test_the_last_step_carries_the_plans_receipt(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    await started(engine, hc_room, glocal, id_steps()[:1] + plain_steps())
    tools = guided_tools(engine, hc_room, glocal)
    value_of(await press(engine, tools, hc_room))
    assert ((await the_pending(engine)).card or {})["receipt"] == "1 motor IDs set"


async def test_an_expert_user_gets_no_more_line_on_a_step(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    await hc_room.db.execute(
        update(User).where(User.id == hc_room.owner.id).values(sol_mode=SolMode.EXPERT)
    )
    await hc_room.db.commit()
    await started(engine, hc_room, glocal, id_steps())
    assert ((await the_pending(engine)).card or {})["more"] is None


# --- pressing ----------------------------------------------------------------------------------


async def test_a_press_writes_the_stored_step_and_parks_the_next(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    tools, op_id, _ = await started(engine, hc_room, glocal, id_steps())
    value = value_of(await press(engine, tools, hc_room))
    assert value == {
        "ended": False,
        "step": 1,
        "line": "Wrote unlock, ID → 6, lock.",
        "wrote": True,
    }
    assert glocal.handle.writes() == [("write", 1, "id", 6)]  # the press's own responder (L1)
    assert OPERATIONS._ops[op_id].current == 1  # noqa: SLF001
    events = await _hc_logged(hc_room.db, "hardware.guided_step")
    assert events == [{"step": 0, "ok": True, "wrote": True}]


async def test_an_out_of_order_step_is_refused_and_ends_the_operation(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    tools, op_id, _ = await started(engine, hc_room, glocal, id_steps())
    tool = GuidedStepTool(_factory(engine), hc_room.project.id, hc_room.owner.id)
    with pytest.raises(ToolException) as caught:
        await tool.invoke({"operation_id": op_id, "step": 3})
    assert str(caught.value) == MISMATCH_WORDS
    assert glocal.handle.writes() == [] and glocal.handle.closes == 1
    assert op_id not in OPERATIONS._ops  # noqa: SLF001
    ended = await _hc_logged(hc_room.db, "hardware.guided_ended")
    assert ended == [{"reason": "mismatch", "steps_done": 0}]
    # the card that was waiting can no longer run anything
    assert not (await press(engine, tools, hc_room)).ok
    assert glocal.handle.writes() == []


async def test_a_failed_check_on_a_write_step_ends_with_nothing_written(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    tools, op_id, _ = await started(engine, hc_room, glocal, id_steps())
    glocal.handle.responders = [1, 2]
    result = await press(engine, tools, hc_room)
    assert message_of(result) == "2 motors answered."
    assert glocal.handle.writes() == [] and glocal.handle.closes == 1
    assert op_id not in OPERATIONS._ops and await rows_of(engine, ConfirmationStatus.PENDING) == []  # noqa: SLF001
    assert await _hc_logged(hc_room.db, "hardware.guided_step") == [
        {"step": 0, "ok": False, "wrote": False}
    ]
    assert await _hc_logged(hc_room.db, "hardware.guided_ended") == [
        {"reason": "check_failed", "steps_done": 0}
    ]


async def test_a_plain_step_whose_check_fails_repeats(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    glocal.handle.torque_off = False
    tools, op_id, _ = await started(engine, hc_room, glocal, plain_steps())
    value = value_of(await press(engine, tools, hc_room))
    assert value == {"ended": False, "repeated": True, "line": "Torque is on."}
    assert (await the_pending(engine)).args == {"operation_id": op_id, "step": 0}
    assert len(await rows_of(engine)) == 2  # the pressed row is decided, a fresh one waits
    assert OPERATIONS._ops[op_id].row is not None  # noqa: SLF001


async def test_the_last_step_ends_done_and_frees_the_adapter(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    tools, op_id, _ = await started(engine, hc_room, glocal, plain_steps())
    value = value_of(await press(engine, tools, hc_room))
    assert value == {
        "ended": True,
        "reason": "done",
        "line": "guided steps finished",
        "wrote": False,
    }
    assert op_id not in OPERATIONS._ops and glocal.handle.closes == 1  # noqa: SLF001
    assert await rows_of(engine, ConfirmationStatus.PENDING) == []
    assert await _hc_logged(hc_room.db, "hardware.guided_ended") == [
        {"reason": "done", "steps_done": 1}
    ]


async def test_a_whole_calibration_walk_ends_done_and_says_the_arm_is_limp(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    glocal.handle.responders = [1, 2, 3, 4, 5, 6]
    tools, _, _ = await started(engine, hc_room, glocal, calibration_steps())
    for _ in range(3):
        assert value_of(await press(engine, tools, hc_room))["ended"] is False
    last = value_of(await press(engine, tools, hc_room))
    assert last == {
        "ended": True,
        "reason": "done",
        "line": f"calibration readings taken. {LIMP_LINE}",
        "wrote": True,
    }
    assert [c[:2] for c in glocal.handle.calls if c[0] == "record"] == [
        ("record", "middle"),
        ("record", "range"),
    ]


async def test_a_write_that_may_have_landed_ends_in_the_runtimes_words(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    tools, _, _ = await started(engine, hc_room, glocal, id_steps())
    glocal.handle.write_error = bus_uncertain()
    assert message_of(await press(engine, tools, hc_room)) == "ID 6 may have landed."
    assert await _hc_logged(hc_room.db, "hardware.guided_step") == [
        {"step": 0, "ok": False, "wrote": True}
    ]
    assert await _hc_logged(hc_room.db, "hardware.guided_ended") == [
        {"reason": "uncertain", "steps_done": 0}
    ]


async def test_a_torque_off_write_that_failed_still_says_the_arm_may_be_limp(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    glocal.handle.responders = [1, 2, 3, 4, 5, 6]
    tools, _, _ = await started(engine, hc_room, glocal, calibration_steps()[:2])
    value_of(await press(engine, tools, hc_room))
    glocal.handle.write_error = bus_uncertain("Torque may have changed.")
    assert message_of(await press(engine, tools, hc_room)).endswith(LIMP_LINE)


# --- stop and the alternative ------------------------------------------------------------------


async def test_declining_a_step_ends_once_and_closes_once(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    _, op_id, _ = await started(engine, hc_room, glocal, id_steps())
    tool = GuidedStepTool(_factory(engine), hc_room.project.id, hc_room.owner.id)
    args = (await the_pending(engine)).args
    await tool.on_declined(args)
    await tool.on_declined(args)
    assert op_id not in OPERATIONS._ops and glocal.handle.closes == 1  # noqa: SLF001
    assert glocal.handle.writes() == []
    assert await _hc_logged(hc_room.db, "hardware.guided_ended") == [
        {"reason": "stopped", "steps_done": 0}
    ]


async def test_declining_a_step_with_an_alternative_ends_as_the_alternative(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    await started(engine, hc_room, glocal, plain_steps(alternative="Skip it"))
    tool = GuidedStepTool(_factory(engine), hc_room.project.id, hc_room.owner.id)
    await tool.on_declined((await the_pending(engine)).args)
    assert await _hc_logged(hc_room.db, "hardware.guided_ended") == [
        {"reason": "alternative", "steps_done": 0}
    ]


@pytest.mark.parametrize("args", [{}, {"operation_id": "nope", "step": 0}, {"operation_id": 7}])
async def test_declining_what_is_not_running_never_raises(
    engine: Any, hc_room: World, glocal: GLocal, args: dict[str, Any]
) -> None:
    tool = GuidedStepTool(_factory(engine), hc_room.project.id, hc_room.owner.id)
    await tool.on_declined(args)


# --- ends no press reports ---------------------------------------------------------------------


async def _turns(engine: Any, conversation: Conversation) -> list[ConversationTurn]:
    async with _factory(engine)() as session:
        found = await session.scalars(
            select(ConversationTurn).where(ConversationTurn.conversation_id == conversation.id)
        )
        return list(found)


async def test_a_timeout_expires_the_row_and_tells_the_person(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    _, op_id, conversation = await started(engine, hc_room, glocal, id_steps())
    row = await the_pending(engine)
    await OPERATIONS.end(op_id, "timeout")
    assert await rows_of(engine, ConfirmationStatus.PENDING) == []
    assert (await rows_of(engine, ConfirmationStatus.EXPIRED))[0].id == row.id
    (turn,) = await _turns(engine, conversation)
    assert turn.role is TurnRole.TOOL
    assert turn.content == "The guided steps ended: they timed out. Nothing more was written."
    assert turn.attrs == {"confirmation_id": str(row.id), "guided_end": "timeout"}
    assert glocal.handle.closes == 1


async def test_a_deleted_conversation_ends_the_steps_on_the_next_sweep(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    _, op_id, conversation = await started(engine, hc_room, glocal, id_steps())
    await hc_room.db.execute(
        update(Conversation).where(Conversation.id == conversation.id).values(deleted_at=utcnow())
    )
    await hc_room.db.commit()
    await OPERATIONS.sweep()
    assert op_id not in OPERATIONS._ops  # noqa: SLF001
    assert len(await rows_of(engine, ConfirmationStatus.EXPIRED)) == 1
    assert await _turns(engine, conversation) == []  # nobody is reading that thread


async def test_after_a_restart_a_waiting_step_runs_nothing(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    tools, op_id, _ = await started(engine, hc_room, glocal, id_steps())
    op = OPERATIONS._ops.pop(op_id)  # noqa: SLF001 — the API process restarted
    assert op.poll_task is not None
    op.poll_task.cancel()
    assert message_of(await press(engine, tools, hc_room)) == OVER_WORDS
    tool = GuidedStepTool(_factory(engine), hc_room.project.id, hc_room.owner.id)
    with pytest.raises(ToolException) as caught:
        await tool.invoke({"operation_id": op_id, "step": 0})
    assert str(caught.value) == OVER_WORDS
    assert glocal.handle.writes() == []


async def test_orphaned_step_rows_expire_and_nothing_else_does(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    _, _, conversation = await started(engine, hc_room, glocal, id_steps())
    async with _factory(engine)() as session:
        session.add(
            ToolConfirmation(
                project_id=hc_room.project.id,
                team_id=hc_room.project.team_id,
                user_id=hc_room.owner.id,
                conversation_id=conversation.id,
                tool="hardware.add_parts",
                args={},
                summary="other",
                preview=[],
                expires_at=utcnow(),
            )
        )
        await session.commit()
    assert await expire_orphaned_steps(_factory(engine)) == 1
    assert await rows_of(engine, ConfirmationStatus.PENDING) == []
    async with _factory(engine)() as session:
        other = await session.scalar(
            select(ToolConfirmation).where(ToolConfirmation.tool == "hardware.add_parts")
        )
    assert other is not None and other.status is ConfirmationStatus.PENDING


# --- isolation and the model --------------------------------------------------------------------


async def test_another_member_cannot_decide_or_run_a_step(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    tools, op_id, _ = await started(engine, hc_room, glocal, id_steps())
    row = await the_pending(engine)
    mate_tools = guided_tools(engine, hc_room, glocal, hc_room.mate)
    result = await _approve(
        engine,
        mate_tools,
        _waiting(row),
        hc_room.project.id,
        hc_room.mate.id,
    )
    assert message_of(result) == "No such pending action."
    mate = GuidedStepTool(_factory(engine), hc_room.project.id, hc_room.mate.id)
    with pytest.raises(ToolException) as caught:
        await mate.invoke({"operation_id": op_id, "step": 0})
    assert str(caught.value) == OVER_WORDS
    await mate.on_declined({"operation_id": op_id, "step": 0})  # does not end someone else's
    assert OPERATIONS._ops[op_id].current == 0 and glocal.handle.closes == 0  # noqa: SLF001
    assert glocal.handle.writes() == []


async def test_a_model_call_with_no_operation_runs_nothing(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    tools = guided_tools(engine, hc_room, glocal)
    result = await tools.invoke(ToolCall(tool=STEP, args={}))
    assert message_of(result) == OVER_WORDS
    extra = await tools.invoke_stored(
        ToolCall(tool=STEP, args={"operation_id": "x", "step": 0, "x": 1})
    )
    assert extra.error is not None and extra.error.code is ToolErrorCode.INVALID_ARGS


async def test_step_rows_are_a_pure_function_of_the_stored_plan(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    _, op_id, _ = await started(engine, hc_room, glocal, id_steps())
    op = OPERATIONS._ops[op_id]  # noqa: SLF001
    calls = list(glocal.handle.calls)
    assert step_rows(op, 2) == step_rows(op, 2)
    assert step_rows(op, 2)[0]["after"] == "Set wrist_flex"
    assert glocal.handle.calls == calls  # no bus I/O


async def test_the_same_user_in_another_project_cannot_reach_the_operation(
    engine: Any, hc_room: World, glocal: GLocal
) -> None:
    _, op_id, _ = await started(engine, hc_room, glocal, id_steps())
    elsewhere = GuidedStepTool(_factory(engine), uuid.uuid4(), hc_room.owner.id)
    with pytest.raises(ToolException) as caught:
        await elsewhere.invoke({"operation_id": op_id, "step": 0})
    assert str(caught.value) == OVER_WORDS
    await elsewhere.on_declined({"operation_id": op_id, "step": 0})
    assert OPERATIONS._ops[op_id].current == 0 and glocal.handle.closes == 0  # noqa: SLF001
