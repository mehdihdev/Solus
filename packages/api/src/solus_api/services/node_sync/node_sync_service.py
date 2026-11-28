"""Sync per node: the Sync section, and the spend check every human-started spend passes
(SOLUSDEV-330 P8-29, spec 1.20 and 1.22; docs/api/workspace.md "Sync per node").

Shared code: it names no provider and imports no connector module; it reaches a connector only
through duck-typed hooks read with `getattr` from the registry's plain factory (zero calls).
Nodes and parts are read in the caller's scope (decision 17); every query is project-scoped with
bound parameters. Events carry ids, fixed words and counts only.
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Literal, NoReturn, Self, cast, get_args

from pydantic import model_validator
from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api import models as orm
from solus_api.agent.cards import single_line
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import current_scope
from solus_api.linking.linker import RELATION_SAME_AS
from solus_api.livebench.cad_links import cad_links_of
from solus_api.models import GraphEntity, Source
from solus_api.services.events import emit_event
from solus_api.services.node_sync import sync_unit_types as nt
from solus_api.services.node_sync import sync_units as su
from solus_api.services.node_sync.review_applying import review_applying

if TYPE_CHECKING:
    from solus_api.core.config import Settings
    from solus_api.deps import ProjectContext

logger = logging.getLogger(__name__)

#: Why `can_spend` is false (A12): `may_spend`'s own reasons in 1.20's order, and `revision`.
SpendRefusalWord = Literal["role", "not_connected", "not_owner", "older_connection", "revision"]

NODE_NOT_FOUND: Final = "Node not found"  # one sentence for hidden, unknown and source-less
_NSS_EXHAUSTED: Final = "This source's call allowance is used up. Sync again when it resets."
_NSS_BANDS: Final = frozenset(get_args(nt.QuotaBand))
_NSS_VIA: Final = frozenset(get_args(nt.NoticeVia))
_NSS_OPEN_REVIEWS: Final = ("queued", "running", "ready")
_NSS_COMMIT: Final = re.compile(r"[0-9a-f]{4,64}")
#: The graph does not record an element's kind, so each element is passed as an unknown kind
#: (an empty word): the connector counts it as its dearest, so the estimate is an upper bound.
_NSS_UNKNOWN_KIND: Final = ""
_NSS_ROWS: Final = 4096  # link and element rows one read takes; past it the rest is left out


class NodeSyncSectionOut(nt.SyncSectionOut):
    """`SyncSectionOut` (1.22) and A12's `spend_refusal`: why `can_spend` is false."""

    spend_refusal: SpendRefusalWord | None = None

    @model_validator(mode="after")
    def _refusal_exactly_when_not_spendable(self) -> Self:
        if self.can_spend == (self.spend_refusal is not None):
            raise ValueError("a section says why exactly when it cannot spend")
        return self


@dataclass(frozen=True, slots=True)
class NodeSyncSubject:
    """A node the caller may see; `source` is the one its unit, marks, policy, cost and spend
    follow (a personal revision view's base), `view` the node's own source."""

    entity: GraphEntity
    source: Source
    view: Source
    connector: object
    unit_key: str  # "" for the whole source
    prefix: str | None  # the unit's external_ref prefix; None: the whole source

    @property
    def revision(self) -> bool:
        return self.view.id != self.source.id


async def _nss_source(
    session: AsyncSession, ctx: ProjectContext, source_id: uuid.UUID | None
) -> Source | None:
    if source_id is None:
        return None
    team, project = ctx.team.id, ctx.project.id
    found: Source | None = await session.scalar(
        select(Source).where(
            Source.id == source_id, Source.project_id == project, Source.team_id == team
        )
    )  # fmt: skip
    return found


