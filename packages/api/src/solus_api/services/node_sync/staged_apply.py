"""Apply a review: its kept `SyncResult` lands as a sync of its unit with no connector call
(SOLUSDEV-330 P8-30 and P8-30b, spec A22 and A23; docs/api/workspace.md "Sync per node").

Apply is a compare-and-swap: `runtime.commit_staged_sync` runs this module's guard inside the
commit's own transaction, under the source's sync lock. The guard locks the review row and lands
nothing unless the review is still `ready` with its copy (a second Apply of it is told it is not
ready) and the unit's base (its last succeeded sync and the digest of its cursor entries) is
still the review's; the review turns `applied` in that same transaction. A stale Apply is the
review's failure (`failed`, `review_stale`, its copy dropped), never the source's. Any other
failure (a graph write, the bound `REVIEW_APPLY_SECONDS`, a cancellation) leaves the review
`ready` with its copy until it expires: the calls are spent once. An end that comes after the
commit landed (the bound or a cancel in the work after it) never undoes it. After a landed Apply
the twin and the scenes follow (`staged_finish`), dispatched as `routers/sources._dispatch_sync`
dispatches a sync: in this background task when syncs run inline or there is no queue, else as
one worker job carrying ids only. Marks are cleared up to the review's start, never later: a
notice that came after the review read the unit stays.

Shared code: it names no provider. Events and logs carry ids, fixed words and codes.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Any, Final, cast

from sqlalchemy import null, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api import models as orm
from solus_api.connectors import contracts as cc
from solus_api.connectors import runtime
from solus_api.models import NodeSyncReview, Source, SourceStatus
from solus_api.services.events import emit_event
from solus_api.services.node_sync import node_sync_service as nss
from solus_api.services.node_sync import staged_review as sr
from solus_api.services.node_sync import sync_unit_types as nt
from solus_api.services.node_sync import sync_units as su

if TYPE_CHECKING:
    from fastapi import FastAPI

    from solus_api.deps import ProjectContext

logger = logging.getLogger(__name__)

_SA_FINISH_JOB: Final = "finish_staged_apply"  # the worker's job: source, unit key, sync id
_SA_INTERRUPTED: Final = "interrupted"  # an end with no code: the review stays ready
_SA_NOT_CONNECTED: Final = "not_connected"  # a revoke came first: the purge's end, `expired`
#: The job of an Apply no Sync ever began (still `queued`) ends `failed` with one of these.
_SA_UNBEGUN: Final = {
    _SA_INTERRUPTED: "The apply did not start",
    _SA_NOT_CONNECTED: "This source is not connected",
}

#: The base a review goes stale against: the unit's last succeeded sync and its cursor digest.
_SaBase = tuple[uuid.UUID | None, str | None]


@dataclass(frozen=True)
class _SaApply:
    """One queued Apply: its review, the copy it lands, the unit, its job, the review's base and
    when the review started (marks made after it are newer than the copy)."""

    review_id: uuid.UUID
    result: cc.SyncResult
    subject: nss.NodeSyncSubject
    job_id: uuid.UUID
    base: _SaBase
    fetched_at: datetime


async def _sa_check(
    session: AsyncSession, review: NodeSyncReview, subject: nss.NodeSyncSubject
) -> None:
    """409 `review_expired`, `review_not_ready`, `sync_in_progress`, `review_stale`."""
    if sr._sr_state(review) == "expired":
        raise sr._sr_refusal("review_expired")
    if review.state != "ready" or review.result is None:
        raise sr._sr_refusal("review_not_ready")
    if subject.source.status is SourceStatus.SYNCING:
        raise sr._sr_refusal("sync_in_progress")
    made = (review.source_id, review.unit_key, review.base_sync_id, review.base_cursor_digest)
    if (subject.source.id, subject.unit_key, *await sr._sr_base(session, subject)) != made:
        raise sr._sr_refusal("review_stale")


async def apply_review(
    session: AsyncSession, ctx: ProjectContext, review_id: uuid.UUID, *, app: FastAPI
) -> tuple[uuid.UUID, Callable[[], Awaitable[None]]]:
    """Queue the Apply of the caller's ready review as a job of kind sync (no connector call).
    Answers the job id and the work to run after the response. The review stays `ready` until
    its commit lands (A23 b): the commit, not this request, moves it."""
    review = await sr._sr_own(session, ctx, review_id, with_result=True)
    registry = app.state.connector_registry
    subject = await nss.node_sync_subject(session, ctx, review.entity_id, registry=registry)
    await _sa_check(session, review, subject)
    result = cc.SyncResult.model_validate(review.result)
    job = orm.Job(
        project_id=ctx.project.id, team_id=ctx.team.id, kind=orm.JobKind.SYNC,
        status=orm.JobStatus.QUEUED, created_by=ctx.user.id, result_ref=sr.apply_ref(review.id),
    )  # fmt: skip
    session.add(job)
    payload = {"source_id": str(review.source_id), "unit": review.unit_key}
    emit_event(
        session, user=ctx.user, event_type="node.sync_review_applied", team_id=ctx.team.id,
        project_id=ctx.project.id, payload=payload,
    )  # fmt: skip
    await session.commit()
    base = (review.base_sync_id, review.base_cursor_digest)
    apply = _SaApply(review.id, result, subject, job.id, base, review.created_at)
    return job.id, partial(_sa_start, app, apply)


async def _sa_start(app: FastAPI, apply: _SaApply) -> None:
    """The Apply runs on the app's review runner, keyed by its job (it holds no person's slot):
    an API shutdown cancels it there, once, and its end is recorded (A22 c, g); the request's
    own cancellation (a client gone) leaves it running. This awaits its end."""
    ended = asyncio.Event()

    async def run() -> None:
        try:
            await _sa_run(app, apply)
        finally:
            ended.set()

    sr.review_runner(app.state).start(apply.job_id, run())
    await ended.wait()


def _sa_admit(source: Source) -> None:
    """An Apply spends only a connected source's kept calls: one the spend rule calls not
    connected (PENDING or DISCONNECTED; a revoke sets DISCONNECTED) refuses it, nothing landed."""
    if source.status in sr._SR_UNCONNECTED:
        raise cc.ConnectorError(_SA_NOT_CONNECTED, "This source is not connected")


async def _sa_guard(session: AsyncSession, source: Source, *, apply: _SaApply) -> None:
    """A22 (a), A23 (b), inside the commit under the sync lock (`source` is the Source re-read in
    that transaction): the source's row locked FOR NO KEY UPDATE (a revoke waits for this commit;
    a row that references the source, a new review or a mark, does not) and still connected, the
    review row locked and still `ready` with its copy, the unit's base still the review's; the
    review then reads `applied` in the transaction that lands its rows."""
    await session.refresh(source, with_for_update={"key_share": True})
    _sa_admit(source)
    review = NodeSyncReview
    ready = await session.scalar(
        select(review.id).where(
            review.id == apply.review_id, review.state == "ready", review.result.is_not(None)
        ).with_for_update()
    )  # fmt: skip
    if ready is None:  # another Apply landed it, or it expired or failed meanwhile
        raise cc.ConnectorError("review_not_ready", "This review is not ready to apply")
    if await sr._sr_base(session, replace(apply.subject, source=source)) != apply.base:
        raise cc.ConnectorError("review_stale", "The node synced since this review")
    await session.execute(
        update(review).where(review.id == ready).values(state="applied", result=null())
    )


async def _sa_run(app: FastAPI, apply: _SaApply) -> None:
    """The Apply job: the conditional commit within its bound, the review settled by how it
    ended, then the finish of a landed Apply. A cancel that comes after the commit landed (in
    the work after it) leaves it landed: the finish still runs, then the cancel goes on."""
    state, subject = app.state, apply.subject
    code, sync_id = cast(str | None, _SA_INTERRUPTED), cast(uuid.UUID | None, None)
    try:
        sync_id, code = await runtime.commit_staged_sync(
            state.sessionmaker, subject.source.id, apply.result,
            unit_key=subject.unit_key or None, job_id=apply.job_id,
            hub=getattr(state, "graph_hub", None), registry=state.connector_registry,
            connector=subject.connector, guard=partial(_sa_guard, apply=apply),
            seconds=nt.REVIEW_APPLY_SECONDS, marks_before=apply.fetched_at, admit=_sa_admit,
        )  # fmt: skip
    except asyncio.CancelledError:
        sync_id = await _sa_landed(state, apply.job_id)
        code = _SA_INTERRUPTED if sync_id is None else None
        raise
    except Exception as exc:  # noqa: BLE001 - a begin that raised: no Sync; the job ends below
        refused = isinstance(exc, cc.ConnectorError) and exc.code == _SA_NOT_CONNECTED
        code = _SA_NOT_CONNECTED if refused else _SA_INTERRUPTED
        logger.warning(
            "review apply interrupted: job=%s code=%s error=%s",
            apply.job_id, code, type(exc).__name__,
        )  # fmt: skip
    finally:
        await _sa_settle(state, apply, code)
        logger.info("review applied: review=%s job=%s code=%s", apply.review_id, apply.job_id, code)
        if code is None and sync_id is not None:
            await _sa_finish(app, subject, sync_id)


async def _sa_landed(state: Any, job_id: uuid.UUID) -> uuid.UUID | None:
    """The Apply's own Sync when its commit landed (it reads SUCCEEDED), else None."""
    async with state.sessionmaker() as session:
        landed: uuid.UUID | None = await session.scalar(
            select(orm.Sync.id).where(
                orm.Sync.job_id == job_id, orm.Sync.status == orm.JobStatus.SUCCEEDED
            )
        )
    return landed


