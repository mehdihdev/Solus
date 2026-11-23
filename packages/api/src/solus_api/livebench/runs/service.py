"""Run start and stop, moved out of the routes so a hardware routine files its Run the same way
a person's Start/Stop does: same locks, same limits, same errors (SOLUSDEV-326 P8)."""

import asyncio
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.livebench.runs import store
from solus_api.livebench.runs.capture import Capture, RunCaptureManager
from solus_api.livebench.runs.models import RoutineRecord, RunSummary, encode_manifest
from solus_api.livebench.runs.snapshot import snapshot
from solus_api.livebench.sessions import SessionManager, SessionNotFoundError
from solus_api.models import GraphEntity, utcnow
from solus_api.services.solus_graph import lock_project
from solus_api.storage import ArtifactStore

MAX_PROJECT_RUNS = 4
MAX_APP_RUNS = 64


async def start_run(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    robot_id: uuid.UUID,
    session_id: uuid.UUID,
    name: str,
    bench_sessions: SessionManager,
    captures: RunCaptureManager,
    artifacts: ArtifactStore,
    routine: RoutineRecord | None = None,
) -> RunSummary:
    await lock_project(session, project_id)
    active = list(
        await session.scalars(
            select(GraphEntity).where(
                GraphEntity.project_id == project_id,
                GraphEntity.kind == store.RUN_KIND,
                GraphEntity.deleted_at.is_(None),
                GraphEntity.attrs["summary"]["status"].astext == "running",
            )
        )
    )
    actual = [row for row in active if captures.contains(row.id)]
    if len(actual) >= MAX_PROJECT_RUNS or len(captures.active) >= MAX_APP_RUNS:
        raise APIError(409, "run_limit", "Stop an active run before starting another")
    try:
        bench = bench_sessions.get(project_id, session_id)
    except SessionNotFoundError:
        raise APIError(404, "not_found", "Session not found") from None
    if bench.status != "active":
        raise APIError(409, "session_inactive", "Run capture requires an active session")
    manifest = await snapshot(session, project_id, robot_id, bench)
    manifest.routine = routine
    data = await asyncio.to_thread(encode_manifest, manifest)
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=robot_id,
        session_id=session_id,
        name=name,
        origin="live",
        status="running",
        started_at=manifest.started_at,
    )
    entity = store.new_record(project_id, info, user_id)
    session.add(entity)
    await session.flush()
    await store.save(session, artifacts, entity, info, manifest, user_id, final=False)
    captures.add(Capture(project_id, user_id, info, manifest, len(data)))
    return info


async def stop_run(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    captures: RunCaptureManager,
    artifacts: ArtifactStore,
    ttl: int,
    user_id: uuid.UUID,
    end_reason: str | None = None,
) -> RunSummary:
    entity = await store.record(session, project_id, run_id)
    capture = captures.active.get(run_id)
    if capture is not None and end_reason and capture.manifest.routine:
        async with capture.lock:
            capture.manifest.routine = capture.manifest.routine.model_copy(
                update={"end_reason": end_reason}
            )
    info = await captures.stop(run_id)
    if info is not None:
        return info
    info = store.summary(entity)
    if info.status != "running":
        return info
    # The project lock before the record's: the order Add/Remove from graph takes them.
    await lock_project(session, project_id)
    entity = await store.record(session, project_id, run_id, lock=True)
    info = store.summary(entity)
    if info.status == "running":
        info.status = "interrupted"
        info.ended_at = utcnow()
        manifest = await store.load(session, artifacts, entity, user_id, ttl)
        if end_reason and manifest.routine:
            manifest.routine = manifest.routine.model_copy(update={"end_reason": end_reason})
        await store.save(session, artifacts, entity, info, manifest, user_id, final=True)
    return info
