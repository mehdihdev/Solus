"""Sync per node: a source's units, their marks, the default policy and the spend rule
(SOLUSDEV-330 P8, spec 1.20; docs/schemas/sync-units.md, docs/api/workspace.md).

Shared code: it names no provider and imports no connector module. A connector is reached only
through its duck-typed hooks (`sync_call_budget`), read with `getattr` from the connector the
registry's plain factory builds for the source's type (zero calls). Every query is filtered by
project AND team with bound parameters; nothing is written into entity attrs.
"""

from __future__ import annotations

import functools
import logging
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final, Literal, cast, get_args

from solus_contracts.live_events import GraphChangeCounts, GraphChanged
from sqlalchemy import ColumnElement, and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from uuid6 import uuid7

from solus_api.graph.live import Channel
from solus_api.graph.live_publisher import queue_frame
from solus_api.models import (
    ROLE_RANK,
    AccountConnection,
    ConnectionStatus,
    Role,
    Source,
    SourceStatus,
    SourceSyncUnit,
    User,
    utcnow,
)
from solus_api.services.node_sync.sync_unit_types import (
    MARKS_MAX_UNITS,
    OWNER_NAME_MAX_CHARS,
    WHOLE_SOURCE_KEY,
    NoticeVia,
    SyncPolicy,
)

if TYPE_CHECKING:
    from solus_api.connectors.registry import ConnectorRegistry
    from solus_api.deps import ProjectContext

logger = logging.getLogger(__name__)

#: Why `may_spend` refused, in 1.20's order (the Sync section's `spend_refusal` words, A12).
SpendReason = Literal["role", "not_connected", "not_owner", "older_connection"]

SPEND_REFUSAL_MESSAGES: Final[dict[SpendReason, str]] = {
    "role": "Requires member role on this team",
    "not_connected": "Source is not connected yet",
    "not_owner": "This source uses another person's account. Ask them to sync it.",
    "older_connection": (
        "This source uses an older connection. Reconnect it from your account to sync it."
    ),
}
_SU_CODES: Final[dict[SpendReason, str]] = {"role": "forbidden", "not_connected": "not_connected"}
_SU_POLICIES: Final = frozenset(get_args(SyncPolicy))
# The sources router's own `not_connected` gate: a failed sync leaves a source ERROR with its
# credential, and its owner may retry it.
_SU_UNCONNECTED: Final = frozenset({SourceStatus.PENDING, SourceStatus.DISCONNECTED})
_SU_ZERO: Final = GraphChangeCounts(**dict.fromkeys(GraphChangeCounts.model_fields, 0))


@dataclass(frozen=True, slots=True)
class SpendVerdict:
    """`may_spend`'s answer: `owner_name` only for `not_owner` (the connection's owner)."""

    allowed: bool
    owner_name: str | None = None
    reason: SpendReason | None = None

    @property
    def code(self) -> str | None:
        """The route's error code (403 `not_connection_owner`, 409 `not_connected`)."""
        return None if self.reason is None else _SU_CODES.get(self.reason, "not_connection_owner")

    @property
    def message(self) -> str | None:
        return None if self.reason is None else SPEND_REFUSAL_MESSAGES[self.reason]


@dataclass(frozen=True, slots=True)
class UnitMark:
    """One marked unit as the marks read answers it (never a `nothing` unit)."""

    source_id: uuid.UUID
    unit_key: str
    at: datetime
    via: NoticeVia
    verified: bool
    policy: SyncPolicy


# -------------------------------------------------------------------- the connector's hooks


@functools.lru_cache(maxsize=1)
def _su_default_registry() -> ConnectorRegistry:
    from solus_api.connectors.registry import build_registry
    from solus_api.core.config import Settings

    return build_registry(Settings())  # type: ignore[call-arg]  # the process environment


def unit_connector(source: Source, registry: ConnectorRegistry | None = None) -> object | None:
    """The connector for `source`'s type from a plain factory (zero calls), or None."""
    from solus_api.connectors.registry import UnknownConnectorError

    chosen = registry if registry is not None else _su_default_registry()
    try:
        return chosen.create(source.type.value)
    except UnknownConnectorError:
        return None


def charges_calls(connector: object | None) -> bool:
    """True when the connector counts its calls (`sync_call_budget`); no hook: free."""
    hook = getattr(connector, "sync_call_budget", None)
    return bool(hook()) if callable(hook) else False


def default_policy(metered: bool) -> SyncPolicy:
    """8.10 "Free sources auto": a source with no call cost syncs alone; a metered one waits."""
    return "tell_me" if metered else "automatic"


def _su_scope(source: Source) -> tuple[ColumnElement[bool], ...]:
    return (
        SourceSyncUnit.project_id == source.project_id,
        SourceSyncUnit.team_id == source.team_id,
        SourceSyncUnit.source_id == source.id,
    )


