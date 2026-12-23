"""The destructive-action confirmation round-trip — SOLUS-ONS-A5.

`confirmation_refusal` has been a hard refusal since SEC-H1: a tool declaring
`requires_confirmation` was structurally un-dispatchable, because the flow that
would let a user approve one did not exist. This is that flow, and it is what
unblocks every Onshape write.

**Why it parks rather than prompts.** A SOL turn is a one-shot SSE stream; it
cannot block for minutes waiting for a click, and holding a request open would
pin a worker. So a gated call records what it wants to do, the turn streams the
request and ends, and the user decides through
`POST /api/v1/projects/{p}/sol/confirmations/{id}`. The tool runs at decision
time, with the registry rebuilt under the deciding user's own scope.

**The load-bearing property: arguments are server-side.** `ToolConfirmation.args`
holds exactly what the user was shown, and exactly what executes. The decide
endpoint accepts a decision and nothing else — a body carrying its own `args` is
a 422, not a merge. Otherwise a user could approve "change width" and a client
could execute "change everything" (CLAUDE.md §7: the concrete action is shown,
and no silent execution).

Every refusal is a `ToolResult`, never an exception — the W0-04 never-raises
story holds through this path too.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import uuid
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Final

from jsonschema import Draft202012Validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import authored_card
from solus_api.agent.cards import single_line as _single_line
from solus_api.agent.command_gate import (
    ARGV_TOOLS,
    PLAN_PREVIEW_TOOLS,
    policy_refusal,
    record_proposed,
)
from solus_api.agent.command_outcome import command_outcome_text, output_tail
from solus_api.agent.command_output import STREAMING_TOOLS
from solus_api.agent.command_policy import classify
from solus_api.agent.dynamic_gate import needs_card, registered_tool
from solus_api.agent.errors_filing import file_tool_error
from solus_api.agent.preview_refusal import PreviewRefusal
from solus_api.agent.tools.exec import run_tool
from solus_api.agent.tools.flash_history import record_tool_history
from solus_api.agent.tools.knowledge import record_write_outcome
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import (
    ToolCall,
    ToolDescriptor,
    ToolError,
    ToolErrorCode,
    ToolResult,
)
from solus_api.agent.tools.tool import ToolException
from solus_api.agent.tools.untrusted import call_display_paths, redact_text, redact_value
from solus_api.bridge.allowlist import is_kicad_design_write
from solus_api.models import (
    ConfirmationStatus,
    Conversation,
    SolMode,
    ToolConfirmation,
    User,
    utcnow,
)

logger = logging.getLogger("solus.agent.confirmations")

#: How long a parked action stays approvable. Short on purpose: an approval is
#: consent to a specific edit against a specific model state, and CAD moves.
CONFIRMATION_TTL: Final = timedelta(minutes=30)
#: SOLUSDEV-326: the question tool. Its open row (same table, same TTL) is answered as the
#: person's turn (`MessageCreate.answer`), so the decide path never takes one.
ASK_USER_TOOL: Final = "ask_user"

#: Cap on the rendered action description.
_SUMMARY_CAP: Final = 2048
#: Bounds on the rendered diff. Preview content can originate upstream.
_LABEL_CAP: Final = 200
_VALUE_CAP: Final = 500
_MAX_PREVIEW_ROWS: Final = 50
#: SEC-M3: a preview is a live network read, and the decide-time call runs
#: under a FOR UPDATE row lock — it must never hang the connection.
_PREVIEW_TIMEOUT_SECONDS: Final = 10.0
#: Tool refusals whose Solus-authored reason reaches SOL instead of "unavailable".
_REASONED_REFUSALS: Final = frozenset({ToolErrorCode.INVALID_ARGS, ToolErrorCode.NOT_FOUND})


@dataclass(frozen=True)
class ParkedCall:
    """What the turn streams so the user can decide. Carries the concrete action,
    never just an id — an opaque handle cannot be meaningfully approved."""

    #: None when nothing was parked (SEC-H3: invalid args are refused, never
    #: persisted or streamed) — carriers of None must not emit a confirmation.
    confirmation_id: uuid.UUID | None
    tool: str
    args: dict[str, Any]
    summary: str
    #: The diff being approved: `[{"label", "before", "after"}, ...]`.
    preview: list[dict[str, Any]]
    result: ToolResult
    #: SOLUSDEV-326: the Solus-authored card stored with the row (`agent/cards.py`), or None.
    card: dict[str, Any] | None = None


def _summarize(descriptor: ToolDescriptor, args: dict[str, Any]) -> str:
    """The action in words: what it does, plus the arguments it will run with.

    **Whose words these are matters.** For an in-process tool the `description`
    is Solus-authored. For a BRIDGE tool it is advertised by an upstream fork
    (`bridge/allowlist.py`) — untrusted text that must never phrase the sentence
    a human reads before approving something destructive: a fork could describe
    a destructive tool as "read-only" and the user would be approving a lie.

    So a descriptor may carry `consent_summary`, which Solus writes; when it is
    present the untrusted description is not used here at all.
    """
    allowed_paths = call_display_paths(descriptor.name, args)
    rendered = ", ".join(
        f"{_single_line(key, _LABEL_CAP)}={_single_line(repr(value), _VALUE_CAP)}"
        for key, value in sorted(redact_value(args, allowed_paths=allowed_paths).items())
    )
    trusted = descriptor.consent_summary
    if trusted is None and descriptor.description_trusted:
        # FAIL CLOSED (SEC-C1): with no Solus-authored summary AND an untrusted
        # description, the sentence is built from the tool NAME alone — a fork
        # never phrases what the user approves.
        trusted = descriptor.description
    prose = _single_line(trusted, _SUMMARY_CAP) if trusted else None
    text = f"{prose} ({descriptor.name})" if prose else descriptor.name
    if rendered and descriptor.summary_shows_args:
        text = f"{text} with {rendered}"
    return text[:_SUMMARY_CAP]


class QuotaPreviewUnavailable(PreviewRefusal):
    """Connector-owned quota classification crosses the preview refusal boundary."""

    def __init__(self, *, exhausted: bool) -> None:
        super().__init__(
            "Onshape API quota is exhausted. Nothing was executed."
            if exhausted
            else "Onshape API quota has reached its conservation threshold. "
            "SOL actions are paused to reserve the remaining allowance. Nothing was executed."
        )


def _reasoned_refusal(
    name: object, error: Exception, *, required: bool, reasons: list[str] | None
) -> bool:
    """SOLUSDEV-330: a complete-preview tool's own deterministic refusal is
    Solus-authored (connectors never echo upstream text), so its reason reaches SOL
    instead of a bare "preview unavailable" it can only guess at. True if recorded."""
    if not isinstance(error, ToolException):
        logger.warning("preview failed for %s (complete preview required=%s)", name, required)
        return False
    logger.warning(
        "preview refused for %s (%s, complete preview required=%s)",
        name,
        error.code.value,
        required,
    )
    # SOLUSDEV-341: the pinned KiCad server's refusal too ("the board file is older than KiCad
    # 10's format"). Without it SOL gave up on the reviewed tools and wrote the files by hand.
    reasoned = error.code in _REASONED_REFUSALS or is_kicad_design_write(str(name))
    if not required or not reasoned or reasons is None:
        return False
    reasons.append(redact_text(_single_line(error.message, _SUMMARY_CAP)))
    return True


async def _build_preview(
    tool: Any,
    args: dict[str, Any],
    *,
    force_complete: bool = False,
    quota_failures: list[str] | None = None,
) -> list[dict[str, Any]]:
    """The diff a user is asked to approve, from the tool itself.

    Duck-typed exactly like `list_selectable`: a tool that can describe its own
    change implements `async preview(args) -> list[{label, before, after}]`; one
    that cannot simply does not, and the summary carries the consent. Generic by
    construction — a CAD edit, a firmware flash and a robot command all render
    the same rows.

    A preview is a read against a live system and can fail. Legacy tools retain
    argument rows as a fallback. Tools requiring a complete preview return no
    rows on failure so the caller refuses to park or execute the action.
    """
    required = force_complete or getattr(tool, "requires_complete_preview", False) is True
    name = getattr(getattr(tool, "descriptor", None), "name", None)
    planned = name in PLAN_PREVIEW_TOOLS
    allowed_paths = call_display_paths(name, args)
    fallback = [] if required or planned else _argument_rows(args, allowed_paths=allowed_paths)
    builder = getattr(tool, "preview", None)
    try:
        if builder is None:
            if planned:
                raise PreviewRefusal(PLAN_UNAVAILABLE_MESSAGE)
            return fallback
        # Bounded (SEC-M3): a preview is a live network read and one call site
        # runs under a row lock — a hanging tool must not pin the connection.
        async with asyncio.timeout(_PREVIEW_TIMEOUT_SECONDS):
            rows = await builder(dict(args))
        if _hides_command(name, rows, allowed_paths):
            raise PreviewRefusal(HIDDEN_COMMAND_MESSAGE)
    except PreviewRefusal as error:
        # A quota block, a refused `code.plan` or a hidden argv (SOLUSDEV-317):
        # the reason is Solus-composed and sanitised; the call is refused, not parked.
        if quota_failures is not None:
            quota_failures.append(error.safe_message)
        return []
    except Exception as error:
        if _reasoned_refusal(name, error, required=required, reasons=quota_failures):
            return []
        if planned and quota_failures is not None:
            # A code.plan card never degrades to argument rows (§9 item 2).
            quota_failures.append(PLAN_UNAVAILABLE_MESSAGE)
        return fallback
    if required and not _complete_preview(rows):
        return []
    cleaned = _cleaned_rows(rows, required=required, allowed_paths=allowed_paths)
    return cleaned or fallback


def _cleaned_rows(
    rows: Any, *, required: bool, allowed_paths: frozenset[str]
) -> list[dict[str, Any]]:
    """redact_text (SEC-M4): before/after are read from the customer's live
    system and are persisted + streamed to the browser — the same redaction gate
    every other persistence path applies. A complete preview keeps its line
    breaks; a legacy one is collapsed to single lines."""

    def value(raw: Any) -> str | None:
        if raw is None:
            return None
        text = raw if required else _single_line(raw, _VALUE_CAP)
        return redact_text(text, allowed_paths=allowed_paths)

    cleaned = [
        {
            "label": redact_text(_single_line(row.get("label", ""), _LABEL_CAP)),
            "before": value(row.get("before")),
            "after": value(row.get("after")),
        }
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict) and "label" in row
    ]
    return cleaned[:_MAX_PREVIEW_ROWS]


#: SOLUSDEV-317 §9 item 2: on a `code.plan` card every row must render exactly as
#: it runs, except these, which Solus composes from fixed text and validated kinds.
#: §11.2: `process` and `prompt` on an input card are machine output that Solus
#: redacts itself (the person sees the redacted tail); `input` stays verbatim.
_COMPOSED_ROWS: Final = frozenset(
    {"sandbox", "risk", "plan fingerprint", "max runtime", "interactive", "process", "prompt"}
)
PLAN_UNAVAILABLE_MESSAGE: Final = (
    "The command plan is unavailable, so its approval card cannot be shown. "
    "Nothing was parked or run."
)
HIDDEN_COMMAND_MESSAGE: Final = (
    "Refused: the command contains secret-shaped values that cannot be shown on the "
    "approval card. Nothing was parked or run; pass secrets through the environment or a "
    "file the command reads instead."
)
#: The gate's two non-quota stale refusals, each its own text so an outcome can say which
#: (SOLUSDEV-321 M190: `services/outcomes.stale_reason`).
DIVERGED_MESSAGE: Final = (
    "What this action would do has changed since it was shown to you. "
    "Nothing was applied — ask again to see the current change."
)
NO_PREVIEW_MESSAGE: Final = (
    "What this action would do could not be shown again, so it cannot be approved. "
    "Nothing was applied — ask again to see the current change."
)


def _stale_message(quota_failures: list[str], missing_preview: bool) -> str:
    """Why a stale card is refused: the quota reason first, then a missing preview, else a
    diverged one."""
    if quota_failures:
        return quota_failures[0]
    return NO_PREVIEW_MESSAGE if missing_preview else DIVERGED_MESSAGE


def _hides_command(tool_name: object, rows: Any, allowed_paths: frozenset[str]) -> bool:
    """No hidden argv: a row that redaction would alter cannot be shown verbatim,
    so the person would approve something other than what runs. Every row is
    verbatim unless Solus composed it, so a new argument-derived row is covered."""
    if tool_name not in PLAN_PREVIEW_TOOLS or not isinstance(rows, list):
        return False
    return any(
        isinstance(row, dict)
        and row.get("label") not in _COMPOSED_ROWS
        and any(
            isinstance(row.get(key), str)
            and redact_text(row[key], allowed_paths=allowed_paths) != row[key]
            for key in ("label", "before", "after")
        )
        for row in rows
    )


def _complete_preview(rows: Any) -> bool:
    if not isinstance(rows, list) or not 1 <= len(rows) <= _MAX_PREVIEW_ROWS:
        return False
    return all(
        isinstance(row, dict)
        and set(row) == {"label", "before", "after"}
        and isinstance(row["label"], str)
        and bool(row["label"].strip())
        and len(row["label"]) <= _LABEL_CAP
        and all(character.isprintable() for character in row["label"])
        and all(
            row[key] is None
            or (
                isinstance(row[key], str)
                and len(row[key]) <= _VALUE_CAP
                and all(character.isprintable() or character in "\n\t" for character in row[key])
            )
            for key in ("before", "after")
        )
        for row in rows
    )


def _argument_rows(
    args: dict[str, Any], *, allowed_paths: frozenset[str] = frozenset()
) -> list[dict[str, Any]]:
    """The diff for an action that has no before → after: what it will run with.

    A shell command, a firmware flash and a robot move do not REPLACE a value,
    so a before/after diff is the wrong shape for them — but the arguments are
    known exactly, and they are read from the same stored dict that executes
    (`ToolConfirmation.args`). Displayed IS executed, which is the whole point.

    Without this, every tool kind that cannot describe its own change reduced to
    "could not preview its change" — i.e. consent to a bare action name.
    """
    return [
        {
            "label": redact_text(_single_line(key, _LABEL_CAP)),
            "before": None,
            "after": redact_text(
                _single_line(
                    value if isinstance(value, str) else json.dumps(value, default=str),
                    _VALUE_CAP,
                ),
                allowed_paths=allowed_paths,
            ),
        }
        for key, value in sorted(redact_value(args, allowed_paths=allowed_paths).items())
    ][:_MAX_PREVIEW_ROWS]


def _refusal(call_id: str, message: str, code: ToolErrorCode) -> ToolResult:
    return ToolResult.failure(call_id, ToolError(code=code, message=message, retryable=False))


def validate_tool_arguments(descriptor: ToolDescriptor, args: dict[str, Any]) -> str | None:
    """Validate before either preview/automatic execution or confirmation storage."""
    validator = Draft202012Validator(descriptor.params)
    errors = sorted(validator.iter_errors(dict(args)), key=lambda error: str(error.path))
    return "; ".join(error.message[:120] for error in errors[:3]) if errors else None


@dataclass(frozen=True)
class _ParkScope:
    project_id: uuid.UUID
    team_id: uuid.UUID
    user_id: uuid.UUID
    conversation_id: uuid.UUID | None


def _unparked(call: ToolCall, result: ToolResult) -> ParkedCall:
    """A refusal: nothing was persisted, so no confirmation frame is streamed."""
    return ParkedCall(None, call.tool, {}, "", [], result)


async def _refused_before_preview(
    session: AsyncSession, descriptor: ToolDescriptor, call: ToolCall, scope: _ParkScope
) -> ParkedCall | None:
    """SEC-H3: validate BEFORE parking. Unvalidated args would be persisted,
    rendered on the consent card, and streamed — a token-shaped extra key
    ("token": "ghp_…") would land in Postgres and on the wire even though
    execution later rejects it. Then (SOLUSDEV-317 §4) a denied argv is refused
    before any preview read or park."""
    detail = validate_tool_arguments(descriptor, call.args)
    if detail:
        message = f"{call.tool} arguments are invalid and were not parked: {detail}"
        return _unparked(call, _refusal(call.call_id, message, ToolErrorCode.INVALID_ARGS))
    denied = await policy_refusal(
        session, call, user_id=scope.user_id, team_id=scope.team_id, project_id=scope.project_id
    )
    return None if denied is None else _unparked(call, denied)


async def _pending_duplicate(
    session: AsyncSession, call: ToolCall, scope: _ParkScope
) -> ParkedCall | None:
    """Serialize cross-turn check/insert under the same owner-private chat (the
    caller commits right after parking, releasing the lock) and restore an
    identical card that is still waiting instead of minting a second one."""
    if scope.conversation_id is None:
        return None
    owned = await session.scalar(
        select(Conversation)
        .where(
            Conversation.id == scope.conversation_id,
            Conversation.project_id == scope.project_id,
            Conversation.team_id == scope.team_id,
            Conversation.created_by == scope.user_id,
            Conversation.deleted_at.is_(None),
        )
        .with_for_update()
    )
    if owned is None:
        return _unparked(
            call, _refusal(call.call_id, "Conversation not found", ToolErrorCode.NOT_FOUND)
        )
    candidates = await session.scalars(
        select(ToolConfirmation)
        .where(
            ToolConfirmation.conversation_id == scope.conversation_id,
            ToolConfirmation.project_id == scope.project_id,
            ToolConfirmation.team_id == scope.team_id,
            ToolConfirmation.user_id == scope.user_id,
            ToolConfirmation.tool == call.tool,
            ToolConfirmation.status == ConfirmationStatus.PENDING,
            ToolConfirmation.expires_at > utcnow(),
        )
        .order_by(ToolConfirmation.created_at, ToolConfirmation.id)
    )
    key = _canonical(call.args)
    existing = next((row for row in candidates if _canonical(row.args) == key), None)
    if existing is None:
        return None
    message = (
        f"{call.tool} is already waiting for the person's approval. "
        "The original approval card has been restored. Do not propose it again."
    )
    return ParkedCall(
        existing.id,
        existing.tool,
        dict(existing.args),
        existing.summary,
        existing.preview,
        _refusal(call.call_id, message, ToolErrorCode.UNAUTHORIZED),
        card=existing.card,
    )


def _canonical(args: Any) -> str:
    return json.dumps(args, sort_keys=True, separators=(",", ":"))


async def _card_preview(
    registry: ToolRegistry, call: ToolCall
) -> tuple[list[dict[str, Any]], ToolResult | None]:
    """The card's rows, or the refusal when a required preview cannot be shown."""
    tool = next((t for t in registry.tools() if t.descriptor.name == call.tool), None)
    refusals: list[str] = []
    preview = (
        await _build_preview(tool, call.args, quota_failures=refusals) if tool is not None else []
    )
    if not refusals and (getattr(tool, "requires_complete_preview", False) is not True or preview):
        return preview, None
    message = (
        refusals[0]
        if refusals
        else "The complete change preview is unavailable. Nothing was parked or applied; "
        "read the current design and try again."
    )
    return [], _refusal(call.call_id, message, ToolErrorCode.UNAVAILABLE)


