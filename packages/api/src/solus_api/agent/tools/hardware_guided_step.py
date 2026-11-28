"""SOLUSDEV-326 P7-T8 — `hardware.guided_step`: the server-driven card of one guided step.

The model is never offered this tool (T13 adds it to SERVER_DRIVEN_TOOLS; its schema is empty and
`stored_args` refuses a model's call). The server parks one step at a time as a PENDING
`tool_confirmations` row, written directly as `ask_user` writes its row (docs/contracts/
action-gate.md §Cards 8): stored arguments `{operation_id, step}` only, a preview built from the
operation's stored plan alone (decide runs it under a row lock: no bus I/O), the usual TTL.
Approve is `invoke`: the runtime re-checks and performs only the step's stored write. Reject (the
card's second button) is `on_declined`, which ends the steps. `StepParking` is the runtime's
callback set (park, on_end, still_wanted).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any, ClassVar, Final

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.cards import shown_card
from solus_api.agent.confirmations import CONFIRMATION_TTL, _build_preview
from solus_api.agent.preview_refusal import PreviewRefusal
from solus_api.agent.tools.hardware_bus_names import GUIDED_STEP, STOP_LABEL
from solus_api.agent.tools.hardware_bus_write import clear_stopped_notice
from solus_api.agent.tools.hardware_card_words import _line_row
from solus_api.agent.tools.shapes import ToolDescriptor, ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.hardware.guided import (
    LIMP_LINE,
    OPERATIONS,
    OVER_WORDS,
    GuidedOperation,
    OperationOver,
    StepAdvanced,
    StepDone,
    StepEnded,
    StepRepeat,
)
from solus_api.livebench.robot_link import bus_route
from solus_api.models import (
    ConfirmationStatus,
    Conversation,
    ConversationTurn,
    Project,
    SolMode,
    ToolConfirmation,
    TurnRole,
    User,
    utcnow,
)
from solus_api.services.events import emit_event

logger = logging.getLogger("solus.agent.tools.hardware_guided_step")

CHECK_WORDS: Final = {
    "exactly_one_responder": "one motor answers",
    "responders_equal": "every motor answers",
    "torque_is_off": "torque reads off",
    "joint_moved": "every joint moves",
}
_RECORD_WORDS: Final = {"middle": "records the middle", "range": "records the range"}
_END_WORDS: Final = {
    "timeout": "they timed out",
    "conversation_deleted": "the conversation was deleted",
}
_MORE_PLAIN: Final = "Solus checks again when you press this, then moves to the next step."
_MORE_WRITE: Final = (
    "Solus checks the motors again when you press this, then writes only what is shown."
)


def write_words(field: str, value: int) -> str:
    """What a write does to the motor's memory, in Solus words."""
    return f"unlock, ID → {value}, lock" if field == "id" else "torque → 0"


def step_words(
    check: str | None, write: tuple[str, int] | None = None, record: str | None = None
) -> str:
    """One step's checks and writes, in Solus words (a pure function of the stored plan)."""
    parts = [CHECK_WORDS.get(check or "", "no check")]
    if record:
        parts.append(_RECORD_WORDS[record])
    if write:
        parts.append("writes: " + write_words(*write))
    return " · ".join(parts)


def _words_of(step: Any) -> str:
    write = (step.write.field, step.write.value) if step.write else None
    return step_words(step.check.name if step.check else None, write, step.record)


def step_rows(op: GuidedOperation, index: int) -> list[dict[str, Any]]:
    """The step's rows: only what the stored plan says."""
    step = op.plan.steps[index]
    rows = [
        _line_row(f"Step {index + 1} of {len(op.plan.steps)}", step.title),
        _line_row("Solus checks", _words_of(step)),
    ]
    if step.line:
        rows.append(_line_row("Solus says", step.line))
    return rows


