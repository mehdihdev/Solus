"""SOLUSDEV-341 (ADR-049): `POST /projects/{project_id}/design-reports`, the composer's `/report`
(docs/api/kicad-development.md, "Design report").

Streams the work as Server-Sent Events: `progress` per step, then `report` with the stored PDF's
reference; `designs` instead when the folder holds several and none was named; `error` when it
cannot be made. Solus code from end to end: no model, no credits. Closing the request stops it.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated, Any, Final

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.conversation import ConversationService
from solus_api.agent.tools.circuit_simulation import last_simulated
from solus_api.core.errors import APIError
from solus_api.deps import (
    BridgeSessionsDep,
    ProjectCtx,
    SessionDep,
    SessionMakerDep,
    SettingsDep,
    get_project_context,
    require_role,
)
from solus_api.extensions.ratelimit import get_or_create_limiter
from solus_api.models import Role, TurnRole, User
from solus_api.reports.collect import (
    DRAWINGS,
    Collector,
    Design,
    Finished,
    Progress,
    ReportError,
    outcomes,
)
from solus_api.routers.sol_resume import lock_conversation
from solus_api.services.artifacts import create_artifact
from solus_api.services.events import emit_event

logger = logging.getLogger("solus.design_reports")

router = APIRouter(prefix="/api/v1/projects/{project_id}/design-reports")

SOURCE_TOOL: Final = "design_report"
#: A report runs about ten exports on the person's machine.
REPORTS_PER_HOUR: Final = 10
#: Each unanswered "which design?" walks the folder, so asking has a limit of its own.
LISTINGS_PER_HOUR: Final = 60
_HOUR: Final = 3600
_SERVICE: Final = ConversationService()
_RUNNING: Final = "A report is already being made."
_SSE_HEADERS: Final = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class DesignReportCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: The chat that keeps the report's card; left out, the report is only returned.
    conversation_id: uuid.UUID | None = None
    #: One of the `designs` this route listed.
    project_path: Annotated[str, StringConstraints(min_length=1, max_length=1024)] | None = None


@dataclass(frozen=True, slots=True)
class _Request:
    """What outlives the request's own session while the answer streams."""

    app_state: Any
    sessions: async_sessionmaker[AsyncSession]
    collector: Collector
    body: DesignReportCreate


