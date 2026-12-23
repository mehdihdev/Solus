"""SOL chat — the agent's conversation surface (SOLUSDEV-135 / SOLUS-SYS-01).

PROPOSED route plan (docs/api has SOL as a later phase — flagged in the completion
report for human approval). Project-scoped and owner-private: every route resolves
through `ProjectCtx` (tenant isolation) and the conversation service's owner scope, so
one teammate's thread never leaks to another. Writes require MEMBER; reads need only a
resolvable project. The streaming turn (SSE) runs the reasoning loop behind the
`AgentRunner` seam and invokes tools through the per-request W0-04 registry.
"""

import asyncio
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import (
    Field,
    StrictBool,
    ValidationError,
    ValidatorFunctionWrapHandler,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.cards import working_line
from solus_api.agent.carried_request import request_to_estimate
from solus_api.agent.command_gate import completion_events
from solus_api.agent.confirmations import (
    ParkedCall,
    _feed_back_outcome,
    request_confirmation,
)
from solus_api.agent.conversation import (
    ConversationService,
    serialize_conversation,
    serialize_turn,
)
from solus_api.agent.deterministic_facts import GraphFactSources
from solus_api.agent.drive.binding import FrontAppBinding
from solus_api.agent.execution_policy import BuildExecutionPolicy
from solus_api.agent.expertise import turn_expertise
from solus_api.agent.front_app import attached_event
from solus_api.agent.history_evidence import enrich_history, settle_decisions
from solus_api.agent.modes import ActionMode, build_mode_dispatch
from solus_api.agent.onshape_turn_sync import OnshapeTurnSync, create_turn_sync
from solus_api.agent.preferences import EngineeringPreferences
from solus_api.agent.project_card import card_inputs
from solus_api.agent.reason import MAX_ANCHORS, FocusIn
from solus_api.agent.research import strip_web_command
from solus_api.agent.runtime import (
    AgentRunContext,
    TurnView,
    build_dispatch,
    with_front_app,
)
from solus_api.agent.screen import (
    MAX_DIMENSION,
    ScreenshotBlock,
    ScreenshotError,
    ScreenshotSource,
    decode_screenshot,
)
from solus_api.agent.sol_anchors import (
    prior_tool_entity_ids,
    require_turn_targets,
    visible_entity_ids,
)
from solus_api.agent.stream import (
    THINKING_TURN_CAP,
    AgentEvent,
    AgentEventType,
    format_sse,
    persisted_answer,
)
from solus_api.agent.tools import ToolRegistry
from solus_api.agent.tools.knowledge import load_knowledge_notes, with_knowledge_notes
from solus_api.agent.tools.shapes import ToolCall, ToolError, ToolErrorCode, ToolResult
from solus_api.agent.tools.untrusted import call_display_paths, redact_text, redact_value
from solus_api.agent.turn_context import with_conversation
from solus_api.agent.turn_limits import kicad_design_limits, turn_limits
from solus_api.bridge.allowlist import is_kicad_design_write
from solus_api.bridge.registry import BridgeSessionRegistry
from solus_api.contracts.action_gate import BenchNotice, DeviceNotice, QuestionAnswer
from solus_api.core.errors import APIError
from solus_api.core.pagination import cursor_filter, page_meta
from solus_api.core.responses import envelope
from solus_api.deps import (
    AgentRunnerDep,
    BridgeSessionsDep,
    ProjectCtx,
    SecretStoreDep,
    SessionDep,
    SessionMakerDep,
    SettingsDep,
    SolRegistryDep,
    SolSystemsDep,
    _drive_budget,
    require_role,
)
from solus_api.extensions.attribution import ExtensionAttribution
from solus_api.models import (
    ConfirmationStatus,
    Conversation,
    ConversationTurn,
    GraphEntity,
    Role,
    Source,
    ToolConfirmation,
    TurnRole,
    User,
    utcnow,
)
from solus_api.orchestration.config import load_orchestration_config
from solus_api.orchestration.cost import has_sufficient_credits
from solus_api.orchestration.gates import (
    AcademicExpiredError,
    FrequencyCapExceededError,
    InsufficientCreditsError,
    TrialCapReachedError,
    TrialExpiredError,
    check_frequency_cap,
)
from solus_api.orchestration.providers import ProviderRefusalError, ProviderTransientError
from solus_api.routers.sol_bench_notice import BenchTurn, bench_turn
from solus_api.routers.sol_bench_scene import record_scene, scene_prompt
from solus_api.routers.sol_cards import answer_prompt, close_question
from solus_api.routers.sol_confirmations import sync_enqueuer
from solus_api.routers.sol_notice import notice_prompt, record_notice
from solus_api.routers.sol_resume import (
    ResumeTicket,
    check_resume,
    claim_resume,
    lock_conversation,
    resume_prompt,
)
from solus_api.routers.sol_wake import (
    ProcessPrompt,
    WakeTicket,
    admit_wake,
    check_wake,
    continuation_attrs,
    wake_prompt,
)
from solus_api.schemas import StrictModel
from solus_api.services.events import emit_event
from solus_api.services.onshape_write_sync import schedule_onshape_write_sync
from solus_api.services.outcomes import record_outcome

logger = logging.getLogger("solus.sol")

# SEC-M6: policy blocks are caller-facing, not crashes — masked as "internal"
# they would read as an outage instead of a limit.
# Loaded once per process — static config, same source as the gateway's caps.
_ORCHESTRATION_LIMITS = load_orchestration_config().limits

_LIMIT_MESSAGE = "SOL is rate-limited or out of credits for your team right now."
#: SOLUSDEV-236: wireflow billing.md Expert copy (the policy table is static; the date
#: and the Guide variant are rendered by the client from `trial_expired`).
#: SOLUSDEV-319: the model declined and the one round-1 re-route did not apply or also declined.
#: Solus-authored; the provider's category and wording stay in the operator log (§7).
_MODEL_REFUSED_MESSAGE = "The model declined to answer this. Try rephrasing."
_TRIAL_EXPIRED_MESSAGE = "Trial ended. Model features paused — choose a plan in Billing."
#: ADR-042: the Academic plan's equivalent (Expert copy; the client renders Guide).
_ACADEMIC_EXPIRED_MESSAGE = "Academic plan ended. Model features paused — verify again in Billing."
#: SOLUSDEV-252, live: a turn that parked a gated call then hit the account's own
#: 10k-TPM window ("Please try again in 39.456s") reported `internal` — an outage,
#: as far as the person could tell, from a limit no retry inside the request can
#: outlast. Both MESSAGES here are Solus-authored: the upstream text names the
#: model, the organization and the token counts, and none of that is caller-facing
#: (§7 / ADR-026).
_POLICY_BLOCKS: dict[type[BaseException], tuple[str, str]] = {
    FrequencyCapExceededError: ("frequency_cap", _LIMIT_MESSAGE),
    TrialCapReachedError: ("trial_cap", _LIMIT_MESSAGE),
    TrialExpiredError: ("trial_expired", _TRIAL_EXPIRED_MESSAGE),
    AcademicExpiredError: ("academic_expired", _ACADEMIC_EXPIRED_MESSAGE),
    InsufficientCreditsError: ("insufficient_credits", _LIMIT_MESSAGE),
    ProviderTransientError: (
        "provider_unavailable",
        "The reasoning service is busy right now. Try that again in a moment.",
    ),
    # SOLUSDEV-319: a backstop — a turn's refusal is normally a bounded abort in
    # `_run_and_persist`, which keeps the tool turns that already ran.
    ProviderRefusalError: ("model_refused", _MODEL_REFUSED_MESSAGE),
}


#: A structured refusal's code prefix (`stale_plan: <explanation>`) — snake_case
#: words only, and only in that `<code>: ` form, so a bare one-token message
#: (which could be any value a tool echoed) is never recorded.
_REASON_PREFIX = re.compile(r"([a-z]{1,24}(?:_[a-z]{1,24}){1,5}): ")


def _failure_fields(result: dict[str, Any]) -> dict[str, Any]:
    """`agent.tool_invoked` failure detail: the ToolErrorCode and, when the tool's
    message leads with a stable reason code, that code — never the message text,
    which can carry untrusted tool output (paths, design contents)."""
    error = result.get("error")
    if result.get("ok") is not False or not isinstance(error, dict):
        return {}
    fields: dict[str, Any] = {"error_code": error.get("code")}
    message = error.get("message")
    match = _REASON_PREFIX.match(message) if isinstance(message, str) else None
    if match:
        fields["reason"] = match.group(1)
    return fields


def _turn_failure_sse(exc: Exception, conversation_id: uuid.UUID) -> str:
    """One SSE error frame for a failed turn: a distinct, caller-facing code for
    a policy block; a generic, author-safe `internal` for everything else (§7)."""
    block = _POLICY_BLOCKS.get(type(exc))
    if block is not None:
        code, message = block
        # A budget/rate policy is expected traffic; a provider that will not answer
        # is an OPERATOR's problem, and the reason (which model, rate-limited vs
        # overloaded) only exists in the exception. Logging it at info with just a
        # class name is how a run of failed turns looks like nothing at all.
        if code == "provider_unavailable":
            logger.warning("SOL turn failed for conversation %s: %s", conversation_id, exc)
        else:
            logger.info(
                "SOL turn blocked by %s for conversation %s", type(exc).__name__, conversation_id
            )
        return format_sse(AgentEvent.error(code, message))
    logger.exception("SOL turn failed for conversation %s", conversation_id)
    return format_sse(AgentEvent.error("internal", "The SOL turn failed."))


router = APIRouter(prefix="/api/v1/projects/{project_id}/sol")

SERVICE = ConversationService()
MAX_MESSAGE_CHARS = 8000
MAX_LIMIT = 200
_SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
# §7 loop/timeout guards enforced at the SEAM (in plumbing that outlives the swappable
# runner), not inside the runner: an upper bound on tool calls per turn and a wall-clock
# budget on the whole turn. The scaffold never trips these; they protect the transport
# once the model-backed runner (SOL-01/02) swaps in with no endpoint change.
#: Flat pre-flight estimate for one SOL turn.
#: ponytail: a turn is a variable number of model rounds, so this is a floor, not
#: a forecast. The real per-call enforcement is `assert_can_spend` inside the
#: gateway; this exists so a broke user gets a 402 instead of an error frame
#: mid-stream. Make it token-aware if turn cost varies enough to matter.
SOL_TURN_CREDIT_ESTIMATE = 1
#: S3 review L4: a screenshot adds the VISUAL_LOG extractor call plus image
#: tokens on the live turn — a broke user learns that up front, not mid-stream.
SCREENSHOT_EXTRA_CREDITS = 2
_ABORT_MESSAGES = {
    "timeout": "The SOL turn timed out.",
    "loop_limit": "SOL stopped: too many tool calls in one turn.",
    "model_refused": _MODEL_REFUSED_MESSAGE,
}


class ConversationCreate(StrictModel):
    title: str | None = Field(default=None, max_length=512)


class ConversationRename(StrictModel):
    """SOLUSDEV-233: the sidebar rename action — a non-blank title, trimmed."""

    title: str = Field(min_length=1, max_length=512)

    @field_validator("title")
    @classmethod
    def _trimmed_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class ScreenshotIn(StrictModel):
    """SOLUSDEV-252 S3 (sol-window.md §8): one screenshot on this turn.

    `data` is deliberately NOT length-capped here: a pydantic failure echoes the
    offending input back in the 422 body, and this field is megabytes of pixels.
    `agent/screen.py` caps it (3.5 MiB encoded, 2.5 MiB decoded) and sniffs the
    magic bytes; the route turns its reason into a 422 that never echoes data.
    """

    media_type: Literal["image/png", "image/jpeg"]
    data: str
    #: Accepted for wire compatibility, ignored: dims come from the image header
    #: (`agent/screen.py`, review L1) so the transcript never records a lie.
    width: int | None = Field(default=None, ge=1, le=MAX_DIMENSION)
    height: int | None = Field(default=None, ge=1, le=MAX_DIMENSION)
    source: ScreenshotSource | None = None
    #: The downscaled surrounding screen as base64 PNG (sol-window.md §8) — read by
    #: the extractor pass only, never the reasoning turn. Same never-echo posture
    #: as `data`: capped in `agent/screen.py` (1.5 MiB decoded), not here.
    context: str | None = None

    def decode(self) -> ScreenshotBlock:
        try:
            return decode_screenshot(
                media_type=self.media_type,
                data=self.data,
                width=self.width,
                height=self.height,
                source=self.source,
                context=self.context,
            )
        except ScreenshotError as exc:
            raise APIError(422, "validation_error", str(exc)) from exc


#: The turns Solus writes the words of, each with what it may not be combined with and the 422's
#: reason: a resume and a wake carry no words or pixels from the person (SOLUSDEV-317), a notice
#: nothing else at all, an answer no words but its own (SOLUSDEV-326, action-gate §Cards 4–5).
_EXCLUSIVE = (
    (
        "scene",
        ("content", "screenshot", "resume_confirmation_id", "process_prompt", "notice", "answer"),
        "a scene pick carries no content, screenshot, resume, wake, notice or answer",
    ),
    (
        "process_prompt",
        ("content", "screenshot", "resume_confirmation_id", "surface"),
        "a wake carries no content, screenshot, resume or surface",
    ),
    (
        "resume_confirmation_id",
        ("content", "screenshot"),
        "a resume carries no content or screenshot",
    ),
    (
        "notice",
        ("content", "screenshot", "resume_confirmation_id", "process_prompt", "answer", "surface"),
        "a notice carries no content, screenshot, resume, wake, answer or surface",
    ),
    (
        "answer",
        ("content", "notice", "resume_confirmation_id", "process_prompt"),
        "an answer carries no content, notice, resume or wake",
    ),
)


class MessageCreate(StrictModel):
    #: Required unless Solus writes the turn's words (`_EXCLUSIVE`, SOLUSDEV-317 §5.5).
    content: str | None = Field(default=None, min_length=1, max_length=MAX_MESSAGE_CHARS)
    #: SOLUSDEV-317 §5.5: continue after a decided command card. Mutually
    #: exclusive with `content` and `screenshot` — a resume carries no words or
    #: pixels from the person, and no user turn is stored.
    resume_confirmation_id: uuid.UUID | None = None
    #: SOLUSDEV-317 §11.2: wake SOL for a waiting interactive process. Mutually
    #: exclusive with `content`, `screenshot` and `resume_confirmation_id`.
    process_prompt: ProcessPrompt | None = None
    #: SOLUSDEV-326 (action-gate contract §Cards 4): something was plugged into the person's own
    #: machine. The server checks the device is there now and writes the turn's words itself.
    #: SOLUSDEV-330 P2: or something happened on the Live Bench (`routers/sol_bench_notice.py`).
    notice: Annotated[DeviceNotice | BenchNotice, Field(discriminator="kind")] | None = None
    #: SOLUSDEV-330 P2: the screen's SOL the turn came from. It grants nothing: it only selects
    #: the bench data block. Refused (422) with a notice (its kind selects the block) or a wake.
    surface: Literal["bench"] | None = None
    #: SOLUSDEV-330 P9 (decision 40): the id of a scene node of THIS project picked in the
    #: Simulation panel, never a path or a name; bench only; `sol_bench_scene` writes its words.
    scene: uuid.UUID | None = None
    #: SOLUSDEV-326 (§Cards 5): the person's answer to an open `ask_user` card of theirs, or
    #: their edit of an open card that shows a field. The server closes it and writes the turn's
    #: words from the chosen button and their text.
    answer: QuestionAnswer | None = None
    #: SOLX-01: how SOL may act on this message — guide (explain + point) or do
    #: (operate the tool). Guide is the safe default; per-action resolution
    #: inside a turn is the reasoning loop's refinement (SOL-02) on top of this
    #: request-level choice.
    action_mode: ActionMode = ActionMode.GUIDE
    #: A review request can reduce Build authority; prompt text cannot restore it.
    force_confirmation: StrictBool = False
    #: S1-W3: the composer's "Think harder" — the runner bumps the estimator's
    #: tier by one for this turn. Never a model name: routing stays Solus's.
    think_harder: bool = False
    #: SOLUSDEV-168: graph entities the user pointed at explicitly (the
    #: composer's `@`). Integration-agnostic on purpose — an entity id addresses
    #: any node in the graph at any depth, so one field serves Onshape, KiCad,
    #: ROS and whatever connector lands next, where a per-tool "selection" field
    #: would need widening for each.
    #:
    #: Bounded by the anchor cap ITSELF, not a copy of its value — two
    #: constants would drift. The cap is also re-applied in `turn_scope.plan_scope` rather
    #: than trusted from here: it is what bounds the neighbourhood query's DB
    #: work, so it must hold for every caller, not just this route.
    #:
    #: Checked for visibility at admission (`_validate_mentions`): an id the person's
    #: current view of THIS project cannot see — another team's, deleted, or hidden by a
    #: source view — is a 409 `stale_mentions`, the same answer as for an id that never
    #: existed, so the refusal is no cross-tenant existence oracle (the posture
    #: `agent/tools/get_entity.py` documents). `load_neighborhood` is project-scoped too.
    mentions: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_ANCHORS)
    #: SOLUSDEV-321 P0-T3: the chat's pinned nodes. A selection like `mentions` — same cap,
    #: same 409 — but kept apart from them, so the context manifest can say which it was.
    pins: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_ANCHORS)
    #: The workspace focus the SOL page sends with every turn. Sent without the person
    #: choosing it, so unlike a selection a stale id in it is dropped with its reason
    #: (`turn_scope.plan_scope`) — never a 4xx that costs them their question.
    focus: FocusIn | None = None
    #: The finding / bench robot the person asked from. Each must be one of THIS project's
    #: own live ones, else 404 `not_found` (`require_turn_targets`).
    finding_id: uuid.UUID | None = None
    robot_id: uuid.UUID | None = None
    #: SOLUSDEV-244 / HOME H3: the person's engineering conventions, read by the
    #: desktop from their own `~/.solus/preferences.json` and attached per turn.
    #: The server keeps no copy (ADR-034 amendment 2026-09-06); the schema
    #: re-applies the file's caps so a non-desktop caller cannot smuggle an
    #: unbounded document into the system prompt.
    preferences: EngineeringPreferences | None = None
    #: SOLUSDEV-252 S3: at most one screenshot per turn. Pixels live for this
    #: turn only — the transcript keeps `{width, height, app}`.
    screenshot: ScreenshotIn | None = None
    #: SOLUSDEV-319 slice 4 (sol-drive.md §2.2): the app the person summoned SOL over,
    #: from desktop main's summon snapshot. Build turns only (dropped on a Guide turn),
    #: refused on resume and wake turns, and a 422 never echoes it (`_front_app_opaque`).
    #: Not in the transcript, `sol.message` or logs — but a parked `drive.step
    #: {app: "front"}` stores its copied window binding (title included) in
    #: `tool_confirmations.args`, which the card and its decide/execute re-checks read.
    front_app: FrontAppBinding | None = None

    @field_validator("front_app", mode="wrap")
    @classmethod
    def _front_app_opaque(cls, value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
        """One opaque error for any bad `front_app`: the nested errors would echo a
        short title or name as their `input`, which the 422 handler only redacts when
        it is long. The whole object is a dict, so the handler redacts it."""
        try:
            return handler(value)
        except ValidationError:
            raise PydanticCustomError("front_app", "front_app is not a valid snapshot") from None

    @model_validator(mode="after")
    def _content_or_resume(self) -> "MessageCreate":
        if self.front_app is not None and (
            self.process_prompt is not None or self.resume_confirmation_id is not None
        ):
            raise ValueError("a resume or wake carries no front_app")
        for kind, others, reason in _EXCLUSIVE:
            if getattr(self, kind) is not None and any(
                getattr(self, other) is not None for other in others
            ):
                raise ValueError(reason)
        if self.scene is not None and self.surface != "bench":
            raise ValueError("a scene is picked on the bench surface only")
        if self.content is None and not self.solus_written():
            # Reported as the field's own `missing` error (the API.md shape a
            # required `content` always had); the error handler redacts `input`.
            raise ValidationError.from_exception_data(
                type(self).__name__,
                [{"type": "missing", "loc": ("content",), "input": {}}],
            )
        if self.front_app is not None and self.action_mode is not ActionMode.DO:
            # Security L-5: only a Build turn may put the front app before the model
            # or offer `drive.step {app: "front"}`; a Guide turn's copy is ignored.
            self.front_app = None
        return self

    def solus_written(self) -> bool:
        """Whether Solus writes this turn's words — a resume, a wake, or (SOLUSDEV-326) a notice
        or an answer — so the person's `content` is neither needed nor taken."""
        return any(getattr(self, kind) is not None for kind, _, _ in _EXCLUSIVE)


def _tool_descriptors(registry: ToolRegistry) -> list[dict[str, Any]]:
    return [d.model_dump(mode="json") for d in registry.list()]


@router.get("/tools")
async def list_tools(_ctx: ProjectCtx, registry: SolRegistryDep) -> dict[str, Any]:
    """The tool set SOL may invoke for this project — the W0-04 descriptors the model
    reads. The set is fixed by Solus code, identical for every caller in the project."""
    return envelope(_tool_descriptors(registry))


@router.post("/conversations", status_code=201)
async def create_conversation(
    body: ConversationCreate, ctx: ProjectCtx, session: SessionDep
) -> dict[str, Any]:
    require_role(ctx, Role.MEMBER)
    conversation = await SERVICE.create(
        session,
        project_id=ctx.project.id,
        team_id=ctx.team.id,
        user_id=ctx.user.id,
        title=body.title,
    )
    emit_event(
        session,
        user=ctx.user,
        event_type="sol.conversation.created",
        team_id=ctx.team.id,
        project_id=ctx.project.id,
        payload={"conversation_id": str(conversation.id)},
    )
    await session.commit()
    await session.refresh(conversation)
    return envelope(serialize_conversation(conversation))


@router.get("/conversations")
async def list_conversations(
    ctx: ProjectCtx,
    session: SessionDep,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 50,
) -> dict[str, Any]:
    stmt = SERVICE.owned_query(project_id=ctx.project.id, user_id=ctx.user.id)
    if cursor:
        stmt = stmt.where(cursor_filter(Conversation.created_at, Conversation.id, cursor))
    stmt = stmt.order_by(Conversation.created_at.desc(), Conversation.id.desc()).limit(limit + 1)
    rows = list((await session.scalars(stmt)).all())
    visible, meta = page_meta(rows, limit)
    return envelope([serialize_conversation(c) for c in visible], meta=meta)


async def _owned_or_404(
    ctx: ProjectCtx, session: SessionDep, conversation_id: uuid.UUID
) -> Conversation:
    conversation = await SERVICE.get_owned(
        session, conversation_id=conversation_id, project_id=ctx.project.id, user_id=ctx.user.id
    )
    if conversation is None:
        raise APIError(404, "not_found", "Conversation not found")
    return conversation


@router.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation_id: uuid.UUID, ctx: ProjectCtx, session: SessionDep
) -> dict[str, Any]:
    conversation = await _owned_or_404(ctx, session, conversation_id)
    return envelope(serialize_conversation(conversation))


