"""An approved native CAD mutation produces a hint for the existing sync spine."""

from __future__ import annotations

import asyncio
import logging
import math
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.connectors.contracts import ConnectorError
from solus_api.connectors.httpcache import CacheStore
from solus_api.connectors.integration_cache import IntegrationCache
from solus_api.connectors.onshape import tracked_document_ids
from solus_api.connectors.onshape_ops import operation_by_name
from solus_api.models import (
    AccountConnection,
    ConnectionStatus,
    Source,
    SourceStatus,
    SourceType,
    SyncTrigger,
    utcnow,
)
from solus_api.services.connections import account_ref_for
from solus_api.services.onshape_webhooks import (
    DEFAULT_QUIET_SECONDS,
    active_write_holds,
    add_write_hold,
    dirty,
    hint_state,
    owe_reconcile,
    quiet_remaining,
    release_write_hold,
    save_state,
    state_for,
)

logger = logging.getLogger("solus.onshape_write_sync")
#: Schedules the source's deferred quiet-period sync (ADR-038 §2). Never a Job row.
Enqueue = Callable[[AsyncSession, Source], Awaitable[object]]
SCHEDULING_TIMEOUT_SECONDS = 5
#: Provider calls of a sync caused by SOL's own write are attributed to it (ADR-038 §4).
WRITE_SYNC_LABEL: Final = "agent_write"


@dataclass(frozen=True)
class QuietSyncScheduler:
    """Joins the source's ONE deferred `onshape-quiet` job, the webhook path's queue.

    SOLUSDEV-330: an approved write used to queue an immediate manual sync, so N approvals
    paid for N full syncs. A stable job id (arq refuses a duplicate while one is pending)
    or the in-process quiet task makes a burst of approvals ONE sync after the quiet
    period. A lost job is harmless: the dirty generation is durable and the recovery cron
    re-queues it. "Sync now" stays on its own immediate path (`routers/sources.py`)."""

    app: Any
    settings: Any

    @property
    def quiet_seconds(self) -> int:
        return int(getattr(self.settings, "onshape_quiet_period_seconds", DEFAULT_QUIET_SECONDS))

    async def __call__(self, db: AsyncSession, source: Source) -> None:
        from solus_api.connectors import worker

        state = self.app.state
        pool = getattr(state, "arq_pool", None)
        if pool is None and getattr(self.settings, "redis_url", None):
            from solus_api.routers.sources import _arq_pool

            pool = await _arq_pool(self.app)
        if pool is not None:
            await pool.enqueue_job(
                "sync_source",
                str(source.id),
                webhook=True,
                quiet=True,
                label=WRITE_SYNC_LABEL,
                _job_id=worker.quiet_job_id(source.id),
                _defer_by=self.quiet_seconds,
            )
            return
        source_id = source.id

        async def run() -> None:
            await worker.execute_source_sync(
                sessionmaker=state.sessionmaker,
                registry=state.connector_registry,
                secret_store=state.secret_store,
                source_id=source_id,
                trigger=SyncTrigger.WEBHOOK,
                store=getattr(state, "integration_store", None),
                hub=getattr(state, "graph_hub", None),
                artifact_store=getattr(state, "artifact_store", None),
                webhook_callback_base=getattr(self.settings, "public_api_base_url", None),
                label=WRITE_SYNC_LABEL,
            )

        worker.schedule_inline_quiet(
            source_id, sessionmaker=state.sessionmaker, quiet_seconds=self.quiet_seconds, run=run
        )


def quiet_seconds_of(enqueue: object) -> int:
    value = getattr(enqueue, "quiet_seconds", None)
    return value if isinstance(value, int) else DEFAULT_QUIET_SECONDS


