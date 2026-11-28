"""The choke point: one decision for every automatic sync starter (SOLUSDEV-330 P8, spec 1.21;
docs/api/workspace.md "Change notices: the choke point").

`on_change_notice` marks the units a notice names, decides per unit by its policy (1.20) and
answers which units the starter may sync. It never enqueues, never calls a connector over the
network and commits nothing; its one zero-count `graph.changed` frame is published only after
the caller's commit. What a notice carries is untrusted: unit keys are checked against what the
source tracks (the connector's `narrow_config` hook) and the token is cleaned and bounded before
a row is written. Shared code: it names no provider and imports no connector module; it reaches
the connector's `acknowledge_notice` hook with `getattr`.
"""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Final

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from uuid6 import uuid7

from solus_api.models import Source, SourceSyncUnit, User, utcnow
from solus_api.services.events import emit_event
from solus_api.services.node_sync.sync_unit_types import (
    CHANGED_TOKEN_MAX_CHARS,
    MARKS_MAX_UNITS,
    UNIT_KEY_MAX_CHARS,
    WHOLE_SOURCE_KEY,
    NoticeVia,
)
from solus_api.services.node_sync.sync_units import (
    queue_marks_frame,
    unit_connector,
    unit_policies,
    unit_rows,
)

if TYPE_CHECKING:
    from solus_api.connectors.registry import ConnectorRegistry

logger = logging.getLogger(__name__)

# A token is cut to this many characters before it is cleaned, so a huge hint costs nothing.
_CN_TOKEN_SCAN_MAX: Final = CHANGED_TOKEN_MAX_CHARS * 8


async def _cn_mark(
    session: AsyncSession,
    source: Source,
    unit_keys: Sequence[str],
    *,
    via: NoticeVia,
    token: str | None,
    verified: bool,
) -> None:
    """Write or refresh each unit's mark: one upsert on (source, unit), scoped to the source's
    project and team; the keys and the token were checked first."""
    now = utcnow()
    mark = {"changed_at": now, "changed_via": via, "changed_verified": verified,
            "changed_token": token, "updated_at": now}  # fmt: skip
    values = [
        {"id": uuid7(), "project_id": source.project_id, "team_id": source.team_id,
         "source_id": source.id, "unit_key": key, **mark}
        for key in unit_keys
    ]  # fmt: skip
    statement = pg_insert(SourceSyncUnit).values(values)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[SourceSyncUnit.source_id, SourceSyncUnit.unit_key],
            set_=mark,
            where=(SourceSyncUnit.project_id == source.project_id)
            & (SourceSyncUnit.team_id == source.team_id),
        )
    )


@dataclass(frozen=True, slots=True)
class NoticeOutcome:
    """The units a notice marked, and those of them whose policy says sync now (`automatic`)."""

    marked: tuple[str, ...] = ()
    sync: tuple[str, ...] = ()

    @property
    def queues(self) -> bool:  # the one rule every starter queues by (A19)
        return bool(self.sync) and self.sync == self.marked


def _cn_token(token: str | None) -> str | None:
    """Control and format characters removed, then cut to `CHANGED_TOKEN_MAX_CHARS`."""
    if not isinstance(token, str):
        return None
    kept = (ch for ch in token[:_CN_TOKEN_SCAN_MAX] if not unicodedata.category(ch).startswith("C"))
    return "".join(kept)[:CHANGED_TOKEN_MAX_CHARS] or None


def tracked_unit(connector: object | None, source: Source, key: object) -> bool:
    """The whole-source unit always; a document id only when the connector narrows to it (a
    row of a unit the source stopped tracking outlives it: never marked, never picked)."""
    if key == WHOLE_SOURCE_KEY:
        return True
    if not isinstance(key, str) or len(key) > UNIT_KEY_MAX_CHARS:
        return False
    narrow = getattr(connector, "narrow_config", None)
    if not callable(narrow) or not (key.isascii() and key.isalnum()):
        return False
    try:
        narrow(source.config, key)
    except (ValueError, TypeError, AttributeError, KeyError):
        return False
    return True


async def _cn_units(
    session: AsyncSession,
    source: Source,
    unit_keys: Sequence[str] | None,
    connector: object | None,
) -> tuple[str, ...]:
    if unit_keys is None:
        named = [row.unit_key for row in await unit_rows(session, source)] + [WHOLE_SOURCE_KEY]
    else:
        named = list(unit_keys)[:MARKS_MAX_UNITS]
    return tuple(sorted({key for key in named if tracked_unit(connector, source, key)}))