async def unit_rows(
    session: AsyncSession, source: Source, unit_keys: Sequence[str] | None = None
) -> list[SourceSyncUnit]:
    """The source's unit rows (all, or the named keys), freshly read."""
    statement = select(SourceSyncUnit).where(*_su_scope(source))
    if unit_keys is not None:
        statement = statement.where(SourceSyncUnit.unit_key.in_(list(unit_keys)))
    statement = statement.order_by(SourceSyncUnit.unit_key)
    rows = await session.scalars(statement.execution_options(populate_existing=True))
    return list(rows)


def queue_marks_frame(session: AsyncSession, source: Source) -> None:
    """One zero-count `graph.changed` frame, published after the caller's commit (1.21)."""
    frame = GraphChanged(
        project_id=source.project_id,
        source_id=source.id,
        sync_id=None,
        counts=_SU_ZERO,
        at=datetime.now(UTC).isoformat(),
    )
    queue_frame(session, Channel.project(source.project_id), frame)


def whole_mark_covers(mark_at: datetime | None, own: SourceSyncUnit | None) -> bool:
    """A23 (d), the one rule of the badge and the Sync section: the whole-source mark covers a
    unit with no row of its own, or whose row's last sync started before the mark."""
    if mark_at is None:
        return False
    return own is None or own.synced_at is None or own.synced_at < mark_at


async def _su_uncover(
    session: AsyncSession, source: Source, unit_key: str, before: datetime
) -> int:
    """A unit sync takes its unit out from under a whole-source mark made at or before its start:
    the unit's row (made if it has none) records that start as `synced_at`."""
    whole = await unit_rows(session, source, [WHOLE_SOURCE_KEY])
    mark = whole[0].changed_at if whole else None
    if not unit_key or mark is None or mark > before:
        return 0
    keys = {"project_id": source.project_id, "team_id": source.team_id, "source_id": source.id}
    sync = {"synced_at": before, "updated_at": utcnow()}
    statement = pg_insert(SourceSyncUnit).values(id=uuid7(), unit_key=unit_key, **keys, **sync)
    stale = or_(SourceSyncUnit.synced_at.is_(None), SourceSyncUnit.synced_at < before)
    statement = statement.on_conflict_do_update(
        index_elements=[SourceSyncUnit.source_id, SourceSyncUnit.unit_key], set_=sync,
        where=and_(*_su_scope(source), stale),
    )  # fmt: skip
    return len((await session.execute(statement.returning(SourceSyncUnit.id))).all())


async def clear_mark(
    session: AsyncSession, source_id: uuid.UUID, unit_key: str | None, *, before: datetime | None
) -> bool:
    """Clear the unit's mark (`unit_key` None: every unit's of the source) when it was made at
    or before `before`, the sync's own start: a notice that landed during the sync is newer
    than its data and stays (None: no start known, nothing cleared). `synced_at` records that
    start, and a unit sync also clears the whole-source mark's cover of its unit (A23 d). True
    when a badge changed; it then queues the zero-count frame. The caller commits."""
    source = await session.get(Source, source_id)
    if source is None or before is None:
        return False
    statement = update(SourceSyncUnit).where(
        *_su_scope(source), SourceSyncUnit.changed_at <= before
    )
    if unit_key is not None:
        statement = statement.where(SourceSyncUnit.unit_key == unit_key)
    result = await session.execute(
        statement.values(
            changed_at=None, changed_via=None, changed_verified=True, changed_token=None,
            synced_token=SourceSyncUnit.changed_token, synced_at=before, updated_at=utcnow(),
        ).returning(SourceSyncUnit.id)
    )  # fmt: skip
    cleared = len(result.all())
    if unit_key is not None:
        cleared += await _su_uncover(session, source, unit_key, before)
    if cleared:
        queue_marks_frame(session, source)
        logger.info("sync marks cleared source=%s units=%d", source_id, cleared)
    return cleared > 0


async def _su_connection_owner(session: AsyncSession, source: Source) -> uuid.UUID | None:
    if source.connection_id is None:
        return None
    connection = await session.get(AccountConnection, source.connection_id)
    return None if connection is None else connection.user_id


def _su_effective(
    row: SourceSyncUnit | None, metered: bool, owner: uuid.UUID | None
) -> tuple[SyncPolicy, bool]:
    """`(policy, policy_default)`. An `automatic` row on a metered source holds only while the
    person who set it owns the source's account connection (a re-bound connection never spends
    a new owner's calls on an old choice)."""
    if row is None or row.policy not in _SU_POLICIES:
        return default_policy(metered), True
    if row.policy == "automatic" and metered and (owner is None or row.updated_by != owner):
        return "tell_me", True
    return cast(SyncPolicy, row.policy), False


