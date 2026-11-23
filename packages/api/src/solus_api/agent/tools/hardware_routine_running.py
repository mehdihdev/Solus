"""SOLUSDEV-326 P8-T7 — `hardware.routine_running`: the server-driven row of a running routine.

Modelled on `hardware_guided_step`. The model is never offered this tool (T10 adds it to
SERVER_DRIVEN_TOOLS; its schema is empty and `stored_args` refuses a model's call). The server
parks one PENDING `tool_confirmations` row when a routine starts, with stored arguments
`{routine_id}` only and a preview built from the stored plan alone (docs/api/hardware.md "The
running row"). Stop is the reject: `on_declined` runs `ROUTINES.stop(..., "stopped")`. Done
(`invoke`) is refused while the routine moves and answers with the outcome after it.
`RoutineParking`
is the registry's callback set in part: `park`, `on_end`, `still_wanted` (T9 adds `is_severe` and
`active_runs`).
"""

from __future__ import annotations

import logging
import uuid
from collections import OrderedDict
from collections.abc import Mapping
from datetime import datetime
from typing import Any, ClassVar, Final

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.cards import shown_card
from solus_api.agent.confirmations import CONFIRMATION_TTL
from solus_api.agent.preview_refusal import PreviewRefusal
from solus_api.agent.tools.hardware_bus_names import ROUTINE_RUNNING, STOP_LABEL
from solus_api.agent.tools.hardware_card_words import _line_row
from solus_api.agent.tools.hardware_guided_step import _uid, log_event
from solus_api.agent.tools.shapes import ToolDescriptor, ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.hardware.interrupted import expire_and_note
from solus_api.hardware.routines import ROUTINES, RoutineOperation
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

logger = logging.getLogger("solus.agent.tools.hardware_routine_running")

STILL_MOVING: Final = "Still moving: press Stop to stop it."
OVER_WORDS: Final = "That routine is over."
TORQUE_ON: Final = (
    "The arm is holding its pose with torque on; turning torque off is a separate card."
)
TORQUE_UNKNOWN: Final = "The arm's torque state is not known: check the arm before touching it."
STOP_NOTE: Final = "Stop holds the arm where it is."
_MAX_ROWS: Final = 50
_KEEP_OUTCOMES: Final = 64
# ponytail: ended routines' outcomes, in memory (a restart forgets them, as it forgets the routine);
# the row expires at the end, so this only serves a Done pressed in the instant around the end.
_OUTCOMES: OrderedDict[str, dict[str, Any]] = OrderedDict()


