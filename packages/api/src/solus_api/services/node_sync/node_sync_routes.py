"""The sync routes (SOLUSDEV-330 P8-29, spec 1.22; docs/api/workspace.md "The routes").

`GET /entities/{id}/sync`, `GET /sources/sync-marks`, `PUT /sources/{id}/sync-units/{unit}/policy`
and `POST /entities/{id}/sync`; P8-30 adds the review routes. Every route: authenticated
(`ProjectCtx`: no token 401, another team's project 404), `require_verified` at router level,
team-scoped, 404 for an unknown or hidden row alike. The reads answer every role and make zero
connector calls; `PUT` and `POST` need MEMBER. A node sync goes through the one enqueue
(`routers/sources.enqueue_sync`), which checks who may spend a metered source's calls.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from pydantic import BaseModel
from sqlalchemy import ColumnElement, and_, not_, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from uuid6 import uuid7

from solus_api.core.errors import APIError
from solus_api.deps import (
    ProjectContext,
    ProjectCtx,
    RegistryDep,
    SessionDep,
    SettingsDep,
    require_role,
    require_verified,
)
from solus_api.graph.read_scope import current_scope
from solus_api.models import GraphEntity, Role, Source, SourceSyncUnit, utcnow
from solus_api.routers.sources import enqueue_sync
from solus_api.services.events import emit_event
from solus_api.services.node_sync import node_sync_service as nss
from solus_api.services.node_sync import staged_apply as sa
from solus_api.services.node_sync import staged_review as sr
from solus_api.services.node_sync import sync_unit_types as nt
from solus_api.services.node_sync import sync_units as su
from solus_api.services.node_sync.node_sync_enqueue import checked_node

logger = logging.getLogger(__name__)

node_sync_router = APIRouter(
    prefix="/api/v1/projects/{project_id}", dependencies=[Depends(require_verified)]
)


class SyncSectionEnvelope(BaseModel):
    data: nss.NodeSyncSectionOut


class SyncMarksEnvelope(BaseModel):
    data: nt.SyncMarksOut


class SyncPolicyEnvelope(BaseModel):
    data: nt.SyncPolicyOut


class NodeSyncEnvelope(BaseModel):
    data: nt.NodeSyncOut


def _nsr_redis(request: Request) -> object | None:
    return getattr(request.app.state, "redis", None)


@node_sync_router.get("/entities/{entity_id}/sync", response_model=SyncSectionEnvelope)
async def read_node_sync(
    entity_id: uuid.UUID,
    ctx: ProjectCtx,
    session: SessionDep,
    request: Request,
    settings: SettingsDep,
    registry: RegistryDep,
) -> SyncSectionEnvelope:
    """The node's Sync section; zero connector calls."""
    subject = await nss.node_sync_subject(session, ctx, entity_id, registry=registry)
    section = await nss.sync_section(
        session, ctx, subject, settings=settings, redis=_nsr_redis(request), registry=registry
    )
    return SyncSectionEnvelope(data=section)


# ------------------------------------------------------------------------- the marks read


def _nsr_in_unit(source: Source, unit_key: str, registry: Any) -> ColumnElement[bool] | None:
    """The entities of one unit of `source`, through the connector's prefix hook."""
    hook = getattr(su.unit_connector(source, registry), "unit_key_prefix", None)
    try:
        prefix = str(hook(unit_key)) if callable(hook) else None
    except ValueError:
        return None
    return None if prefix is None else GraphEntity.external_ref.startswith(prefix, autoescape=True)


async def _nsr_unit_rows(
    session: AsyncSession, mark: su.UnitMark, sources: dict[uuid.UUID, Source], registry: Any
) -> ColumnElement[bool] | None:
    """The entity rows of one marked unit. A whole-source mark leaves out the units it no longer
    covers (`su.whole_mark_covers`, the Sync section's rule too: A23 d) and every `nothing`
    unit: no badge on the canvas or the twin (its panel still shows the chip)."""
    source = sources.get(mark.source_id)
    if source is None:
        return None
    rows = GraphEntity.source_id == source.id
    if not mark.unit_key:
        units = await su.unit_rows(session, source)
        out = [
            r.unit_key
            for r in units
            if r.unit_key and (r.policy == "nothing" or not su.whole_mark_covers(mark.at, r))
        ]
        kept = [_nsr_in_unit(source, key, registry) for key in out]
        return and_(rows, *(not_(in_unit) for in_unit in kept if in_unit is not None))
    in_unit = _nsr_in_unit(source, mark.unit_key, registry)
    return None if in_unit is None else and_(rows, in_unit)