async def unit_policies(
    session: AsyncSession,
    source: Source,
    unit_keys: Sequence[str],
    *,
    registry: ConnectorRegistry | None = None,
) -> dict[str, tuple[SyncPolicy, bool]]:
    """Each named unit's `(policy, policy_default)`."""
    metered = charges_calls(unit_connector(source, registry))
    owner = await _su_connection_owner(session, source) if metered else None
    rows = {row.unit_key: row for row in await unit_rows(session, source, unit_keys)}
    return {key: _su_effective(rows.get(key), metered, owner) for key in unit_keys}


async def unit_policy(
    session: AsyncSession,
    source: Source,
    unit_key: str,
    *,
    registry: ConnectorRegistry | None = None,
) -> tuple[SyncPolicy, bool]:
    return (await unit_policies(session, source, [unit_key], registry=registry))[unit_key]


# ------------------------------------------------------------------------- the marks read


async def marked_units(
    session: AsyncSession,
    project_id: uuid.UUID,
    team_id: uuid.UUID,
    *,
    source_ids: Iterable[uuid.UUID] | None = None,
    registry: ConnectorRegistry | None = None,
) -> tuple[list[UnitMark], bool]:
    """The project's marked units, newest first, at most `MARKS_MAX_UNITS`, and whether there
    were more. A `nothing` unit is left out (only an explicit row reads `nothing`)."""
    statement = (
        select(SourceSyncUnit, Source)
        .join(Source, Source.id == SourceSyncUnit.source_id)
        .where(
            SourceSyncUnit.project_id == project_id,
            SourceSyncUnit.team_id == team_id,
            Source.project_id == project_id,
            Source.team_id == team_id,
            SourceSyncUnit.changed_at.is_not(None),
            or_(SourceSyncUnit.policy.is_(None), SourceSyncUnit.policy != "nothing"),
        )
        .order_by(SourceSyncUnit.changed_at.desc(), SourceSyncUnit.id)
        .limit(MARKS_MAX_UNITS + 1)
    )
    if source_ids is not None:
        statement = statement.where(SourceSyncUnit.source_id.in_(list(source_ids)))
    pairs = (await session.execute(statement)).tuples().all()
    terms: dict[uuid.UUID, tuple[bool, uuid.UUID | None]] = {}
    marks: list[UnitMark] = []
    for row, source in pairs[:MARKS_MAX_UNITS]:
        if source.id not in terms:
            metered = charges_calls(unit_connector(source, registry))
            owner = await _su_connection_owner(session, source) if metered else None
            terms[source.id] = (metered, owner)
        marks.append(_su_mark(row, _su_effective(row, *terms[source.id])[0]))
    return marks, len(pairs) > MARKS_MAX_UNITS


def _su_mark(row: SourceSyncUnit, policy: SyncPolicy) -> UnitMark:
    assert row.changed_at is not None  # selected by `changed_at IS NOT NULL`
    via = cast(NoticeVia, row.changed_via)
    return UnitMark(row.source_id, row.unit_key, row.changed_at, via, row.changed_verified, policy)


# ------------------------------------------------------------------------- the spend rule


async def _su_owner_name(session: AsyncSession, user_id: uuid.UUID) -> str | None:
    user = await session.get(User, user_id)
    name = " ".join((user.display_name or "").split()) if user is not None else ""
    return name[:OWNER_NAME_MAX_CHARS] or None


def _su_is_member(ctx: ProjectContext, source: Source) -> bool:
    membership: Any = ctx.membership
    if source.project_id != ctx.project.id or source.team_id != ctx.team.id:
        return False  # another project's source: refused, nothing of it is read
    return membership is not None and ROLE_RANK[membership.role] >= ROLE_RANK[Role.MEMBER]


async def may_spend(
    session: AsyncSession,
    ctx: ProjectContext,
    source: Source,
    *,
    registry: ConnectorRegistry | None = None,
) -> SpendVerdict:
    """8.8 "Owner only", in 1.20's order: a viewer never; a free source any member; a metered
    source that is not connected nobody; a metered source on an account connection only that
    connection's owner while it is CONNECTED; a legacy per-source grant nobody (6.D5)."""
    if not _su_is_member(ctx, source):
        return SpendVerdict(False, reason="role")
    if not charges_calls(unit_connector(source, registry)):
        return SpendVerdict(True)
    if source.status in _SU_UNCONNECTED or source.secret_ref is None:
        return SpendVerdict(False, reason="not_connected")
    if source.connection_id is None:
        return SpendVerdict(False, reason="older_connection")
    connection = await session.get(AccountConnection, source.connection_id)
    if connection is None or connection.status is not ConnectionStatus.CONNECTED:
        return SpendVerdict(False, reason="not_connected")
    if connection.user_id == ctx.user.id:
        return SpendVerdict(True)
    return SpendVerdict(False, await _su_owner_name(session, connection.user_id), "not_owner")
