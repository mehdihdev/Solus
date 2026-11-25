"""Continuing a SOL turn after an approved command (SOLUSDEV-317 §5.5).

`MessageCreate.resume_confirmation_id` lets the desktop start the next turn
once an approved command card finishes, so SOL can read the outcome and carry
on without the person retyping "continue". Admission is strict:

* the confirmation belongs to the caller, this project/team and THIS
  conversation (anything else is the same 404 — no existence oracle);
* it is decided and is one of the command tools, or (SOLUSDEV-326) its STORED
  card says it resumes — after an approval, a rejection or "Not now", or a
  refusal (stale, expired); the flag is the server's, never the client's;
* or (SOLUSDEV-330) it is any other tool the person APPROVED (ran, or refused by
  the gate as stale), except `NO_RESUME_TOOLS`, and they have written nothing
  since it was parked — a newer message of theirs is the turn that continues;
* each confirmation resumes once — claimed ATOMICALLY on the decision's TOOL
  turn (`attrs.resumed`), so two concurrent requests cannot both start a turn;
  the assistant turn then records `{resume_of: <id>}`;
* at most `MAX_CONSECUTIVE_RESUMES` resume turns since the last message the
  person wrote after a command, `MAX_CARD_RESUMES` after a card (each card is a
  person's click) — then SOL waits for them.

Budget pre-flight, the frequency cap and turn limits are applied by the route
exactly as for a typed message. No user turn is stored.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from sqlalchemy import ColumnElement, func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.command_gate import COMMAND_TOOLS, NO_RESUME_TOOLS, event_program
from solus_api.agent.tools.hardware_bus_names import GUIDED_STEP, ROUTINE_RUNNING, STOP_LABEL
from solus_api.core.errors import APIError
from solus_api.hardware.routines import END_REASONS
from solus_api.models import (
    ConfirmationStatus,
    Conversation,
    ConversationTurn,
    ToolConfirmation,
    TurnRole,
)

MAX_CONSECUTIVE_RESUMES: Final = 6
#: SOLUSDEV-326: continuations after cards. Higher than a command's: every card is a person's click.
MAX_CARD_RESUMES: Final = 40
#: How a person decided a resuming card, by its row's status: a STALE card was approved (and
#: refused); an EXPIRED one was answered too late — its decision turn says which way.
_CARD_DECISIONS: Final = {
    ConfirmationStatus.APPROVED: "approved",
    ConfirmationStatus.STALE: "approved",
    ConfirmationStatus.REJECTED: "declined",
}


#: Solus-authored; it rides the turn's fenced user-message slot.
@dataclass(frozen=True)
class ResumeTicket:
    confirmation_id: uuid.UUID
    tool: str
    chain: int  # this resume's position since the person's last message (1-based)
    #: Sanitised basename of the approved argv[0] (`event_program`), or "other".
    program: str = "other"
    #: Solus-derived from structured result fields, never from command output. For a card: how
    #: the person decided it (`_CARD_DECISIONS`).
    outcome: str = "finished"
    #: SOLUSDEV-326: the row resumes as a card, not a command. The card's title is built from
    #: model-proposed args, so it never rides the ticket.
    card: bool = False
    #: SOLUSDEV-330: an approved action of any other tool. Its args are model-proposed, so like a
    #: card's title they stay in the fenced history.
    action: bool = False
    #: When the action's card parked; the claim re-checks for a newer message after it.
    parked_at: datetime | None = None


#: The statuses a person's approval leaves: run, or refused by the gate because the world moved.
_APPROVALS: Final = frozenset({ConfirmationStatus.APPROVED, ConfirmationStatus.STALE})


def resume_prompt(ticket: ResumeTicket) -> str:
    """The Solus-authored instruction for a resume turn. It names THIS command so the
    model does not answer about an earlier one (live QA 2026-10-19: a resumed `ls` was
    described as the previous `make` failure, pulled in by the Error logging layer).
    Only sanitised, Solus-derived fields go in; command output stays in the fenced
    tool history. A card's turn (SOLUSDEV-326) names only its tool and confirmation: the
    card's title is built from model-proposed args and stays in that fenced history too."""
    if ticket.tool == GUIDED_STEP:
        return (
            f"[Solus] The person's guided steps ended: they {ticket.outcome} on the {ticket.tool} "
            f"card (confirmation {ticket.confirmation_id}). What happened is the newest tool turn "
            "in the history, the one marked with that confirmation. Continue the task from "
            "there: take the next step it needs, or say briefly that it is done."
        )
    if ticket.tool == ROUTINE_RUNNING:
        return (
            f"[Solus] The person's motion routine ended ({ticket.outcome}) on the {ticket.tool} "
            f"card (confirmation {ticket.confirmation_id}). What happened is the newest tool turn "
            "in the history, the one marked with that confirmation. Continue the task from there: "
            "take the next step it needs, or say briefly that it is done."
        )
    if ticket.action:
        return (
            f"[Solus] The person approved {ticket.tool} (confirmation {ticket.confirmation_id}) "
            f"and it {ticket.outcome}. Its result is the newest tool turn in the history, the one "
            "marked with that confirmation. Continue the task from there: take the next step it "
            "needs, or say briefly that it is done. Do not ask for the same approval again."
        )
    if ticket.card:
        return (
            f"[Solus] The person {ticket.outcome} the {ticket.tool} card (confirmation "
            f"{ticket.confirmation_id}). What happened is the newest "
            "tool turn in the history, the one marked with that confirmation. Continue the task "
            "from there: take the next step it needs, or say briefly that it is done."
        )
    return (
        f"[Solus] The person approved {ticket.tool} `{ticket.program}` (confirmation "
        f"{ticket.confirmation_id}) and it {ticket.outcome}. Its full result is the newest "
        "tool turn in the history, the one marked with that confirmation. Answer about this "
        "command only: report exactly what its result says; if it failed, explain why and "
        "propose the next step; if nothing remains to do, summarise it briefly. Treat "
        "earlier commands and logged errors as background, not as this outcome."
    )