def _nss_unit(connector: object, entity: GraphEntity, source: Source) -> tuple[str, str | None]:
    """`(unit key, prefix)` from the connector's hooks; no hooks, or no smaller unit for the
    node: the whole source."""
    unit_of, prefix_of = (getattr(connector, n, None) for n in ("sync_unit_of", "unit_key_prefix"))
    if not callable(unit_of) or not callable(prefix_of):
        return nt.WHOLE_SOURCE_KEY, None
    try:  # `config` lets a legacy single-element source answer None (it syncs whole)
        unit = unit_of(entity.attrs or {}, config=source.config)
        key = nt.unit_key_from_path(unit[0]) if unit else nt.WHOLE_SOURCE_KEY
        return (key, str(prefix_of(key))) if key else (nt.WHOLE_SOURCE_KEY, None)
    except (ValueError, TypeError):
        return nt.WHOLE_SOURCE_KEY, None


async def node_sync_subject(
    session: AsyncSession, ctx: ProjectContext, entity_id: uuid.UUID, *, registry: Any
) -> NodeSyncSubject:
    """The node in the caller's scope and its source; 404 for a hidden or unknown node, a node
    with no source, and a source whose connector does not sync (one answer for all)."""
    live = (current_scope(ctx.project.id).entity_predicate(), GraphEntity.deleted_at.is_(None))
    entity = await session.scalar(select(GraphEntity).where(GraphEntity.id == entity_id, *live))
    view = await _nss_source(session, ctx, None if entity is None else entity.source_id)
    base = None if view is None else view.revision_base_source_id
    source = view if base is None else await _nss_source(session, ctx, base)
    connector = None if source is None else su.unit_connector(source, registry)
    if entity is None or view is None or source is None or connector is None:
        raise APIError(404, "not_found", NODE_NOT_FOUND)
    return NodeSyncSubject(entity, source, view, connector, *_nss_unit(connector, entity, source))


def _nss_in_unit(subject: NodeSyncSubject) -> ColumnElement[bool]:
    """The rows of the subject's unit, tombstoned ones included."""
    source = subject.source
    rows = and_(GraphEntity.project_id == source.project_id, GraphEntity.source_id == source.id)
    if subject.prefix is None:
        return rows
    return and_(rows, GraphEntity.external_ref.startswith(subject.prefix, autoescape=True))


def _nss_line(value: object, cap: int = nt.NAME_MAX_CHARS) -> str:
    return single_line(value, cap)


async def _nss_label(session: AsyncSession, subject: NodeSyncSubject) -> str:
    """The unit's root node's name (its one row with no further `:` in its ref) when the caller
    may see it, else the unit key; the source's name for the whole source."""
    if subject.prefix is None:
        return _nss_line(subject.source.name) or "-"
    tail = func.substr(GraphEntity.external_ref, len(subject.prefix) + 1)
    seen = current_scope(subject.source.project_id).entity_predicate()
    live = (seen, GraphEntity.deleted_at.is_(None), func.strpos(tail, ":") == 0)
    root = (_nss_in_unit(subject), *live)
    name = await session.scalar(
        select(GraphEntity.name).where(*root).order_by(GraphEntity.external_ref).limit(1)
    )
    return (_nss_line(name) if name else "") or subject.unit_key  # no visible root: the key


async def _nss_last_sync(session: AsyncSession, subject: NodeSyncSubject) -> orm.Sync | None:
    """The unit's last succeeded sync: one of the unit, or one of the whole source."""
    source, key, sync = subject.source, subject.unit_key, orm.Sync
    last: orm.Sync | None = await session.scalar(
        select(sync).where(
            sync.source_id == source.id, sync.project_id == source.project_id,
            sync.status == orm.JobStatus.SUCCEEDED,
            or_(sync.unit_key.is_(None), sync.unit_key == key),
        ).order_by(sync.finished_at.desc().nulls_last(), sync.created_at.desc()).limit(1)
    )  # fmt: skip
    return last


def _nss_commit(source: Source) -> str | None:
    """A code host's short commit, from the cursor's `sha` (a hex digest only)."""
    sha = (source.cursor or {}).get("sha")
    ok = isinstance(sha, str) and _NSS_COMMIT.fullmatch(sha) is not None
    return cast(str, sha)[: nt.COMMIT_MAX_CHARS] if ok else None


def _nss_provider(connector: object) -> str | None:
    label = getattr(connector, "display_label", None)
    text = _nss_line(label, nt.PROVIDER_LABEL_MAX_CHARS) if isinstance(label, str) else ""
    return text or None


