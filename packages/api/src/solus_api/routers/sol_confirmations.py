"""Deciding a parked SOL action (SOLUS-ONS-A5) and reading its live output
(SOLUSDEV-317 §5.4), split out of `routers/sol.py`.

The turn that proposed an action has long since ended — a one-shot SSE stream
cannot block for a click — so the tool runs HERE, with the registry rebuilt
under the deciding user's own scope and the ARGUMENTS TAKEN FROM THE STORED ROW.
The request body carries a decision and nothing else, so what the user approved
is what executes (CLAUDE.md §7). After it runs, this module records the decision
turn the next model reads, the command facts (§5.6, basename-only) and the audit
event.
"""

import logging
import uuid
from typing import Annotated, Any, Final

from fastapi import APIRouter, BackgroundTasks, Query, Request
from sqlalchemy import Row, select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.command_gate import completion_events
from solus_api.agent.confirmations import (
    ASK_USER_TOOL,
    command_outcome_text,
    decide_confirmation,
)
from solus_api.agent.conversation import ConversationService
from solus_api.agent.dynamic_gate import registered_tool
from solus_api.agent.tools.hardware_bus_names import (
    DECIDING_CONFIRMATION,
    GUIDED_STEP,
    ROUTINE_RUNNING,
)
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolResult
from solus_api.agent.tools.untrusted import call_display_paths, redact_value
from solus_api.core.errors import APIError
from solus_api.core.responses import envelope
from solus_api.deps import (
    BridgeSessionsDep,
    ProjectCtx,
    RequireVerified,
    SessionDep,
    SettingsDep,
    SolRegistryDep,
    require_role,
)
from solus_api.hardware.device_memory import dismiss
from solus_api.hardware.guided import LIMP_LINE
from solus_api.hardware.host_topology import LocalHostProvider
from solus_api.models import ConfirmationStatus, Role, ToolConfirmation, TurnRole
from solus_api.orchestration.config import load_orchestration_config
from solus_api.orchestration.gates import FrequencyCapExceededError, check_frequency_cap
from solus_api.schemas import ConfirmationDecision
from solus_api.services.events import emit_event
from solus_api.services.onshape_write_sync import (
    Enqueue,
    QuietSyncScheduler,
    schedule_onshape_write_sync,
)
from solus_api.services.outcomes import (
    outcome_decision,
    record_outcome,
    signals_at_click,
    stale_reason,
)

router = APIRouter(prefix="/api/v1/projects/{project_id}/sol")
logger = logging.getLogger(__name__)

SERVICE = ConversationService()
_ORCHESTRATION_LIMITS = load_orchestration_config().limits
#: Call arguments a decision turn may keep: validated, call-bound display paths.
_DISPLAY_ARGS = frozenset({"path", "schematic_path"})

SyncEnqueue = Enqueue


def sync_enqueuer(
    request: Request, background_tasks: BackgroundTasks, settings: SettingsDep, ctx: ProjectCtx
) -> QuietSyncScheduler:
    """The post-write graph sync, shared by the decide route and Build (SOLUSDEV-330).

    It joins the source's quiet-period job instead of queuing a manual sync, so a burst of
    approvals is one sync. `background_tasks` and `ctx` are kept for the callers'
    signature; the quiet job runs on the worker, or in-process without Redis. Like main's
    `after_write=True` reconcile, it never goes through `enqueue_sync`, so the P8-29 spender
    check (an approved write already ran on the owner's connection) is not applied to it."""
    del background_tasks, ctx
    return QuietSyncScheduler(request.app, settings)


ROUTINE_STOP_SUMMARY: Final = (
    "the routine was stopped by you; the arm holds where it is with torque on"
)


def _stop_summary(declined: dict[str, Any] | None) -> str:
    """A guided Stop: earlier steps may have written, so never "nothing was applied"."""
    if declined is None:
        return "guided steps stopped by you"
    n = declined.get("wrote_steps", 0)
    text = (
        f"stopped by you after {n} steps that wrote to the motors"
        if n
        else "stopped by you before any step wrote to the motors"
    )
    return f"{text}. {LIMP_LINE}" if declined.get("limp") else text