@router.get("/conversations/{conversation_id}/turns")
async def list_turns(
    conversation_id: uuid.UUID,
    ctx: ProjectCtx,
    session: SessionDep,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 100,
) -> dict[str, Any]:
    await _owned_or_404(ctx, session, conversation_id)
    stmt = SERVICE.turns_query(
        conversation_id=conversation_id, project_id=ctx.project.id, newest_first=True
    )
    if cursor:
        stmt = stmt.where(cursor_filter(ConversationTurn.created_at, ConversationTurn.id, cursor))
    stmt = stmt.limit(limit + 1)
    rows = list((await session.scalars(stmt)).all())
    visible, meta = page_meta(rows, limit)
    return envelope([serialize_turn(t) for t in visible], meta=meta)


@router.get("/conversations/{conversation_id}/confirmations")
async def list_conversation_confirmations(
    conversation_id: uuid.UUID, ctx: ProjectCtx, session: SessionDep
) -> dict[str, Any]:
    await _owned_or_404(ctx, session, conversation_id)
    rows = await session.scalars(
        select(ToolConfirmation)
        .where(
            ToolConfirmation.conversation_id == conversation_id,
            ToolConfirmation.project_id == ctx.project.id,
            ToolConfirmation.team_id == ctx.team.id,
            ToolConfirmation.user_id == ctx.user.id,
            ToolConfirmation.status == ConfirmationStatus.PENDING,
            ToolConfirmation.expires_at > utcnow(),
        )
        .order_by(ToolConfirmation.created_at, ToolConfirmation.id)
    )
    return envelope(
        [
            {
                "confirmation_id": str(row.id),
                "tool": row.tool,
                "summary": row.summary,
                "preview": row.preview,
                "expires_at": row.expires_at.isoformat(),
                # SOLUSDEV-326: the card stored when it parked, null when its tool authors none.
                "card": row.card,
            }
            for row in rows
        ]
    )


