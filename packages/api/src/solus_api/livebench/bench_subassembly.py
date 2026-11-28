"""SOLUSDEV-330 P2-04: the CAD node a hardware part is linked to, and the sub-assembly that node
sits in (docs/api/bench-sessions.md section 13, `cad_node_id` and `subassembly`).

One helper, `subassemblies_of`, for the part views and for the later phases that group by
sub-assembly. It reads the graph and nothing else, in a bounded number of statements however
many parts are asked about: the parts' identity links, then at most `MAX_ASSEMBLY_STEPS` rounds
of parents.

- **The CAD node** is the other end of the part's link (`cad_links.py`: the fingerprint
  matcher's matched link or a person's confirmed one) when exactly one link leads to a live
  mechanical entity a connector wrote.
- **The sub-assembly** is the nearest node above it that says `attrs.is_assembly` and itself has
  a parent, so the top assembly is never a group. The hierarchy is read both ways it is stored:
  `part_of` (child to parent, what `connectors/mechanical.py` writes) and `contains` (parent to
  child). Only a mechanical part-like node is a parent: a CAD document that wraps the top
  assembly and a robot that holds a CAD part are not assemblies above it.

Every read is the caller's (`current_scope`): a node hidden from them is neither a CAD node nor
a group, and with nothing bound nothing is hidden, so a caller outside a route binds its
member's scope first. A name is ingested text and comes back as one printable line.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from sqlalchemy import and_, case, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import single_line
from solus_api.graph.read_scope import GraphReadScope, current_scope
from solus_api.hardware.store import PART_KINDS
from solus_api.livebench.bench_part_view_types import PartViewGroup
from solus_api.livebench.cad_links import live_cad_links
from solus_api.models import Domain, GraphEdge, GraphEntity

logger = logging.getLogger("solus.livebench.bench_subassembly")

MAX_ASSEMBLY_STEPS: Final = 8
#: Rows one statement reads. Past it the answer would be a guess, so it is nothing (logged).
_BSA_PARENT_ROWS: Final = 4096
_BSA_PART_OF: Final = "part_of"
_BSA_CONTAINS: Final = "contains"
_BSA_NAME_CHARS: Final = 160
_BSA_UNNAMED: Final = "Sub-assembly"


@dataclass(frozen=True)
class _BsaNode:
    """One node above a CAD node: what a group would be named, and whether it is an assembly."""

    id: UUID
    name: str
    assembly: bool


async def _bsa_links(
    db: AsyncSession, scope: GraphReadScope, part_ids: Collection[UUID]
) -> dict[UUID, UUID]:
    """Each part with exactly one link (`cad_links`' one rule) to a CAD node the caller may
    see → that node."""
    links = await live_cad_links(db, scope, part_ids)
    return {part_id: nodes[0] for part_id, nodes in links.items() if len(nodes) == 1}


async def _bsa_parents(
    db: AsyncSession, scope: GraphReadScope, children: Collection[UUID]
) -> dict[UUID, _BsaNode | None]:
    """Each of `children` that has a parent the caller may see → that parent; None for a child
    with two (an ambiguous occurrence has no group). A child with none is absent."""
    child = case(
        (GraphEdge.relation_type == _BSA_PART_OF, GraphEdge.src_id), else_=GraphEdge.dst_id
    )
    parent_end = or_(
        and_(
            GraphEdge.relation_type == _BSA_PART_OF,
            GraphEdge.src_id.in_(children),
            GraphEntity.id == GraphEdge.dst_id,
        ),
        and_(
            GraphEdge.relation_type == _BSA_CONTAINS,
            GraphEdge.dst_id.in_(children),
            GraphEntity.id == GraphEdge.src_id,
        ),
    )
    found = await db.execute(
        select(child, GraphEntity.id, GraphEntity.name, GraphEntity.attrs)
        .select_from(GraphEdge)
        .join(GraphEntity, parent_end)
        .where(
            GraphEdge.project_id == scope.project_id,
            GraphEdge.deleted_at.is_(None),
            scope.entity_predicate(),
            GraphEntity.domain == Domain.MECHANICAL,
            GraphEntity.kind.in_(PART_KINDS),
            GraphEntity.deleted_at.is_(None),
        )
        .order_by(GraphEdge.id)
        .limit(_BSA_PARENT_ROWS + 1)
    )
    rows = found.tuples().all()
    if len(rows) > _BSA_PARENT_ROWS:
        logger.warning(
            "too many CAD parents to read, no sub-assembly is named project=%s nodes=%s",
            scope.project_id,
            len(children),
        )
        return {}
    parents: dict[UUID, _BsaNode | None] = {}
    for child_id, parent_id, name, attrs in rows:
        if scope.hides(attrs or {}):
            continue
        known = parents.get(child_id)
        if child_id in parents and (known is None or known.id != parent_id):
            parents[child_id] = None
            continue
        parents[child_id] = _bsa_node(parent_id, name, attrs or {})
    return parents


def _bsa_node(node_id: UUID, name: object, attrs: Mapping[str, Any]) -> _BsaNode:
    return _BsaNode(
        id=node_id,
        name=single_line(name, _BSA_NAME_CHARS) or _BSA_UNNAMED,
        assembly=attrs.get("is_assembly") is True,
    )


async def _bsa_ancestry(
    db: AsyncSession, scope: GraphReadScope, starts: Iterable[UUID]
) -> dict[UUID, _BsaNode | None]:
    """The parent of every node within `MAX_ASSEMBLY_STEPS` rounds above `starts`. A node is
    asked about once, so a cycle costs no extra round."""
    parents: dict[UUID, _BsaNode | None] = {}
    asked: set[UUID] = set()
    frontier = set(starts)
    for _ in range(MAX_ASSEMBLY_STEPS):
        if not frontier:
            break
        found = await _bsa_parents(db, scope, frontier)
        parents.update(found)
        asked |= frontier
        frontier = {node.id for node in found.values() if node is not None} - asked
    return parents


def _bsa_group(start: UUID, parents: Mapping[UUID, _BsaNode | None]) -> PartViewGroup | None:
    """The nearest assembly above `start` that has a parent of its own; None when there is
    none within reach, at an ambiguous parent and on a cycle."""
    seen, node_id = {start}, start
    for _ in range(MAX_ASSEMBLY_STEPS):
        parent = parents.get(node_id)
        if parent is None or parent.id in seen:
            return None
        if parent.assembly and parents.get(parent.id) is not None:
            return PartViewGroup(id=parent.id, name=parent.name)
        seen.add(parent.id)
        node_id = parent.id
    return None


async def subassemblies_of(
    db: AsyncSession, project_id: UUID, part_ids: Iterable[UUID]
) -> dict[UUID, tuple[UUID | None, PartViewGroup | None]]:
    """Each of `part_ids` → (its CAD node, the sub-assembly that node sits in), either None when
    there is none the caller may see. Every part asked about is a key, in the order asked."""
    wanted = tuple(dict.fromkeys(part_ids))
    if not wanted:
        return {}
    scope = current_scope(project_id)
    links = await _bsa_links(db, scope, frozenset(wanted))
    parents = await _bsa_ancestry(db, scope, links.values())
    return {
        part_id: (
            links.get(part_id),
            _bsa_group(links[part_id], parents) if part_id in links else None,
        )
        for part_id in wanted
    }
