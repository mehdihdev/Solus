"""SOLUSDEV-330 P8-08: sync-time capture of twin meshes (spec 1.12).

When a sync fetches the export of an element the twin already draws (a `cad_twin_meshes` row
exists for its source, document and element, at any revision), the element's mesh is queued at
its new revision after the sync's commit, as the system: no person asks, so neither the per-team
cap nor the data event applies. The job then reads the export from the cache the sync just
filled: no call beyond the sync's own. The capture records ids only, never the export text, and
never raises into the sync. A sync skipped as unchanged fetches nothing, so it observes nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.graph import kinds
from solus_api.livebench.twin import twin_meshes
from solus_api.models import CadTwinMesh, Domain, GraphEntity, JobStatus, Source, Sync

logger = logging.getLogger("solus.livebench.twin.capture")

ExportObserver = Callable[[str, str, str, str], None]  # (document, element, revision, content)
_TcMaker = async_sessionmaker[AsyncSession]

_TC_ELEMENTS_MAX: Final = 256  # elements one capture watches (read once, before the sync)
_TC_DEPS: dict[str, twin_meshes.MeshJobDeps] = {}  # this process's runner dependencies


def bind_twin_capture_deps(deps: twin_meshes.MeshJobDeps | None) -> None:
    """What this process's mesh runner needs for a capture made by an inline sync (the API
    process binds it at startup; a worker dispatches through its ARQ pool). None unbinds."""
    _TC_DEPS.pop("deps", None)
    if deps is not None:
        _TC_DEPS["deps"] = deps


@dataclass
class TwinCapture:
    """The elements a twin draws (`known`), and those of them the sync fetched (`captured`)."""

    source_id: UUID
    project_id: UUID
    team_id: UUID
    known: frozenset[tuple[str, str]]
    captured: set[tuple[str, str]] = field(default_factory=set)

    def observe(self, document: str, element: str, revision: str, content: str) -> None:
        """Record the element when a twin draws it; its revision and text are not kept."""
        key = (document, element)
        if key in self.known:
            self.captured.add(key)

    def chained(self, scene: ExportObserver | None) -> ExportObserver:
        """One observer for the connector: the scene refresh's (when it has one), then this."""

        def observe(document: str, element: str, revision: str, content: str) -> None:
            if scene is not None:
                scene(document, element, revision, content)
            self.observe(document, element, revision, content)

        return observe

    async def complete(self, maker: _TcMaker, sync_id: UUID | None, *, enqueue: Any = None) -> None:
        """After the sync's commit: queue the captured elements at their new revision and
        dispatch them (through `enqueue`, the worker's ARQ pool, when given; else this process's
        runner). Nothing for a failed sync or an empty capture. Never raises."""
        if not self.captured or sync_id is None:
            return
        try:
            rows = await self._queue(maker, sync_id)
            await self._dispatch(rows, enqueue)
        except Exception as exc:  # noqa: BLE001 - a capture never fails the sync it follows
            why = type(exc).__name__
            logger.error(
                "twin capture source=%s failed after sync %s: %s", self.source_id, sync_id, why
            )

    async def _queue(self, maker: _TcMaker, sync_id: UUID) -> tuple[UUID, ...]:
        async with maker() as session:
            if not await _tc_succeeded(session, self, sync_id):
                return ()
            found = [await _tc_leaf(session, self, key) for key in sorted(self.captured)]
            leaves, scope = [leaf for leaf in found if leaf], (self.project_id, self.team_id, None)
            done = await twin_meshes.queue_element_meshes(
                session, scope=scope, leaves=leaves, capped=False
            )
            await session.commit()
        return done.dispatch

    async def _dispatch(self, rows: Sequence[UUID], enqueue: Any | None) -> None:
        if not rows:
            return
        if enqueue is not None:
            for row_id in rows:
                await enqueue(twin_meshes.MESH_JOB_NAME, str(self.project_id), str(row_id))
            return
        deps = _TC_DEPS.get("deps")
        if deps is None:
            logger.warning(
                "twin capture source=%s: %d mesh row(s) not dispatched (no runner)",
                self.source_id,
                len(rows),
            )
        elif not await twin_meshes.dispatch_mesh_jobs(rows, deps=deps):
            logger.warning("twin capture source=%s: the mesh runner is full", self.source_id)


async def open_twin_capture(maker: _TcMaker, source_id: UUID) -> TwinCapture:
    """The capture of one sync, before it runs: the elements of this source a twin draws."""
    async with maker() as session:
        source = await session.get(Source, source_id)
        if source is None:
            raise ValueError("Source missing")
        rows = await session.execute(
            select(CadTwinMesh.document_key, CadTwinMesh.element_key)
            .where(
                CadTwinMesh.source_id == source_id,
                CadTwinMesh.project_id == source.project_id,
                CadTwinMesh.team_id == source.team_id,
            )
            .distinct()
            .limit(_TC_ELEMENTS_MAX)
        )
        known = frozenset((document, element) for document, element in rows)
        return TwinCapture(source_id, source.project_id, source.team_id, known)


async def unit_twin_capture(maker: _TcMaker, source_id: UUID, prefix: str | None) -> TwinCapture:
    """SOLUSDEV-330 P8-30b: the capture of an applied review, whose fetch already ran: every
    element a twin draws with a live leaf under the unit's external-ref `prefix` (None: the whole
    source) counts as captured; a mesh job reads its export from the cache that fetch filled."""
    capture = await open_twin_capture(maker, source_id)
    async with maker() as session:
        for key in sorted(capture.known):
            leaf = await _tc_leaf(session, capture, key)
            if leaf is not None and (leaf.external_ref or "").startswith(prefix or ""):
                capture.captured.add(key)
    return capture


async def _tc_succeeded(session: AsyncSession, capture: TwinCapture, sync_id: UUID) -> bool:
    sync = await session.get(Sync, sync_id)
    expected = (capture.source_id, capture.project_id, JobStatus.SUCCEEDED)
    return sync is not None and (sync.source_id, sync.project_id, sync.status) == expected


async def _tc_leaf(
    session: AsyncSession, capture: TwinCapture, key: tuple[str, str]
) -> GraphEntity | None:
    """One live leaf of the element as the sync left it (every leaf carries its export attrs)."""
    shape = {"document_id": key[0], "element_id": key[1], "is_assembly": False}
    leaves = await session.scalars(
        select(GraphEntity)
        .where(
            GraphEntity.project_id == capture.project_id,
            GraphEntity.source_id == capture.source_id,
            GraphEntity.deleted_at.is_(None),
            GraphEntity.kind == kinds.PART,
            GraphEntity.domain == Domain.MECHANICAL,
            GraphEntity.origin == "connector",
            GraphEntity.attrs.contains(shape),
        )
        .order_by(GraphEntity.id)
        .limit(1)
    )
    return leaves.first()
