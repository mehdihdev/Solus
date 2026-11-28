"""Review changes: a staged sync (SOLUSDEV-330 P8-30, spec 1.22; docs/api/workspace.md "Review
changes: a staged sync").

A review runs the node's narrowed sync ONCE in this API process (at most `REVIEWS_AT_ONCE`, one a
person), through the one builder of a scoped connector (`worker.scoped_connector_for`), and keeps
its `SyncResult` (at most `REVIEW_MAX_BYTES`) instead of applying it: it writes no graph row.
Apply (`staged_apply`, P8-30b) lands the kept result with no connector call. A kept result is
purged at expiry or when its source is no longer connected.

Shared code: it names no provider and imports no connector module of one; a connector is reached
through the registry and duck-typed hooks. Every query is project and team scoped; a review is
read and applied only by its author. Events and logs carry ids, fixed words and counts.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from collections.abc import Coroutine, Mapping
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final, NoReturn, cast

from sqlalchemy import ColumnElement, and_, delete, func, null, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import defer

from solus_api import models as orm
from solus_api.agent.cards import single_line
from solus_api.connectors import contracts as cc
from solus_api.connectors import runtime, worker
from solus_api.connectors.code_content import read_software
from solus_api.connectors.scoped_apply import live_unit_edges, live_unit_entities, scope_sync_result
from solus_api.core.errors import APIError
from solus_api.livebench.cad_links import cad_links_of
from solus_api.models import GraphEntity, NodeSyncReview, Source, SourceStatus
from solus_api.services.events import emit_event
from solus_api.services.node_sync import node_sync_service as nss
from solus_api.services.node_sync import sync_unit_types as nt
from solus_api.services.node_sync import sync_units as su
from solus_api.services.node_sync.review_applying import REVIEW_APPLY_REF, review_applying

if TYPE_CHECKING:
    from solus_api.deps import ProjectContext

logger = logging.getLogger(__name__)

_SR_RUN_SECONDS: Final = 1200  # one review's fetch; a queued or running row expires after it
_SR_END_SECONDS: Final = 5  # a cancelled fetch's last write (`failed`, its frame) at shutdown
_SR_CANCELLED: Final = "sync_cancelled"  # the reason a fetch cancelled at shutdown ends with
_SR_FETCHING: Final = ("queued", "running")  # the only states a fetch's last write lands on
_SR_OPEN: Final = (*_SR_FETCHING, "ready")
_SR_ENDED: Final = ("applied", "failed", "expired")  # a review's end states
_SR_KEEP_DAYS: Final = 7  # an ended review's row is deleted by the hourly purge after it
#: A source the spend rule calls not connected (`sync_units`' own set; a test pins them equal).
_SR_UNCONNECTED: Final = (SourceStatus.PENDING, SourceStatus.DISCONNECTED)
_SR_PLACE_KEYS: Final = ("placement", "transform", "position")  # where a node sits
_SR_SHAPE_KEYS: Final = ("geometry",)  # the measured shape of a node
_SR_REFUSALS: Final[dict[str, tuple[int, str]]] = {
    "not_found": (404, "Review not found"),
    "review_in_flight": (409, "Your review of a node is still fetching. Wait for it to finish."),
    "review_queue_full": (429, "Too many reviews are fetching right now. Try again in a minute."),
    "review_stale": (409, "The node synced since this review. Review its changes again."),
    "review_expired": (409, "This review has expired. Review the changes again."),
    "review_not_ready": (409, "This review is not ready to apply."),
    "sync_in_progress": (409, "A sync is already running for this source"),
    "unit_not_tracked": (409, "This source does not track that unit"),
}

#: One used-by row kept from the request: (part id, part name, the CAD node's external_ref).
_SrUsed = tuple[uuid.UUID, str, str]


def _sr_refusal(code: str) -> APIError:
    status, message = _SR_REFUSALS[code]
    return APIError(status, code, message)


class ReviewRunner:
    """The reviews fetching in this API process: one a person (`REVIEW_IN_FLIGHT_PER_USER` is 1,
    so a set), `REVIEWS_AT_ONCE` in all."""

    def __init__(self) -> None:
        self._held: set[uuid.UUID] = set()
        self._tasks: set[asyncio.Task[None]] = set()

    def take(self, user_id: uuid.UUID) -> str | None:
        """Hold the person's slot, or answer why not (no await: the check and the hold are one)."""
        if user_id in self._held:
            return "review_in_flight"
        if len(self._held) >= nt.REVIEWS_AT_ONCE:
            return "review_queue_full"
        self._held.add(user_id)
        return None

    def release(self, user_id: uuid.UUID, task: asyncio.Task[None] | None = None) -> None:
        self._held.discard(user_id)
        if task is not None:
            self._tasks.discard(task)

    def start(self, user_id: uuid.UUID, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(partial(self.release, user_id))

    async def idle(self) -> None:
        while self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    async def aclose(self) -> None:
        for task in self._tasks:
            task.cancel()
        await self.idle()


def review_runner(state: Any) -> ReviewRunner:
    """The app's one runner, made on first use."""
    runner = getattr(state, "node_sync_reviews", None)
    if not isinstance(runner, ReviewRunner):
        runner = state.node_sync_reviews = ReviewRunner()
    return runner


# -------------------------------------------------------------------------------- the purge


async def _sr_expire(session: AsyncSession, *where: ColumnElement[bool]) -> int:
    """One statement: the kept result of every review matching `where` that no transaction holds
    (an Apply committing holds its row, so it is never expired under it) is dropped and the
    review reads `expired`; each source's canvases are told. The caller commits."""
    review = NodeSyncReview
    free = select(review.id).where(review.result.is_not(None), *where)
    expired = await session.scalars(
        update(review).where(review.id.in_(free.with_for_update(skip_locked=True)))
        .values(result=null(), state="expired").returning(review.source_id)
    )  # fmt: skip
    sources = list(expired)
    for source_id in set(sources):
        if (source := await session.get(Source, source_id)) is not None:
            su.queue_marks_frame(session, source)
    return len(sources)


async def purge_reviews(session: AsyncSession) -> int:
    """Every kept result past `expires_at`, or whose source is not connected (the spend rule's
    word: PENDING or DISCONNECTED; a revoke sets DISCONNECTED; a source in ERROR stays its
    owner's to spend, so its review's result is kept), is dropped (`_sr_expire`). It commits (a
    refused request keeps the purge)."""
    review = NodeSyncReview
    unconnected = select(Source.id).where(Source.status.in_(_SR_UNCONNECTED))
    late = and_(review.expires_at < func.now(), ~review_applying(review))
    purged = await _sr_expire(session, or_(late, review.source_id.in_(unconnected)))
    await session.commit()
    if purged:
        logger.info("staged reviews purged: count=%d", purged)
    return purged


async def _sr_end_stuck(session: AsyncSession) -> int:
    """A review a crash left `queued` or `running` (nothing in any process fetches it once it is
    past its `expires_at`, the fetch's own bound) ends `failed` `sync_cancelled`, as a fetch
    cancelled at shutdown ends; the delete then takes it after `_SR_KEEP_DAYS`. A row a
    transaction holds is passed over. The caller commits."""
    review = NodeSyncReview
    stuck = select(review.id).where(review.state.in_(_SR_FETCHING), review.expires_at < func.now())
    ended = await session.scalars(
        update(review).where(review.id.in_(stuck.with_for_update(skip_locked=True)))
        .values(state="failed", reason=_SR_CANCELLED).returning(review.source_id)
    )  # fmt: skip
    sources = list(ended)
    for source_id in set(sources):
        if (source := await session.get(Source, source_id)) is not None:
            su.queue_marks_frame(session, source)
    return len(sources)


async def _sr_delete_ended(session: AsyncSession) -> int:
    """The hourly end of a review's row: one applied, failed or expired more than
    `_SR_KEEP_DAYS` ago goes, its `summary` with it. The caller commits."""
    review, made = NodeSyncReview, orm.utcnow() - timedelta(days=_SR_KEEP_DAYS)
    gone = await session.scalars(
        delete(review).where(review.state.in_(_SR_ENDED), review.created_at < made)
        .returning(review.id)
    )  # fmt: skip
    return len(list(gone))


async def purge_stored_reviews(sessionmaker: async_sessionmaker[AsyncSession]) -> int:
    """The purge in its own session (the worker's hourly cron, the API's start), the end of rows
    a crash left fetching, then the delete of ended rows. It never raises: a database that fails
    must not stop the API booting; the hourly cron tries again. Answers the results purged."""
    try:
        async with sessionmaker() as session:
            purged = await purge_reviews(session)
            stuck = await _sr_end_stuck(session)
            deleted = await _sr_delete_ended(session)
            await session.commit()
    except Exception as exc:  # noqa: BLE001 - logged; the next run purges
        logger.warning("staged review purge failed: error=%s", type(exc).__name__)
        return 0
    if stuck or deleted:
        logger.info("staged reviews ended: stuck=%d deleted=%d", stuck, deleted)
    return purged


# ------------------------------------------------------------------------- a review starts


def _sr_digest(subject: nss.NodeSyncSubject) -> str | None:
    """A digest of the unit's cursor entries (the whole cursor for the whole source); None when
    the source no longer tracks the unit."""
    source, key = subject.source, subject.unit_key or None
    try:
        _, entries = runtime.unit_view(subject.connector, source.config, source.cursor, key)
    except cc.ConnectorError:
        return None
    text = json.dumps(entries, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode()).hexdigest()


async def _sr_base(
    session: AsyncSession, subject: nss.NodeSyncSubject
) -> tuple[uuid.UUID | None, str | None]:
    """What a review goes stale against: the unit's last succeeded sync and its cursor."""
    last = await nss._nss_last_sync(session, subject)
    return (None if last is None else last.id), _sr_digest(subject)


async def _sr_used_by(
    session: AsyncSession, ctx: ProjectContext, subject: nss.NodeSyncSubject
) -> tuple[_SrUsed, ...]:
    """Every part the reviewer may see linked to a node of the unit, with that node's ref."""
    links = await cad_links_of(session, ctx.project.id, await nss._nss_linked(session, subject))
    ends, entity = {link.cad_node_id for link in links.values()}, GraphEntity
    nodes = await session.execute(
        select(entity.id, entity.external_ref).where(entity.id.in_(ends), nss._nss_in_unit(subject))
    )
    refs = {node: ref for node, ref in nodes.tuples() if ref}
    kept = {part: refs[ln.cad_node_id] for part, ln in links.items() if ln.cad_node_id in refs}
    in_project = (entity.id.in_(kept), entity.project_id == ctx.project.id)
    named = await session.execute(select(entity.id, entity.name).where(*in_project))
    rows = [(part, single_line(name, nt.NAME_MAX_CHARS), kept[part]) for part, name in named]
    return tuple(sorted(rows, key=lambda row: (row[1], str(row[0])))[: nt.USED_BY_MAX])


def _sr_caller(ctx: ProjectContext) -> Any:
    """The reviewer as `may_spend` reads a context (ids and role), kept past the request."""
    ids = {name: SimpleNamespace(id=getattr(ctx, name).id) for name in ("project", "team", "user")}
    role = None if ctx.membership is None else SimpleNamespace(role=ctx.membership.role)
    return SimpleNamespace(**ids, membership=role)


async def _sr_refuse_applying(session: AsyncSession, *same_unit: ColumnElement[bool]) -> None:
    """409 `sync_in_progress` while the person's review of this unit has an Apply under way: a
    second fetch would spend the unit's calls again for changes that Apply is landing. (A new
    review of another unit keeps that review's copy: `_sr_record` expires around it.)"""
    row = NodeSyncReview
    held = await session.scalar(select(row.id).where(*same_unit, review_applying(row)).limit(1))
    if held is not None:
        logger.info("review refused: review=%s reason=apply_under_way", held)
        raise _sr_refusal("sync_in_progress")


async def _sr_record(
    session: AsyncSession, ctx: ProjectContext, subject: nss.NodeSyncSubject
) -> tuple[uuid.UUID, tuple[_SrUsed, ...]]:
    (base, digest), source, key = await _sr_base(session, subject), subject.source, subject.unit_key
    if digest is None:
        raise _sr_refusal("unit_not_tracked")
    used = await _sr_used_by(session, ctx, subject)
    review = NodeSyncReview(
        project_id=ctx.project.id, team_id=ctx.team.id, source_id=source.id, unit_key=key,
        entity_id=subject.entity.id, user_id=ctx.user.id, state="queued", base_sync_id=base,
        base_cursor_digest=digest, expires_at=orm.utcnow() + timedelta(seconds=_SR_RUN_SECONDS),
    )  # fmt: skip
    row = NodeSyncReview  # A23 (d): one stored result a person; queued and running rows stay
    mine = row.user_id == ctx.user.id, row.project_id == ctx.project.id, row.team_id == ctx.team.id
    await _sr_refuse_applying(session, *mine, row.source_id == source.id, row.unit_key == key)
    await _sr_expire(session, *mine, row.state == "ready", ~review_applying(row))
    session.add(review)
    emit_event(
        session, user=ctx.user, event_type="node.sync_reviewed", team_id=ctx.team.id,
        project_id=ctx.project.id, payload={"source_id": str(source.id), "unit": key},
    )  # fmt: skip
    await session.commit()
    logger.info("review queued: review=%s source=%s user=%s", review.id, source.id, ctx.user.id)
    return review.id, used


async def _sr_refuse(session: AsyncSession, ctx: ProjectContext, code: str) -> NoReturn:
    """409 for the person's second review; 429 past the process's bound, its
    `rate_limit.exceeded` committed in its own session."""
    logger.info("review refused: user=%s reason=%s", ctx.user.id, code)
    if code == "review_queue_full":
        async with AsyncSession(session.bind, expire_on_commit=False) as own:
            emit_event(
                own, user=ctx.user, event_type="rate_limit.exceeded", team_id=ctx.team.id,
                project_id=ctx.project.id, payload={"budget": code},
            )  # fmt: skip
            await own.commit()
    raise _sr_refusal(code)


async def start_review(
    session: AsyncSession, ctx: ProjectContext, subject: nss.NodeSyncSubject, *, state: Any
) -> uuid.UUID:
    """Record a queued review of the subject's unit (`node.sync_reviewed`) and start its fetch
    on the app's runner. The caller has checked the spend rule; the fetch checks it again."""
    runner = review_runner(state)
    if (refusal := runner.take(ctx.user.id)) is not None:
        await _sr_refuse(session, ctx, refusal)
    try:
        review_id, used = await _sr_record(session, ctx, subject)
    except BaseException:
        runner.release(ctx.user.id)
        raise
    runner.start(ctx.user.id, _sr_run(state, review_id, _sr_caller(ctx), used))
    return review_id


# ----------------------------------------------------------------------- the staged fetch


@dataclass(frozen=True, slots=True)
class _SrFetch:
    source: Source  # detached; read only
    plain: Any  # the registry's plain connector (its hooks)
    scoped: Any  # the connector the fetch runs, from `worker.scoped_connector_for`
    prefix: str | None
    config: dict[str, Any]
    cursor: dict[str, Any]


async def _sr_begin(state: Any, review_id: uuid.UUID, caller: Any) -> _SrFetch:
    """The spend rule again, the unit's view and the scoped connector; the row reads running."""
    registry = state.connector_registry
    async with state.sessionmaker() as session:
        review = await session.get(NodeSyncReview, review_id)
        source = None if review is None else await session.get(Source, review.source_id)
        if review is None or source is None:
            raise cc.ConnectorError("not_found", "The review or its source is gone")
        verdict = await su.may_spend(session, caller, source, registry=registry)
        if not verdict.allowed:
            raise cc.ConnectorError(verdict.code or "forbidden", "Not yours to spend")
        plain, key = su.unit_connector(source, registry), review.unit_key or None
        config, cursor = runtime.unit_view(plain, source.config, source.cursor, key)
        scoped = worker.scoped_connector_for(
            source, registry, trigger=orm.SyncTrigger.MANUAL, label="sync",
            acting_user_id=caller.user.id,
        )  # fmt: skip
        prefix = None if key is None else str(cast(Any, plain).unit_key_prefix(key))
        review.state = "running"
        await session.commit()
        return _SrFetch(source, plain, scoped, prefix, config, cursor)


async def _sr_fetch(fetch: _SrFetch, store: Any) -> cc.SyncResult:
    """The narrowed sync, once, with the one refresh the ordinary path allows."""
    connector, ref = fetch.scoped, fetch.source.secret_ref
    if connector.auth_kind is cc.AuthKind.NONE:
        credentials = cc.Credentials(token="")
    elif not ref:
        raise cc.ConnectorError("no_credentials", "Source has no stored credentials")
    else:
        credentials = await runtime.resolve_credentials(store, ref)
    context = partial(cc.SyncContext, config=fetch.config, cursor=fetch.cursor)
    result: cc.SyncResult = await runtime.call_with_refresh(
        connector=connector, credentials=credentials, secret_store=store, secret_ref=ref,
        run=lambda creds: connector.sync(context(credentials=creds)),
    )  # fmt: skip
    return await read_software(connector, credentials, fetch.config, result)


def _sr_differs(old: Mapping[str, Any], new: Mapping[str, Any], keys: tuple[str, ...]) -> bool:
    return any(old.get(key) != new.get(key) for key in keys)


def _sr_word(row: GraphEntity | None, out: cc.EntityOut | None, moved: set[str]) -> nt.ReviewChange:
    if out is None or row is None:
        return "added" if row is None else "removed"
    attrs = row.attrs or {}
    if _sr_differs(attrs, out.properties, _SR_SHAPE_KEYS):
        return "geometry"
    if out.source_key in moved or _sr_differs(attrs, out.properties, _SR_PLACE_KEYS):
        return "moved"
    return "renamed" if row.name != out.name else "unchanged"


def _sr_updated(row: GraphEntity, out: cc.EntityOut) -> bool:
    owned = runtime.SOLUS_OWNED_ATTR_KEYS
    attrs = {key: value for key, value in (row.attrs or {}).items() if key not in owned}
    return row.name != out.name or row.kind != out.type or attrs != dict(out.properties)


async def _sr_relations(
    session: AsyncSession, fetch: _SrFetch, rows: dict[str, GraphEntity], result: cc.SyncResult
) -> tuple[set[str], int]:
    """The refs whose outgoing placement moved, and how many relations the Apply changes."""
    refs = {row.id: ref for ref, row in rows.items()}
    live: dict[tuple[str, str, str], dict[str, Any]] = {}
    for edge in await session.scalars(live_unit_edges(fetch.source.id, fetch.prefix)):
        ends = (refs.get(edge.src_id, str(edge.src_id)), refs.get(edge.dst_id, str(edge.dst_id)))
        live[(*ends, edge.relation_type)] = dict(edge.attrs or {})
    new = {(rel.from_key, rel.to_key, rel.type): dict(rel.properties) for rel in result.relations}
    both = live.keys() & new.keys()
    moved = {key[0] for key in both if _sr_differs(live[key], new[key], _SR_PLACE_KEYS)}
    return moved, len(live.keys() ^ new.keys()) + sum(1 for key in both if live[key] != new[key])


async def _sr_changes(
    session: AsyncSession, fetch: _SrFetch, staged: cc.SyncResult, used: tuple[_SrUsed, ...]
) -> nt.ReviewChangesOut:
    """What Apply would change under the unit's prefix, the Used-by rows first."""
    result = scope_sync_result(staged, fetch.prefix, source_id=fetch.source.id)
    live = await session.scalars(live_unit_entities(fetch.source.id, fetch.prefix))
    rows = {row.external_ref: row for row in live if row.external_ref}
    new = {out.source_key: out for out in result.entities}
    moved, relations = await _sr_relations(session, fetch, rows, result)
    words = {ref: _sr_word(rows.get(ref), new.get(ref), moved) for ref in rows.keys() | new.keys()}
    used_by = [
        nt.ReviewUsedByOut(id=p, name=n, change=words.get(r, "unchanged")) for p, n, r in used
    ]
    return nt.ReviewChangesOut(
        used_by=used_by, created=len(new.keys() - rows.keys()),
        updated=sum(1 for ref, out in new.items() if ref in rows and _sr_updated(rows[ref], out)),
        deleted=len(rows.keys() - new.keys()), relations_changed=relations,
    )  # fmt: skip


def _sr_calls(before: Any | None, after: Any | None) -> int | None:
    """What the fetch spent, from the meter's position (None: no counter)."""
    if before is None or after is None:
        return None
    return max(int(after.used) - int(before.used), 0)


async def _sr_stage(
    state: Any, review_id: uuid.UUID, caller: Any, used: tuple[_SrUsed, ...]
) -> None:
    fetch, redis = await _sr_begin(state, review_id, caller), getattr(state, "redis", None)
    position = partial(nss.quota_position, fetch.plain, state.settings, redis)
    before = await position(fetch.source)
    staged = await _sr_fetch(fetch, state.secret_store)
    calls = _sr_calls(before, await position(fetch.source))
    stored = staged.model_dump(mode="json")
    if len(json.dumps(stored, separators=(",", ":")).encode()) > nt.REVIEW_MAX_BYTES:
        raise cc.ConnectorError("review_too_large", "The staged result is over its bound")
    async with state.sessionmaker() as session:
        changes = await _sr_changes(session, fetch, staged, used)  # bounded: USED_BY_MAX rows
        ready, ttl = orm.utcnow(), timedelta(seconds=nt.REVIEW_TTL_SECONDS)
        landed = await session.scalar(
            update(NodeSyncReview).where(_sr_fetching(review_id)).values(
                state="ready", result=stored, summary=changes.model_dump(mode="json"),
                calls=calls, ready_at=ready, expires_at=ready + ttl,
            ).returning(NodeSyncReview.id)
        )  # fmt: skip
        if landed is None:  # the purge (or another end) took the row while it fetched
            logger.info("review not stored: review=%s write=ready state=ended", review_id)
            return
        su.queue_marks_frame(session, fetch.source)  # the panel re-reads on this frame
        await session.commit()
    logger.info("review ready: review=%s source=%s calls=%s", review_id, fetch.source.id, calls)


def _sr_fetching(review_id: uuid.UUID) -> ColumnElement[bool]:
    """The row a fetch's last write lands on: its own, only while still `queued` or `running`
    (an ended row, one the purge ended under it included, keeps its state and reason)."""
    return and_(NodeSyncReview.id == review_id, NodeSyncReview.state.in_(_SR_FETCHING))


async def _sr_fail(state: Any, review_id: uuid.UUID, reason: str) -> None:
    async with state.sessionmaker() as session:
        source_id = await session.scalar(
            update(NodeSyncReview).where(_sr_fetching(review_id))
            .values(state="failed", reason=reason).returning(NodeSyncReview.source_id)
        )  # fmt: skip
        if source_id is not None and (source := await session.get(Source, source_id)):
            su.queue_marks_frame(session, source)
        await session.commit()


async def _sr_cancelled(state: Any, review_id: uuid.UUID) -> None:
    """The end of a cancelled fetch: shielded from a second cancel, bounded in time, and never
    raising (a database gone at shutdown leaves the row to its `expires_at`)."""
    logger.warning("review failed: review=%s reason=%s", review_id, _SR_CANCELLED)
    try:
        async with asyncio.timeout(_SR_END_SECONDS):
            await asyncio.shield(_sr_fail(state, review_id, _SR_CANCELLED))
    except Exception as exc:  # noqa: BLE001 — logged; the cancel goes on
        logger.warning("review end failed: review=%s error=%s", review_id, type(exc).__name__)


async def _sr_run(state: Any, review_id: uuid.UUID, caller: Any, used: tuple[_SrUsed, ...]) -> None:
    """One review's fetch, bounded in time; any failure ends it `failed` with a fixed reason
    (`timeout`, or the error's code: a refusal's, `review_too_large`, a connector's); a fetch
    cancelled (the API's shutdown) ends `failed` `sync_cancelled`, then the cancel goes on."""
    try:
        async with asyncio.timeout(_SR_RUN_SECONDS):
            await _sr_stage(state, review_id, caller, used)
    except asyncio.CancelledError:
        await _sr_cancelled(state, review_id)
        raise
    except Exception as exc:  # noqa: BLE001 — the review fails, never the process
        timed_out = isinstance(exc, TimeoutError)
        code = "timeout" if timed_out else runtime.connector_error_payload(exc)["code"]
        reason = code[: nt.REVIEW_REASON_MAX_CHARS]
        logger.warning("review failed: review=%s reason=%s", review_id, reason)
        await _sr_fail(state, review_id, reason)


# ------------------------------------------------------------------------ read and apply


async def _sr_own(
    session: AsyncSession, ctx: ProjectContext, review_id: uuid.UUID, *, with_result: bool
) -> NodeSyncReview:
    """The caller's own review; one 404 for another person's, another team's and unknown."""
    review = NodeSyncReview
    statement = select(review).where(
        review.id == review_id, review.project_id == ctx.project.id,
        review.team_id == ctx.team.id, review.user_id == ctx.user.id,
    )  # fmt: skip
    statement = statement if with_result else statement.options(defer(review.result))
    if (found := await session.scalar(statement)) is None:
        raise _sr_refusal("not_found")
    return found


def _sr_state(review: NodeSyncReview, held: bool = False) -> nt.ReviewState:
    """The stored state; an open review past its `expires_at` reads expired, but one `held` by
    its Apply (`review_applying`: ready, its newest Apply under way) reads ready till it ends."""
    late = review.expires_at is not None and review.expires_at <= orm.utcnow()
    expired = review.state in _SR_OPEN and late and not held
    return cast(nt.ReviewState, "expired" if expired else review.state)


def apply_ref(review_id: uuid.UUID) -> str:
    """How an Apply's job names its review (`Job.result_ref`)."""
    return f"{REVIEW_APPLY_REF}{review_id}"


async def _sr_apply(
    session: AsyncSession, ctx: ProjectContext, review_id: uuid.UUID
) -> nt.ReviewApplyJobOut | None:
    """The newest Apply of the caller's review, under the review's own scope (its project, team
    and author); a cancelled job reads `failed`, its reason the job's code."""
    job = orm.Job
    row = (
        await session.execute(
            select(job.id, job.status, job.error).where(
                job.result_ref == apply_ref(review_id), job.project_id == ctx.project.id,
                job.team_id == ctx.team.id, job.created_by == ctx.user.id,
            ).order_by(job.created_at.desc(), job.id.desc()).limit(1)
        )
    ).first()  # fmt: skip
    if row is None:
        return None
    ended = row.status in (orm.JobStatus.FAILED, orm.JobStatus.CANCELLED)
    code = (row.error or {}).get("code") if ended else None
    reason = str(code)[: nt.REVIEW_REASON_MAX_CHARS] if code else None
    state = "failed" if ended else row.status.value
    return nt.ReviewApplyJobOut(job_id=row.id, state=cast(nt.ApplyJobState, state), reason=reason)


async def read_review(
    session: AsyncSession, ctx: ProjectContext, review_id: uuid.UUID
) -> nt.ReviewOut:
    review = await _sr_own(session, ctx, review_id, with_result=False)
    summary, apply = review.summary, await _sr_apply(session, ctx, review.id)
    row = NodeSyncReview
    held = bool(await session.scalar(select(review_applying(row)).where(row.id == review.id)))
    return nt.ReviewOut(
        review_id=review.id, state=_sr_state(review, held), entity_id=review.entity_id,
        unit_key=review.unit_key, expires_at=review.expires_at, calls=review.calls,
        reason=review.reason,
        changes=None if summary is None else nt.ReviewChangesOut.model_validate(summary),
        apply=apply,
    )  # fmt: skip