@router.patch("/conversations/{conversation_id}")
async def rename_conversation(
    conversation_id: uuid.UUID, body: ConversationRename, ctx: ProjectCtx, session: SessionDep
) -> dict[str, Any]:
    """Rename an owned conversation (SOLUSDEV-233 sidebar context menu)."""
    require_role(ctx, Role.MEMBER)
    conversation = await _owned_or_404(ctx, session, conversation_id)
    conversation.title = body.title
    emit_event(
        session,
        user=ctx.user,
        event_type="sol.conversation.renamed",
        team_id=ctx.team.id,
        project_id=ctx.project.id,
        # Identifier only — titles are user-authored text (§7 event hygiene).
        payload={"conversation_id": str(conversation_id)},
    )
    await session.commit()
    await session.refresh(conversation)
    return envelope(serialize_conversation(conversation))


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(
    conversation_id: uuid.UUID, ctx: ProjectCtx, session: SessionDep
) -> Response:
    require_role(ctx, Role.MEMBER)
    conversation = await _owned_or_404(ctx, session, conversation_id)
    conversation.deleted_at = utcnow()
    await session.commit()
    return Response(status_code=204)


def _tool_turn_summary(
    call: dict[str, Any], result: dict[str, Any], parked_tools: frozenset[str] = frozenset()
) -> str:
    """What the NEXT turn's model is told this call did.

    A parked call is not a failed one. It comes back UNAUTHORIZED because the
    gate refused to run it *yet* — but recording that verbatim told the model
    `"onshape.add_feature → unauthorized"`, and `ConversationService.history`
    replays every role, so on the next message SOL was shown its own write as
    FAILED even when the person had approved it seconds earlier. A model that
    believes its change did not land will propose it again.
    """
    tool = str(call.get("tool", "tool"))
    if result.get("ok"):
        return f"{tool} → ok"
    # Keyed on what the gate ACTUALLY parked this turn, never on the error code:
    # UNAUTHORIZED is also what a revoked grant returns, and the two must not
    # read the same in the transcript.
    if tool in parked_tools:
        return f"{tool} → parked, awaiting your approval"
    return f"{tool} → {(result.get('error') or {}).get('code', 'error')}"