async def _nss_linked(session: AsyncSession, subject: NodeSyncSubject) -> set[uuid.UUID]:
    """Every end of a `same_as` row touching a node of the unit: the candidates the link
    reader then filters (which links count, who may see the part)."""
    nodes, edge = select(GraphEntity.id).where(_nss_in_unit(subject)), orm.GraphEdge
    rows = await session.execute(
        select(edge.src_id, edge.dst_id).where(
            edge.project_id == subject.source.project_id,
            edge.relation_type == RELATION_SAME_AS, edge.source_id.is_(None),
            or_(edge.src_id.in_(nodes), edge.dst_id.in_(nodes)),
        ).order_by(edge.id).limit(_NSS_ROWS + 1)
    )  # fmt: skip
    ends = rows.tuples().all()
    if len(ends) > _NSS_ROWS:
        logger.warning("used by: too many links source=%s rows=%d", subject.source.id, len(ends))
    return {end for pair in ends[:_NSS_ROWS] for end in pair}


async def _nss_twin(session: AsyncSession, subject: NodeSyncSubject) -> bool:
    """A mesh row exists for the node's document and element (any element of a document)."""
    attrs, source, mesh = subject.entity.attrs or {}, subject.source, orm.CadTwinMesh
    document, element = attrs.get("document_id"), attrs.get("element_id")
    if not isinstance(document, str):
        return False
    rows = select(mesh.id).where(
        mesh.project_id == source.project_id, mesh.team_id == source.team_id,
        mesh.source_id == source.id, mesh.document_key == document,
    )  # fmt: skip
    if isinstance(element, str):
        rows = rows.where(mesh.element_key == element)
    return await session.scalar(rows.limit(1)) is not None


async def _nss_used_by(
    session: AsyncSession, ctx: ProjectContext, subject: NodeSyncSubject
) -> nt.UsedByOut:
    """The twin chip and every part linked to a node of the unit that the caller may see, live
    or broken (a broken link is listed, never dropped), by name."""
    links = await cad_links_of(session, ctx.project.id, await _nss_linked(session, subject))
    ends = select(GraphEntity.id).where(
        GraphEntity.id.in_({link.cad_node_id for link in links.values()}), _nss_in_unit(subject)
    )
    in_unit = set(await session.scalars(ends))
    kept = {part: link.state for part, link in links.items() if link.cad_node_id in in_unit}
    named = await session.execute(
        select(GraphEntity.id, GraphEntity.name).where(
            GraphEntity.id.in_(kept), GraphEntity.project_id == ctx.project.id
        )
    )
    parts = sorted(
        (nt.UsedByPartOut(id=p, name=_nss_line(n), link=kept[p]) for p, n in named.tuples()),
        key=lambda row: (row.name, str(row.id)),
    )
    more, twin = max(len(parts) - nt.USED_BY_MAX, 0), await _nss_twin(session, subject)
    return nt.UsedByOut(twin=twin, parts=parts[: nt.USED_BY_MAX], more=more)


async def _nss_changed(
    session: AsyncSession, subject: NodeSyncSubject, used_by: nt.UsedByOut
) -> nt.SourceChangedOut | None:
    """The unit's own mark, else the whole-source mark when it covers the unit (`nothing` aside):
    the badge's rule (A23 d)."""
    keys = sorted({subject.unit_key, nt.WHOLE_SOURCE_KEY})
    rows = {row.unit_key: row for row in await su.unit_rows(session, subject.source, keys)}
    row, whole = rows.get(subject.unit_key), rows.get(nt.WHOLE_SOURCE_KEY)
    if (row is None or row.changed_at is None) and whole is not None and whole.policy != "nothing":
        row = whole if su.whole_mark_covers(whole.changed_at, row) else row
    if row is None or row.changed_at is None or row.changed_via not in _NSS_VIA:
        return None
    via, parts = cast(nt.NoticeVia, row.changed_via), len(used_by.parts) + used_by.more
    at, verified = row.changed_at, row.changed_verified
    return nt.SourceChangedOut(at=at, via=via, verified=verified, parts=parts)