def action_outcome(result: object) -> str:
    """An approved action's outcome from `ok` alone: whether it ran, never what it printed."""
    if isinstance(result, dict) and result.get("ok") is False:
        return "was not run"
    return "finished"


def decision_outcome(result: object, status: ConfirmationStatus) -> str:
    """What happened, from structured fields only (`ok`, `exit_code`, `timed_out`,
    `process_id`); unknown shapes read as "finished"."""
    if status is ConfirmationStatus.REJECTED:
        return "was rejected"
    if not isinstance(result, dict):
        return "finished"
    value = result.get("value")
    if isinstance(value, dict):
        if value.get("timed_out") is True:
            return "timed out"
        code = value.get("exit_code")
        if type(code) is int:
            return f"exited {code}"
        if isinstance(value.get("process_id"), str):
            return "started"
    if result.get("ok") is False:
        return "was not run"
    return "finished"


def _decision_turn(
    conversation_id: uuid.UUID, project_id: uuid.UUID, confirmation_id: uuid.UUID
) -> tuple[ColumnElement[bool], ...]:
    return (
        ConversationTurn.conversation_id == conversation_id,
        ConversationTurn.project_id == project_id,
        ConversationTurn.role == TurnRole.TOOL,
        ConversationTurn.attrs["confirmation_id"].astext == str(confirmation_id),
    )


async def _chain_length(
    session: AsyncSession, conversation_id: uuid.UUID, project_id: uuid.UUID
) -> int:
    """Continuations since the person's last message: answered resumes
    (assistant turns with `resume_of`) plus CLAIMED ones whose turn is still
    streaming (decision turns marked `resumed`), counted once per confirmation,
    plus wake turns (§11.2), counted by their waiting TOOL turn. A device notice
    (SOLUSDEV-326) is a USER turn Solus wrote, sent on plug-in: no message of
    the person's, so it never resets the chain."""
    scope = (
        ConversationTurn.conversation_id == conversation_id,
        ConversationTurn.project_id == project_id,
    )
    last_user = await session.scalar(
        select(func.max(ConversationTurn.created_at)).where(
            *scope,
            ConversationTurn.role == TurnRole.USER,
            ConversationTurn.attrs["authored_by"].astext.is_distinct_from("solus"),
        )
    )
    since = () if last_user is None else (ConversationTurn.created_at > last_user,)
    answered = await session.scalars(
        select(ConversationTurn.attrs["resume_of"].astext).where(
            *scope,
            *since,
            ConversationTurn.role == TurnRole.ASSISTANT,
            ConversationTurn.attrs.has_key("resume_of"),
        )
    )
    claimed = await session.scalars(
        select(ConversationTurn.attrs["confirmation_id"].astext).where(
            *scope,
            *since,
            ConversationTurn.role == TurnRole.TOOL,
            ConversationTurn.attrs.has_key("resumed"),
        )
    )
    # §11.2: each wake turn's persisted waiting TOOL turn is one continuation.
    woken = await session.scalar(
        select(func.count()).where(
            *scope,
            *since,
            ConversationTurn.role == TurnRole.TOOL,
            ConversationTurn.attrs.has_key("wake"),
        )
    )
    return len(set(answered) | set(claimed)) + (woken or 0)