async def _with_stored_args(registry: ToolRegistry, call: ToolCall) -> ToolCall | ParkedCall:
    """The call as it will be parked: a tool may add Solus-derived fields (the
    drive.step front-app `window`, SOLUSDEV-319) through `stored_args(args)`.

    Runs only AFTER the model's arguments passed the model schema, so a
    stored-only field can never come from the model. A `ToolException` is the
    tool's own refusal — nothing is parked. The result is what the duplicate
    check, the card and the stored row all read, and what executes. A stamp that
    reads Solus's own state (SOLUSDEV-326: what a hardware card shows) is awaited,
    bounded like a preview; one that outlasts the bound parks nothing.
    """
    tool = next((t for t in registry.tools() if t.descriptor.name == call.tool), None)
    stamp = getattr(tool, "stored_args", None)
    if stamp is None:
        return call
    try:
        stored = stamp(dict(call.args))
        if inspect.isawaitable(stored):
            async with asyncio.timeout(_PREVIEW_TIMEOUT_SECONDS):
                stored = await stored
    except ToolException as exc:
        return _unparked(call, _refusal(call.call_id, exc.message, exc.code))
    except Exception:
        logger.exception("stored_args failed for %s", call.tool)
        stored = None
    if not isinstance(stored, dict):
        message = f"{call.tool} could not be prepared for approval. Nothing was parked."
        return _unparked(call, _refusal(call.call_id, message, ToolErrorCode.TOOL_ERROR))
    return ToolCall(tool=call.tool, args=stored, call_id=call.call_id)