def _action_key(call: ToolCall) -> str:
    """The identity of a proposed ACTION, for per-turn deduplication.

    Tool plus arguments, canonically ordered — two calls that would do the same
    thing are the same action however the model happened to order the keys.
    """
    return f"{call.tool}:{json.dumps(call.args, sort_keys=True, default=str)}"


def _refusal_result(call_id: str, message: str) -> ToolResult:
    return ToolResult.failure(
        call_id, ToolError(code=ToolErrorCode.UNAUTHORIZED, message=message, retryable=False)
    )


def _tool_turn_attrs(
    call: dict[str, Any], result: dict[str, Any], parked_ids: Mapping[str, str]
) -> dict[str, Any]:
    """A tool row's attrs. Redacted before persistence, not just before model context:
    this row is served back out of /turns to the browser, so a secret-shaped tool value
    would otherwise sit in Postgres in the clear AND render in the UI (SOLUS-RUN-01).
    SOLUSDEV-330: a parked call names its card, so a decision clicked while this turn
    still streamed is replayed after it (`history_evidence.settle_decisions`)."""
    attrs = redact_value(
        {"call": call, "result": result},
        allowed_paths=call_display_paths(call.get("tool"), call.get("args")),
    )
    card = parked_ids.get(str(result.get("call_id")))
    return attrs if card is None else {**attrs, "parked_confirmation_id": card}


async def _persist_turn(
    *,
    sessionmaker: async_sessionmaker[Any],
    conversation_id: uuid.UUID,
    project_id: uuid.UUID,
    team_id: uuid.UUID,
    user_id: uuid.UUID,
    sol_mode: str,
    action_mode: str,
    tool_turns: list[tuple[dict[str, Any], dict[str, Any]]],
    final_text: str,
    aborted: str | None,
    parked_tools: frozenset[str] = frozenset(),
    assistant_attrs: dict[str, Any] | None = None,
    parked_ids: Mapping[str, str] | None = None,
) -> uuid.UUID:
    """Persist the completed turn (tool turns + the assistant turn) in a FRESH session and
    log the interaction. Returns the assistant turn id for the `done` marker."""
    async with sessionmaker() as session:
        for call, result in tool_turns:
            await SERVICE.append_turn(
                session,
                conversation_id=conversation_id,
                project_id=project_id,
                role=TurnRole.TOOL,
                content=_tool_turn_summary(call, result, parked_tools),
                # Redacted before persistence, not just before model context:
                # this row is served back out of /turns to the browser, so a
                # secret-shaped tool value would otherwise sit in Postgres in the
                # clear AND render in the UI (SOLUS-RUN-01).
                attrs=_tool_turn_attrs(call, result, parked_ids or {}),
            )
        assistant = await SERVICE.append_turn(
            session,
            conversation_id=conversation_id,
            project_id=project_id,
            role=TurnRole.ASSISTANT,
            content=final_text,
            attrs={
                "sol_mode": sol_mode,
                "action_mode": action_mode,
                "tool_calls": len(tool_turns),
                "aborted": aborted,
                **(assistant_attrs or {}),
            },
        )
        user = await session.get(User, user_id)
        if user is not None:
            # agent.tool_invoked (agent-tool contract §7): emitted by the loop
            # that holds the request context, one per dispatched call —
            # identifiers, mode, and outcome only, never argument values.
            for call, result in tool_turns:
                emit_event(
                    session,
                    user=user,
                    event_type="agent.tool_invoked",
                    team_id=team_id,
                    project_id=project_id,
                    payload={
                        "tool": call.get("tool"),
                        "call_id": call.get("call_id"),
                        "action_mode": action_mode,
                        "ok": result.get("ok"),
                        **_failure_fields(result),
                    },
                )
            emit_event(
                session,
                user=user,
                event_type="sol.turn.completed",
                team_id=team_id,
                project_id=project_id,
                payload={
                    "conversation_id": str(conversation_id),
                    "tool_calls": len(tool_turns),
                    "aborted": aborted,
                    # SOLUSDEV-321: who answered (the first tier) and the budget the turn
                    # reached — fixed names and counts, null when the turn had neither.
                    "answer_source": (assistant_attrs or {}).get("answer_source"),
                    "budget_reached": (assistant_attrs or {}).get("budget_reached"),
                    # SOLUSDEV-326: how much thought summary the turn showed — a count only.
                    "thinking_chars": sum(
                        len(segment)
                        for segment in ((assistant_attrs or {}).get("thinking") or {}).get(
                            "segments", []
                        )
                    ),
                },
            )
        await session.commit()
        return assistant.id


def _thinking_attr(transcript: "_TurnTranscript") -> dict[str, Any]:
    """SOLUSDEV-326: `{"thinking": {segments, ms}}` when the turn thought aloud, else {}."""
    thinking = transcript.thinking_attrs()
    return {"thinking": thinking} if thinking is not None else {}


async def _close_runner(stream: AsyncIterator[AgentEvent]) -> None:
    close = getattr(stream, "aclose", None)
    if close is not None:
        try:
            await _bounded_await(close(), 5.0)
        except (TimeoutError, RuntimeError):
            logger.warning("SOL runner cleanup did not complete within its bound")


async def _cleanup_turn(
    stream: AsyncIterator[AgentEvent], turn_sync: OnshapeTurnSync | None
) -> None:
    async def cleanup() -> None:
        await _close_runner(stream)
        if turn_sync is not None:
            await turn_sync.flush()

    try:
        await _bounded_await(cleanup(), 5.0)
    except TimeoutError:
        logger.warning("Turn cleanup grace expired; durable holds will recover")


def _consume_task(task: asyncio.Future[Any]) -> None:
    if not task.cancelled():
        task.exception()


async def _bounded_await(awaitable: Any, seconds: float) -> Any:
    task = asyncio.ensure_future(awaitable)
    task.add_done_callback(_consume_task)
    try:
        done, _ = await asyncio.wait({task}, timeout=max(0.0, seconds))
        if not done:
            raise TimeoutError
        return task.result()
    finally:
        if not task.done():
            task.cancel()


async def _bounded_events(
    stream: AsyncIterator[AgentEvent], seconds: Callable[[], float]
) -> AsyncIterator[AgentEvent]:
    """The stream's events until `seconds()` after the start, asked again for each event: a KiCad
    design turn's allowance grows once it has edited the design (SOLUSDEV-341)."""
    clock = asyncio.get_running_loop().time
    started = clock()
    while True:
        try:
            event = await _bounded_await(anext(stream), started + seconds() - clock())
        except StopAsyncIteration:
            return
        yield event


def _abort_code(error: BaseException) -> str:
    return "timeout" if isinstance(error, TimeoutError) else "cancelled"


def _abort_event(code: str, error: BaseException | None) -> AgentEvent:
    if code == "cancelled":
        assert error is not None
        raise error
    return AgentEvent.error(code, _ABORT_MESSAGES[code])


