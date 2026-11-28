"""SOLUSDEV-330 P8-05: which links count, and each part's `cad_link` (docs/api/bench-sessions.md
section 13, `cad_node_id` and `cad_link`).

A **link** is a `same_as` edge between a hardware part (`hardware.store.PART_KINDS`) and a
connector-origin mechanical node the viewer may see, that is either the fingerprint matcher's
matched link (origin `fingerprint`, `attrs.matched`, confidence at least 0.8) or the edge
`hardware.link_part` writes (origin `manual`, confidence 1.0, a `USER_CONFIRMED` evidence
entry). Either direction; de-duplicated by CAD node. Both ends are read in the caller's scope
(`current_scope`), the part's too: a link to a part the viewer may not read is no link for them.

`live_cad_links` is the one read of live links (`bench_subassembly` and the twin call it).
`cad_links_of` also reads links whose CAD end is tombstoned, so a link that broke after a sync is
flagged, not dropped: `removed_from_cad` (the edge is live, its CAD end was tombstoned by a sync)
or `link_retracted` (the linker retracted a fingerprint link whose CAD end is tombstoned).

Reads only: nothing is written and no finding is raised. A revoked connection breaks no link (its
CAD rows keep their origin and source); a disconnect leaves no connector-origin node behind, so a
link to what it kept is no link. A name is ingested text and comes back as one printable line.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, TypeGuard
from uuid import UUID

from solus_contracts.relations import EdgeOrigin, EvidenceKind
from sqlalchemy import Select, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import single_line
from solus_api.graph.read_scope import GraphReadScope, current_scope
from solus_api.hardware.store import PART_KINDS
from solus_api.linking.linker import LINK_ORIGIN, RELATION_SAME_AS
from solus_api.livebench.twin.twin_types import TWIN_NAME_MAX_CHARS, CadLinkOut
from solus_api.models import Domain, GraphEdge, GraphEntity

logger = logging.getLogger("solus.livebench.cad_links")

CAD_LINK_MIN_CONFIDENCE: Final = 0.8
_CL_MANUAL: Final = EdgeOrigin.MANUAL.value
_CL_CONFIRMED: Final = EvidenceKind.USER_CONFIRMED.value
_CL_CAD_ORIGIN: Final = "connector"
#: Rows one statement reads. Past it the answer would be a guess, so it is nothing (logged).
_CL_ROWS: Final = 2048


@dataclass(frozen=True)
class _ClRow:
    """One link as read: the part, its CAD end, and whether either end of it is gone."""

    part_id: UUID
    cad_id: UUID
    name: str
    edge_live: bool
    cad_gone: datetime | None


def _cl_number(value: object) -> TypeGuard[float]:
    """A finite number that is not a bool."""
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _cl_matched(confidence: object, attrs: object) -> bool:
    """The fingerprint matcher's confirmed match: `attrs.matched` and 0.8 to 1."""
    if not isinstance(attrs, Mapping) or attrs.get("matched") is not True:
        return False
    return _cl_number(confidence) and CAD_LINK_MIN_CONFIDENCE <= confidence <= 1


def _cl_confirmed(confidence: object, attrs: object) -> bool:
    """A person's link: confidence 1.0 and a `USER_CONFIRMED` evidence entry."""
    if not _cl_number(confidence) or confidence != 1.0 or not isinstance(attrs, Mapping):
        return False
    evidence = attrs.get("evidence")
    if not isinstance(evidence, list):
        return False
    return any(isinstance(item, Mapping) and item.get("kind") == _CL_CONFIRMED for item in evidence)


def counts_as_link(origin: object, confidence: object, attrs: object) -> bool:
    """Whether a `same_as` row is a link: the one predicate every reader of links uses."""
    if origin == LINK_ORIGIN:
        return _cl_matched(confidence, attrs)
    if origin == _CL_MANUAL:
        return _cl_confirmed(confidence, attrs)
    return False