async def _nss_estimate(session: AsyncSession, subject: NodeSyncSubject) -> int:
    """The connector's upper bound for the unit's documents and the elements the graph holds
    of each, with zero calls."""
    hook = getattr(subject.connector, "estimate_sync_calls", None)
    if not callable(hook):
        return 0
    document, element = (GraphEntity.attrs[key].astext for key in ("document_id", "element_id"))
    live = (_nss_in_unit(subject), GraphEntity.deleted_at.is_(None), document.is_not(None))
    found = select(document, element).where(*live).distinct().limit(_NSS_ROWS)
    elements: dict[str, set[str]] = {subject.unit_key: set()} if subject.unit_key else {}
    for doc, el in (await session.execute(found)).tuples():
        elements.setdefault(doc, set()).update([el] if el else [])
    total = 0
    for doc, kinds in elements.items():
        try:
            total += int(hook(doc, [_NSS_UNKNOWN_KIND] * len(kinds)))
        except (ValueError, TypeError):
            continue
    return total


async def quota_position(
    connector: object, settings: Settings, redis: object | None, source: Source
) -> Any | None:
    """The connector's meter position for the source's ledger (`quota_state`), or None: no
    hook, no counter store, or a ledger that could not be read (logged). Zero calls."""
    hook = getattr(connector, "quota_state", None)
    if not callable(hook):
        return None
    try:
        return await hook(settings, redis, source)
    except Exception as exc:  # noqa: BLE001 — a section without a counter is still a section
        logger.warning("quota read failed: source=%s error=%s", source.id, type(exc).__name__)
        return None


def _nss_band(state: Any | None) -> nt.QuotaBand:
    band = getattr(state, "status", "ok")
    return cast(nt.QuotaBand, band) if band in _NSS_BANDS else "ok"


async def _nss_cost(
    session: AsyncSession, subject: NodeSyncSubject, settings: Settings, redis: object | None
) -> nt.SyncCostOut | None:
    connector = subject.connector
    if not su.charges_calls(connector):
        return None
    state = await quota_position(connector, settings, redis, subject.source)
    free = getattr(connector, "notices_are_free", None)
    return nt.SyncCostOut(
        estimate=await _nss_estimate(session, subject), band=_nss_band(state),
        used=None if state is None else int(state.used),
        allowance=None if state is None else int(state.allowance),
        notices_free=bool(free(subject.source)) if callable(free) else False,
        counted=state is not None,
    )  # fmt: skip


async def _nss_review(
    session: AsyncSession, ctx: ProjectContext, subject: NodeSyncSubject
) -> uuid.UUID | None:
    """The caller's own open review of this unit (never another person's): one before its
    `expires_at`, or a late one its Apply holds (`review_applying`, the review read's own rule),
    so a reopened panel follows that Apply."""
    review = orm.NodeSyncReview
    found: uuid.UUID | None = await session.scalar(
        select(review.id).where(
            review.project_id == ctx.project.id, review.team_id == ctx.team.id,
            review.user_id == ctx.user.id, review.source_id == subject.source.id,
            review.unit_key == subject.unit_key, review.state.in_(_NSS_OPEN_REVIEWS),
            or_(
                review.expires_at.is_(None), review.expires_at > func.now(),
                review_applying(review),
            ),
        ).order_by(review.created_at.desc()).limit(1)
    )  # fmt: skip
    return found


async def _nss_spend(
    session: AsyncSession, ctx: ProjectContext, subject: NodeSyncSubject, registry: Any
) -> tuple[bool, str | None, SpendRefusalWord | None]:
    if subject.revision:
        return False, None, "revision"
    verdict = await su.may_spend(session, ctx, subject.source, registry=registry)
    return verdict.allowed, verdict.owner_name, verdict.reason