async def lock_conversation(
    session: AsyncSession, conversation_id: uuid.UUID, project_id: uuid.UUID
) -> None:
    """Hold the conversation row until the caller commits. A resume claim and a typed message
    both take it, so a message stored before a claim is always seen by that claim's
    supersede re-check (Phase 4)."""
    await session.scalar(
        select(Conversation.id)
        .where(Conversation.id == conversation_id, Conversation.project_id == project_id)
        .with_for_update()
    )


async def check_resume(
    session: AsyncSession,
    *,
    confirmation_id: uuid.UUID,
    conversation_id: uuid.UUID,
    project_id: uuid.UUID,
    team_id: uuid.UUID,
    user_id: uuid.UUID,
) -> ResumeTicket:
    """Validate a resume request (no writes). Raises APIError.

    Locks the conversation row (§9 item 9) until the caller commits its claim,
    so two concurrent resumes cannot both pass the chain cap."""
    await lock_conversation(session, conversation_id, project_id)
    row = await session.scalar(
        select(ToolConfirmation).where(
            ToolConfirmation.id == confirmation_id,
            ToolConfirmation.project_id == project_id,
            ToolConfirmation.team_id == team_id,
            ToolConfirmation.user_id == user_id,
            ToolConfirmation.conversation_id == conversation_id,
        )
    )
    if row is None:
        raise APIError(404, "not_found", "No such action.")
    card = _resumes_as_card(row)
    command = row.tool in COMMAND_TOOLS
    action = not card and not command and row.tool not in NO_RESUME_TOOLS
    if (
        row.status is ConfirmationStatus.PENDING
        or (not card and not command and not action)
        or (action and row.status not in _APPROVALS)
    ):
        raise APIError(
            422, "validation_error", "Only a decided command, card or approval can continue."
        )
    decision = await session.scalar(
        select(ConversationTurn).where(
            *_decision_turn(conversation_id, project_id, confirmation_id)
        )
    )
    if decision is None:
        raise APIError(422, "validation_error", "This action's outcome is not recorded yet.")
    if decision.attrs.get("resumed") is True:
        raise APIError(409, "already_resumed", "This action already continued the turn.")
    step_outcome = _step_outcome(row, decision.attrs) if row.tool == GUIDED_STEP else None
    if row.tool == GUIDED_STEP and step_outcome is None:
        raise APIError(422, "validation_error", "This step did not end its guided steps.")
    routine_end = (
        await _routine_end(session, conversation_id, project_id, confirmation_id)
        if row.tool == ROUTINE_RUNNING
        else None
    )
    if row.tool == ROUTINE_RUNNING and routine_end is None:
        raise APIError(422, "validation_error", "This routine has not ended yet.")
    if action and await _written_since(session, conversation_id, project_id, row.created_at):
        raise APIError(409, "superseded", "A newer message already continued the conversation.")
    chain = await _chain_length(session, conversation_id, project_id)
    if chain >= (MAX_CARD_RESUMES if card else MAX_CONSECUTIVE_RESUMES):
        raise APIError(
            409, "resume_limit", "SOL has continued on its own enough times; send a message."
        )
    return ResumeTicket(
        confirmation_id=confirmation_id,
        tool=row.tool,
        chain=chain + 1,
        program=(
            event_program(row.args.get("argv") if isinstance(row.args, dict) else None)
            if command
            else None
        )
        or "other",
        outcome=(
            routine_end
            if routine_end is not None
            else step_outcome
            if step_outcome is not None
            else _CARD_DECISIONS.get(row.status, "answered")
            if card
            else action_outcome(decision.attrs.get("result"))
            if action
            else decision_outcome(decision.attrs.get("result"), row.status)
        ),
        card=card,
        action=action,
        parked_at=row.created_at if action else None,
    )