def _decision_summary(
    decision: str,
    result: ToolResult,
    tool: str | None = None,
    declined: dict[str, Any] | None = None,
) -> str:
    """What the decision did, in the words the next turn's model reads.

    Deliberately distinguishes the three outcomes a person can produce from the
    one the gate produces: a rejection is not a failure, and a STALE refusal is
    not a rejection — it means the world moved and NOTHING was applied, which is
    the one the model most needs to understand before it tries again.
    """
    if result.ok:
        outcome = (
            command_outcome_text(result.value, tool=tool)
            if isinstance(result.value, dict)
            else None
        )
        if outcome is not None:
            return "approved by you" + outcome
        sync = result.value.get("graph_sync") if isinstance(result.value, dict) else None
        sync_note = ""
        if isinstance(sync, dict):
            sync_note = (
                f"; graph sync scheduled in about {sync.get('after_seconds')} s"
                if sync.get("status") == "scheduled"
                else "; graph sync unavailable — retry source sync, not the CAD change"
            )
        return "approved by you and applied ok" + sync_note
    if decision != "approve":
        if tool == GUIDED_STEP:
            return _stop_summary(declined)
        if tool == ROUTINE_RUNNING:
            return ROUTINE_STOP_SUMMARY
        return "rejected by you; nothing was applied"
    code = result.error.code.value if result.error is not None else "error"
    return f"not applied ({code}) — ask again to see the current change"


@router.get("/confirmations/{confirmation_id}/output")
async def confirmation_output(
    confirmation_id: uuid.UUID,
    ctx: ProjectCtx,
    session: SessionDep,
    cursor: Annotated[int, Query(ge=0, le=256)] = 0,
) -> dict[str, Any]:
    from solus_api.agent.command_output import output_store

    owned = await session.scalar(
        select(ToolConfirmation.id).where(
            ToolConfirmation.id == confirmation_id,
            ToolConfirmation.project_id == ctx.project.id,
            ToolConfirmation.user_id == ctx.user.id,
        )
    )
    if owned is None:
        raise APIError(404, "not_found", "No such action.")
    return {"data": output_store.read((ctx.project.id, ctx.user.id, confirmation_id), cursor)}


async def _admit_decision(
    request: Request, ctx: ProjectCtx, session: AsyncSession, decision: str, pending: bool
) -> None:
    """SEC (SOLX-04 review): the decide endpoint is a destructive EXECUTION point
    — REST source creation requires a verified account (ADR-009), so executing
    the identical mutation from chat must too; and it gets the same admission
    gate as the message route. A reject of a PENDING row runs no tool and is never
    frequency-capped (ADR-043 points 4/d: Stop must always land); a repeat on a finished row is."""
    require_role(ctx, Role.MEMBER)
    if decision == "reject" and pending:
        return
    try:
        await check_frequency_cap(
            ctx.user.id,
            redis=getattr(request.app.state, "redis", None),
            limits=_ORCHESTRATION_LIMITS,
            session=session,
        )
    except FrequencyCapExceededError as exc:
        raise APIError(429, "frequency_cap", "Too many decisions right now; slow down.") from exc


async def _decided_row(
    session: AsyncSession, ctx: ProjectCtx, confirmation_id: uuid.UUID
) -> Row[Any] | None:
    """SCOPED, like `decide_confirmation`'s own read. `session.get` by id alone
    would let another project's confirmation name a tool in this project's event
    stream — the same no-existence-oracle rule, applied to the audit path. The status and
    the card's rows are what the decision's outcome row is made of (SOLUSDEV-321 P8)."""
    return (
        await session.execute(
            select(
                ToolConfirmation.tool,
                ToolConfirmation.conversation_id,
                ToolConfirmation.args,
                ToolConfirmation.status,
                ToolConfirmation.preview,
            ).where(
                ToolConfirmation.id == confirmation_id,
                ToolConfirmation.project_id == ctx.project.id,
                ToolConfirmation.user_id == ctx.user.id,
                # SOLUSDEV-326: like `decide_confirmation`, never a question — so a decide POST
                # for one records no decision turn and no outcome.
                ToolConfirmation.tool != ASK_USER_TOOL,
            )
        )
    ).first()


async def _with_graph_sync(
    request: Request, enqueue: SyncEnqueue, ctx: ProjectCtx, decided: Row[Any], result: ToolResult
) -> ToolResult:
    graph_sync = await schedule_onshape_write_sync(
        request.app.state.sessionmaker,
        project_id=ctx.project.id,
        team_id=ctx.team.id,
        tool_name=decided.tool,
        args=decided.args,
        store=getattr(request.app.state, "integration_store", None),
        enqueue=enqueue,
    )
    if graph_sync is not None and isinstance(result.value, dict):
        return result.model_copy(update={"value": {**result.value, "graph_sync": graph_sync}})
    return result


