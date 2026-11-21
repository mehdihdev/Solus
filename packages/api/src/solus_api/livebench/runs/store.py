"""Project-scoped durable run records, checkpoint artifacts and final .solus filing."""

import asyncio
import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.graph.read_scope import current_scope, flags_of
from solus_api.livebench.runs.models import RunManifest, RunSummary, encode_manifest, parse_manifest
from solus_api.models import (
    Artifact,
    Domain,
    GraphEntity,
    SolusEntry,
    SolusEntryKind,
    SolusSection,
    utcnow,
)
from solus_api.services.artifacts import CAPTURE_TOOL, create_artifact, fetch_artifact_bytes
from solus_api.services.solus_config import add_artifact_entry
from solus_api.services.solus_graph import lock_project
from solus_api.storage import ArtifactStore

RUN_KIND = "bench_run"
logger = logging.getLogger(__name__)


async def record(
    session: AsyncSession, project_id: UUID, run_id: UUID, *, lock: bool = False
) -> GraphEntity:
    query = select(GraphEntity).where(
        GraphEntity.project_id == project_id,
        GraphEntity.id == run_id,
        GraphEntity.kind == RUN_KIND,
        GraphEntity.origin == "system",
        GraphEntity.deleted_at.is_(None),
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    entity = await session.scalar(query)
    # SOLUSDEV-326: a run of hardware another member keeps out of the graph is unknown here.
    if entity is None or current_scope(project_id).hides(entity.attrs):
        raise APIError(404, "not_found", "Run not found")
    return entity


class RunRead(RunSummary):
    """A run as the routes and the retrieval tool read it: its summary, whether it is its
    robot's baseline and whether it is pinned. The flags are the record's own attrs
    (`POST …/baseline`, `POST …/pin`), never part of a saved summary (`save` and `new_record`
    leave them out)."""

    baseline: bool = False
    pinned: bool = False


#: The read-side flags a saved summary never carries.
FLAGS: set[str] = {"baseline", "pinned"}


def summary(entity: GraphEntity) -> RunRead:
    return RunRead.model_validate(
        {
            **entity.attrs["summary"],
            "baseline": entity.attrs.get("baseline") is True,
            "pinned": entity.attrs.get("pinned") is True,
        }
    )


async def baseline_for(session: AsyncSession, project_id: UUID, robot_id: UUID) -> RunRead | None:
    """The robot's baseline run (`POST …/baseline` keeps one per robot): the marked live record of
    THIS project whose summary names the robot — the newest, should two ever be marked. None
    without one. The window evaluator loads its manifest for the learned bounds (SOLUSDEV-321
    P2-T3, M56)."""
    entity = await session.scalar(
        select(GraphEntity)
        .where(
            GraphEntity.project_id == project_id,
            GraphEntity.kind == RUN_KIND,
            GraphEntity.origin == "system",
            GraphEntity.deleted_at.is_(None),
            GraphEntity.attrs["baseline"].astext == "true",
            GraphEntity.attrs["summary"]["robot_id"].astext == str(robot_id),
        )
        .order_by(GraphEntity.updated_at.desc())
        .limit(1)
    )
    return summary(entity) if entity is not None else None


async def save(
    session: AsyncSession,
    store: ArtifactStore,
    entity: GraphEntity,
    info: RunSummary,
    manifest: RunManifest,
    user_id: UUID,
    *,
    final: bool,
) -> None:
    if manifest.sensors:
        ids = {sensor.artifact_id for sensor in manifest.sensors}
        sensors = list(
            await session.scalars(
                select(Artifact)
                .where(
                    Artifact.id.in_(ids),
                    Artifact.project_id == entity.project_id,
                    Artifact.deleted_at.is_(None),
                )
                .with_for_update()
            )
        )
        if {sensor.id for sensor in sensors} != ids:
            raise APIError(404, "not_found", "Sensor artifact not found")
        for sensor in sensors:
            sensor.retained = True
    data = await asyncio.to_thread(encode_manifest, manifest)
    artifact = await create_artifact(
        session,
        store,
        project_id=entity.project_id,
        created_by=user_id,
        data=data,
        media_type="application/vnd.solus.bench-run+json",
        source_tool=CAPTURE_TOOL,
        tool_call_id=None,
    )
    # Interrupted runs must survive the transient-artifact TTL as well.
    artifact.retained = True
    old_id = entity.attrs.get("checkpoint_id")
    info.packet_count = len(manifest.packets)
    # SOLUSDEV-326 (docs/api/hardware.md §1a): a run and its filing are seen by whoever sees its
    # robot. Its keys are read under the locks Add/Remove from graph flips a robot's runs under:
    # the project's for a final save, the record's own for a checkpoint.
    if final:
        await lock_project(session, entity.project_id)
    flags = flags_of(
        await session.scalar(
            select(GraphEntity.attrs).where(
                GraphEntity.id == info.robot_id, GraphEntity.project_id == entity.project_id
            )
        )
        or {}
    )
    if final:
        await add_artifact_entry(
            session,
            entity.project_id,
            SolusSection.DOCUMENTATION,
            subsection="guides",
            artifact_id=artifact.id,
            name=f"{info.name}.bench-run.json",
            created_by=user_id,
            attrs=flags,
        )
        info.artifact_id = artifact.id
    entity.attrs = {
        **flags,
        "summary": info.model_dump(mode="json", exclude=FLAGS),
        "checkpoint_id": str(artifact.id),
        "created_by": str(user_id),
        # SOLUSDEV-322 P5-T4: what retention (P7-T3) reads without loading the manifest.
        **(
            {
                "sim": manifest.sim.model_dump(mode="json") if manifest.sim else None,
                "findings_linked": bool(manifest.findings),
            }
            if final
            else {}
        ),
    }
    if old_id:
        old = await session.scalar(
            select(Artifact).where(
                Artifact.id == UUID(old_id), Artifact.project_id == entity.project_id
            )
        )
        if old is not None:
            old.retained = False
            old.deleted_at = utcnow()
    await session.commit()
    logger.info(
        "run persisted project=%s run=%s status=%s packets=%s",
        entity.project_id,
        entity.id,
        info.status,
        info.packet_count,
    )
    if old_id:
        # DB now points at the new durable bytes. Cleanup failure must not
        # unwind a committed checkpoint or accidentally repeat an action.
        try:
            await store.delete(old_id)
        except Exception:
            logger.warning("old run checkpoint cleanup failed: run=%s", entity.id)


async def load(
    session: AsyncSession,
    store: ArtifactStore,
    entity: GraphEntity,
    user_id: UUID,
    ttl_seconds: int,
) -> RunManifest:
    checkpoint = entity.attrs.get("checkpoint_id")
    if not checkpoint:
        raise APIError(
            409, "checkpoint_unavailable", "No persisted capture checkpoint is available"
        )
    _, data = await fetch_artifact_bytes(
        session,
        store,
        project_id=entity.project_id,
        artifact_id=UUID(checkpoint),
        requester_id=user_id,
        ttl_seconds=ttl_seconds,
        max_bytes=8 * 1024 * 1024,
    )
    return await asyncio.to_thread(parse_manifest, data)


async def robot_runs(session: AsyncSession, project_id: UUID, robot_id: UUID) -> list[GraphEntity]:
    """The robot's run records and every `.solus` document filed from a manifest they name (the
    checkpoint or the saved one: the artifacts `owner_attrs` stamps a filing from): what
    Add/Remove from graph moves with the robot (SOLUSDEV-326). A record is read under its row
    lock, since a checkpoint rewrites it whole."""
    runs = list(
        await session.scalars(
            select(GraphEntity)
            .where(
                GraphEntity.project_id == project_id,
                GraphEntity.kind == RUN_KIND,
                GraphEntity.origin == "system",
                GraphEntity.deleted_at.is_(None),
                GraphEntity.attrs["summary"]["robot_id"].astext == str(robot_id),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    filed = [
        artifact
        for run in runs
        for artifact in (run.attrs.get("checkpoint_id"), run.attrs["summary"].get("artifact_id"))
    ]
    documents = await session.scalars(
        select(GraphEntity)
        .join(SolusEntry, SolusEntry.entity_id == GraphEntity.id)
        .where(
            SolusEntry.project_id == project_id,
            SolusEntry.kind == SolusEntryKind.ARTIFACT,
            SolusEntry.artifact_id.in_([UUID(artifact) for artifact in filed if artifact]),
            SolusEntry.deleted_at.is_(None),
            GraphEntity.project_id == project_id,
            GraphEntity.deleted_at.is_(None),
        )
        .execution_options(populate_existing=True)
    )
    return [*runs, *documents]


def new_record(project_id: UUID, info: RunSummary, user_id: UUID) -> GraphEntity:
    return GraphEntity(
        id=info.id,
        project_id=project_id,
        kind=RUN_KIND,
        domain=Domain.PROJECT,
        origin="system",
        name=info.name,
        attrs={
            "summary": info.model_dump(mode="json", exclude=FLAGS),
            "created_by": str(user_id),
        },
    )


def detail(info: RunSummary, manifest: RunManifest) -> dict[str, Any]:
    return {"summary": info.model_dump(mode="json"), "manifest": manifest.model_dump(mode="json")}