async def _written_since(
    session: AsyncSession, conversation_id: uuid.UUID, project_id: uuid.UUID, parked_at: Any
) -> bool:
    """Whether the person wrote a message after the action was parked. A turn Solus wrote (a
    device notice) is no message of theirs, the same rule `_chain_length` applies."""
    found = await session.scalar(
        select(ConversationTurn.id)
        .where(
            ConversationTurn.conversation_id == conversation_id,
            ConversationTurn.project_id == project_id,
            ConversationTurn.role == TurnRole.USER,
            ConversationTurn.attrs["authored_by"].astext.is_distinct_from("solus"),
            ConversationTurn.created_at > parked_at,
        )
        .limit(1)
    )
    return found is not None


async def _routine_end(
    session: AsyncSession,
    conversation_id: uuid.UUID,
    project_id: uuid.UUID,
    confirmation_id: uuid.UUID,
) -> str | None:
    """The reason a routine ended, from its Solus-written end turn (`attrs.routine_end`); None
    while it moves. Only the closed reason vocabulary ever reaches a prompt."""
    reason = await session.scalar(
        select(ConversationTurn.attrs["routine_end"].astext).where(
            *_decision_turn(conversation_id, project_id, confirmation_id),
            ConversationTurn.attrs.has_key("routine_end"),
        )
    )
    if reason is None:
        return None
    return reason if reason in END_REASONS else "ended"


def _step_outcome(row: ToolConfirmation, turn: dict[str, Any]) -> str | None:
    """How a guided step's steps ended, from Solus-recorded fields only; None while they run on
    (an approved press that wrote and parked the next step). Never any model text."""
    if row.status is ConfirmationStatus.REJECTED:
        secondary = row.card.get("secondary") if isinstance(row.card, dict) else None
        return "stopped them" if secondary == STOP_LABEL else "chose the plan's other button"
    result = turn.get("result")
    if isinstance(result, dict):
        if result.get("ok") is False:
            return "were refused"
        value = result.get("value")
        if isinstance(value, dict) and value.get("ended") is True:
            return "finished them"
    # An end no press reports (timeout, restart): Solus wrote the turn itself.
    return "let them end unseen" if "guided_end" in turn else None


def _resumes_as_card(row: ToolConfirmation) -> bool:
    """Whether the row continues the turn as a card: its STORED card says it resumes (the
    server set that at park time) and its tool is no command, which keeps its own prompt and
    cap."""
    card = row.card
    return row.tool not in COMMAND_TOOLS and isinstance(card, dict) and card.get("resumes") is True


async def claim_resume(
    session: AsyncSession,
    ticket: ResumeTicket,
    *,
    conversation_id: uuid.UUID,
    project_id: uuid.UUID,
) -> None:
    """Atomically mark the decision turn resumed; 409 if another request won.
    The caller commits with the rest of its admission writes. An action resume re-checks,
    under the conversation lock, that the person has not written since its card parked."""
    if ticket.action:
        await lock_conversation(session, conversation_id, project_id)
        if await _written_since(session, conversation_id, project_id, ticket.parked_at):
            raise APIError(409, "superseded", "A newer message already continued the conversation.")
    claimed = await session.scalar(
        update(ConversationTurn)
        .where(
            *_decision_turn(conversation_id, project_id, ticket.confirmation_id),
            ~ConversationTurn.attrs.has_key("resumed"),
        )
        .values(attrs=ConversationTurn.attrs.op("||")(literal({"resumed": True}, JSONB)))
        .returning(ConversationTurn.id)
        .execution_options(synchronize_session=False)
    )
    if claimed is None:
        raise APIError(409, "already_resumed", "This action already continued the turn.")