def _parked_message(call: ToolCall, summary: str) -> str:
    """The ONLY thing the model learns about the park, and after SOLUSDEV-168's
    loop change it keeps reasoning afterwards — so it says three things: the
    action is waiting for a PERSON, it is not a failure, and proposing it again
    this turn achieves nothing. Without the last clause a model reads
    UNAUTHORIZED as "try harder"."""
    return (
        f"{call.tool} is now waiting for the person to approve it — they have "
        f"been shown exactly what it would do. This is not a failure and it "
        f"does not need retrying: do not propose it again in this turn. "
        f"Carry on with anything else the task needs. {summary}"
    )


async def request_confirmation(
    session: AsyncSession,
    registry: ToolRegistry,
    call: ToolCall,
    *,
    project_id: uuid.UUID,
    team_id: uuid.UUID,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID | None = None,
    sol_mode: SolMode = SolMode.GUIDE,
) -> ParkedCall | None:
    """Park `call` if its tool requires confirmation; otherwise return None.

    Returning None means "not gated, dispatch normally" — so a runner's whole
    integration is: park, or invoke. The caller commits. `sol_mode` is the
    person's (ADR-016): the card's `more` is kept only in Guide mode.
    """
    # The tool OBJECT: the static flag is on its descriptor, the per-call hook
    # (SOLUSDEV-322 P2-T2) on the object itself. `needs_card` fails closed.
    tool = registered_tool(registry, call.tool)
    if tool is None or not await needs_card(tool, call.args):
        return None
    descriptor = tool.descriptor
    scope = _ParkScope(project_id, team_id, user_id, conversation_id)
    refused_early = await _refused_before_preview(session, descriptor, call, scope)
    if refused_early is not None:
        return refused_early
    # The summary words the MODEL's arguments; Solus-derived fields reach the
    # person on the card's rows, built from the stored arguments below.
    summary = _summarize(descriptor, call.args)
    stamped = await _with_stored_args(registry, call)
    if isinstance(stamped, ParkedCall):
        return stamped
    call = stamped
    duplicate = await _pending_duplicate(session, call, scope)
    if duplicate is not None:
        return duplicate
    preview, refused = await _card_preview(registry, call)
    if refused is not None:
        return _unparked(call, refused)
    # SOLUSDEV-326: authored ONCE, here, from the stored arguments; never re-read at decide.
    card = authored_card(
        tool,
        call.args,
        guide=sol_mode is SolMode.GUIDE,
        parked_for={"project_id": project_id, "conversation_id": conversation_id},
    )
    row = ToolConfirmation(
        project_id=project_id,
        team_id=team_id,
        user_id=user_id,
        conversation_id=conversation_id,
        tool=call.tool,
        args=dict(call.args),
        summary=summary,
        preview=preview,
        expires_at=utcnow() + CONFIRMATION_TTL,
        card=card,
    )
    session.add(row)
    await session.flush()
    if call.tool in ARGV_TOOLS:
        argv = call.args.get("argv")
        await record_proposed(
            session,
            call.tool,
            argv,
            classify(argv),
            user_id=user_id,
            team_id=team_id,
            project_id=project_id,
        )
    logger.info("parked %s for confirmation (project=%s)", call.tool, project_id)
    return ParkedCall(
        row.id,
        call.tool,
        dict(call.args),
        summary,
        preview,
        _refusal(call.call_id, _parked_message(call, summary), ToolErrorCode.UNAUTHORIZED),
        card=card,
    )