@dataclass
class _TurnTranscript:
    """What a turn's streamed events leave behind to persist: each tool call paired with
    its result, and the final message text."""

    pending: dict[str, dict[str, Any]] = field(default_factory=dict)
    tool_turns: list[tuple[dict[str, Any], dict[str, Any]]] = field(default_factory=list)
    final_text: str = ""
    tool_calls: int = 0
    #: SOLUSDEV-326: the turn's thought summary, one segment per stretch between tool calls —
    #: already masked and bounded by the runtime (agent/thinking.py).
    thinking: list[str] = field(default_factory=list)
    #: How many tool calls preceded each segment, so a reload places it among the steps.
    thinking_after: list[int] = field(default_factory=list)
    #: Whether the next `thinking` frame continues the last segment (no tool call since).
    thinking_open: bool = False
    #: Seconds spent inside thought segments — the time between tool calls is not thinking.
    thinking_seconds: float = 0.0
    #: Monotonic time of the last `thinking` frame.
    thinking_last: float | None = None

    def thinking_attrs(self) -> dict[str, Any] | None:
        """What the assistant turn stores of the thought (`attrs.thinking`), or None: the
        segments, how many tool calls preceded each (`after`), and how long SOL spent thinking —
        so a reload places each segment among the turn's steps as the live turn did."""
        if not self.thinking:
            return None
        # Masked again WHOLE: the frames were masked one by one, and a stored segment is served
        # back on every reload (security review M1).
        segments = [redact_text(segment) for segment in self.thinking]
        return {
            "segments": segments,
            "after": list(self.thinking_after),
            "ms": int(self.thinking_seconds * 1000),
        }

    def _note_thinking(self, text: str) -> None:
        # The runtime's relay already holds a turn to the cap; this keeps the stored copy bounded
        # whichever runner streamed the frames (security review L4).
        text = text[: THINKING_TURN_CAP - sum(len(segment) for segment in self.thinking)]
        if not text:
            return
        now = time.monotonic()
        if self.thinking_open and self.thinking_last is not None:
            self.thinking_seconds += now - self.thinking_last
            self.thinking[-1] += text
        else:
            self.thinking.append(text)
            self.thinking_after.append(self.tool_calls)
        self.thinking_last = now
        self.thinking_open = True

    def record(self, event: AgentEvent, max_tool_calls: int) -> bool:
        """Note `event`; False when it is the tool call past the loop guard, which is
        then NOT recorded (the turn aborts before it streams)."""
        if event.type is AgentEventType.THINKING:
            self._note_thinking(event.data["text"])
            return True
        if event.type is AgentEventType.TOOL_CALL:
            self.thinking_open = False  # the next thought is a new segment
            self.tool_calls += 1
            # Loop guard enforced HERE, independent of the runner: a runaway
            # (real, model-driven) runner is cut off by the plumbing, not by
            # its own restraint.
            if self.tool_calls > max_tool_calls:
                return False
            self.pending[event.data["call_id"]] = event.data
        elif event.type is AgentEventType.TOOL_RESULT:
            self.tool_turns.append((self.pending.get(event.data["call_id"], {}), event.data))
        elif event.type is AgentEventType.MESSAGE:
            self.final_text = event.data["content"]
        return True

    def is_kicad_write(self, event: AgentEvent) -> bool:
        """Whether `event` is the result of a KiCad design write (parked or run)."""
        if event.type is not AgentEventType.TOOL_RESULT:
            return False
        call = self.pending.get(event.data["call_id"], {})
        return is_kicad_design_write(str(call.get("tool", "")))


class _TurnBounds:
    """The turn's ceilings at the stream: the mode's, or a KiCad design turn's once it has edited
    the design (SOLUSDEV-341), as the runner's own budget does."""

    def __init__(self, mode: ActionMode) -> None:
        self._mode = mode
        self.limits = turn_limits(mode)

    def seconds(self) -> float:
        return self.limits.timeout_seconds

    def raise_for_kicad_design(self) -> None:
        self.limits = kicad_design_limits(self.limits, self._mode)


def _note_parked(
    parked: Iterable[ParkedCall], parked_tools: set[str], parked_ids: dict[str, str]
) -> None:
    """M184: each card's tool, and (SOLUSDEV-330) which card each parked call made."""
    for p in parked:
        if p.confirmation_id is not None:
            parked_tools.add(p.tool)
            parked_ids[p.result.call_id] = str(p.confirmation_id)


def _drain_parked(
    parked: list[ParkedCall], parked_tools: set[str], parked_ids: dict[str, str]
) -> Iterator[str]:
    """SOLUS-ONS-A5: a call the gate parked streams straight after its result, so the
    client can show the concrete action and offer approve/reject inline. Each card is
    noted as it is popped (the drained list names none)."""
    _note_parked(parked, parked_tools, parked_ids)
    while parked:
        request = parked.pop(0)
        yield format_sse(
            AgentEvent.tool_confirmation(
                confirmation_id=str(request.confirmation_id),
                tool=request.tool,
                args=request.args,
                summary=request.summary,
                preview=request.preview,
                card=request.card,
            )
        )


async def _run_and_persist(
    *,
    runner: AgentRunnerDep,
    ctx: AgentRunContext,
    sessionmaker: async_sessionmaker[Any],
    conversation_id: uuid.UUID,
    project_id: uuid.UUID,
    team_id: uuid.UUID,
    user_id: uuid.UUID,
    sol_mode: str,
    action_mode: str,
    parked: list[ParkedCall],
    turn_sync: OnshapeTurnSync | None = None,
    assistant_attrs: dict[str, Any] | None = None,
) -> AsyncIterator[str]:
    """Stream the runner's events and, once the turn completes, persist the tool and
    assistant turns in a FRESH session (the request session is gone by the time the
    response body streams). The turn is bounded at the seam by a tool-call loop guard and
    a wall-clock timeout (§7). Any failure is logged server-side and surfaced only as a
    generic, author-safe `error` event — never a traceback (§7)."""
    transcript = _TurnTranscript()
    aborted: str | None = None
    abort_error: BaseException | None = None
    #: SOLUSDEV-321: what the streamed frames say about the turn — a first-tier answer's envelope
    #: (P1-T2), a budget the turn reached (P1-T3) — stored on the assistant turn.
    answered: dict[str, Any] = {}
    #: M184: each parked card's tool, kept as the card is popped (the drained list names none).
    parked_tools: set[str] = set()
    parked_ids: dict[str, str] = {}
    bounds = _TurnBounds(ctx.action_mode)
    stream = runner.run(ctx)
    try:
        try:
            started = asyncio.get_running_loop().time()
            async with asyncio.timeout(bounds.seconds()) as clock:
                async for event in _bounded_events(stream, bounds.seconds):
                    answered = {**answered, **persisted_answer(event, answered)}
                    if not transcript.record(event, bounds.limits.tool_calls):
                        aborted = "loop_limit"
                        break
                    if transcript.is_kicad_write(event) and (
                        event.data["call_id"] in ctx.executed_build_calls
                    ):
                        bounds.raise_for_kicad_design()
                        clock.reschedule(started + bounds.seconds())
                    yield format_sse(event)
                    for frame in _drain_parked(parked, parked_tools, parked_ids):
                        yield frame
        except (TimeoutError, asyncio.CancelledError, GeneratorExit) as error:
            aborted = _abort_code(error)
            abort_error = error
        except ProviderRefusalError as error:
            # SOLUSDEV-319: deterministic, so a bounded abort — the tool turns that already ran
            # are kept. Only the validated category is logged, never provider text.
            logger.warning(
                "SOL turn refused by the model conversation_id=%s category=%s",
                conversation_id,
                error.category,
            )
            aborted, abort_error = "model_refused", error
        finally:
            await _cleanup_turn(stream, turn_sync)

        _note_parked(parked, parked_tools, parked_ids)  # any an abort left unstreamed
        # Persist whatever completed — for a clean turn OR a bounded abort (a truncated
        # transcript is still worth keeping). A hard failure below falls to the outer except.
        done_turn_id = await _persist_turn(
            sessionmaker=sessionmaker,
            conversation_id=conversation_id,
            project_id=project_id,
            team_id=team_id,
            user_id=user_id,
            sol_mode=sol_mode,
            action_mode=action_mode,
            tool_turns=transcript.tool_turns,
            final_text=transcript.final_text,
            aborted=aborted,
            parked_tools=frozenset(parked_tools),
            parked_ids=parked_ids,
            assistant_attrs={
                **(assistant_attrs or {}),
                **answered,
                **_thinking_attr(transcript),
            },
        )
        if aborted is not None:
            yield format_sse(_abort_event(aborted, abort_error))
        yield format_sse(
            AgentEvent.done(conversation_id=str(conversation_id), turn_id=str(done_turn_id))
        )
    except Exception as exc:
        yield _turn_failure_sse(exc, conversation_id)


async def _validate_mentions(
    session: SessionDep, project_id: uuid.UUID, mentions: list[uuid.UUID]
) -> None:
    """The person's selections (`mentions` and `pins` alike) must all be visible in their
    current view of this project, else 409 — the same answer whether an id is another
    team's, deleted, hidden by a source view, or never existed."""
    wanted = set(mentions)
    if wanted - await visible_entity_ids(session, project_id, wanted):
        raise APIError(
            409,
            "stale_mentions",
            "The selected source view changed. Refresh and select these mentions again.",
        )


