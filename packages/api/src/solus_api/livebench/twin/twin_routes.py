"""SOLUSDEV-330 P8-09: the twin routes (spec 1.13; docs/api/bench-scene.md "The routes").

`GET /bench/twin`, `POST /bench/twin/meshes`, `GET /bench/twin/meshes/{mesh_id}` and
`GET /bench/cad-nodes`; P8-10 adds `PUT` and `GET /bench/runs/{run_id}/twin` (run pins, spec 1.14;
`twin_pins.py`) and the mesh read's `run=`. Every route: authenticated (`ProjectCtx`: no token
401, another team's project 404), `require_verified` at router level, the member role (a viewer
403), read in the viewer's scope (decision 17), inputs bounded. A GET writes nothing. No route
builds a connector client, enqueues a sync or reads a credential: geometry is the synced copy and
mesh rows Solus already made. A mesh's bytes are served for the exact node and revision asked (or
the mesh a readable run's pin names for it), never cached.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel

from solus_api.core.config import Settings
from solus_api.core.errors import APIError
from solus_api.deps import (
    ProjectContext,
    ProjectCtx,
    SessionDep,
    SettingsDep,
    require_role,
    require_verified,
)
from solus_api.graph.read_scope import resolve_scope
from solus_api.livebench.twin import twin_meshes, twin_pins
from solus_api.livebench.twin import twin_types as tt
from solus_api.livebench.twin.twin_service import assemble_twin, cad_node_rows, servable_mesh
from solus_api.models import Role
from solus_api.services.events import emit_event
from solus_api.storage.artifact_store import ArtifactNotFoundError

logger = logging.getLogger("solus.livebench.twin.routes")

twin_router = APIRouter(
    prefix="/api/v1/projects/{project_id}/bench", dependencies=[Depends(require_verified)]
)

_TR_NOT_FOUND: Final = "Twin resource not found"
_TR_NO_STORE: Final = {"Cache-Control": "private, no-store"}  # geometry never in a disk cache
_TR_BUSY: Final = {
    "twin_mesh_queue_full": "Too many meshes are being prepared; try again shortly.",
    "twin_mesh_team_busy": "Your team has too many meshes waiting; try again shortly.",
    "twin_pin_limit": "This run's twin has been pinned as many times as a run allows.",
}


class TwinEnvelope(BaseModel):
    """`{data: TwinOut}`: the success envelope, so the schema names the twin's shape."""

    data: tt.TwinOut


class MeshRequestEnvelope(BaseModel):
    data: tt.MeshRequestOut


class CadNodesEnvelope(BaseModel):
    data: tt.CadNodesOut


@twin_router.get("/twin", response_model=TwinEnvelope)
async def read_twin(
    ctx: ProjectCtx,
    session: SessionDep,
    root: Annotated[list[UUID] | None, Query(max_length=tt.TWIN_MAX_ROOTS)] = None,
    part: Annotated[list[UUID] | None, Query(max_length=tt.TWIN_MAX_PARTS)] = None,
) -> TwinEnvelope:
    """The twin of the `root` ids (CAD nodes, robots) and the bench's `part` ids."""
    require_role(ctx, Role.MEMBER)
    scope = await resolve_scope(session, ctx.project.id, ctx.user.id)
    twin = await assemble_twin(session, scope, ctx.team.id, root or [], part or [])
    return TwinEnvelope(data=twin)


async def _tr_refused(session: SessionDep, ctx: ProjectContext, code: str) -> APIError:
    """A capacity refusal: its `rate_limit.exceeded` committed (it outlives the refused
    request), one log line with ids, and the 429 to raise."""
    emit_event(
        session,
        user=ctx.user,
        event_type="rate_limit.exceeded",
        team_id=ctx.team.id,
        project_id=ctx.project.id,
        payload={"budget": code},
    )
    await session.commit()
    logger.warning(
        "twin meshes refused project=%s user=%s code=%s", ctx.project.id, ctx.user.id, code
    )
    return APIError(429, code, _TR_BUSY[code])


async def _tr_pool(request: Request, settings: Settings) -> Any:
    """The API's ARQ pool where a worker runs (`routers/sources.py:_dispatch_sync`'s rule), else
    None: this process's bounded runner."""
    if settings.sync_inline or not settings.redis_url:
        return None
    from solus_api.routers.sources import _arq_pool

    return await _arq_pool(request.app)