def scheduled(state: dict[str, Any], quiet_seconds: int) -> dict[str, Any]:
    """The honest result: no job id exists until the quiet window closes."""
    from solus_api.connectors.worker import _QUIET_MAX_WAIT_SECONDS

    wait = quiet_remaining(
        state, now=utcnow(), quiet_seconds=quiet_seconds, max_wait_seconds=_QUIET_MAX_WAIT_SECONDS
    )
    return {"status": "scheduled", "after_seconds": math.ceil(wait)}


#: Sync errors that leave the account's authority intact: a raced graph snapshot,
#: and (SOLUSDEV-330) a transient rate limit.
TRANSIENT_SYNC_ERRORS = ("revision_changed", "rate_limited")


def usable_onshape_source() -> Any:
    """THE rule for an Onshape source SOL may read or write through. One copy:
    the write-hold bookkeeping and every onshape.* tool share it (SOLUSDEV-330: a
    drifted copy here refused rate-limited sources the tools had accepted)."""
    return or_(
        Source.status.in_((SourceStatus.CONNECTED, SourceStatus.SYNCING)),
        and_(
            Source.status == SourceStatus.ERROR,
            Source.last_error["code"].as_string().in_(TRANSIENT_SYNC_ERRORS),
        ),
    )


_usable_source = usable_onshape_source


async def hold_onshape_write_sync(
    maker: async_sessionmaker[AsyncSession],
    *,
    project_id: uuid.UUID,
    team_id: uuid.UUID,
    tool_name: str,
    args: dict[str, Any],
    store: CacheStore | None,
    turn_id: uuid.UUID,
    turn_deadline: datetime,
) -> uuid.UUID | None:
    """Durable bookkeeping for an already-admitted write; never grants authority."""
    operation = operation_by_name(tool_name)
    if operation is None or not operation.requires_confirmation or "write" not in operation.tags:
        return None
    try:
        async with asyncio.timeout(SCHEDULING_TIMEOUT_SECONDS), maker() as db:
            sources = await db.scalars(
                select(Source)
                .where(
                    Source.project_id == project_id,
                    Source.team_id == team_id,
                    Source.type == SourceType.ONSHAPE,
                    _usable_source(),
                    Source.revision_base_source_id.is_(None),
                )
                .with_for_update()
            )
            selected = [
                row
                for row in sources
                if args.get("document_id") in tracked_document_ids(row.config)
            ]
            if len(selected) != 1 or not selected[0].secret_ref:
                raise ConnectorError("unavailable", "CAD source is unavailable for reconciliation")
            source = selected[0]
            refs = await _cache_refs(db, source)
            if refs is None:
                raise ConnectorError("unavailable", "CAD grant is unavailable for reconciliation")
            held = add_write_hold(state_for(source), turn_id, turn_deadline)
            if store is not None:
                for ref in refs:
                    await store.delete(
                        IntegrationCache.signal_key("onshape", ref, args["document_id"])
                    )
            save_state(source, owe_reconcile(hint_state(held)))
            await db.commit()
            return source.id
    except ConnectorError:
        raise
    except Exception:
        raise ConnectorError(
            "unavailable", "CAD reconciliation bookkeeping failed; write was not started"
        ) from None


async def release_onshape_write_sync(
    maker: async_sessionmaker[AsyncSession],
    *,
    project_id: uuid.UUID,
    team_id: uuid.UUID,
    source_id: uuid.UUID,
    turn_id: uuid.UUID,
    enqueue: Enqueue,
) -> dict[str, str]:
    """Release only this turn's scoped owner; dirty state survives enqueue failure."""
    try:
        async with asyncio.timeout(SCHEDULING_TIMEOUT_SECONDS), maker() as db:
            source = await db.scalar(
                select(Source)
                .where(
                    Source.id == source_id,
                    Source.project_id == project_id,
                    Source.team_id == team_id,
                    Source.type == SourceType.ONSHAPE,
                    Source.revision_base_source_id.is_(None),
                )
                .with_for_update()
            )
            if source is None:
                return {"status": "unavailable"}
            before = state_for(source)
            owned = str(turn_id) in before.get("write_turn_holds", {})
            state = release_write_hold(before, turn_id)
            save_state(source, state)
            if not owned or active_write_holds(state) or not dirty(state):
                await db.commit()
                return {"status": "deferred"}
            allowed = source.status in (SourceStatus.CONNECTED, SourceStatus.SYNCING) or (
                source.status == SourceStatus.ERROR
                and (source.last_error or {}).get("code") == "revision_changed"
            )
            if not allowed or not source.secret_ref or await _cache_refs(db, source) is None:
                await db.commit()
                return {"status": "unavailable"}
            await db.commit()
            await enqueue(db, source)
            return scheduled(state, quiet_seconds_of(enqueue))
    except Exception:
        logger.warning("CAD turn reconciliation release failed project=%s", project_id)
        return {"status": "failed"}