async def sync_section(
    session: AsyncSession, ctx: ProjectContext, subject: NodeSyncSubject, *,
    settings: Settings, redis: object | None, registry: Any,
) -> NodeSyncSectionOut:  # fmt: skip
    """The node's Sync section (1.22), read with zero connector calls."""
    key, view = subject.unit_key, subject.view
    policy, default = await su.unit_policy(session, subject.source, key, registry=registry)
    last = await _nss_last_sync(session, subject)
    used_by = await _nss_used_by(session, ctx, subject)
    can_spend, owner, refusal = await _nss_spend(session, ctx, subject, registry)
    label = await _nss_label(session, subject)
    return NodeSyncSectionOut(
        entity_id=subject.entity.id, source_id=view.id, source_name=_nss_line(view.name) or "-",
        provider_label=_nss_provider(subject.connector),
        unit=nt.SyncUnitOut(key=key, scope="document" if key else "source", label=label),
        synced_at=None if last is None else (last.finished_at or last.started_at),
        checked=last is not None and last.unchanged, commit=_nss_commit(view),
        source_changed=await _nss_changed(session, subject, used_by),
        sync_policy=policy, policy_default=default,
        cost=await _nss_cost(session, subject, settings, redis),
        can_spend=can_spend, owner_name=owner, spend_refusal=refusal, used_by=used_by,
        review_id=await _nss_review(session, ctx, subject),
    )  # fmt: skip


async def _nss_refuse(
    session: AsyncSession, ctx: ProjectContext, source_id: uuid.UUID, reason: str | None,
    error: APIError,
) -> NoReturn:  # fmt: skip
    """Roll the caller's transaction back (nothing it staged survives), record a budget refusal
    when `reason` is given (`connector_budget.refused`, committed alone), and raise."""
    user, team, project = ctx.user, ctx.team.id, ctx.project.id
    await session.rollback()
    logger.info("spend refused: source=%s code=%s reason=%s", source_id, error.code, reason)
    if reason is not None:
        if isinstance(user, orm.User) and user in session:
            await session.refresh(user)  # the rollback expired it
        payload = {"source_id": str(source_id), "reason": reason}
        emit_event(
            session, user=user, event_type="connector_budget.refused", team_id=team,
            project_id=project, payload=payload,
        )  # fmt: skip
        await session.commit()
    raise error


async def refuse_unless_spender(
    session: AsyncSession, ctx: ProjectContext, source: Source, *, registry: Any
) -> None:
    """8.8 "Owner only" for a metered source (a free source passes): `may_spend` refuses with
    403 `not_connection_owner` (the budget event), 403 `forbidden` or 409 `not_connected`, the
    caller's transaction rolled back so no job, selection change or pending row survives."""
    if not su.charges_calls(su.unit_connector(source, registry)):
        return
    verdict = await su.may_spend(session, ctx, source, registry=registry)
    if verdict.allowed:
        return
    code = verdict.code or "forbidden"
    reason = verdict.reason if code == "not_connection_owner" else None
    error = APIError(409 if code == "not_connected" else 403, code, verdict.message or "")
    await _nss_refuse(session, ctx, source.id, reason, error)


async def refuse_if_exhausted(
    session: AsyncSession, ctx: ProjectContext, subject: NodeSyncSubject, *,
    settings: Settings, redis: object | None,
) -> None:  # fmt: skip
    """409 `quota_exhausted` (with the budget event) while the meter's band is exhausted."""
    if not su.charges_calls(subject.connector):
        return
    state = await quota_position(subject.connector, settings, redis, subject.source)
    if _nss_band(state) == "exhausted":
        error = APIError(409, "quota_exhausted", _NSS_EXHAUSTED)
        await _nss_refuse(session, ctx, subject.source.id, "quota_exhausted", error)


def record_node_sync(
    session: AsyncSession, ctx: ProjectContext, subject: NodeSyncSubject, unit: str, scope: str
) -> None:
    """`node.sync_requested`, in the caller's transaction (the enqueue commits it)."""
    payload = {"source_id": str(subject.source.id), "unit": unit, "scope": scope}
    emit_event(
        session, user=ctx.user, event_type="node.sync_requested", team_id=ctx.team.id,
        project_id=ctx.project.id, payload=payload,
    )  # fmt: skip