async def _record_decision_turn(
    session: AsyncSession,
    ctx: ProjectCtx,
    confirmation_id: uuid.UUID,
    decided: Row[Any],
    decision: str,
    result: ToolResult,
    declined: dict[str, Any] | None = None,
) -> uuid.UUID:
    """THE OTHER HALF OF THE HISTORY FIX. The turn that proposed this recorded it
    as "parked, awaiting your approval" and then ended. Without a second turn
    recording what the decision actually did, the transcript stops at "parked"
    forever — so the next message shows SOL a change it proposed, never learned
    the fate of, and will helpfully propose again. Returns the turn's id, which
    the decision's outcome row links (SOLUSDEV-321 P8)."""
    paths = call_display_paths(decided.tool, decided.args)
    turn = await SERVICE.append_turn(
        session,
        conversation_id=decided.conversation_id,
        project_id=ctx.project.id,
        role=TurnRole.TOOL,
        content=f"{decided.tool} → {_decision_summary(decision, result, decided.tool, declined)}",
        attrs=redact_value(
            {
                "confirmation_id": str(confirmation_id),
                "call": {
                    "tool": decided.tool,
                    "args": {
                        key: value
                        for key, value in decided.args.items()
                        if key in _DISPLAY_ARGS and isinstance(value, str) and value in paths
                    },
                },
                "result": result.model_dump(mode="json"),
            },
            allowed_paths=paths,
        ),
    )
    return turn.id


def _emit_decision_events(
    session: AsyncSession,
    ctx: ProjectCtx,
    confirmation_id: uuid.UUID,
    decided: Row[Any] | None,
    decision: str,
    result: ToolResult,
) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    if decision == "approve" and result.ok and decided is not None:
        # SOLUSDEV-317 §5.6: basename-only command facts, never the argv.
        value = result.value if isinstance(result.value, dict) else {}
        events.extend(completion_events(decided.tool, dict(decided.args), value, auto=False))
    # SEC-L3: abuse detection must answer "which destructive tool was approved"
    # from the event stream alone.
    events.append(
        (
            "sol.tool_confirmation_decided",
            {
                "decision": decision,
                "ok": result.ok,
                "confirmation_id": str(confirmation_id),
                "tool": decided.tool if decided is not None else None,
            },
        )
    )
    for event_type, payload in events:
        emit_event(
            session,
            user=ctx.user,
            event_type=event_type,
            team_id=ctx.team.id,
            project_id=ctx.project.id,
            payload=payload,
        )


async def _status_before(
    session: AsyncSession, ctx: ProjectCtx, confirmation_id: uuid.UUID
) -> ConfirmationStatus | None:
    """The card's status before this decision, read under the row lock `decide_confirmation`
    takes next in the same transaction: a concurrent second click waits for the first and
    then reads the card settled, so one card writes one outcome (SOLUSDEV-321 P8)."""
    status: ConfirmationStatus | None = await session.scalar(
        select(ToolConfirmation.status)
        .where(
            ToolConfirmation.id == confirmation_id,
            ToolConfirmation.project_id == ctx.project.id,
            ToolConfirmation.user_id == ctx.user.id,
        )
        .with_for_update()
    )
    return status


async def _dismiss_declined_device(
    request: Request,
    session: AsyncSession,
    ctx: ProjectCtx,
    registry: ToolRegistry,
    confirmation_id: uuid.UUID,
    decided: Row[Any] | None,
) -> None:
    """SOLUSDEV-326 P3: "Not now" on a device offer is the caller's "Not now" to that device
    (docs/api/hardware.md §4). The tool says which device its STORED call was about
    (`declined_device`, duck-typed); it joins the caller's own list on this API's machine through
    the service `POST /devices/dismissals` uses. Best effort, in a savepoint: no machine, an
    unknown one or any failure records nothing more and never changes the decision."""
    if decided is None or decided.status is not ConfirmationStatus.REJECTED:
        return
    try:
        hook = getattr(registered_tool(registry, decided.tool), "declined_device", None)
        device_ref = hook(decided.args) if hook is not None else None
        if device_ref is None:
            return
        require_role(ctx, Role.MEMBER)
        host = await LocalHostProvider(request.app.state.bench_local).identity()
        async with session.begin_nested():
            await dismiss(session, ctx.project.id, host, ctx.user.id, device_ref)
            emit_event(
                session,
                user=ctx.user,
                event_type="hardware.device_dismissed",
                team_id=ctx.team.id,
                project_id=ctx.project.id,
                payload={"device_ref": device_ref},
            )
    except Exception as exc:  # noqa: BLE001 — the decision stands whatever this does
        logger.info(
            "declined offer not dismissed confirmation=%s project=%s reason=%s",
            confirmation_id,
            ctx.project.id,
            type(exc).__name__,
        )