async def _sa_settle(state: Any, apply: _SaApply, code: str | None) -> None:
    """The review after its Apply ended (A22 b, d; A23 b): a landed Apply turned it `applied` in
    its own commit; a stale one fails it here, only while it still reads `ready`; any other end
    leaves it `ready` with its copy; a source no longer connected ends it as the purge does
    (`expired`, its copy dropped). A job no Sync ever began (still `queued`) ends `failed`
    (`interrupted` or `not_connected`), so no panel follows it forever. The source's canvases
    are told on every end: the panel reads the review again on that frame."""
    review, job = NodeSyncReview, orm.Job
    async with state.sessionmaker() as session:
        if code == "review_stale":
            await session.execute(
                update(review).where(review.id == apply.review_id, review.state == "ready")
                .values(result=null(), state="failed", reason="review_stale")
            )  # fmt: skip
        if code == _SA_NOT_CONNECTED:
            await sr._sr_expire(session, review.id == apply.review_id)
        if code in _SA_UNBEGUN:
            error = {"code": code, "message": _SA_UNBEGUN[code]}
            await session.execute(
                update(job).where(job.id == apply.job_id, job.status == orm.JobStatus.QUEUED)
                .values(status=orm.JobStatus.FAILED, error=error, finished_at=orm.utcnow())
            )  # fmt: skip
        if (source := await session.get(Source, apply.subject.source.id)) is not None:
            su.queue_marks_frame(session, source)
        await session.commit()


async def _sa_finish(app: FastAPI, subject: nss.NodeSyncSubject, sync_id: uuid.UUID) -> None:
    """A22 (f): the finish as `_dispatch_sync` decides for a sync: here when syncs run inline or
    there is no queue, else one worker job through the app's one pool (ids only)."""
    from solus_api.livebench.twin.twin_meshes import MeshJobDeps
    from solus_api.routers.sources import _arq_pool
    from solus_api.services.node_sync import staged_finish

    settings, key = app.state.settings, subject.unit_key or None
    if settings.sync_inline or not settings.redis_url:
        await staged_finish.finish_staged_apply(
            MeshJobDeps.of_app(app.state), subject.source.id, key, sync_id,
            hub=getattr(app.state, "graph_hub", None),
        )  # fmt: skip
        return
    ids = (str(subject.source.id), subject.unit_key, str(sync_id))
    try:
        await (await _arq_pool(app)).enqueue_job(_SA_FINISH_JOB, *ids)
    except Exception as exc:  # noqa: BLE001 - the Apply landed; the next sync finishes it
        logger.warning(
            "staged apply finish not queued: source=%s sync=%s error=%s",
            subject.source.id, sync_id, type(exc).__name__,
        )  # fmt: skip