def _cl_statement(
    scope: GraphReadScope, part_ids: Collection[UUID], *, broken: bool
) -> Select[Any]:
    """The `same_as` rows from `part_ids` (the parts the viewer may read) to a connector CAD
    node the viewer may see. Live rows to live nodes only, unless `broken`: then also live rows
    to tombstoned nodes, and fingerprint rows the linker retracted whose node is tombstoned."""
    parts = (
        select(GraphEntity.id)
        .where(
            GraphEntity.id.in_(part_ids),
            scope.entity_predicate(),
            GraphEntity.deleted_at.is_(None),
            GraphEntity.kind.in_(PART_KINDS),
        )
        .correlate(None)
    )
    cad_end = or_(
        and_(GraphEdge.src_id.in_(parts), GraphEntity.id == GraphEdge.dst_id),
        and_(GraphEdge.dst_id.in_(parts), GraphEntity.id == GraphEdge.src_id),
    )
    gone = (
        or_(
            GraphEdge.deleted_at.is_(None),
            and_(GraphEdge.origin == LINK_ORIGIN, GraphEntity.deleted_at.is_not(None)),
        )
        if broken
        else and_(GraphEdge.deleted_at.is_(None), GraphEntity.deleted_at.is_(None))
    )
    return (
        select(
            GraphEdge.src_id,
            GraphEdge.dst_id,
            GraphEdge.origin,
            GraphEdge.confidence,
            GraphEdge.attrs,
            GraphEdge.deleted_at,
            GraphEntity.id,
            GraphEntity.name,
            GraphEntity.attrs,
            GraphEntity.deleted_at,
        )
        .select_from(GraphEdge)
        .join(GraphEntity, cad_end)
        .where(
            GraphEdge.project_id == scope.project_id,
            GraphEdge.relation_type == RELATION_SAME_AS,
            GraphEdge.origin.in_((LINK_ORIGIN, _CL_MANUAL)),
            GraphEdge.source_id.is_(None),
            GraphEdge.confidence >= CAD_LINK_MIN_CONFIDENCE,
            scope.entity_predicate(),
            GraphEntity.domain == Domain.MECHANICAL,
            GraphEntity.origin == _CL_CAD_ORIGIN,
            gone,
        )
        .order_by(GraphEdge.id, GraphEntity.id)
        .limit(_CL_ROWS + 1)
    )


def _cl_row(
    scope: GraphReadScope, part_ids: Collection[UUID], found: Sequence[Any]
) -> _ClRow | None:
    """One read row as a link, or None when it is no link for this viewer."""
    src_id, dst_id, origin, confidence, attrs, edge_gone, cad_id, name, cad_attrs, cad_gone = found
    part_id = dst_id if cad_id == src_id else src_id
    if part_id not in part_ids or not counts_as_link(origin, confidence, attrs):
        return None
    if scope.hides(cad_attrs or {}):
        return None
    return _ClRow(
        part_id=part_id,
        cad_id=cad_id,
        name=single_line(name, TWIN_NAME_MAX_CHARS),
        edge_live=edge_gone is None,
        cad_gone=cad_gone,
    )


async def _cl_rows(
    db: AsyncSession, scope: GraphReadScope, part_ids: Collection[UUID], *, broken: bool
) -> list[_ClRow]:
    """The links of `part_ids`, in one statement however many parts are asked about."""
    if not part_ids:
        return []
    found = (await db.execute(_cl_statement(scope, part_ids, broken=broken))).tuples().all()
    if len(found) > _CL_ROWS:
        logger.warning(
            "too many identity links to read, no CAD link is named project=%s parts=%s",
            scope.project_id,
            len(part_ids),
        )
        return []
    rows = (_cl_row(scope, part_ids, row) for row in found)
    return [row for row in rows if row is not None]


async def live_cad_links(
    db: AsyncSession, scope: GraphReadScope, part_ids: Collection[UUID]
) -> dict[UUID, tuple[UUID, ...]]:
    """Each of `part_ids` with a live link → its distinct CAD nodes, in read order. A part with
    two is in no answer of one: the callers bind or name nothing for it."""
    ends: dict[UUID, dict[UUID, None]] = {}
    for row in await _cl_rows(db, scope, frozenset(part_ids), broken=False):
        ends.setdefault(row.part_id, {})[row.cad_id] = None
    return {part_id: tuple(nodes) for part_id, nodes in ends.items()}


def _cl_link(rows: Sequence[_ClRow]) -> CadLinkOut | None:
    """A part's one link: live when it has exactly one live link; else broken when its links
    lead to exactly one tombstoned node; else None."""
    live = {row.cad_id: row for row in rows if row.edge_live and row.cad_gone is None}
    if live:
        (only, *more) = live.values()
        return None if more else CadLinkOut(state="live", cad_node_id=only.cad_id, name=only.name)
    # A live edge to the node outranks the linker's retracted history of it.
    gone = {row.cad_id: row for row in sorted(rows, key=lambda row: row.edge_live)}
    if len(gone) != 1:
        return None
    (row,) = gone.values()
    return CadLinkOut(
        state="broken",
        cad_node_id=row.cad_id,
        name=row.name,
        reason="removed_from_cad" if row.edge_live else "link_retracted",
        broken_at=row.cad_gone,
    )


async def cad_links_of(
    db: AsyncSession, project_id: UUID, part_ids: Iterable[UUID]
) -> dict[UUID, CadLinkOut]:
    """Each of `part_ids` that has a `cad_link` → it, live or broken, read in the caller's scope
    with tombstoned CAD ends included. A part with none is absent."""
    by_part: dict[UUID, list[_ClRow]] = {}
    for row in await _cl_rows(db, current_scope(project_id), frozenset(part_ids), broken=True):
        by_part.setdefault(row.part_id, []).append(row)
    links = {part_id: _cl_link(rows) for part_id, rows in by_part.items()}
    return {part_id: link for part_id, link in links.items() if link is not None}
