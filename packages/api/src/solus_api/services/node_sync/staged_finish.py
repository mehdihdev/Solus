"""After an applied review: the twin and the scenes follow as after a sync of that unit, with no
connector call (SOLUSDEV-330 P8-30b, spec A22 e; docs/api/workspace.md "Sync per node").

An ordinary sync observes the exports it fetches and, after its commit, queues the twin's meshes
and refreshes the bound scenes from them. An Apply fetches nothing: the review's fetch already
stored every export in the integration cache, so this reads them back through the plain
connector's `stored_export` hook (no client, no credential, no call):

- the twin: every element a twin draws with a live leaf under the unit's prefix is completed
  through `TwinCapture.complete` (a mesh job reads the stored export; a miss ends its row
  `refused` `no_stored_geometry`; an element whose current revision has a row is not queued);
- the scenes: `cad_refresh.prepare` for the unit, split into one part per scene (and one for
  the pending imports), each with only its own targets; per part `cad_refresh.capture_stored`,
  then `cad_refresh.complete`. When an export a scene needs is no longer stored, nothing of
  that scene is written and it alone reads `stale` (which is true) until the next sync of the
  unit; the unit's other scenes follow (A23 b).

It runs only for the unit's succeeded Sync, never raises (a log line with ids and an error type),
and is the system's work: no per-team mesh cap and no data event apply, as after a sync. Shared
code: it names no provider; connector hooks are read with `getattr`.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import replace
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.livebench.scene import cad_refresh
from solus_api.livebench.twin import twin_capture
from solus_api.livebench.twin.twin_meshes import MeshJobDeps
from solus_api.models import GraphEntity, JobStatus, Source, Sync
from solus_api.services.node_sync import sync_units as su

logger = logging.getLogger(__name__)


async def finish_staged_apply(
    deps: MeshJobDeps, source_id: uuid.UUID, unit_key: str | None, sync_id: uuid.UUID, *,
    hub: Any | None = None, enqueue: Any | None = None,
) -> None:  # fmt: skip
    """The twin, then the scenes, of the applied unit (`unit_key`, None: the whole source) after
    its succeeded Sync `sync_id`; `enqueue` is the worker's queue (None: this process's runner,
    as an inline sync). Never raises."""
    connector = await _sf_connector(deps, source_id, unit_key, sync_id)
    if connector is None:
        return
    for part, work in (("twin", _sf_twin), ("scenes", _sf_scenes)):
        try:
            await work(deps, connector, source_id, unit_key, sync_id, hub, enqueue)
        except Exception as exc:  # noqa: BLE001 - the Apply stands; the next sync catches up
            logger.warning(
                "staged finish failed: part=%s source=%s sync=%s error=%s",
                part, source_id, sync_id, type(exc).__name__,
            )  # fmt: skip


async def _sf_connector(
    deps: MeshJobDeps, source_id: uuid.UUID, unit_key: str | None, sync_id: uuid.UUID
) -> object | None:
    """The source's plain connector when `sync_id` is this unit's succeeded Sync, else None."""
    async with deps.sessionmaker() as session:
        source = await session.get(Source, source_id)
        sync = await session.get(Sync, sync_id)
    if source is None or sync is None:
        return None
    ours = (sync.source_id, sync.project_id, sync.unit_key) == (
        source.id,
        source.project_id,
        unit_key,
    )
    if not ours or sync.status is not JobStatus.SUCCEEDED:
        logger.info("staged finish skipped: source=%s sync=%s", source_id, sync_id)
        return None
    return su.unit_connector(source, deps.registry)


async def _sf_twin(
    deps: MeshJobDeps, connector: Any, source_id: uuid.UUID, unit_key: str | None,
    sync_id: uuid.UUID, hub: Any | None, enqueue: Any | None,
) -> None:  # fmt: skip
    prefix = None if unit_key is None else str(connector.unit_key_prefix(unit_key))
    capture = await twin_capture.unit_twin_capture(deps.sessionmaker, source_id, prefix)
    await capture.complete(deps.sessionmaker, sync_id, enqueue=enqueue)


async def _sf_scenes(
    deps: MeshJobDeps, connector: Any, source_id: uuid.UUID, unit_key: str | None,
    sync_id: uuid.UUID, hub: Any | None, enqueue: Any | None,
) -> None:  # fmt: skip
    async with deps.sessionmaker() as session:
        plan = await cad_refresh.prepare(session, source_id, unit_key=unit_key)
        parts = await _sf_parts(session, plan)
    stale = 0
    for part in parts:  # one scene (or the pending imports) at a time (A23 b)
        if not await cad_refresh.capture_stored(deps.sessionmaker, part, connector, deps.cache):
            stale += len(part.models) + len(part.imports)
            continue
        store = deps.artifact_store
        await cad_refresh.complete(deps.sessionmaker, store, part, sync_id, hub, enqueue=enqueue)
    if stale:
        logger.info(
            "staged finish left scenes stale: source=%s sync=%s scenes=%d of=%d",
            source_id, sync_id, stale, len(plan.models) + len(plan.imports),
        )  # fmt: skip


async def _sf_parts(
    session: AsyncSession, plan: cad_refresh.RefreshPlan
) -> list[cad_refresh.RefreshPlan]:
    """The unit's plan split by scene, each with only the targets its own bindings need, then one
    part for the pending imports: an export no longer stored leaves stale only what needs it."""
    parts = []
    for model in plan.models:  # as `prepare` reads a scene's bindings
        bound = [binding.get("source_entity_id") for binding in model.bindings]
        found = [await _sf_target(session, plan, raw, leaf=True) for raw in bound]
        parts.append(_sf_part(plan, found, models=[model], imports=[]))
    if plan.imports:  # as `pending_imports` reads an import's root
        rows = [await session.get(GraphEntity, identity) for identity in plan.imports]
        roots = [row.attrs.get("source_entity_id") for row in rows if row is not None]
        found = [await _sf_target(session, plan, raw, leaf=False) for raw in roots]
        parts.append(_sf_part(plan, found, models=[], imports=plan.imports))
    return parts


def _sf_part(
    plan: cad_refresh.RefreshPlan, found: list[tuple[str, str] | None], **only: Any
) -> cad_refresh.RefreshPlan:
    targets = {target for target in found if target is not None} & plan.capture.targets
    return replace(plan, capture=cad_refresh.ExportCapture(targets), **only)


async def _sf_target(
    session: AsyncSession, plan: cad_refresh.RefreshPlan, raw: Any, *, leaf: bool
) -> tuple[str, str] | None:
    """(document, element) of the entity `raw` names in the plan's source: a scene's live leaf
    through `target_of` (`leaf`), an import's root by its attrs; None when there is none."""
    try:
        entity = await session.get(GraphEntity, uuid.UUID(str(raw)))
    except ValueError:
        return None
    if entity is None or entity.source_id != plan.source_id:
        return None
    if not leaf:
        return str(entity.attrs.get("document_id", "")), str(entity.attrs.get("element_id", ""))
    if entity.deleted_at is not None:
        return None
    try:
        document, element, _, _ = cad_refresh.target_of(entity)
    except APIError:
        return None
    return document, element
