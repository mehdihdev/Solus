"""Twin meshes go with their source and their project, bytes included (SOLUSDEV-330 P8-35,
spec 1.7a). The mesh rows and their artifact rows go in the CALLER's transaction; the bytes go
only after its commit, from the list it built (a rollback, or a rolled-back savepoint holding the
purge, drops the list). Rows are matched only by ids the server holds, each joined to its own
project, team and source. Nothing else deletes a mesh (not a revocation, not a re-sync). The
residual (6.D4): a process dying between the commit and the deletes leaves unnamed bytes.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import Any, Final
from uuid import UUID

from sqlalchemy import ColumnElement, Select, delete, event, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

from solus_api.models import Artifact, CadTwinMesh, Project, Source
from solus_api.services.artifacts import TWIN_MESH_TOOL
from solus_api.storage.artifact_store import ArtifactStore

logger = logging.getLogger("solus.livebench.twin.mesh_purge")

_TMP_INFO_KEY: Final = "twin_mesh_purge"
_TMP_MAX_IDS: Final = 1024  # store deletes per commit; the rest is logged as a count
_TMP_BOUND: dict[str, ArtifactStore] = {}  # this process's store (`bind_twin_mesh_store`)
_TMP_TASKS: set[asyncio.Task[None]] = set()  # strong references until each task ends
_TmpQueued = list[tuple[SessionTransaction | None, list[UUID]]]  # (savepoint, artifact ids)


def bind_twin_mesh_store(store: ArtifactStore | None) -> None:
    """The store the bytes are deleted from (the API and the worker bind theirs at startup)."""
    _TMP_BOUND.pop("store", None)
    if store is not None:
        _TMP_BOUND["store"] = store


def _tmp_rows(project_ids: Sequence[UUID], source_id: UUID | None) -> Select[Any]:
    named: list[ColumnElement[bool]] = []
    if project_ids:
        named.append(CadTwinMesh.project_id.in_(list(project_ids)))
    if source_id is not None:
        named.append(CadTwinMesh.source_id == source_id)
    return (
        select(CadTwinMesh.id, CadTwinMesh.artifact_id, CadTwinMesh.project_id)
        .join(Project, Project.id == CadTwinMesh.project_id)
        .join(Source, Source.id == CadTwinMesh.source_id)
        .where(Project.team_id == CadTwinMesh.team_id, Source.team_id == CadTwinMesh.team_id)
        .where(Source.project_id == CadTwinMesh.project_id, *named)
    )


async def queue_twin_mesh_purge(
    session: AsyncSession, *, project_ids: Sequence[UUID] = (), source_id: UUID | None = None
) -> int:
    """Delete the meshes of these projects (or of this source) and their artifact rows in the
    caller's transaction; their bytes go after its commit. Returns the mesh rows deleted."""
    if not project_ids and source_id is None:
        return 0
    found = (await session.execute(_tmp_rows(project_ids, source_id))).all()
    if not found:
        return 0
    await session.execute(delete(CadTwinMesh).where(CadTwinMesh.id.in_([r.id for r in found])))
    named = [(r.artifact_id, r.project_id) for r in found if r.artifact_id is not None]
    artifact_ids = list(
        await session.scalars(  # a twin mesh artifact of the mesh row's own project, only
            delete(Artifact)
            .where(tuple_(Artifact.id, Artifact.project_id).in_(named))
            .where(Artifact.source_tool == TWIN_MESH_TOOL)
            .returning(Artifact.id)
        )
    )
    if artifact_ids:
        queued: _TmpQueued = session.info.setdefault(_TMP_INFO_KEY, [])
        queued.append((session.sync_session.get_nested_transaction(), artifact_ids))
    logger.info("twin meshes purged rows=%d artifacts=%d", len(found), len(artifact_ids))
    return len(found)


async def _tmp_delete_all(store: ArtifactStore, artifact_ids: list[UUID]) -> None:
    for artifact_id in artifact_ids:
        try:
            await store.delete(str(artifact_id))
        except Exception:  # noqa: BLE001 - a store failure never reaches the request
            logger.warning("twin mesh bytes not deleted artifact=%s", artifact_id)


def _tmp_schedule(artifact_ids: list[UUID]) -> None:
    store = _TMP_BOUND.get("store")
    if store is None:
        logger.warning("twin mesh bytes kept: no store bound count=%d", len(artifact_ids))
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.warning("twin mesh bytes kept: no running loop count=%d", len(artifact_ids))
        return
    if len(artifact_ids) > _TMP_MAX_IDS:
        logger.warning("twin mesh bytes past the bound count=%d", len(artifact_ids) - _TMP_MAX_IDS)
    task = loop.create_task(_tmp_delete_all(store, artifact_ids[:_TMP_MAX_IDS]))
    _TMP_TASKS.add(task)
    task.add_done_callback(_TMP_TASKS.discard)


@event.listens_for(Session, "after_commit")
def _tmp_committed(session: Session) -> None:
    if session.in_nested_transaction():
        return  # a savepoint release is not a commit; the outer commit deletes
    queued: _TmpQueued | None = session.info.pop(_TMP_INFO_KEY, None)
    if queued:
        _tmp_schedule([artifact_id for _savepoint, ids in queued for artifact_id in ids])


def _tmp_within(savepoint: SessionTransaction | None, rolled_back: SessionTransaction) -> bool:
    while savepoint is not None and savepoint is not rolled_back:
        savepoint = savepoint.parent
    return savepoint is not None


@event.listens_for(Session, "after_soft_rollback")
def _tmp_rolled_back(session: Session, previous: SessionTransaction) -> None:
    queued: _TmpQueued | None = session.info.get(_TMP_INFO_KEY)
    if queued and previous.nested:  # a root rollback ends the root: `_tmp_ended` drops it all
        session.info[_TMP_INFO_KEY] = [q for q in queued if not _tmp_within(q[0], previous)]


@event.listens_for(Session, "after_transaction_end")
def _tmp_ended(session: Session, transaction: SessionTransaction) -> None:
    if transaction.parent is None:  # committed (already popped), rolled back or closed
        session.info.pop(_TMP_INFO_KEY, None)


async def _tmp_drain() -> None:
    """Wait for this process's byte deletes (tests and orderly shutdown)."""
    while _TMP_TASKS:
        await asyncio.gather(*list(_TMP_TASKS), return_exceptions=True)