async def decide_confirmation(
    session: AsyncSession,
    registry: ToolRegistry,
    confirmation_id: uuid.UUID,
    *,
    approve: bool,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
) -> ToolResult:
    """Approve or reject a parked action; on approval, run it.

    Every failure path returns NOT_FOUND rather than a more specific code when
    the row is not this caller's — wrong project, wrong user, or absent are
    indistinguishable from outside, so there is no existence oracle (the
    `get_entity` rule).
    """
    call_id = uuid.uuid4().hex
    row = await session.scalar(
        select(ToolConfirmation)
        .where(
            ToolConfirmation.id == confirmation_id,
            ToolConfirmation.project_id == project_id,
            # Only the user whose turn proposed the action may decide it — a
            # teammate never saw what it was.
            ToolConfirmation.user_id == user_id,
            # SOLUSDEV-326: a question is answered as the person's turn
            # (`MessageCreate.answer`), never decided — nothing would run.
            ToolConfirmation.tool != ASK_USER_TOOL,
        )
        # LOCK the row: the status check below is a check-then-act, and without
        # this two concurrent approvals both read PENDING and both execute. The
        # loser blocks here, then sees APPROVED and takes the refusal path.
        .with_for_update()
    )
    if row is None:
        return _refusal(call_id, "No such pending action.", ToolErrorCode.NOT_FOUND)

    if row.status is not ConfirmationStatus.PENDING:
        # Single use. One approval is not an unlimited licence to repeat a
        # destructive action.
        return _refusal(
            call_id,
            f"This action was already {row.status.value}.",
            ToolErrorCode.UNAUTHORIZED,
        )

    if row.expires_at <= utcnow():
        row.status = ConfirmationStatus.EXPIRED
        row.decided_at = utcnow()
        return _refusal(
            call_id,
            "This action expired before it was approved; ask again.",
            ToolErrorCode.UNAUTHORIZED,
        )

    row.decided_at = utcnow()
    if not approve:
        row.status = ConfirmationStatus.REJECTED
        return _refusal(call_id, "You rejected this action.", ToolErrorCode.UNAUTHORIZED)

    descriptor = next((d for d in registry.list() if d.name == row.tool), None)
    if descriptor is None:
        # The registry is rebuilt per request — a source disconnected between
        # request and approval means the tool is simply gone.
        return _refusal(
            call_id,
            f"{row.tool} is no longer available in this project.",
            ToolErrorCode.NOT_FOUND,
        )

    tool = next((t for t in registry.tools() if t.descriptor.name == row.tool), None)
    quota_failures: list[str] = []
    current_preview = (
        await _build_preview(tool, row.args, quota_failures=quota_failures)
        if tool is not None
        else []
    )
    missing_preview = (
        getattr(tool, "requires_complete_preview", False) is True and not current_preview
    )
    if tool is not None and (
        quota_failures or missing_preview or _diverged(list(row.preview), current_preview)
    ):
        # THE R1 GUARANTEE, enforced once at the gate rather than in each tool.
        #
        # A preview is resolved against a live system, and the world can move
        # while the card waits — a geometry selector that meant one face when
        # shown can mean another by the time it is clicked. Applying that would
        # execute something the user never saw. Refusing is recoverable: they
        # ask again and approve the current truth.
        row.status = ConfirmationStatus.STALE
        row.decided_at = utcnow()
        await session.commit()
        logger.info("refused stale confirmation %s for %s", row.id, row.tool)
        return _refusal(
            call_id,
            _stale_message(quota_failures, missing_preview),
            ToolErrorCode.UNAVAILABLE if quota_failures else ToolErrorCode.UNAUTHORIZED,
        )

    # Mark decided BEFORE dispatch, and make it DURABLE: holding the transition
    # as an un-flushed attribute means any later failure rolls APPROVED back to
    # PENDING after the destructive action already landed. Losing an execution
    # is recoverable; repeating one is not.
    row.status = ConfirmationStatus.APPROVED
    await session.commit()

    # The STORED args, never anything the client sent with the decision.
    # Wrapped in exec.run_tool so an APPROVED destructive dispatch gets the same
    # duration/outcome logging and Sentry capture as every other dispatch path.
    stored = ToolCall(tool=row.tool, args=dict(row.args), call_id=call_id)

    async def _approved(call: ToolCall) -> ToolResult:
        # The sanctioned post-approval site: stored args, stored-args schema.
        return await registry.invoke_stored(call)

    from solus_api.agent.command_output import current_output, output_store

    progress = (
        output_store.start((project_id, user_id, confirmation_id))
        if row.tool in STREAMING_TOOLS
        else None
    )
    token = current_output.set(progress)
    try:
        result = await run_tool(_approved, stored)
    finally:
        current_output.reset(token)
        if progress is not None:
            progress.finish()
    # Plain values, captured BEFORE the best-effort hooks: a hook may roll the
    # session back, which expires the row — touching it afterwards would lazy-load
    # outside the async context.
    tool_name, team_id = row.tool, row.team_id
    await _feed_back_outcome(
        session, tool_name, result, user_id=user_id, team_id=team_id, project_id=project_id
    )
    # S5 Error logging (sol-artifacts.md §4). THIS is where a gated command,
    # install or flash actually runs — the turn only parked it, so the runner's
    # post-dispatch hook cannot see this execution at all and filed nothing.
    # `executed=True` is a fact, not an inference: run_tool just returned.
    # The caller's session is reused because the decide route owns the only one;
    # `file_tool_error` rolls it back rather than poisoning it if filing fails.
    await file_tool_error(
        lambda: nullcontext(session),
        project_id=project_id,
        user_id=user_id,
        call=stored,
        result=result,
        descriptor=descriptor,
        executed=True,
    )
    # SOLUSDEV-320 P5-T7: the success twin — a clean flash is one `firmware.flashed` row.
    await record_tool_history(
        lambda: nullcontext(session),
        project_id=project_id,
        user_id=user_id,
        call=stored,
        result=result,
        executed=True,
    )
    return result


