"""The scoped apply: a unit sync lands only under its unit's `external_ref` prefix (SOLUSDEV-330
P8-25; the P8 spec 1.21).

A connector that syncs one unit of a source (its `unit_key_prefix` capability, read with
`getattr` by the caller) hands `runtime.apply_sync_result` a `key_prefix`. With it, the live rows
read, the stale tombstoning and the connector-edge reconcile take only rows whose `external_ref`
starts with the prefix (an edge by its src entity's ref), so every other unit of the source stays
exactly as it was. The result's own entities and relations outside the prefix are refused, one
error each, and never written: a connector can neither create nor change a row of another unit
through a unit sync. `None` is the whole-source apply, unchanged. The prefix is matched literally
(`LIKE` wildcards in it are escaped). No connector is named here.
"""

from __future__ import annotations

import logging
import uuid
from typing import Final

from sqlalchemy import ColumnElement, Select, select

from solus_api.connectors.contracts import RelationOut, SyncError, SyncResult
from solus_api.models import GraphEdge, GraphEntity

logger = logging.getLogger("solus.connectors.scoped_apply")

#: The fixed per-item error of a result row outside the synced unit (no connector text in it).
OUTSIDE_UNIT_MESSAGE: Final = "outside the synced unit; not written"


def _sa_under(key_prefix: str) -> ColumnElement[bool]:
    return GraphEntity.external_ref.startswith(key_prefix, autoescape=True)


def live_unit_entities(source_id: uuid.UUID, key_prefix: str | None) -> Select[tuple[GraphEntity]]:
    """The source's live entity rows, limited to the unit; every live row with no prefix."""
    live = select(GraphEntity).where(
        GraphEntity.source_id == source_id, GraphEntity.deleted_at.is_(None)
    )
    return live if key_prefix is None else live.where(_sa_under(key_prefix))


def live_unit_edges(source_id: uuid.UUID, key_prefix: str | None) -> Select[tuple[GraphEdge]]:
    """The source's live CONNECTOR-origin edges (a `system` edge under the same source is
    another module's to reconcile), limited to the edges whose src entity is in the unit."""
    live = select(GraphEdge).where(
        GraphEdge.source_id == source_id,
        GraphEdge.origin == "connector",
        GraphEdge.deleted_at.is_(None),
    )
    if key_prefix is None:
        return live
    inside = select(GraphEntity.id).where(GraphEntity.source_id == source_id, _sa_under(key_prefix))
    return live.where(GraphEdge.src_id.in_(inside))


def _sa_inside_relation(relation: RelationOut, key_prefix: str) -> bool:
    return relation.from_key.startswith(key_prefix) and relation.to_key.startswith(key_prefix)


def scope_sync_result(
    result: SyncResult, key_prefix: str | None, *, source_id: uuid.UUID
) -> SyncResult:
    """`result` with every entity and relation outside the unit replaced by one error each (a
    NEW result; `result` is not changed). With no prefix, `result` itself."""
    if key_prefix is None:
        return result
    entities = [e for e in result.entities if e.source_key.startswith(key_prefix)]
    relations = [r for r in result.relations if _sa_inside_relation(r, key_prefix)]
    refused = [
        *(e.source_key for e in result.entities if not e.source_key.startswith(key_prefix)),
        *(
            f"{r.from_key} -> {r.to_key}"
            for r in result.relations
            if not _sa_inside_relation(r, key_prefix)
        ),
    ]
    if not refused:
        return result
    logger.warning(
        "unit sync result held rows outside its unit; refused source=%s entities=%d relations=%d",
        source_id,
        len(result.entities) - len(entities),
        len(result.relations) - len(relations),
    )
    errors = [*result.errors, *(SyncError(item=i, message=OUTSIDE_UNIT_MESSAGE) for i in refused)]
    return result.model_copy(
        update={"entities": entities, "relations": relations, "errors": errors}
    )
