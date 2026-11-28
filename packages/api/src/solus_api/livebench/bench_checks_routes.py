"""SOLUSDEV-330 P1-07 — `GET /bench/sessions/{session_id}/checks`
(docs/api/bench-sessions.md §8): what a session's window evaluator could and could not check,
per part, as the session's check ledger last said it.

Read only; any member, through `ProjectCtx` (the same centralized auth and team scoping as every
other route). A session follows the hardware it listens to (§6): an unknown session and one hidden
from the caller are the same `404 not_found`, and a part the caller may not see is left out of a
session they may see.
"""

import uuid
from typing import Any

from fastapi import APIRouter, Request

from solus_api.core.errors import APIError
from solus_api.core.responses import envelope
from solus_api.deps import ProjectCtx, SessionDep
from solus_api.graph.read_scope import current_scope
from solus_api.livebench.bench_router import get_session_manager
from solus_api.livebench.bench_subjects import session_hidden
from solus_api.livebench.findings.session_check_types import SessionChecks
from solus_api.livebench.findings.session_checks import visible_checks
from solus_api.livebench.sessions import SessionNotFoundError

router = APIRouter(prefix="/api/v1/projects/{project_id}/bench")

SESSION_NOT_FOUND = "Session not found"


@router.get("/sessions/{session_id}/checks")
async def read_session_checks(
    ctx: ProjectCtx, session: SessionDep, request: Request, session_id: uuid.UUID
) -> dict[str, Any]:
    """`{data: SessionChecks}`: the stored checks without the parts hidden from the caller;
    empty `parts` before the session's first assessment."""
    manager, project_id = get_session_manager(request), ctx.project.id
    try:
        record = manager.get(project_id, session_id)
        owner = manager.owner_of(project_id, session_id)
        stored = manager.checks(project_id, session_id)
    except SessionNotFoundError as exc:
        raise APIError(404, "not_found", SESSION_NOT_FOUND) from exc
    if await session_hidden(session, project_id, ctx.user.id, record, owner):
        raise APIError(404, "not_found", SESSION_NOT_FOUND)
    checks = stored if isinstance(stored, SessionChecks) else SessionChecks(session_id=session_id)
    hidden = await current_scope(project_id).hidden_ids(session)
    return envelope(visible_checks(checks, hidden).model_dump(mode="json"))