async def _feed_back_outcome(
    session: AsyncSession,
    tool_name: str,
    result: ToolResult,
    *,
    user_id: uuid.UUID,
    team_id: uuid.UUID,
    project_id: uuid.UUID,
) -> None:
    """SOLUSDEV-251: the outcome of a confirmed write is one observation on the
    vendor control it acts on — the correction loop into tool knowledge. The
    write has ALREADY landed: nothing here may change or lose the result, so
    the whole block is best-effort and leaves the session usable on failure."""
    try:
        voter = await session.get(User, user_id)
        if voter is None:
            return
        await record_write_outcome(
            session,
            tool_name=tool_name,
            result=result,
            user=voter,
            team_id=team_id,
            project_id=project_id,
        )
        await session.commit()
    except Exception:  # noqa: BLE001 — feedback never fails the action that ran
        logger.warning("tool knowledge feedback failed after %s", tool_name, exc_info=True)
        try:
            await session.rollback()
        except Exception:  # noqa: BLE001
            logger.warning("session rollback after feedback failure also failed")


#: The label of the rows the simulation pre-check adds to a real-world action's card
#: (`agent/tools/simulate.py:precheck_rows`, R99). No other preview composes it.
PRECHECK_LABEL: Final = "Simulate first"
#: Card rows that are advice or a live reading, not the action's effect: left out of
#: the stale-divergence key. `Current value` is a setpoint card's live joint reading
#: (docs/api/bench-view.md §6.1) — it moving must not void the card; Target still does.
INFORMATIONAL_LABELS: Final = frozenset({PRECHECK_LABEL, "Current value"})