async def _nsr_marked_entities(
    session: AsyncSession, ctx: ProjectContext, rows: list[ColumnElement[bool]]
) -> list[uuid.UUID]:
    if not rows:
        return []
    visible = (current_scope(ctx.project.id).entity_predicate(), GraphEntity.deleted_at.is_(None))
    found = await session.scalars(
        select(GraphEntity.id)
        .where(*visible, or_(*rows))
        .order_by(GraphEntity.id)
        .limit(nt.MARKS_MAX_ENTITIES + 1)
    )
    return list(found)


@node_sync_router.get("/sources/sync-marks", response_model=SyncMarksEnvelope)
async def read_sync_marks(
    ctx: ProjectCtx, session: SessionDep, registry: RegistryDep
) -> SyncMarksEnvelope:
    """The project's marked units (never a `nothing` one) and the live entities in them the
    caller may see: the canvas badges. Zero connector calls."""
    project, team = ctx.project.id, ctx.team.id
    marks, more = await su.marked_units(session, project, team, registry=registry)
    found = await session.scalars(
        select(Source).where(
            Source.id.in_({m.source_id for m in marks}),
            Source.project_id == project,
            Source.team_id == team,
        )
    )
    sources = {source.id: source for source in found}
    found_rows = [await _nsr_unit_rows(session, m, sources, registry) for m in marks]
    rows = [row for row in found_rows if row is not None]
    ids, cap = await _nsr_marked_entities(session, ctx, rows), nt.MARKS_MAX_ENTITIES
    units = [
        nt.SyncMarkOut(
            source_id=m.source_id, unit_key=m.unit_key, at=m.at, via=m.via, policy=m.policy
        )
        for m in marks
    ]
    marks_out = nt.SyncMarksOut(units=units, entity_ids=ids[:cap], more=more or len(ids) > cap)
    return SyncMarksEnvelope(data=marks_out)


# ------------------------------------------------------------------------------- the policy


def _nsr_unit_key(source: Source, unit: str, connector: object) -> str:
    """The path's unit as a key the source tracks: 422 malformed, 409 `unit_not_tracked`."""
    try:
        key = nt.unit_key_from_path(unit)
    except ValueError:
        logger.info("policy refused: source=%s reason=malformed_unit", source.id)
        raise APIError(422, "validation_error", "The unit is not a document id or -") from None
    narrow = getattr(connector, "narrow_config", None)
    try:
        if key and callable(narrow):
            narrow(source.config, key)
        elif key:
            raise ValueError("no unit hook")
    except (ValueError, TypeError, KeyError):
        logger.info("policy refused: source=%s reason=unit_not_tracked", source.id)
        raise APIError(409, "unit_not_tracked", "This source does not track that unit") from None
    return key


async def _nsr_write_policy(
    session: AsyncSession, ctx: ProjectContext, source: Source, key: str, policy: str
) -> None:
    """One upsert on (source, unit), scoped to the source's project and team."""
    values = {"policy": policy, "updated_by": ctx.user.id, "updated_at": utcnow()}
    insert = pg_insert(SourceSyncUnit).values(
        id=uuid7(), project_id=source.project_id, team_id=source.team_id, source_id=source.id,
        unit_key=key, **values,
    )  # fmt: skip
    scoped = and_(
        SourceSyncUnit.project_id == source.project_id, SourceSyncUnit.team_id == source.team_id
    )
    await session.execute(
        insert.on_conflict_do_update(
            index_elements=[SourceSyncUnit.source_id, SourceSyncUnit.unit_key],
            set_=values,
            where=scoped,
        )
    )


@node_sync_router.put(
    "/sources/{source_id}/sync-units/{unit}/policy", response_model=SyncPolicyEnvelope
)
async def set_unit_policy(
    source_id: uuid.UUID,
    unit: str,
    body: nt.SyncPolicyIn,
    ctx: ProjectCtx,
    session: SessionDep,
    registry: RegistryDep,
) -> SyncPolicyEnvelope:
    """Set one unit's policy: `tell_me` and `nothing` spend nothing (any MEMBER); `automatic`
    on a metered source only for a person `may_spend` allows. A revision view sets nothing."""
    require_role(ctx, Role.MEMBER)
    source = await session.scalar(
        select(Source).where(
            Source.id == source_id, Source.project_id == ctx.project.id,
            Source.team_id == ctx.team.id, Source.revision_base_source_id.is_(None),
        )
    )  # fmt: skip
    connector = None if source is None else su.unit_connector(source, registry)
    if source is None or connector is None:
        raise APIError(404, "not_found", "Source not found")
    key = _nsr_unit_key(source, unit, connector)
    if body.policy == "automatic":
        await nss.refuse_unless_spender(session, ctx, source, registry=registry)
    await _nsr_write_policy(session, ctx, source, key, body.policy)
    emit_event(
        session, user=ctx.user, event_type="source.sync_policy_set", team_id=ctx.team.id,
        project_id=ctx.project.id, payload={"source_id": str(source.id), "policy": body.policy},
    )  # fmt: skip
    await session.commit()
    return SyncPolicyEnvelope(data=nt.SyncPolicyOut(policy=body.policy))