def _frame(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'), sort_keys=True)}\n\n"


@router.post("", response_model=None)
async def create_design_report(
    body: DesignReportCreate,
    request: Request,
    ctx: ProjectCtx,
    session: SessionDep,
    sessionmaker: SessionMakerDep,
    settings: SettingsDep,
    bridge: BridgeSessionsDep,
) -> StreamingResponse:
    # As binding a companion and reading a stored artifact do.
    require_role(ctx, Role.MEMBER)
    if body.conversation_id is not None:
        owned = await _SERVICE.get_owned(
            session,
            conversation_id=body.conversation_id,
            project_id=ctx.project.id,
            user_id=ctx.user.id,
        )
        if owned is None:
            raise APIError(404, "not_found", "Conversation not found")
    live = bridge.get(ctx.user.id, ctx.team.id, ctx.project.id)
    if live is None:
        raise APIError(
            409, "companion_offline", "Open this project's folder in Solus to make a report."
        )
    collector = Collector(
        live=live,
        sessions=sessionmaker,
        store=request.app.state.artifact_store,
        project_id=ctx.project.id,
        team_id=ctx.team.id,
        user_id=ctx.user.id,
        ttl_seconds=settings.artifact_ttl_seconds,
        call_cap_bytes=settings.bridge_tool_call_max_bytes,
    )
    if not collector.offers(DRAWINGS):
        raise APIError(409, "kicad_unavailable", "Turn on the KiCad tools to make a report.")
    if ctx.user.id in _running(request.app.state):
        raise APIError(409, "report_running", _RUNNING)
    return StreamingResponse(
        _stream(_Request(request.app.state, sessionmaker, collector, body)),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


def _running(app_state: Any) -> set[uuid.UUID]:
    """Who has a report in the making. ponytail: per API process, as the companion's sessions."""
    running = getattr(app_state, "design_reports_running", None)
    if running is None:
        running = app_state.design_reports_running = set()
    return running


async def _stream(asked: _Request) -> AsyncIterator[str]:
    user_id = asked.collector.user_id
    running = _running(asked.app_state)
    if user_id in running:
        yield _frame(
            "error", {"code": "report_running", "message": "A report is already being made."}
        )
        return
    running.add(user_id)
    try:
        async for frame in _made(asked):
            yield frame
    except ReportError as exc:
        logger.info("design report refused project=%s: %s", asked.collector.project_id, exc.code)
        yield _frame("error", {"code": exc.code, "message": exc.message})
    except Exception:
        logger.exception("design report failed project=%s", asked.collector.project_id)
        message = "The report could not be made. Please try again."
        yield _frame("error", {"code": "report_failed", "message": message})
    finally:
        running.discard(user_id)


async def _made(asked: _Request) -> AsyncIterator[str]:
    collector, wanted = asked.collector, asked.body.project_path
    await _count(asked, "design_listings", LISTINGS_PER_HOUR)
    designs = await collector.designs(last_simulated(collector.project_id, collector.user_id))
    if not designs:
        raise ReportError("no_design", "This folder has no KiCad project.")
    chosen = next((d for d in designs if d.relative_path == wanted), None)
    if wanted is not None and chosen is None:
        raise ReportError("no_design", "That KiCad project is no longer in this folder.")
    if chosen is None and len(designs) > 1:
        yield _frame("designs", {"designs": [design.model_dump() for design in designs]})
        return
    chosen = chosen or designs[0]
    await _count(asked, "design_reports", REPORTS_PER_HOUR)
    async for event in collector.events(chosen):
        if isinstance(event, Progress):
            yield _frame(
                "progress", {"step": event.step, "steps": event.steps, "label": event.label}
            )
        else:
            yield _frame("report", await _kept(asked, chosen, event))


async def _count(asked: _Request, budget: str, limit: int) -> None:
    """One more of `budget` for this person; past `limit` it is recorded and refused."""
    collector = asked.collector
    limiter = get_or_create_limiter(asked.app_state, f"{budget}_limiter", _HOUR)
    if limiter.bump(str(collector.user_id)) <= limit:
        return
    async with asked.sessions() as session:
        user = await session.get(User, collector.user_id)
        if user is not None:
            emit_event(
                session,
                user=user,
                event_type="rate_limit.exceeded",
                team_id=collector.team_id,
                project_id=collector.project_id,
                payload={"budget": budget, "retry_after_seconds": _HOUR},
            )
            await session.commit()
    raise ReportError("rate_limited", f"{limit} an hour is the limit for this. Try again later.")


async def _still_allowed(session: AsyncSession, asked: _Request) -> User:
    """A report takes a while: the person may have left the project or deleted the chat since."""
    collector, conversation_id = asked.collector, asked.body.conversation_id
    gone = ReportError("no_access", "This project or chat is no longer yours to write to.")
    user = await session.get(User, collector.user_id)
    if user is None:
        raise gone
    try:
        require_role(await get_project_context(collector.project_id, user, session), Role.MEMBER)
    except APIError:
        raise gone from None
    if conversation_id is None:
        return user
    # Held until the card is stored, so the chat cannot be deleted in between.
    await lock_conversation(session, conversation_id, collector.project_id)
    if not await _SERVICE.get_owned(
        session,
        conversation_id=conversation_id,
        project_id=collector.project_id,
        user_id=collector.user_id,
    ):
        raise gone
    return user


async def _kept(asked: _Request, design: Design, made: Finished) -> dict[str, Any]:
    """Stores the PDF, puts its card in the chat, and returns the card."""
    collector = asked.collector
    async with asked.sessions() as session:
        user = await _still_allowed(session, asked)
        artifact = await create_artifact(
            session,
            collector.store,
            project_id=collector.project_id,
            created_by=collector.user_id,
            data=made.pdf,
            media_type="application/pdf",
            source_tool=SOURCE_TOOL,
            tool_call_id=None,
        )
        pages = f"{made.sheets} sheets"
        card = {
            "artifact_id": str(artifact.id),
            "uri": artifact.uri,
            "media_type": artifact.media_type,
            "title": f"{design.name} design report"[:120],
            "source_tool": SOURCE_TOOL,
            "summary": f"PDF, {pages}. Read from the files as last saved.",
        }
        if asked.body.conversation_id is not None:
            await _add_to_chat(session, collector, asked.body.conversation_id, card)
        emit_event(
            session,
            user=user,
            event_type="design_report.created",
            team_id=collector.team_id,
            project_id=collector.project_id,
            payload={
                "sheets": made.sheets,
                "bytes": len(made.pdf),
                "has_board": made.report.has_board,
                **outcomes(made.report),
            },
        )
        await session.commit()
    return card


async def _add_to_chat(
    session: AsyncSession,
    collector: Collector,
    conversation_id: uuid.UUID,
    card: dict[str, Any],
) -> None:
    turns: tuple[tuple[TurnRole, str, dict[str, Any] | None], ...] = (
        (TurnRole.USER, "/report", None),
        (TurnRole.ASSISTANT, f"{card['title']}.", {"artifacts": [card]}),
    )
    for role, content, attrs in turns:
        await _SERVICE.append_turn(
            session,
            conversation_id=conversation_id,
            project_id=collector.project_id,
            role=role,
            content=content,
            attrs=attrs,
        )