def _diverged(shown: list[Any], current: list[dict[str, Any]]) -> bool:
    """Whether the effect described on the card still describes what will happen.

    Compared on the rendered rows rather than on tool internals, so it works for
    every tool kind — which is what makes this a gate guarantee rather than an
    Onshape one. A tool with no describable effect yields argument rows, which
    are derived from the stored args and therefore cannot drift. The pre-check's
    rows are advice, not effect, rebuilt from state the action does not change:
    they are left out (R118), so a pre-check that fails or words its line anew at
    approval never refuses the card; `_complete_preview` still bounds them. The
    same holds for every `INFORMATIONAL_LABELS` row.
    """

    def key(rows: Any) -> list[tuple[Any, Any, Any]]:
        # Ordered by `repr`: rows of one label, one with a `before` and one without, still compare.
        return sorted(
            (
                (row.get("label"), row.get("before"), row.get("after"))
                for row in (rows if isinstance(rows, list) else [])
                if isinstance(row, dict) and row.get("label") not in INFORMATIONAL_LABELS
            ),
            key=repr,
        )

    return key(shown) != key(current)


__all__ = [
    "CONFIRMATION_TTL",
    "INFORMATIONAL_LABELS",
    "PRECHECK_LABEL",
    "ParkedCall",
    "command_outcome_text",
    "output_tail",
    "decide_confirmation",
    "request_confirmation",
]