# ------------------------------------------------------------------------------ a node sync


@node_sync_router.post(
    "/entities/{entity_id}/sync", status_code=202, response_model=NodeSyncEnvelope
)
async def sync_node(
    entity_id: uuid.UUID,
    body: nt.NodeSyncIn,
    ctx: ProjectCtx,
    session: SessionDep,
    request: Request,
    background_tasks: BackgroundTasks,
    settings: SettingsDep,
    registry: RegistryDep,
    response: Response,
) -> NodeSyncEnvelope:
    """Queue the node's unit (`unit`) or its whole source (`source`) through the one enqueue:
    403 `not_connection_owner` for another person's connection, 409 `not_connected`,
    `sync_in_progress` or `quota_exhausted`."""
    subject = await checked_node(session, ctx, entity_id, registry=registry, settings=settings,
                                 redis=_nsr_redis(request))  # fmt: skip
    unit_key = subject.unit_key if body.scope == "unit" and subject.unit_key else None
    nss.record_node_sync(session, ctx, subject, unit_key or nt.WHOLE_SOURCE_KEY, body.scope)
    job_id = await enqueue_sync(
        session, ctx, subject.source, request, background_tasks, settings, response,
        unit_key=unit_key,
    )  # fmt: skip
    return NodeSyncEnvelope(data=nt.NodeSyncOut(job_id=job_id, unit_key=unit_key or ""))


# ------------------------------------------------------------- a review, a staged sync (P8-30)


class ReviewStartEnvelope(BaseModel):
    data: nt.ReviewStartOut


class ReviewEnvelope(BaseModel):
    data: nt.ReviewOut


class ReviewApplyEnvelope(BaseModel):
    data: nt.ReviewApplyOut


@node_sync_router.post(
    "/entities/{entity_id}/sync/review", status_code=202, response_model=ReviewStartEnvelope
)
async def review_node_sync(
    entity_id: uuid.UUID,
    ctx: ProjectCtx,
    session: SessionDep,
    request: Request,
    settings: SettingsDep,
    registry: RegistryDep,
) -> ReviewStartEnvelope:
    """Start a staged sync of the node's unit, in this process (it spends the calls once):
    403 `not_connection_owner`; 409 `not_connected`, `review_in_flight`, `sync_in_progress`,
    `quota_exhausted`; 429 `review_queue_full`. Kept staged results are purged first."""
    require_role(ctx, Role.MEMBER)  # before the purge: a viewer purges nothing
    await sr.purge_reviews(session)
    subject = await checked_node(session, ctx, entity_id, registry=registry, settings=settings,
                                 redis=_nsr_redis(request))  # fmt: skip
    review_id = await sr.start_review(session, ctx, subject, state=request.app.state)
    return ReviewStartEnvelope(data=nt.ReviewStartOut(review_id=review_id))


@node_sync_router.get("/sync-reviews/{review_id}", response_model=ReviewEnvelope)
async def read_node_review(
    review_id: uuid.UUID, ctx: ProjectCtx, session: SessionDep
) -> ReviewEnvelope:
    """The caller's own review; 404 for another person's and an unknown id alike."""
    await sr.purge_reviews(session)
    return ReviewEnvelope(data=await sr.read_review(session, ctx, review_id))


@node_sync_router.post(
    "/sync-reviews/{review_id}/apply", status_code=202, response_model=ReviewApplyEnvelope
)
async def apply_node_review(
    review_id: uuid.UUID,
    ctx: ProjectCtx,
    session: SessionDep,
    request: Request,
    background_tasks: BackgroundTasks,
    response: Response,
) -> ReviewApplyEnvelope:
    """Apply the caller's ready review as a job of kind sync, with no connector call: 409
    `review_stale`, `review_expired`, `review_not_ready`, `sync_in_progress`."""
    require_role(ctx, Role.MEMBER)
    await sr.purge_reviews(session)
    job_id, run = await sa.apply_review(session, ctx, review_id, app=request.app)
    background_tasks.add_task(run)
    response.headers["Location"] = f"/api/v1/jobs/{job_id}"
    return ReviewApplyEnvelope(data=nt.ReviewApplyOut(job_id=job_id))
