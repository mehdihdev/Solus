"""SOLUSDEV-330 — a board's 3D model for the desktop's orbit viewer
(docs/api/kicad-development.md, "Board 3D model").

`POST /projects/{project_id}/entities/{entity_id}/board-model` reads the entity in the caller's own
graph scope, finds the source that draws it (`Renderers.plan`, the same planner `render_view`
uses), has the CALLER'S OWN companion run that source's flagged model export, reads the one
artifact through `bridge.service.consume_tool_model` (header-checked, read once) and re-stores it
as the caller's TTL artifact, which the existing content route serves. Never reachable by the
model; nothing is dispatched for an entity no source draws.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Final

from fastapi import APIRouter, Request, Response

from solus_api.agent.tools.tool import ToolException
from solus_api.agent.vision.render_view import _subject_of
from solus_api.agent.vision.renderers import Renderers, RenderRefusedError
from solus_api.core.errors import APIError
from solus_api.core.responses import envelope
from solus_api.deps import (
    BridgeSessionsDep,
    ProjectCtx,
    RegistryDep,
    SecretStoreDep,
    SessionDep,
    SessionMakerDep,
    SettingsDep,
    require_role,
)
from solus_api.extensions.ratelimit import get_or_create_limiter, rate_limited_response
from solus_api.graph.read_scope import bind_scope, resolve_scope
from solus_api.models import Role
from solus_api.schemas import serialize_artifact_ref
from solus_api.services.artifacts import create_artifact
from solus_api.services.events import emit_event

logger = logging.getLogger("solus.board_models")

router = APIRouter(prefix="/api/v1/projects/{project_id}/entities")

#: Each request runs an export on the caller's machine: a person opens a viewer, not a stream.
MODEL_LIMIT: Final = 20
_WINDOW_SECONDS: Final = 60
GLB_MEDIA_TYPE: Final = "model/gltf-binary"
SOURCE_TOOL: Final = "board_model"
NO_MODEL: Final = "This entity has no 3D board model"


@router.post("/{entity_id}/board-model", status_code=201, response_model=None)
async def board_model(
    entity_id: uuid.UUID,
    request: Request,
    ctx: ProjectCtx,
    session: SessionDep,
    sessionmaker: SessionMakerDep,
    settings: SettingsDep,
    bridge: BridgeSessionsDep,
    connectors: RegistryDep,
    secret_store: SecretStoreDep,
) -> dict[str, Any] | Response:
    require_role(ctx, Role.VIEWER)
    limiter = get_or_create_limiter(request.app.state, "board_model_limiter", _WINDOW_SECONDS)
    if limiter.bump(f"{ctx.user.id}:{ctx.project.id}") > MODEL_LIMIT:
        return rate_limited_response("Too many 3D model requests; wait a minute", _WINDOW_SECONDS)
    store = request.app.state.artifact_store
    renderers = Renderers(
        sessions=sessionmaker,
        project_id=ctx.project.id,
        user_id=ctx.user.id,
        team_id=ctx.team.id,
        secret_store=secret_store,
        artifact_store=store,
        artifact_ttl_seconds=settings.artifact_ttl_seconds,
        connectors=connectors,
        bridge=bridge,
        call_cap_bytes=settings.bridge_tool_call_max_bytes,
        artifact_max_bytes=settings.artifact_max_bytes,
    )
    scope = await resolve_scope(session, ctx.project.id, ctx.user.id)
    with bind_scope(scope):
        try:
            subject = await _subject_of(session, ctx.project.id, entity_id)
        except ToolException:
            raise APIError(404, "not_found", NO_MODEL) from None
        plan = await renderers.plan(session, subject)
    if plan is None or plan.model_tool is None:
        raise APIError(404, "not_found", NO_MODEL)
    try:
        data = await renderers.board_model(plan)
    except RenderRefusedError as exc:
        logger.info("board model refused project=%s: %s", ctx.project.id, exc)
        raise APIError(409, "model_unavailable", f"No 3D model right now: {exc}") from None
    artifact = await create_artifact(
        session,
        store,
        project_id=ctx.project.id,
        created_by=ctx.user.id,
        data=data,
        media_type=GLB_MEDIA_TYPE,
        source_tool=SOURCE_TOOL,
        tool_call_id=None,
    )
    emit_event(
        session,
        user=ctx.user,
        event_type="board_model.exported",
        team_id=ctx.team.id,
        project_id=ctx.project.id,
        payload={"entity_id": str(subject.id), "bytes": len(data), "renderer": plan.renderer},
    )
    await session.commit()
    return envelope(serialize_artifact_ref(artifact))
