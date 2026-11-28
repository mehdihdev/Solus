"""SOLUSDEV-330 P7-10 — the look routes (P7 spec 1.11; docs/api/bench-sessions.md §16.4, §16.7).

`PUT /bench/sessions/{session_id}/looks` sets how often SOL looks at a live camera session while
a test runs (the scheduler's `set_cadence`; the setter P9's `bench.run_test` calls too): only the
person whose app holds the camera, only on a local, non-production API with a scheduler, only for
an active `local_media` session. It emits `bench.looks_set` `{session_id, cadence_s}`.

`GET /bench/looks/{finding_id}` answers a look's note and `.../stills/{artifact_id}` one of its
stills, the stored JPEG bytes. Every check of who may read a look is `look_notes`' (the one
reader); every refusal is the same `404 not_found` "Look not found". Reads emit no event.

Authenticated (`ProjectCtx`: another team's project is 404), verified (router level), the member
role on every route (a viewer 403).
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Final

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.core.responses import envelope
from solus_api.deps import ProjectContext, ProjectCtx, SessionDep, require_role, require_verified
from solus_api.hardware.device_watch import watcher_wanted
from solus_api.livebench.bench_session_service import visible_session
from solus_api.livebench.bench_subjects import bench_deps_of
from solus_api.livebench.local_media import CAMERAS_NEED_LOCAL
from solus_api.livebench.looks.look_notes import read_look_note, read_look_still
from solus_api.livebench.looks.look_scheduler import LookScheduler
from solus_api.livebench.looks.look_types import LookSettingsIn, SessionLooksOut
from solus_api.livebench.sessions import SessionNotFoundError
from solus_api.models import Role
from solus_api.services.events import emit_event

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/bench", dependencies=[Depends(require_verified)]
)
logger = logging.getLogger(__name__)

LOOK_NOT_FOUND: Final = "Look not found"
LOOKS_OWNER_ONLY: Final = "Only the person whose app holds this camera can change how SOL looks."
NOT_A_CAMERA_SESSION: Final = "SOL looks only at a live camera session."
#: A still is never cached, and never read as anything but the JPEG it is.
LOOK_STILL_HEADERS: Final = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
}
_LR_JPEG: Final = "image/jpeg"


def _lr_not_found() -> APIError:
    return APIError(404, "not_found", LOOK_NOT_FOUND)


def _lr_scheduler(request: Request) -> LookScheduler:
    """The app's scheduler on a local, non-production API; else `503 source_unavailable`."""
    state = request.app.state
    looks: LookScheduler | None = getattr(state, "bench_looks", None)
    if looks is None or not watcher_wanted(
        state.settings.app_env, getattr(state, "bench_local", None)
    ):
        raise APIError(503, "source_unavailable", CAMERAS_NEED_LOCAL)
    return looks


async def _lr_owned(
    request: Request, db: AsyncSession, ctx: ProjectContext, session_id: uuid.UUID
) -> None:
    """A session the caller may see (else 404) and holds (else 403)."""
    deps, project_id = bench_deps_of(request.app.state), ctx.project.id
    await visible_session(deps, db, project_id, ctx.user.id, session_id)
    try:
        owner = deps.manager.owner_of(project_id, session_id)
    except SessionNotFoundError as exc:  # it left the ended ring meanwhile
        raise APIError(404, "not_found", "Session not found") from exc
    if owner != ctx.user.id:
        logger.info(
            "looks set refused session=%s user=%s reason=not_owner", session_id, ctx.user.id
        )
        raise APIError(403, "forbidden", LOOKS_OWNER_ONLY)


def _lr_set(
    looks: LookScheduler, project_id: uuid.UUID, session_id: uuid.UUID, cadence: int
) -> SessionLooksOut:
    """The scheduler's setter; None from it (not an active `local_media` session) is 409."""
    answer = looks.set_cadence(project_id, session_id, cadence)
    if answer is None:
        logger.info("looks set refused session=%s reason=not_a_camera_session", session_id)
        raise APIError(409, "not_a_camera_session", NOT_A_CAMERA_SESSION)
    return answer


@router.put("/sessions/{session_id}/looks")
async def set_session_looks(
    ctx: ProjectCtx, session: SessionDep, request: Request, session_id: uuid.UUID,
    body: LookSettingsIn,
) -> dict[str, Any]:  # fmt: skip
    """`{data: SessionLooksOut}`: the session's looks with the cadence set."""
    require_role(ctx, Role.MEMBER)
    await _lr_owned(request, session, ctx, session_id)
    looks = _lr_scheduler(request)
    answer = _lr_set(looks, ctx.project.id, session_id, body.cadence_s)
    emit_event(
        session, user=ctx.user, event_type="bench.looks_set", team_id=ctx.team.id,
        project_id=ctx.project.id,
        payload={"session_id": str(session_id), "cadence_s": body.cadence_s},
    )  # fmt: skip
    await session.commit()
    return envelope(answer.model_dump(mode="json"))


@router.get("/looks/{finding_id}")
async def get_look_note(
    ctx: ProjectCtx, session: SessionDep, request: Request, finding_id: uuid.UUID
) -> dict[str, Any]:
    """`{data: LookNoteOut}`: what the look saw, under the caller's view."""
    require_role(ctx, Role.MEMBER)
    note = await read_look_note(
        session, request.app.state.artifact_store, project_id=ctx.project.id,
        viewer_id=ctx.user.id, finding_id=finding_id,
        ttl=request.app.state.settings.artifact_ttl_seconds,
    )  # fmt: skip
    if note is None:
        raise _lr_not_found()
    return envelope(note.model_dump(mode="json"))


@router.get("/looks/{finding_id}/stills/{artifact_id}", response_model=None)
async def get_look_still(
    ctx: ProjectCtx, session: SessionDep, request: Request, finding_id: uuid.UUID,
    artifact_id: uuid.UUID,
) -> Response:  # fmt: skip
    """One still the look kept: the stored JPEG bytes, never cached, never sniffed."""
    require_role(ctx, Role.MEMBER)
    data = await read_look_still(
        session, request.app.state.artifact_store, project_id=ctx.project.id,
        viewer_id=ctx.user.id, finding_id=finding_id, artifact_id=artifact_id,
        ttl=request.app.state.settings.artifact_ttl_seconds,
    )  # fmt: skip
    if data is None:
        raise _lr_not_found()
    return Response(content=data, media_type=_LR_JPEG, headers=dict(LOOK_STILL_HEADERS))