async def schedule_onshape_write_sync(
    maker: async_sessionmaker[AsyncSession],
    *,
    project_id: uuid.UUID,
    team_id: uuid.UUID,
    tool_name: str,
    args: dict[str, Any],
    store: CacheStore | None,
    enqueue: Enqueue,
) -> dict[str, str] | None:
    """Called only after successful approval. Never converts a write into a failure.

    A separate session prevents a failed scheduling transaction from poisoning
    confirmation history. The write is recorded as a change hint and joins the
    quiet-period job (`QuietSyncScheduler`), so approvals within the window coalesce.
    """
    operation = operation_by_name(tool_name)
    if operation is None or not operation.requires_confirmation or "write" not in operation.tags:
        return None
    unavailable = {
        "status": "unavailable",
        "message": "CAD change applied; its source is no longer available for graph sync.",
    }
    document_id = args.get("document_id")
    if not isinstance(document_id, str):
        return unavailable
    try:
        async with asyncio.timeout(SCHEDULING_TIMEOUT_SECONDS), maker() as db:
            sources = await db.scalars(
                select(Source).where(
                    Source.project_id == project_id,
                    Source.team_id == team_id,
                    Source.type == SourceType.ONSHAPE,
                    _usable_source(),
                    Source.revision_base_source_id.is_(None),
                )
            )
            selected = [row for row in sources if document_id in tracked_document_ids(row.config)]
            if len(selected) != 1:
                return unavailable
            source = selected[0]
            if not source.secret_ref:
                return unavailable
            refs = await _cache_refs(db, source)
            if refs is None:
                return unavailable
            if store is not None:
                # Delete through the store: cache.invalidate intentionally swallows
                # failures, which could enqueue a sync that trusts the old signal.
                # Include both existing source and account fallback identities.
                for ref in refs:
                    await store.delete(IntegrationCache.signal_key("onshape", ref, document_id))
            await db.refresh(source, with_for_update=True)
            quiet = quiet_seconds_of(enqueue)
            # ADR-044 item 6: the written generation owes a whole-source sync (main's change).
            state = owe_reconcile(hint_state(state_for(source), quiet_seconds=quiet))
            save_state(source, state)
            await db.commit()
            # An active turn hold defers to that turn's release, which schedules; the
            # durable dirty generation recovers it if the turn never releases.
            if not active_write_holds(state):
                await enqueue(db, source)
            return scheduled(state, quiet)
    except Exception:  # noqa: BLE001 — the CAD mutation has already succeeded
        logger.warning("graph sync scheduling failed after CAD write project=%s", project_id)
        return {
            "status": "failed",
            "message": "CAD change applied; graph sync could not be scheduled. "
            "Retry source sync, not the CAD change.",
        }


async def _cache_refs(db: AsyncSession, source: Source) -> set[str] | None:
    refs = {account_ref_for(source)}
    if source.connection_id is not None:
        account = await db.get(AccountConnection, source.connection_id)
        if (
            account is None
            or account.status != ConnectionStatus.CONNECTED
            or account.provider != SourceType.ONSHAPE
            or account.secret_ref != source.secret_ref
        ):
            return None
        refs.add(account_ref_for(account))
    return refs
