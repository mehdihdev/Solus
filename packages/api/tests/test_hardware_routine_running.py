"""SOLUSDEV-326 P8-T7: `hardware.routine_running`, the server-driven row of a running routine
(agent/tools/hardware_routine_running.py). The motion is a fake (tests/routine_rig.py); the rows,
the registry and the conversation are real.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Collection, Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import me
from httpx import AsyncClient
from routine_rig import FakeRoutineHandle
from solus_api.agent.tools.hardware_routine_running import (
    STILL_MOVING,
    RoutineParking,
    RoutineRunningTool,
    expire_orphaned_routine_rows,
)
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.hardware.routines import ROUTINES, RoutineOperation
from solus_api.models import (
    ConfirmationStatus,
    ConversationTurn,
    DataEvent,
    ToolConfirmation,
    User,
)
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_sol import _create_conversation, _project

ROW_TOOL = "hardware.routine_running"
JOINT = {"label": "shoulder_pan", "unit": "deg", "start": 10.0, "lower": 5.0, "upper": 15.0}
PLAN = {
    "kind": "sweep",
    "joints": [JOINT],
    "duration_s": 4.0,
    "summary": "Sweep shoulder_pan for 4 s",
    "robot_name": "Arm",
}
Sessions = async_sessionmaker[AsyncSession]


class Callbacks(RoutineParking):
    """The T6 callback set: T7's park / on_end / still_wanted plus T9's two, stubbed."""

    async def is_severe(self, op: RoutineOperation, ids: Collection[Any]) -> bool:
        return False

    async def active_runs(self, project_id: Any, run_id: str) -> int:
        return 0


@pytest.fixture(autouse=True)
def _no_routines_left() -> Iterator[None]:
    ROUTINES._ops.clear()  # noqa: SLF001
    yield
    ROUTINES._ops.clear()  # noqa: SLF001


@pytest.fixture
def sessions(engine: AsyncEngine) -> Sessions:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def world(client: AsyncClient, alice_headers: dict[str, str]) -> AsyncIterator[Any]:
    _, project = await _project(client, alice_headers)
    conversation = await _create_conversation(client, alice_headers, project["id"])
    user = uuid.UUID((await me(client, alice_headers))["id"])
    yield SimpleNamespace(
        project=uuid.UUID(project["id"]), user=user, conversation=conversation["id"]
    )


async def _start(sessions: Sessions, w: Any, handle: FakeRoutineHandle | None = None) -> Any:
    return await ROUTINES.start(
        handle or FakeRoutineHandle(),
        PLAN,
        project_id=w.project,
        user_id=w.user,
        conversation_id=w.conversation,
        robot_id=uuid.uuid4(),
        device_ref="usb:A",
        run_id="run-1",
        callbacks=Callbacks(sessions),
    )


async def _row(sessions: Sessions) -> ToolConfirmation:
    async with sessions() as s:
        found = await s.scalars(select(ToolConfirmation).where(ToolConfirmation.tool == ROW_TOOL))
        return found.one()


def _tool(sessions: Sessions, w: Any) -> RoutineRunningTool:
    return RoutineRunningTool(sessions, w.project, w.user)


async def _turns(sessions: Sessions) -> list[ConversationTurn]:
    async with sessions() as s:
        return list(await s.scalars(select(ConversationTurn).order_by(ConversationTurn.created_at)))


async def test_a_model_call_is_refused_as_an_unknown_tool(sessions: Sessions, world: Any) -> None:
    with pytest.raises(ToolException) as caught:
        await _tool(sessions, world).stored_args({"routine_id": "x"})
    assert caught.value.code is ToolErrorCode.NOT_FOUND
    assert _tool(sessions, world).descriptor.params["properties"] == {}


async def test_park_writes_a_pending_row_with_the_stored_plan_only(
    sessions: Sessions, world: Any
) -> None:
    op = await _start(sessions, world)

    row = await _row(sessions)

    assert row.status is ConfirmationStatus.PENDING and row.args == {
        "routine_id": op.id,
        "robot_id": str(op.robot_id),
        "robot_name": "Arm",
    }
    assert op.row is not None and op.row[0] == str(row.id)
    assert row.card is not None
    assert (row.card["kind"], row.card["title"]) == ("step", "Moving shoulder_pan")
    assert (row.card["primary"], row.card["secondary"]) == ("Done", "Stop")
    assert "Sweep shoulder_pan for 4 s" in row.card["body"] and row.card["resumes"] is True
    assert row.preview and any("shoulder_pan" in r["label"] for r in row.preview)


async def test_several_joints_title_by_count(sessions: Sessions, world: Any) -> None:
    plan = {**PLAN, "joints": [JOINT, {**JOINT, "label": "elbow"}, {**JOINT, "label": "wrist"}]}
    op = SimpleNamespace(
        id="r", plan=plan, project_id=world.project, user_id=world.user, robot_id=uuid.uuid4(),
        conversation_id=world.conversation,
    )  # fmt: skip

    await Callbacks(sessions).park(op)  # type: ignore[arg-type]

    card = (await _row(sessions)).card
    assert card is not None and card["title"] == "Moving 3 joints"


async def test_done_before_the_end_is_refused(sessions: Sessions, world: Any) -> None:
    op = await _start(sessions, world)

    with pytest.raises(ToolException) as caught:
        await _tool(sessions, world).invoke({"routine_id": op.id})

    assert str(caught.value) == STILL_MOVING == "Still moving: press Stop to stop it."
    assert op.ended is None


async def test_another_persons_routine_is_not_found(sessions: Sessions, world: Any) -> None:
    op = await _start(sessions, world)
    stranger = RoutineRunningTool(sessions, world.project, uuid.uuid4())

    with pytest.raises(ToolException):
        await stranger.invoke({"routine_id": op.id})
    assert await stranger.on_declined({"routine_id": op.id}) is None
    assert op.ended is None


async def test_stop_is_a_reject_that_frees_the_motion(sessions: Sessions, world: Any) -> None:
    handle = FakeRoutineHandle()
    op = await _start(sessions, world, handle)

    note = await _tool(sessions, world).on_declined({"routine_id": op.id})

    assert handle.stops == ["stopped"] and ROUTINES.get(op.id) is None and op.ended == "stopped"
    assert note == {"routine": True, "reason": "stopped"}
    # the same Stop twice is harmless
    assert await _tool(sessions, world).on_declined({"routine_id": op.id}) is None


async def test_the_end_settles_the_row_and_tells_the_thread(sessions: Sessions, world: Any) -> None:
    op = await _start(sessions, world)
    row_id = (await _row(sessions)).id
    op.handle.outcome = SimpleNamespace(
        reason="done", elapsed_s=4.0, torque_verified=True, held_verified=True, hold_note=None
    )

    await ROUTINES.stop(op.id, "done")

    async with sessions() as s:
        row = await s.get(ToolConfirmation, row_id)
    last = (await _turns(sessions))[-1]
    assert row is not None and row.status is ConfirmationStatus.EXPIRED
    assert last.content == (
        "The routine ended: done. The arm is holding its pose with torque on; "
        "turning torque off is a separate card."
    )
    assert last.attrs["routine_end"] == "done"
    assert last.attrs["confirmation_id"] == str(row_id)


async def test_an_unverified_torque_state_says_so(sessions: Sessions, world: Any) -> None:
    op = await _start(sessions, world)
    op.handle.outcome = SimpleNamespace(
        reason="prepare_failed", elapsed_s=0.0, torque_verified=False, held_verified=None,
        hold_note=None,
    )  # fmt: skip

    await ROUTINES.stop(op.id, "prepare_failed")

    assert (await _turns(sessions))[-1].content == (
        "The routine ended: prepare_failed. The arm's torque state is not known: "
        "check the arm before touching it."
    )


async def test_a_pressed_row_stays_as_decided(sessions: Sessions, world: Any) -> None:
    op = await _start(sessions, world)
    async with sessions() as s:
        await s.execute(update(ToolConfirmation).values(status=ConfirmationStatus.REJECTED))
        await s.commit()

    await ROUTINES.stop(op.id, "stopped")

    assert (await _row(sessions)).status is ConfirmationStatus.REJECTED


async def test_done_after_the_end_returns_the_outcome(sessions: Sessions, world: Any) -> None:
    op = await _start(sessions, world)
    await ROUTINES.stop(op.id, "done")

    result = await _tool(sessions, world).invoke({"routine_id": op.id})

    assert result["ended"] is True and result["reason"] == "done"
    assert result["line"] == "Arm: routine done"


async def test_the_end_emits_an_event_for_a_consenting_user(sessions: Sessions, world: Any) -> None:
    async with sessions() as s:
        await s.execute(
            update(User).where(User.id == world.user).values(data_collection_consent=True)
        )
        await s.commit()
    op = await _start(sessions, world)
    await ROUTINES.stop(op.id, "finding")

    async with sessions() as s:
        events = list(
            await s.scalars(
                select(DataEvent).where(DataEvent.event_type == "hardware.routine_ended")
            )
        )
    assert len(events) == 1 and events[0].payload["reason"] == "finding"


async def test_a_deleted_conversation_ends_without_a_turn(sessions: Sessions, world: Any) -> None:
    op = await _start(sessions, world)

    await ROUTINES.stop(op.id, "conversation_deleted")

    assert await _turns(sessions) == []


async def test_a_failed_park_leaves_nothing_registered(sessions: Sessions, world: Any) -> None:
    handle = FakeRoutineHandle()
    with pytest.raises(ToolException):
        await ROUTINES.start(
            handle, PLAN, project_id=world.project, user_id=world.user,
            conversation_id=uuid.uuid4(), robot_id=uuid.uuid4(), device_ref="usb:A",
            run_id="r", callbacks=Callbacks(sessions),
        )  # fmt: skip
    assert handle.stops == ["stopped"] and not ROUTINES._ops  # noqa: SLF001


async def test_orphaned_rows_expire_at_start(sessions: Sessions, world: Any) -> None:
    await _start(sessions, world)
    ROUTINES._ops.clear()  # noqa: SLF001 — the API restarted

    assert await expire_orphaned_routine_rows(sessions) == 1

    assert (await _row(sessions)).status is ConfirmationStatus.EXPIRED
    assert await expire_orphaned_routine_rows(sessions) == 0