def _joints(plan: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [j for j in plan.get("joints") or [] if isinstance(j, Mapping)]


def _title(plan: Mapping[str, Any]) -> str:
    joints = _joints(plan)
    if len(joints) == 1:
        return f"Moving {str(joints[0].get('label', 'joint'))[:24]}"
    return f"Moving {len(joints)} joints"


def _summary(plan: Mapping[str, Any]) -> str:
    named = plan.get("summary")
    if isinstance(named, str) and named:
        return named
    return f"{str(plan.get('kind', 'Routine')).capitalize()} for {plan.get('duration_s', '?')} s"


def routine_rows(plan: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The running row's rows: only what the stored plan says."""
    rows = []
    for j in _joints(plan):
        unit = j.get("unit", "")
        used = f"{j.get('lower', '?')} to {j.get('upper', '?')} {unit}".strip()
        start = j.get("start")
        rows.append(
            _line_row(j.get("label", "joint"), used, None if start is None else f"{start} {unit}")
        )
    rows.append(_line_row("Duration", f"{plan.get('duration_s', '?')} s"))
    rows.append(_line_row("Stops", STOP_NOTE))
    return rows[:_MAX_ROWS]


def routine_card(plan: Mapping[str, Any]) -> dict[str, Any]:
    robot = plan.get("robot_name")
    return {
        "kind": "step",
        "title": _title(plan),
        "body": f"{_summary(plan)}. {STOP_NOTE}",
        "more": "Solus writes the moves; Stop ends them at the next tick and holds the arm.",
        "primary": "Done",
        "secondary": STOP_LABEL,
        "receipt": f"{robot}: routine done" if robot else "Routine done",
    }


def _own(routine_id: object, user_id: uuid.UUID, project_id: uuid.UUID) -> RoutineOperation | None:
    op = ROUTINES.get(str(routine_id))
    if op is None or _uid(op.user_id) != user_id or _uid(op.project_id) != project_id:
        return None
    return op


def outcome_text(op: RoutineOperation, reason: str, detail: str | None) -> str:
    """The thread's line: why it ended, then what the torque is (only if prepare verified it)."""
    out = getattr(op.handle, "outcome", None)
    torque = TORQUE_ON if out is not None and out.torque_verified else TORQUE_UNKNOWN
    note = f" {out.hold_note.rstrip('.')}." if out is not None and out.hold_note else ""
    return f"The routine ended: {(detail or reason).rstrip('.')}.{note} {torque}"


class RoutineParking:
    """The registry's callbacks for the running row: park it, settle it, ask if it is wanted."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def park(self, op: RoutineOperation) -> tuple[str, datetime]:
        # The robot rides along so a restart's sweep can say whose arm was left holding.
        args = {
            "routine_id": op.id,
            "robot_id": str(op.robot_id),
            "robot_name": str(op.plan.get("robot_name") or "")[:80],
        }
        preview = routine_rows(op.plan)  # the stored plan alone, as the tool's preview builds it
        async with self.sessions() as session:
            conversation = await self._conversation(session, op)
            if conversation is None:
                raise ToolException("Conversation not found.", code=ToolErrorCode.NOT_FOUND)
            mode = await session.scalar(select(User.sol_mode).where(User.id == _uid(op.user_id)))
            row = ToolConfirmation(
                project_id=_uid(op.project_id),
                team_id=conversation.team_id,
                user_id=_uid(op.user_id),
                conversation_id=conversation.id,
                tool=ROUTINE_RUNNING,
                args=args,
                summary=_title(op.plan),
                preview=preview,
                card=shown_card(
                    routine_card(op.plan), resumes=True, guide=mode is SolMode.GUIDE, fit=True
                ),
                expires_at=utcnow() + CONFIRMATION_TTL,
            )
            session.add(row)
            await session.commit()
            return str(row.id), row.expires_at

    async def _conversation(
        self, session: AsyncSession, op: RoutineOperation
    ) -> Conversation | None:
        found: Conversation | None = await session.scalar(
            select(Conversation).where(
                Conversation.id == _uid(op.conversation_id),
                Conversation.project_id == _uid(op.project_id),
                Conversation.created_by == _uid(op.user_id),
                Conversation.deleted_at.is_(None),
            )
        )
        return found

    async def still_wanted(self, op: RoutineOperation) -> bool:
        async with self.sessions() as session:
            return await self._conversation(session, op) is not None

    async def on_end(self, op: RoutineOperation, reason: str, detail: str | None) -> None:
        """Settle the row (expired unless a press decided it), tell the thread, log the end."""
        _OUTCOMES[op.id] = {
            "ended": True,
            "reason": reason,
            "line": (
                f"{op.plan['robot_name']}: routine done"
                if reason == "done" and op.plan.get("robot_name")
                else outcome_text(op, reason, detail)
            ),
        }
        while len(_OUTCOMES) > _KEEP_OUTCOMES:
            _OUTCOMES.popitem(last=False)
        confirmation_id = op.row[0] if op.row else None
        async with self.sessions() as session:
            if confirmation_id is not None:
                await session.execute(
                    update(ToolConfirmation)
                    .where(
                        ToolConfirmation.id == uuid.UUID(confirmation_id),
                        ToolConfirmation.status == ConfirmationStatus.PENDING,
                    )
                    .values(status=ConfirmationStatus.EXPIRED)
                )
            if reason != "conversation_deleted" and await self._conversation(session, op):
                session.add(
                    ConversationTurn(
                        conversation_id=_uid(op.conversation_id),
                        project_id=_uid(op.project_id),
                        role=TurnRole.TOOL,
                        content=outcome_text(op, reason, detail),
                        attrs={"confirmation_id": confirmation_id, "routine_end": reason},
                    )
                )
            await session.commit()
        out = getattr(op.handle, "outcome", None)
        await log_event(
            self.sessions,
            _uid(op.project_id),
            _uid(op.user_id),
            "hardware.routine_ended",
            {
                "reason": reason,
                "elapsed_s": round(float(out.elapsed_s), 1) if out is not None else None,
                "run_filed": bool(op.run_id),
            },
        )


class RoutineRunningTool:
    """`hardware.routine_running`, bound to one project and person (the module docstring)."""

    requires_complete_preview: ClassVar[bool] = True
    card_resumes: ClassVar[bool] = True
    stored_params: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "routine_id": {"type": "string", "maxLength": 64},
            "robot_id": {"type": "string", "maxLength": 64},
            "robot_name": {"type": "string", "maxLength": 80},
        },
        "required": ["routine_id"],
        "additionalProperties": False,
    }

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], project_id: uuid.UUID, user_id: uuid.UUID
    ) -> None:
        self.sessions, self.project_id, self.user_id = sessions, project_id, user_id
        self._descriptor = ToolDescriptor(
            name=ROUTINE_RUNNING,
            description="Server-driven: Solus parks the running routine itself. Never call this.",
            params={"type": "object", "properties": {}, "additionalProperties": False},
            returns={"type": "object"},
            requires_confirmation=True,
            consent_summary="Show the running routine and its Stop",
            timeout_seconds=30.0,
        )

    @property
    def descriptor(self) -> ToolDescriptor:
        return self._descriptor

    async def stored_args(self, args: dict[str, Any]) -> dict[str, Any]:
        raise ToolException(f"No tool named {ROUTINE_RUNNING!r}", code=ToolErrorCode.NOT_FOUND)

    def working(self, args: dict[str, Any]) -> str:
        return "Checking the running routine"

    async def preview(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        op = _own(args.get("routine_id"), self.user_id, self.project_id)
        if op is None:
            raise PreviewRefusal(OVER_WORDS)
        return routine_rows(op.plan)

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        """Done: refused while it moves; the outcome once it has ended."""
        routine_id = str(args.get("routine_id"))
        if _own(routine_id, self.user_id, self.project_id) is not None:
            raise ToolException(STILL_MOVING, code=ToolErrorCode.UNAVAILABLE)
        ended = _OUTCOMES.get(routine_id)
        if ended is None or ROUTINES.get(routine_id) is not None:
            raise ToolException(OVER_WORDS, code=ToolErrorCode.UNAVAILABLE)
        return dict(ended)

    async def on_declined(self, args: Mapping[str, Any]) -> dict[str, Any] | None:
        """Stop: the routine ends and the motion is freed. Never raises; None if already over."""
        try:
            op = _own(args.get("routine_id"), self.user_id, self.project_id)
            if op is None:
                return None
            await ROUTINES.stop(op.id, "stopped")
            return {"routine": True, "reason": "stopped"}
        except Exception:
            logger.exception("stopping a routine failed")
            return None


async def expire_orphaned_routine_rows(sessions: async_sessionmaker[AsyncSession]) -> int:
    """At API start no routine survives: every pending running row expires, and each leaves its
    person a notice that the robot's motors may still be holding (hardware/interrupted.py)."""
    async with sessions() as session:
        count = await expire_and_note(session)
        await session.commit()
        return count