def _cn_acknowledge(connector: object | None, source: Source) -> None:
    hook = getattr(connector, "acknowledge_notice", None)
    if not callable(hook):
        return
    try:
        hook(source)
    except Exception:  # noqa: BLE001 — a connector's bookkeeping never loses the notice
        logger.exception("change notice: acknowledge hook failed source=%s", source.id)


async def _cn_marked_rows(
    session: AsyncSession, source: Source, connector: object | None
) -> list[SourceSyncUnit]:
    rows = await unit_rows(session, source)
    return [r for r in rows if r.changed_at and tracked_unit(connector, source, r.unit_key)]


async def automatic_marks(
    session: AsyncSession, source: Source, registry: ConnectorRegistry | None = None
) -> list[str]:
    """P8-28b (A19 b): the source's marked units whose policy is `automatic`, of those it still
    tracks (A23 e): each one's sync, queued or not yet, still needs the pending change."""
    rows = await _cn_marked_rows(session, source, unit_connector(source, registry))
    keys = [row.unit_key for row in rows]
    policies = await unit_policies(session, source, keys, registry=registry) if keys else {}
    return [key for key in keys if policies[key][0] == "automatic"]


async def _cn_settle(
    session: AsyncSession,
    source: Source,
    connector: object | None,
    registry: ConnectorRegistry | None,
) -> None:
    """Acknowledge the notice unless an `automatic` unit's sync still waits on it (r2 [1])."""
    if await automatic_marks(session, source, registry):
        logger.info("change notice not acknowledged: an automatic sync waits source=%s", source.id)
        return
    _cn_acknowledge(connector, source)


async def acknowledge_recorded(
    session: AsyncSession,
    source: Source,
    since: datetime | None,
    registry: ConnectorRegistry | None = None,
) -> bool:
    """The recovery re-asking a pending change whose own notice already marked a tracked unit at
    or after `since` (the change's time; None: any mark), and was held unacknowledged by a
    write's reconcile: acknowledge it and mark nothing more, so each mark keeps its unit and its
    via (r2 [0]). False, touching nothing, when no such mark exists; the caller commits."""
    connector = unit_connector(source, registry)
    rows = await _cn_marked_rows(session, source, connector)
    if not any(since is None or (row.changed_at and row.changed_at >= since) for row in rows):
        return False
    await _cn_settle(session, source, connector, registry)
    logger.info("change notice re-asked, already marked source=%s units=%d", source.id, len(rows))
    return True


def _cn_record(
    session: AsyncSession, source: Source, user: User | None, via: NoticeVia, outcome: NoticeOutcome
) -> None:
    units, synced = len(outcome.marked), len(outcome.sync)
    if user is None:
        logger.info(
            "change notice source=%s units=%d via=%s synced=%d", source.id, units, via, synced
        )
        return
    emit_event(
        session,
        user=user,
        event_type="source.change_noticed",
        team_id=source.team_id,
        project_id=source.project_id,
        payload={"source_id": str(source.id), "units": units, "via": via, "synced": synced},
    )


async def on_change_notice(
    session: AsyncSession,
    source: Source,
    unit_keys: Sequence[str] | None,
    via: NoticeVia,
    *,
    token: str | None = None,
    verified: bool = True,
    user: User | None = None,
    registry: ConnectorRegistry | None = None,
) -> NoticeOutcome:
    """Mark the notice's units and decide: `automatic` units are in `sync`; `tell_me` and
    `nothing` are not. `unit_keys` None marks every unit the source has a row for, plus the
    whole-source unit; a unit the source does not track is dropped. The starter enqueues exactly
    the units in `sync`, in its own way; the caller commits. `user` is the person a starter acts
    for (the event); `registry` defaults to the process's connector registry."""
    connector = unit_connector(source, registry)
    marked = await _cn_units(session, source, unit_keys, connector)
    if not marked:
        await _cn_settle(session, source, connector, registry)
        logger.info("change notice marked nothing source=%s via=%s", source.id, via)
        return NoticeOutcome()
    await _cn_mark(session, source, marked, via=via, token=_cn_token(token), verified=verified)
    policies = await unit_policies(session, source, marked, registry=registry)
    outcome = NoticeOutcome(
        marked=marked, sync=tuple(key for key in marked if policies[key][0] == "automatic")
    )
    if not outcome.queues:  # a queued sync is acknowledged by the worker after it ran
        await _cn_settle(session, source, connector, registry)
    queue_marks_frame(session, source)
    _cn_record(session, source, user, via, outcome)
    return outcome