def step_card(op: GuidedOperation, index: int) -> dict[str, Any]:
    """The step's card as drafted: SOL's words, Solus's line on a write step, Solus's labels."""
    step = op.plan.steps[index]
    last = index == len(op.plan.steps) - 1
    return {
        "kind": "step",
        "title": step.title,
        "body": f"{step.say} {step.line}" if step.line else step.say,
        "more": _MORE_WRITE if step.write else _MORE_PLAIN,
        "primary": step.primary,
        "secondary": step.secondary,
        "receipt": op.plan.receipt if last else "",
    }


def _own_op(
    operation_id: object, user_id: uuid.UUID, project_id: uuid.UUID
) -> GuidedOperation | None:
    """The running operation, only for the person and project it belongs to."""
    # ponytail: reads the registry's table; add GuidedRegistry.get() when T6 is next opened.
    op = OPERATIONS._ops.get(str(operation_id))  # noqa: SLF001
    return (
        op
        if op is not None and op.user_id == user_id and _uid(op.project_id) == project_id
        else None
    )


def running_for(user_id: uuid.UUID, device_ref: str | None = None) -> bool:
    """Whether the person (or anyone, on `device_ref`) already has guided steps running."""
    return any(
        o.user_id == user_id or o.device_ref == device_ref
        for o in list(OPERATIONS._ops.values())  # noqa: SLF001
    )


def _uid(value: uuid.UUID | str) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


async def log_event(
    sessions: async_sessionmaker[AsyncSession],
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    event_type: str,
    payload: dict[str, Any],
) -> None:
    """One data-collection event; a failure to log never undoes what happened."""
    try:
        async with sessions() as session:
            user = await session.get(User, user_id)
            project = await session.get(Project, project_id)
            if user is not None and project is not None:
                emit_event(
                    session,
                    user=user,
                    event_type=event_type,
                    team_id=project.team_id,
                    project_id=project_id,
                    payload=payload,
                )
                await session.commit()
    except Exception:
        logger.exception("could not log %s", event_type)


async def _ended(
    op: GuidedOperation, sessions: async_sessionmaker[AsyncSession], reason: str
) -> None:
    done = len(op.plan.steps) if reason == "done" else op.current
    routed = getattr(op.handle, "routed", False) is True
    await log_event(
        sessions,
        _uid(op.project_id),
        _uid(op.user_id),
        "hardware.guided_ended",
        {"reason": reason, "steps_done": done, "routed": routed},
    )


