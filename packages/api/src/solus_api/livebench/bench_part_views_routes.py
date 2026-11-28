"""SOLUSDEV-330 P2-04 — `GET /bench/part-views` (docs/api/bench-sessions.md §13): one row per
hardware part the caller can see, built by `bench_part_views.part_views`.

Read only; any member (a viewer included), through `ProjectCtx` (the same centralized auth and
team scoping as every other route): no token is 401, a non-member and another team's project
404. The add menu, the picker and the windows read this one route, so what it leaves out is
what the bench never shows: hardware, a robot, a CAD node and a session hidden from the caller.
A `root_id` that is unknown, foreign or hidden matches nothing (no 404: no existence oracle).
The route reads Solus's own state only and makes no connector call.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

from solus_api.deps import ProjectCtx, SessionDep
from solus_api.livebench.bench_part_view_types import MAX_VIEW_ROOTS, PartViewsOut
from solus_api.livebench.bench_part_views import part_views
from solus_api.livebench.bench_subjects import bench_deps_of

router = APIRouter(prefix="/api/v1/projects/{project_id}/bench")


class PartViewsEnvelope(BaseModel):
    """`{data: PartViewsOut}`: the success envelope, so the schema names the row shape."""

    data: PartViewsOut


@router.get("/part-views", response_model=PartViewsEnvelope)
async def read_part_views(
    ctx: ProjectCtx,
    session: SessionDep,
    request: Request,
    root_id: Annotated[list[uuid.UUID] | None, Query(max_length=MAX_VIEW_ROOTS)] = None,
) -> PartViewsEnvelope:
    """Every hardware part the caller can see; with `root_id` (repeatable, at most 16; more is
    422), the rows whose `entity_id` or `root_id` is one of them."""
    views = await part_views(
        session,
        bench_deps_of(request.app.state),
        ctx.project.id,
        ctx.user.id,
        roots=root_id or (),
    )
    return PartViewsEnvelope(data=views)