async def _run_declined_hook(
    ctx: ProjectCtx,
    registry: ToolRegistry,
    confirmation_id: uuid.UUID,
    decided: Row[Any] | None,
) -> dict[str, Any] | None:
    """SOLUSDEV-326 P7: a rejected row's tool may say what the decline means (`on_declined`, duck
    typed; a guided step's Stop ends its steps and says what it did). Best effort: logged,
    never changes the decision."""
    if decided is None or decided.status is not ConfirmationStatus.REJECTED:
        return None
    try:
        hook = getattr(registered_tool(registry, decided.tool), "on_declined", None)
        if hook is not None:
            note = await hook(decided.args)
            return note if isinstance(note, dict) else None
    except Exception as exc:  # noqa: BLE001 — the decision stands whatever this does
        logger.warning(
            "decline hook failed confirmation=%s project=%s reason=%s",
            confirmation_id,
            ctx.project.id,
            type(exc).__name__,
        )
    return None


@router.post("/confirmations/{confirmation_id}")
async def decide_tool_confirmation(
    request: Request,
    background_tasks: BackgroundTasks,
    confirmation_id: uuid.UUID,
    body: ConfirmationDecision,
    ctx: ProjectCtx,
    session: SessionDep,
    registry: SolRegistryDep,
    settings: SettingsDep,
    _verified: RequireVerified,
    bridge: BridgeSessionsDep,
) -> dict[str, Any]:
    """Approve or reject a destructive action SOL parked (SOLUS-ONS-A5). The decision it
    settles becomes one outcome row: approve → `accepted`, reject → `rejected`, and the
    gate's own `expired` / `stale` (SOLUSDEV-321 P8)."""
    before = await _status_before(session, ctx, confirmation_id)
    await _admit_decision(
        request, ctx, session, body.decision, before is ConfirmationStatus.PENDING
    )
    # M5 (R1): the design as it stood at the click, before an approved tool can run (N2: guarded).
    signals = await signals_at_click(session, ctx.project.id, confirmation_id)
    bound = DECIDING_CONFIRMATION.set(str(confirmation_id))
    try:
        result = await decide_confirmation(
            session,
            registry,
            confirmation_id,
            approve=body.decision == "approve",
            project_id=ctx.project.id,
            user_id=ctx.user.id,
        )
    finally:
        DECIDING_CONFIRMATION.reset(bound)
    decided = await _decided_row(session, ctx, confirmation_id)
    declined: dict[str, Any] | None = None
    if before is ConfirmationStatus.PENDING and body.decision == "reject":
        await _dismiss_declined_device(request, session, ctx, registry, confirmation_id, decided)
        declined = await _run_declined_hook(ctx, registry, confirmation_id, decided)
    if body.decision == "approve" and result.ok and decided is not None:
        enqueue = sync_enqueuer(request, background_tasks, settings, ctx)
        result = await _with_graph_sync(request, enqueue, ctx, decided, result)
    turn_id = None
    if (
        before is ConfirmationStatus.PENDING
        and decided is not None
        and decided.conversation_id is not None
    ):
        turn_id = await _record_decision_turn(
            session, ctx, confirmation_id, decided, body.decision, result, declined
        )
    outcome = outcome_decision(before, decided.status if decided is not None else None)
    if decided is not None and outcome is not None:
        await record_outcome(
            session,
            ctx,
            tool=decided.tool,
            args=decided.args,
            decision=outcome,
            conversation_turn_id=turn_id,
            preview=decided.preview,
            bridge=bridge,
            design_signals=signals,
            stale_reason=stale_reason(outcome, result),
        )
    _emit_decision_events(session, ctx, confirmation_id, decided, body.decision, result)
    await session.commit()
    return envelope(result.model_dump(mode="json"))