class StepParking:
    """The runtime's callbacks: park a step row, tell the person when it ends unseen."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def park(self, op: GuidedOperation, index: int) -> tuple[str, datetime]:
        args = {"operation_id": op.id, "step": index}
        tool = GuidedStepTool(self.sessions, _uid(op.project_id), _uid(op.user_id))
        preview = await _build_preview(tool, args, force_complete=True)
        async with self.sessions() as session:
            conversation = await self._conversation(session, op)
            if conversation is None or not preview:
                raise ToolException("Conversation not found.", code=ToolErrorCode.NOT_FOUND)
            mode = await session.scalar(select(User.sol_mode).where(User.id == _uid(op.user_id)))
            row = ToolConfirmation(
                project_id=_uid(op.project_id),
                team_id=conversation.team_id,
                user_id=_uid(op.user_id),
                conversation_id=conversation.id,
                tool=GUIDED_STEP,
                args=args,
                summary=op.plan.steps[index].title,
                preview=preview,
                card=shown_card(
                    step_card(op, index), resumes=True, guide=mode is SolMode.GUIDE, fit=True
                ),
                expires_at=utcnow() + CONFIRMATION_TTL,
            )
            session.add(row)
            await session.commit()
            return str(row.id), row.expires_at

    async def _conversation(
        self, session: AsyncSession, op: GuidedOperation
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

    async def still_wanted(self, op: GuidedOperation) -> bool:
        async with self.sessions() as session:
            return await self._conversation(session, op) is not None

    async def on_end(self, op: GuidedOperation, reason: str, detail: str | None) -> None:
        """An end no press reports: the pending row expires and Solus says so in the thread."""
        async with self.sessions() as session:
            if op.row is not None:
                await session.execute(
                    update(ToolConfirmation)
                    .where(
                        ToolConfirmation.id == uuid.UUID(op.row[1]),
                        ToolConfirmation.status == ConfirmationStatus.PENDING,
                    )
                    .values(status=ConfirmationStatus.EXPIRED)
                )
            if reason != "conversation_deleted" and await self._conversation(session, op):
                why = (detail or _END_WORDS.get(reason, reason)).rstrip(".")
                session.add(
                    ConversationTurn(
                        conversation_id=_uid(op.conversation_id),
                        project_id=_uid(op.project_id),
                        role=TurnRole.TOOL,
                        content=f"The guided steps ended: {why}. Nothing more was written.",
                        attrs={
                            "confirmation_id": op.row[1] if op.row else None,
                            "guided_end": reason,
                        },
                    )
                )
            await session.commit()
        await _ended(op, self.sessions, reason)


class GuidedStepTool:
    """`hardware.guided_step`, bound to one project and person (the module docstring)."""

    requires_complete_preview: ClassVar[bool] = True
    card_resumes: ClassVar[bool] = True
    stored_params: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "operation_id": {"type": "string", "maxLength": 64},
            "step": {"type": "integer", "minimum": 0, "maximum": 15},
        },
        "required": ["operation_id", "step"],
        "additionalProperties": False,
    }

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], project_id: uuid.UUID, user_id: uuid.UUID
    ) -> None:
        self.sessions, self.project_id, self.user_id = sessions, project_id, user_id
        self._descriptor = ToolDescriptor(
            name=GUIDED_STEP,
            description="Server-driven: Solus parks each guided step itself. Never call this.",
            params={"type": "object", "properties": {}, "additionalProperties": False},
            returns={"type": "object"},
            requires_confirmation=True,
            consent_summary="Run the shown guided step on the shown adapter",
            timeout_seconds=30.0,
        )

    @property
    def descriptor(self) -> ToolDescriptor:
        return self._descriptor

    async def stored_args(self, args: dict[str, Any]) -> dict[str, Any]:
        raise ToolException(f"No tool named {GUIDED_STEP!r}", code=ToolErrorCode.NOT_FOUND)

    def working(self, args: dict[str, Any]) -> str:
        return "Running a guided step"

    async def preview(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        """Rows from the operation's stored plan alone; over means nothing to approve."""
        op = _own_op(args.get("operation_id"), self.user_id, self.project_id)
        step = args.get("step")
        if op is None or not isinstance(step, int) or not 0 <= step < len(op.plan.steps):
            raise PreviewRefusal(OVER_WORDS)
        return step_rows(op, step)

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        op = _own_op(args.get("operation_id"), self.user_id, self.project_id)
        index = args.get("step")
        if op is None or not isinstance(index, int):
            raise ToolException(OVER_WORDS, code=ToolErrorCode.UNAVAILABLE)
        spec = op.plan.steps[index] if 0 <= index < len(op.plan.steps) else op.step
        if index == op.current and spec.write is not None:  # its card is an approval (ADR-043)
            try:
                await bus_route.step_measured(op.handle)
            except bus_route.RouteRefusal as slow:
                logger.info("guided step refused before its write: op=%s step=%s", op.id, index)
                async with op.lock:  # K10: an operation that ended meanwhile parks nothing
                    if op.ended is not None:
                        raise ToolException(OVER_WORDS, code=ToolErrorCode.UNAVAILABLE) from None
                    await self._park_again(op)  # not consumed: the person may press again
                raise ToolException(str(slow), code=slow.code) from None
        try:
            outcome = await OPERATIONS.advance(op.id, index, user_id=self.user_id)
        except OperationOver:
            raise ToolException(OVER_WORDS, code=ToolErrorCode.UNAVAILABLE) from None
        except StepEnded as ended:
            maybe = ended.wrote or (ended.reason == "uncertain" and spec.write is not None)
            await self._pressed(op, index, ok=False, wrote=maybe)
            await _ended(op, self.sessions, ended.reason)
            raise ToolException(ended.words, code=ToolErrorCode.UNAVAILABLE) from None
        await self._pressed(op, index, ok=True, wrote=spec.write is not None)
        if spec.write is not None and spec.write.field == "torque_enable":
            await clear_stopped_notice(self.sessions, self.project_id, self.user_id, op.robot_id)
        return await self._answer(op, spec, outcome)

    async def _answer(
        self, op: GuidedOperation, spec: Any, outcome: StepAdvanced | StepRepeat | StepDone
    ) -> dict[str, Any]:
        if isinstance(outcome, StepDone):
            await _ended(op, self.sessions, "done")
            line = f"{outcome.receipt}. {LIMP_LINE}" if op.limp else outcome.receipt
            wrote = any(s.write for s in op.plan.steps)
            return {"ended": True, "reason": "done", "line": line, "wrote": wrote}
        if isinstance(outcome, StepRepeat):
            await self._park_again(op)
            return {"ended": False, "repeated": True, "line": outcome.line}
        wrote = spec.write is not None
        done = f"Wrote {write_words(spec.write.field, spec.write.value)}." if wrote else "Checked."
        return {"ended": False, "step": outcome.step, "line": done, "wrote": wrote}

    async def _park_again(self, op: GuidedOperation) -> None:
        try:
            cid, expires = await StepParking(self.sessions).park(op, op.current)
        except BaseException:
            await OPERATIONS.end(op.id, "mismatch", pressed=True)
            raise
        OPERATIONS.parked(op.id, op.current, cid, expires)

    async def _pressed(self, op: GuidedOperation, index: int, *, ok: bool, wrote: bool) -> None:
        routed = getattr(op.handle, "routed", False) is True
        await log_event(
            self.sessions,
            self.project_id,
            self.user_id,
            "hardware.guided_step",
            {"step": index, "ok": ok, "wrote": wrote, "routed": routed},
        )

    async def on_declined(self, args: Mapping[str, Any]) -> dict[str, Any] | None:
        """The card's second button: the steps end. T9 calls this on reject; it never raises.
        Returns what the end did (`wrote_steps`, `limp`) for the decision turn; None if over."""
        try:
            op = _own_op(args.get("operation_id"), self.user_id, self.project_id)
            if op is None:
                return None
            reason = "stopped" if op.step.secondary == STOP_LABEL else "alternative"
            await OPERATIONS.end(op.id, reason, pressed=True)
            await _ended(op, self.sessions, reason)
            if op.limp and op.row is not None:
                await self._say_limp(op.row[1])
            return {"wrote_steps": op.wrote_steps, "limp": op.limp}
        except Exception:
            logger.exception("declining a guided step failed")
            return None

    async def _say_limp(self, confirmation_id: str) -> None:
        """The decided row's summary, which the slot shows, carries the limp line."""
        async with self.sessions() as session:
            row = await session.get(ToolConfirmation, uuid.UUID(confirmation_id))
            if row is not None:
                row.summary = f"{row.summary.rstrip('.')}. {LIMP_LINE}"[:2048]
                await session.commit()


async def expire_orphaned_steps(sessions: async_sessionmaker[AsyncSession]) -> int:
    """At API start no operation survives: every pending step row expires. T9 calls this."""
    async with sessions() as session:
        result = await session.execute(
            update(ToolConfirmation)
            .where(
                ToolConfirmation.tool == GUIDED_STEP,
                ToolConfirmation.status == ConfirmationStatus.PENDING,
            )
            .values(status=ConfirmationStatus.EXPIRED)
        )
        await session.commit()
        return int(getattr(result, "rowcount", 0) or 0)