async def _record_build_outcome(
    request: Request,
    background_tasks: BackgroundTasks,
    settings: SettingsDep,
    ctx: ProjectCtx,
    sessionmaker: async_sessionmaker[AsyncSession],
    call: ToolCall,
    result: ToolResult,
    turn_sync: OnshapeTurnSync | None = None,
) -> ToolResult:
    """Record Build provenance and retain the normal post-write graph sync path."""
    if turn_sync is not None:
        result = turn_sync.outcome(call, result)
    if result.ok and turn_sync is None:
        graph_sync = await schedule_onshape_write_sync(
            sessionmaker,
            project_id=ctx.project.id,
            team_id=ctx.team.id,
            tool_name=call.tool,
            args=call.args,
            store=getattr(request.app.state, "integration_store", None),
            enqueue=sync_enqueuer(request, background_tasks, settings, ctx),
        )
        if graph_sync is not None and result.value is not None:
            result = result.model_copy(update={"value": {**result.value, "graph_sync": graph_sync}})
    try:
        async with sessionmaker() as recording:
            await _feed_back_outcome(
                recording,
                call.tool,
                result,
                user_id=ctx.user.id,
                team_id=ctx.team.id,
                project_id=ctx.project.id,
            )
            # §10.1: an auto-run command reports like an approved one, `auto: true`.
            value = result.value if result.ok and isinstance(result.value, dict) else None
            for event_type, payload in (
                completion_events(call.tool, call.args, value, auto=True) if value else []
            ):
                emit_event(
                    recording,
                    user=ctx.user,
                    event_type=event_type,
                    team_id=ctx.team.id,
                    project_id=ctx.project.id,
                    payload=payload,
                )
            emit_event(
                recording,
                user=ctx.user,
                event_type="sol.build_action_executed",
                team_id=ctx.team.id,
                project_id=ctx.project.id,
                payload={
                    "tool": call.tool,
                    "call_id": call.call_id,
                    "authorization_origin": "build_policy",
                    "ok": result.ok,
                },
            )
            # SOLUSDEV-321 P8: an auto-run is a decision too — one `accepted_auto` outcome row.
            await record_outcome(
                recording,
                ctx,
                tool=call.tool,
                args=call.args,
                decision="accepted_auto",
                bridge=request.app.state.bridge_sessions,
            )
            await recording.commit()
    except Exception:
        logger.warning("Build outcome recording failed for %s", call.tool)
    return result


async def _resume_ticket(
    session: AsyncSession, ctx: ProjectCtx, conversation_id: uuid.UUID, body: MessageCreate
) -> ResumeTicket | None:
    if body.resume_confirmation_id is None:
        return None
    return await check_resume(
        session,
        confirmation_id=body.resume_confirmation_id,
        conversation_id=conversation_id,
        project_id=ctx.project.id,
        team_id=ctx.team.id,
        user_id=ctx.user.id,
    )


async def _turn_prompt(
    session: AsyncSession,
    ctx: ProjectCtx,
    conversation_id: uuid.UUID,
    body: MessageCreate,
    bridge: BridgeSessionRegistry,
    call_cap_bytes: int,
    bench: BenchTurn | None = None,
) -> tuple[str, ResumeTicket | None, WakeTicket | None]:
    """The turn's prompt: the person's words, or the Solus-authored instruction
    of a resume (§5.5) or a wake (§11.2), or the words Solus writes for a device
    notice or an answer (SOLUSDEV-326) or a bench notice (SOLUSDEV-330), each admitted by
    its own checks."""
    continuing = body.solus_written()
    content = "" if continuing else (body.content or "").strip()
    if not continuing and not content:
        raise APIError(422, "validation_error", "Message content must not be blank")
    await _owned_or_404(ctx, session, conversation_id)
    ticket = await _resume_ticket(session, ctx, conversation_id, body)
    if ticket is not None:
        return resume_prompt(ticket), ticket, None
    if body.process_prompt is not None:
        wake = await check_wake(
            session,
            bridge,
            ctx,
            conversation_id,
            body.process_prompt,
            call_cap_bytes=call_cap_bytes,
        )
        return wake_prompt(wake), None, wake
    if isinstance(body.notice, BenchNotice):
        assert bench is not None  # `bench_turn` builds one for every bench notice
        return await bench.prompt(session, ctx, body.notice), None, None
    if body.notice is not None:
        return await notice_prompt(session, ctx, body.notice), None, None
    if body.answer is not None:
        return await answer_prompt(session, ctx, conversation_id, body.answer), None, None
    if body.scene is not None:
        return await scene_prompt(session, ctx, body.scene), None, None
    return content, None, None


async def _admit_resume(
    session: AsyncSession, ctx: ProjectCtx, conversation_id: uuid.UUID, ticket: ResumeTicket
) -> None:
    """SOLUSDEV-317 §5.5: claim the resume (after the budget pre-flight, so a
    402/429 never consumes it) and log it. No user turn is stored."""
    await claim_resume(session, ticket, conversation_id=conversation_id, project_id=ctx.project.id)
    emit_event(
        session,
        user=ctx.user,
        event_type="sol.turn_resumed",
        team_id=ctx.team.id,
        project_id=ctx.project.id,
        payload={
            "confirmation_id": str(ticket.confirmation_id),
            "tool": ticket.tool,
            "chain": ticket.chain,
        },
    )


async def _admit_message(
    session: AsyncSession,
    ctx: ProjectCtx,
    conversation_id: uuid.UUID,
    content: str,
    body: MessageCreate,
    attribution: Any,
    screenshot: ScreenshotBlock | None,
    bench: BenchTurn | None = None,
) -> None:
    """The person's turn (SOLUSDEV-326): a device notice is Solus-authored and logs no message;
    an answer closes its card (a question, or an edited card) in the same transaction as the
    turn that answers it, after the budget gates, so a refused turn never spends the card.
    SOLUSDEV-330: a bench notice is Solus-authored too, and claims its limits here."""
    if isinstance(body.notice, BenchNotice):
        assert bench is not None  # `bench_turn` builds one for every bench notice
        await bench.record(session, ctx, conversation_id, content, body.notice)
        return
    if body.notice is not None:
        await record_notice(session, ctx, conversation_id, content, body.notice)
        return
    if body.scene is not None:
        await record_scene(session, ctx, conversation_id, content, body.scene)
        return
    answered = None
    if body.answer is not None:
        answered = await close_question(session, ctx, conversation_id, body.answer)
    await _record_user_message(
        session, ctx, conversation_id, content, body, attribution, screenshot, answered
    )


async def _record_user_message(
    session: AsyncSession,
    ctx: ProjectCtx,
    conversation_id: uuid.UUID,
    content: str,
    body: MessageCreate,
    attribution: Any,
    screenshot: ScreenshotBlock | None,
    answered: dict[str, Any] | None = None,
) -> None:
    # Phase 4 H2: the transcript stores the ORIGINAL text with the attribution
    # on `attrs`; the Solus-authored framing exists only in model input. S3: a
    # screenshot leaves dims + app only — never pixels (sol-window.md §8.3).
    # Phase 4: a resume claim re-checks for a newer message under this same lock.
    await lock_conversation(session, conversation_id, ctx.project.id)
    user_attrs: dict[str, Any] = {}
    if answered is not None:
        # SOLUSDEV-326: which card this turn answers and with which button; an edit says so.
        user_attrs["answer"] = answered
    if attribution:
        user_attrs["extension_slug"] = attribution.slug
    if screenshot is not None:
        user_attrs["screenshot"] = screenshot.summary()
    await SERVICE.append_turn(
        session,
        conversation_id=conversation_id,
        project_id=ctx.project.id,
        role=TurnRole.USER,
        content=content,
        attrs=user_attrs or None,
    )
    emit_event(
        session,
        user=ctx.user,
        event_type="sol.message",
        team_id=ctx.team.id,
        project_id=ctx.project.id,
        payload={
            "conversation_id": str(conversation_id),
            "chars": len(content),
            # SOLUSDEV-244: how much the person's conventions add to the system
            # prompt this turn — a COUNT for cost attribution, never the text.
            "preference_chars": (
                sum(len(v) for v in body.preferences.prompt_payload().values())
                if body.preferences is not None
                else 0
            ),
            # S3: a flag for cost/usage attribution — never dims, title or pixels.
            "screenshot": screenshot is not None,
        },
    )
    if body.front_app is not None:
        # sol-drive.md §2.2: two booleans — never the title, name or bundle id.
        emit_event(
            session,
            user=ctx.user,
            event_type="sol.front_app_attached",
            team_id=ctx.team.id,
            project_id=ctx.project.id,
            payload=attached_event(body.front_app),
        )