@twin_router.post("/twin/meshes", status_code=202, response_model=MeshRequestEnvelope)
async def ask_twin_meshes(
    body: tt.MeshRequestIn,
    request: Request,
    ctx: ProjectCtx,
    session: SessionDep,
    settings: SettingsDep,
) -> MeshRequestEnvelope:
    """Rows for the visible leaves named (queued, ready or refused), dispatched after the
    commit; 429 past the team's queued cap or when this process's runner is full."""
    require_role(ctx, Role.MEMBER)
    done = await twin_meshes.request_meshes(session, ctx, body.cad_node_ids)
    if done.team_busy:
        raise await _tr_refused(session, ctx, "twin_mesh_team_busy")
    emit_event(
        session,
        user=ctx.user,
        event_type="bench.twin_meshes_requested",
        team_id=ctx.team.id,
        project_id=ctx.project.id,
        payload=done.out.model_dump(),
    )
    await session.commit()
    deps = twin_meshes.MeshJobDeps.of_app(request.app.state)
    pool = await _tr_pool(request, settings)
    if not await twin_meshes.dispatch_mesh_jobs(done.dispatch, arq_pool=pool, deps=deps):
        raise await _tr_refused(session, ctx, "twin_mesh_queue_full")
    return MeshRequestEnvelope(data=done.out)


@twin_router.get("/twin/meshes/{mesh_id}")
async def read_twin_mesh(
    mesh_id: UUID,
    node: UUID,
    request: Request,
    ctx: ProjectCtx,
    session: SessionDep,
    run: UUID | None = None,
) -> Response:
    """The mesh JSON bytes for `node`: on the live twin (its revision), or with `run` on that
    run's pinned twin (the mesh its pin names for a body the caller keeps)."""
    require_role(ctx, Role.MEMBER)
    scope = await resolve_scope(session, ctx.project.id, ctx.user.id)
    found = (
        await twin_pins.pinned_mesh(session, scope, ctx.team.id, run, mesh_id, node)
        if run is not None
        else await servable_mesh(session, scope, ctx.team.id, mesh_id, node)
    )
    try:
        content = None if found is None else await request.app.state.artifact_store.get(str(found))
    except ArtifactNotFoundError:
        logger.error("twin mesh bytes missing project=%s mesh=%s", ctx.project.id, mesh_id)
        content = None
    if content is None:
        logger.info(
            "twin mesh not served project=%s mesh=%s node=%s", ctx.project.id, mesh_id, node
        )
        raise APIError(404, "not_found", _TR_NOT_FOUND)
    return Response(content=content, media_type="application/json", headers=_TR_NO_STORE)


@twin_router.get("/cad-nodes", response_model=CadNodesEnvelope)
async def read_cad_nodes(
    ctx: ProjectCtx,
    session: SessionDep,
    q: Annotated[str, Query(max_length=tt.CAD_NODES_QUERY_MAX)] = "",
) -> CadNodesEnvelope:
    """The add menu's CAD rows whose name contains `q`."""
    require_role(ctx, Role.MEMBER)
    scope = await resolve_scope(session, ctx.project.id, ctx.user.id)
    return CadNodesEnvelope(data=await cad_node_rows(session, scope, ctx.team.id, q))


# ------------------------------------------------------------------------------- run pins


@twin_router.put("/runs/{run_id}/twin", response_model=TwinEnvelope)
async def pin_run_twin(
    run_id: UUID,
    body: tt.TwinPinIn,
    request: Request,
    ctx: ProjectCtx,
    session: SessionDep,
) -> TwinEnvelope:
    """Pin the twin of these roots and parts to the caller's own running run (spec 1.14)."""
    require_role(ctx, Role.MEMBER)
    captures = getattr(request.app.state, "bench_runs", None)
    held = captures is not None and captures.contains(run_id)
    pinned = await twin_pins.pin_twin(session, ctx, run_id, body, held=held)
    if pinned is None:
        raise await _tr_refused(session, ctx, "twin_pin_limit")
    twin, puts = pinned
    emit_event(
        session,
        user=ctx.user,
        event_type="bench.twin_pinned",
        team_id=ctx.team.id,
        project_id=ctx.project.id,
        payload={"run_id": str(run_id), "bodies": len(twin.bodies), "puts": puts},
    )
    await session.commit()
    return TwinEnvelope(data=twin)


@twin_router.get("/runs/{run_id}/twin", response_model=TwinEnvelope)
async def read_run_twin(
    run_id: UUID, request: Request, ctx: ProjectCtx, session: SessionDep
) -> TwinEnvelope:
    """The run's pinned twin as the caller may read it (spec 1.14)."""
    require_role(ctx, Role.MEMBER)
    state = request.app.state
    twin = await twin_pins.read_pinned_twin(
        session,
        ctx,
        run_id,
        artifacts=state.artifact_store,
        ttl_seconds=state.settings.artifact_ttl_seconds,
    )
    return TwinEnvelope(data=twin)