@router.post("/conversations/{conversation_id}/messages")
async def post_message(
    request: Request,
    background_tasks: BackgroundTasks,
    conversation_id: uuid.UUID,
    body: MessageCreate,
    ctx: ProjectCtx,
    session: SessionDep,
    sessionmaker: SessionMakerDep,
    systems: SolSystemsDep,
    runner: AgentRunnerDep,
    settings: SettingsDep,
    secret_store: SecretStoreDep,
    registry: SolRegistryDep,
    # SOLUSDEV-235 (extensions.md §9): `X-Solus-Extension` resolved as a
    # dependency, so an unauthorized header is 403 `scope_denied` BEFORE admission.
    attribution: ExtensionAttribution,
    bridge: BridgeSessionsDep,
) -> StreamingResponse:
    """Append the user's message and stream SOL's reply as Server-Sent Events. The user
    turn is persisted (and the interaction logged) BEFORE streaming; the assistant/tool
    turns are persisted as the stream completes."""
    require_role(ctx, Role.MEMBER)
    # SOLUSDEV-330 P2: None unless the turn says `surface: "bench"` or carries a bench notice.
    bench = bench_turn(request.app.state, body)
    noticed = bench if isinstance(body.notice, BenchNotice) else None
    content, ticket, wake = await _turn_prompt(
        session, ctx, conversation_id, body, bridge, settings.bridge_tool_call_max_bytes, bench
    )
    # SOLUSDEV-326/330: the server forces confirmation on every turn the person did not type.
    # A device notice is started by a plug-in and carries a device-chosen serial, a wake carries
    # an interactive program's own output, any resume (a card, a command, an approved action)
    # continues one, and a scene pick (SOLUSDEV-330 P9) is written here from a stored node; none
    # may auto-run an owned write because a client left `force_confirmation` off. A wake keeps
    # only the code-owned bare Enter to its own process (`enter_only_process`). Every typed
    # turn — an answer to a question included — keeps the flag its surface sent.
    force_confirmation = (
        body.force_confirmation
        or body.notice is not None
        or ticket is not None
        or wake is not None
        or body.scene is not None
    )
    # S3: decode + sniff BEFORE admission — a bad attachment is a 422, not a spent turn.
    screenshot = body.screenshot.decode() if body.screenshot is not None else None

    # Both before any spend. Pins are selections like mentions (409); the finding and the
    # robot must be this project's own (404). The focus is checked later, by the runtime,
    # and a stale id in it is dropped there rather than refused here.
    await _validate_mentions(session, ctx.project.id, [*body.mentions, *body.pins])
    await require_turn_targets(
        session, ctx.project.id, finding_id=body.finding_id, robot_id=body.robot_id
    )

    # BUDGET GATE (SOLUS-RUN-01). `track_cost` needs NO wiring here — the gateway
    # fires it per model call from inside CompletionStream._finalize, which is the
    # point of that chokepoint. What belongs here is the PRE-FLIGHT, and its value
    # is a correct status code rather than enforcement: `assert_can_spend` already
    # runs per call inside the gateway, but it runs mid-stream, after the SSE
    # response has opened, so a user out of credits would get an error frame
    # instead of a 402 (CLAUDE.md §7; ADR-019/024).
    estimate = SOL_TURN_CREDIT_ESTIMATE + (SCREENSHOT_EXTRA_CREDITS if screenshot else 0)
    if not await has_sufficient_credits(ctx.user.id, estimate, session=session):
        raise APIError(402, "insufficient_credits", "Not enough credits for a SOL turn")
    # SEC-H3 (SOL-02 review): the context pull fires graph + pgvector work
    # BEFORE the first model round reaches the gateway's cap, so turn admission
    # is frequency-gated here too. This records the turn as one admission (the
    # gateway still records each model round — deliberate, both consume real
    # capacity). The cap fails CLOSED: with Redis unset, erroring or slower
    # than gates.REDIS_TIMEOUT_SECONDS it runs on gates.py's per-process local
    # window, so the limit holds per API process instead of fleet-wide.
    try:
        await check_frequency_cap(
            ctx.user.id,
            redis=getattr(request.app.state, "redis", None),
            limits=_ORCHESTRATION_LIMITS,
            session=session,
        )
    except FrequencyCapExceededError as exc:
        raise APIError(429, "frequency_cap", "Too many SOL turns right now; slow down.") from exc
    if wake is not None:
        # §11.2: BEFORE the history read, so the tail is this turn's fenced evidence.
        await admit_wake(session, ctx, conversation_id, wake)
    prior = await SERVICE.history(
        session, conversation_id=conversation_id, project_id=ctx.project.id
    )
    history = tuple(
        TurnView(role=role, content=content)
        for role, content in enrich_history(
            settle_decisions([(t.role.value, t.content, t.attrs) for t in prior])
        )
    )
    if ticket is not None:
        await _admit_resume(session, ctx, conversation_id, ticket)
    elif wake is None:
        await _admit_message(
            session, ctx, conversation_id, content, body, attribution, screenshot, bench
        )
    await session.commit()
    # sol-drive.md §2.2: `drive.step` offers `front` only for this turn's drivable,
    # window-bound front app, rebuilt on the caller's own companion scope.
    registry = with_front_app(
        registry,
        body.front_app,
        sessionmaker,
        ctx.project.id,
        bridge=bridge,
        user_id=ctx.user.id,
        team_id=ctx.team.id,
        call_cap_bytes=settings.bridge_tool_call_max_bytes,
        secret_store=secret_store,
        redis=getattr(request.app.state, "redis", None),
        enqueue=getattr(request.app.state, "enqueue", None),
        budget=_drive_budget(settings),
    )

    # Scope is bound by Solus code, before the runner sees any user content (§7) —
    # in `deps.get_sol_registry`, which is the ONE place a registry is built (above, only
    # `drive.step` is rebuilt for the turn's front app, on the same server-derived scope).
    parked_calls: list[ParkedCall] = []
    #: What this turn has already parked, keyed by the concrete action. The loop
    #: keeps running after a park, so a model that re-proposes would otherwise
    #: mint a second identical row, a second card, and a second LIVE preview read
    #: against the customer's CAD. One action, one card.
    parked_by_action: dict[str, ParkedCall] = {}

    async def park(call: ToolCall) -> ParkedCall | None:
        """SOLUS-ONS-A5: park a destructive call instead of running it.

        Its own session, because the turn streams long after this request's
        session is done with; committed immediately so the confirmation is
        approvable the moment the client sees the event.
        """
        already = parked_by_action.get(_action_key(call))
        if already is not None:
            # Deliberately NOT a fresh park: same confirmation, and a message
            # that tells the model this exact action is already waiting.
            return replace(
                already,
                result=_refusal_result(
                    call.call_id,
                    f"{call.tool} was already proposed earlier in this turn and is "
                    f"waiting for the person to approve it. Do not propose it again.",
                ),
            )
        async with sessionmaker() as parking:
            parked = await request_confirmation(
                parking,
                registry,
                call,
                project_id=ctx.project.id,
                team_id=ctx.team.id,
                user_id=ctx.user.id,
                conversation_id=conversation_id,
                # SOLUSDEV-326: the card keeps its Guide-mode `more` only for a Guide reader.
                sol_mode=ctx.user.sol_mode,
            )
            await parking.commit()
        # An invalid-args refusal carries no confirmation_id — nothing was
        # parked, so nothing streams a confirmation frame (SEC-H3).
        if parked is not None and parked.confirmation_id is not None:
            parked_calls.append(parked)
            parked_by_action[_action_key(call)] = parked
        return parked

    # SOLUSDEV-251: vendor-documented tool knowledge rides each mapped write
    # tool's description as a fenced note (global table, never project data).
    descriptors = with_knowledge_notes(tuple(registry.list()), await load_knowledge_notes(session))
    routine_policy = BuildExecutionPolicy(
        registry,
        body.action_mode,
        force_confirmation=force_confirmation,
        # Only the force the wake itself added is lifted, for a bare Enter to the process that
        # woke the turn: a surface that asked for every card (the Hardware page always does)
        # keeps Enter on a card too, and so does an Enter the model aims at another process.
        enter_only_process=(
            wake.process_id if wake is not None and not body.force_confirmation else None
        ),
    )
    turn_sync = create_turn_sync(request, settings, ctx, sessionmaker)

    async def routine_outcome(call: ToolCall, result: ToolResult) -> ToolResult:
        return await _record_build_outcome(
            request, background_tasks, settings, ctx, sessionmaker, call, result, turn_sync
        )

    # SOLUSDEV-321 P0-T5: layer 2's per-request reads. The machine is the caller's OWN live
    # companion session (server-derived scope), never an id the client sent.
    card = await card_inputs(
        session,
        project_id=ctx.project.id,
        user_id=ctx.user.id,
        live=bridge.get(ctx.user.id, ctx.team.id, ctx.project.id),
        cache=request.app.state.project_card_cache,
        sessions=getattr(request.app.state, "bench_sessions", None),
        connectors=request.app.state.connector_registry,
    )
    run_ctx = AgentRunContext(
        prompt=content,
        # Descriptors + a gated, MODE-WRAPPED dispatcher, never the registry
        # itself: a runner holds nothing it could invoke ungated (CLAUDE.md §7)
        # and, in guide mode, nothing that could mutate (SOLX-01).
        tools=descriptors,
        dispatch=with_conversation(
            build_mode_dispatch(
                body.action_mode,
                descriptors,
                build_dispatch(
                    registry,
                    park,
                    routine_policy=routine_policy,
                    routine_outcome=routine_outcome,
                    routine_start=turn_sync.start,
                ),
                # SOLUSDEV-322 P2-T2: Guide consults a tool's per-call hook too.
                registry=registry,
            ),
            # SOLUSDEV-326: `ask_user` files its question into THIS conversation, the one
            # `_turn_prompt` verified the caller owns — never one a model or client names.
            conversation_id,
        ),
        executed_build_calls=routine_policy.executed_calls,
        systems=systems,
        project_id=ctx.project.id,
        sol_mode=ctx.user.sol_mode,
        # SOLUSDEV-233: reaches the prompt only as a fenced data block.
        custom_instruction=ctx.user.sol_custom_instruction,
        # SOLUSDEV-244: labelled sections only, fenced by the prompt builder.
        engineering_preferences=(
            body.preferences.prompt_payload()
            if body.preferences is not None and not body.preferences.is_empty()
            else None
        ),
        # SOLUSDEV-321 P6: the register's levels, the person's stated ones winning per domain.
        expertise=await turn_expertise(
            session,
            ctx.project.id,
            ctx.user.id,
            body.preferences.expertise if body.preferences is not None else None,
        ),
        action_mode=body.action_mode,
        # SOLUSDEV-326: every action parks a card (the Hardware page always asks), so the prompt
        # says so.
        force_confirmation=force_confirmation,
        think_harder=body.think_harder,
        # Entities the user pointed at with `@`. They lead the neighbourhood's
        # anchors, so SOL grounds on the node meant rather than the one
        # similarity search happened to rank first.
        mentions=tuple(body.mentions),
        # SOLUSDEV-321 P0-T3: the rest of the anchors, each kept apart so the planner can
        # say why it looked where it did. The history ids come from the arguments Solus
        # recorded for this conversation's earlier tool calls.
        focus=body.focus,
        pins=tuple(body.pins),
        finding_id=body.finding_id,
        robot_id=body.robot_id,
        history_entity_ids=prior_tool_entity_ids(prior),
        history=history,
        estimate_from=request_to_estimate(
            content, [(t.role.value, t.content, t.attrs) for t in prior]
        ),
        # SOLUSDEV-321 P0-T4: the turn fences with this conversation's own token, so
        # its prompt prefix is byte-stable across turns (provider prompt caches hit).
        conversation_id=conversation_id,
        project_card=card,
        # SOLUSDEV-321 P1-T2: the facts the first tier answers lookups from, bound to this
        # project and caller — never a client-sent id.
        facts=GraphFactSources(
            sessionmaker,
            ctx.project.id,
            ctx.user.id,
            telemetry=getattr(request.app.state, "telemetry_plumbing", None),
            sessions=getattr(request.app.state, "bench_sessions", None),
        ),
        # SOLUSDEV-321 P1-T5: the composer's `/web <q>` becomes the turn's one web query, taken
        # from the person's own message here (the prompt and the stored turn keep the full text);
        # the shared 7-day cache answers a repeat ask with no web call.
        research_query=strip_web_command(content),
        research_cache=getattr(request.app.state, "research_cache", None),
        # A wake or resume prompt is Solus-authored and embeds the ticket's program: it can say
        # "search", and it is not the person asking for the web.
        # SOLUSDEV-326: nor a notice's or an answer's, whose words Solus wrote too.
        research_allowed=not body.solus_written(),
        # Model-call identity (ADR-018). Without these the gateway silently
        # skips every rate limit and every debit, so LlmRunner refuses outright.
        user_id=ctx.user.id,
        # A sessionmaker, not `session`: that one is closed by the time the SSE
        # body streams, which is why _persist_turn and park each open their own.
        sessionmaker=sessionmaker,
        secret_store=secret_store,
        # SEC-H2: the gateway's frequency cap and cost hook need these. `redis`
        # is on app.state whenever SOLUS_REDIS_URL is set (main.py); without it,
        # or when it errors or is slower than gates.REDIS_TIMEOUT_SECONDS, the
        # cap fails CLOSED on gates.py's per-process local window. `enqueue` is
        # still unassigned, so a dead-lettered debit waits for the worker's
        # per-minute reconciliation sweep instead of an immediate one.
        redis=getattr(request.app.state, "redis", None),
        enqueue=getattr(request.app.state, "enqueue", None),
        # Attribution only: the debit stays on `user_id` (ADR-018/024). The slug
        # frames the live message as an extension REQUEST (Phase 4 H2).
        extension_id=attribution.extension_id if attribution else None,
        extension_slug=attribution.slug if attribution else None,
        # S3: pixels for this turn only; the runner's extractor pass reads them.
        screenshot=screenshot,
        # SOLUSDEV-319 slice 4: this turn's front app — never stored.
        front_app=body.front_app,
        # SOLUSDEV-326: each `tool_call` frame's line, from the tools of THIS turn's registry.
        working=partial(working_line, registry),
        # SOLUSDEV-330 P2: a bench turn's block; a bench notice counts each of its model calls.
        bench=await bench.context(session, ctx) if bench is not None else None,
        on_model_call=noticed.note if noticed is not None else None,
        # SOLUSDEV-330 P4-18: a stopped notice answered from the session's write-up, no model call.
        preset=(
            await noticed.preset(session, ctx, body.notice)
            if noticed is not None and isinstance(body.notice, BenchNotice)
            else None
        ),
    )
    stream = _run_and_persist(
        runner=runner,
        ctx=run_ctx,
        parked=parked_calls,
        turn_sync=turn_sync,
        sessionmaker=sessionmaker,
        conversation_id=conversation_id,
        project_id=ctx.project.id,
        team_id=ctx.team.id,
        user_id=ctx.user.id,
        sol_mode=ctx.user.sol_mode.value,
        action_mode=body.action_mode.value,
        assistant_attrs=continuation_attrs(ticket, wake),
    )
    # SOLUSDEV-330 P2: a bench notice's stream settles its model-call tally when it ends.
    stream = noticed.around(stream, sessionmaker) if noticed is not None else stream
    from solus_api.livebench.looks.look_scheduler import hold_looks  # P7: a bench turn holds looks

    looks = getattr(request.app.state, "bench_looks", None)
    stream = hold_looks(looks, ctx.project.id, ctx.user.id, stream) if bench is not None else stream
    from solus_api.graph.read_scope import current_scope, scoped_stream

    return StreamingResponse(
        scoped_stream(current_scope(ctx.project.id), stream),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


def create_scene_enqueue(
    request: Request,
    background_tasks: BackgroundTasks,
    settings: SettingsDep,
    ctx: ProjectCtx,
) -> Callable[[AsyncSession, GraphEntity], Awaitable[uuid.UUID]]:
    """Share the source queue and actor scope; never retain the SSE dependency session."""

    async def enqueue_scene(session: AsyncSession, pending: GraphEntity) -> uuid.UUID:
        from solus_api.graph.live import graph_changed_frame
        from solus_api.routers.sources import enqueue_sync
        from solus_api.services.physical_robots import GraphChangeCounts

        require_role(ctx, Role.MEMBER)
        source = await session.scalar(
            select(Source).where(
                Source.id == uuid.UUID(pending.attrs["cad_source_id"]),
                Source.project_id == ctx.project.id,
                Source.team_id == ctx.team.id,
            )
        )
        if source is None:
            raise APIError(404, "not_found", "CAD source not found")
        emit_event(
            session,
            user=ctx.user,
            event_type="bench.scene_cad_import_requested",
            team_id=ctx.team.id,
            project_id=ctx.project.id,
            payload={"import_id": str(pending.id)},
        )
        job_id = await enqueue_sync(
            session,
            ctx,
            source,
            request,
            background_tasks,
            settings.model_copy(update={"sync_inline": False}),
            Response(),
        )
        await request.app.state.graph_hub.publish(
            ctx.project.id,
            graph_changed_frame(
                project_id=ctx.project.id,
                source_id=None,
                sync_id=None,
                counts=GraphChangeCounts(entities_created=1),
                at=utcnow().isoformat(),
            ),
        )
        return job_id

    return enqueue_scene
