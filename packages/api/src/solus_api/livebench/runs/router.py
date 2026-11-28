"""Member-only recording routes. Capture never starts a device or commands motion.

SOLUSDEV-330 P1: starting, stopping and comparing run in `run_recording_service` and
`run_compare_service`, which SOL's `bench.*` tools call too; the routes build the bench's deps
and the actor, call, commit and answer (docs/api/bench-runs.md).
"""

import asyncio
import logging
import uuid
from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field, ValidationError, model_validator
from sqlalchemy import Text, cast, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.core.responses import envelope
from solus_api.deps import (
    ProjectContext,
    ProjectCtx,
    SessionDep,
    require_role,
    require_verified,
)
from solus_api.graph.live import graph_changed_frame
from solus_api.graph.read_scope import current_scope, system_view
from solus_api.livebench.bench_subject_types import BenchActor, BenchDeps
from solus_api.livebench.bench_subjects import bench_deps_of
from solus_api.livebench.robot_link.pull_filing import robot_seen
from solus_api.livebench.runs import analysis, store
from solus_api.livebench.runs.baseline_setting import BaselinePlan, apply_baseline, plan_baseline
from solus_api.livebench.runs.capture import RunCaptureManager
from solus_api.livebench.runs.models import (
    MAX_BYTES,
    MAX_RUN_SESSIONS,
    RunManifest,
    RunSummary,
    StrictModel,
    parse_manifest,
)
from solus_api.livebench.runs.run_compare_service import compare_run_pair
from solus_api.livebench.runs.run_recording_service import start_recording, stop_recording
from solus_api.livebench.runs.run_signal_reader import RecordedRunReader, segment_fetcher
from solus_api.livebench.runs.run_visibility import (
    load_visible,
    load_visible_runs,
    recording_seen,
    summary_without_hidden,
    visible_summary,
)
from solus_api.livebench.runs.snapshot import portable_manifest, validate_references
from solus_api.livebench.runs.write_up import (
    WriteUpWriter,
    refuse_not_a_session,
    stored_recording,
    stored_write_up,
    viewer_write_up,
    write_up_kept,
)
from solus_api.models import GraphEntity, Role, utcnow
from solus_api.services.artifacts import fetch_artifact_bytes, get_artifact_metadata
from solus_api.services.physical_robots import GraphChangeCounts
from solus_api.services.solus_graph import lock_project

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/bench/runs", dependencies=[Depends(require_verified)]
)
Name = Annotated[str, Field(min_length=1, max_length=120)]
SessionIds = Annotated[list[uuid.UUID], Field(min_length=1, max_length=MAX_RUN_SESSIONS)]
logger = logging.getLogger("solus.livebench.runs.router")


class StartIn(StrictModel):
    """One capture over the named active sessions (SOLUSDEV-330 P1): `session_ids`, or the one
    `session_id` of an older client, never both. `robot_id` is optional: the sessions say what
    the run is of, and a `robot_id` that is not their root is refused."""

    session_ids: SessionIds | None = None
    session_id: uuid.UUID | None = None
    name: Name
    robot_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _sessions_named_one_way(self) -> Self:
        if (self.session_ids is None) == (self.session_id is None):
            raise ValueError("send exactly one of session_ids and session_id")
        return self

    def sessions(self) -> list[uuid.UUID]:
        """The sessions the body names, whichever way it named them."""
        if self.session_ids is not None:
            return list(self.session_ids)
        return [self.session_id] if self.session_id is not None else []


class ImportIn(StrictModel):
    robot_id: uuid.UUID
    artifact_id: uuid.UUID
    name: Name
    origin: Literal["recorded", "synthetic"]


class CompareIn(StrictModel):
    baseline_id: uuid.UUID
    candidate_id: uuid.UUID
    #: A trajectory simulation of the routine (R117): the twin's run built from it, on the
    #: candidate's parts, stands in for the baseline run.
    sim_result_id: uuid.UUID | None = None


def manager(request: Request) -> RunCaptureManager:
    state = request.app.state
    existing: RunCaptureManager | None = getattr(state, "bench_runs", None)
    if existing is None:
        settings = getattr(state, "settings", None)
        existing = RunCaptureManager(
            state.sessionmaker,
            state.artifact_store,
            state.bench_sessions,
            spool_dir=getattr(settings, "bench_recording_spool_dir", None),
            data_root=getattr(settings, "bench_data_root", None),
        )
        writer: WriteUpWriter | None = getattr(state, "write_ups", None)
        if writer is not None:  # P4-17: a stopped recorded session is written up
            existing.on_stopped = writer.schedule
        state.bench_runs = existing
        state.telemetry_plumbing.capture_sink = existing.ingest
    return existing


def _recording(request: Request, ctx: ProjectContext) -> tuple[BenchDeps, BenchActor]:
    """What the recording service takes from a request: the bench's deps, read once the capture
    manager exists, and who acts."""
    manager(request)
    actor = BenchActor(project_id=ctx.project.id, team_id=ctx.team.id, user=ctx.user, via="bench")
    return bench_deps_of(request.app.state), actor


@router.post("", status_code=201)
async def start_run(
    ctx: ProjectCtx, session: SessionDep, body: StartIn, request: Request
) -> dict[str, Any]:
    require_role(ctx, Role.MEMBER)
    deps, actor = _recording(request, ctx)
    info = await start_recording(
        deps, session, actor, body.sessions(), body.name, robot_id=body.robot_id
    )
    return envelope(info.model_dump(mode="json"))


@router.post("/import", status_code=201)
async def import_run(
    ctx: ProjectCtx, session: SessionDep, body: ImportIn, request: Request
) -> dict[str, Any]:
    require_role(ctx, Role.MEMBER)
    settings = request.app.state.settings
    _, data = await fetch_artifact_bytes(
        session,
        request.app.state.artifact_store,
        project_id=ctx.project.id,
        artifact_id=body.artifact_id,
        requester_id=ctx.user.id,
        ttl_seconds=settings.artifact_ttl_seconds,
        max_bytes=MAX_BYTES,
    )
    try:
        manifest = await asyncio.to_thread(parse_manifest, data)
        manifest = await asyncio.to_thread(portable_manifest, manifest)
    except (ValueError, ValidationError):
        raise APIError(
            422, "invalid_run", "Run manifest is invalid or exceeds its bounds"
        ) from None
    if manifest.robot_id is None:  # a part's or some parts' run: imports need a robot until P6
        raise APIError(422, "validation_error", "An imported run names the robot it was run on")
    if manifest.robot_id != body.robot_id:
        raise APIError(404, "not_found", "Recording does not match this robot")
    await validate_references(session, ctx.project.id, manifest)
    # review S4.5: the project's lock (which the final save takes anyway) before the checks, so
    # two imports naming one sensor run one after the other and the second sees it listed
    await lock_project(session, ctx.project.id)
    # P4-20: a sensor file is the importer's own upload that no run lists (a listed or marked
    # one is already unknown here), refused as unknown before anything is saved
    for sensor in manifest.sensors:
        held = await get_artifact_metadata(
            session,
            project_id=ctx.project.id,
            artifact_id=sensor.artifact_id,
            requester_id=ctx.user.id,
            requester_has_project_access=True,
            ttl_seconds=settings.artifact_ttl_seconds,
        )
        if held.created_by != ctx.user.id:
            raise APIError(404, "not_found", "Artifact not found")
    named = cast(sorted({str(sensor.artifact_id) for sensor in manifest.sensors}), ARRAY(Text))
    listing = select(GraphEntity.id).where(
        GraphEntity.project_id == ctx.project.id,
        GraphEntity.kind == store.RUN_KIND,
        GraphEntity.deleted_at.is_(None),
        GraphEntity.attrs[store.SENSOR_IDS].has_any(named),
    )
    if manifest.sensors and await session.scalar(listing.limit(1)) is not None:
        raise APIError(404, "not_found", "Artifact not found")
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=body.robot_id,
        name=body.name,
        origin=body.origin,
        status="completed",
        started_at=manifest.started_at,
        ended_at=utcnow(),
        packet_count=len(manifest.packets),
    )
    entity = store.new_record(ctx.project.id, info, ctx.user.id)
    session.add(entity)
    await session.flush()
    await store.save(
        session, request.app.state.artifact_store, entity, info, manifest, ctx.user.id, final=True
    )
    return envelope(info.model_dump(mode="json"))


@router.get("")
async def list_runs(
    ctx: ProjectCtx,
    session: SessionDep,
    request: Request,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: uuid.UUID | None = None,
    subject: uuid.UUID | None = None,
) -> dict[str, Any]:
    """One page of the runs the caller may see, newest first. `subject` (SOLUSDEV-330 P1) keeps
    the runs whose root or recorded parts include that id."""
    require_role(ctx, Role.MEMBER)
    rows, next_cursor = await store.list_records(
        session, ctx.project.id, ctx.user.id, subject=subject, limit=limit, cursor=cursor
    )
    captures = manager(request)
    # a run the caller may see can hold a part hidden from them: its id is never listed
    hidden = await current_scope(ctx.project.id).hidden_ids(session)
    summaries = []
    for row in rows:
        info = summary_without_hidden(store.summary(row), hidden)
        if captures.lost(row.id, info.status, row.updated_at):  # the heartbeat rule (T1.2)
            info.status = "interrupted"
        summaries.append(info.model_dump(mode="json"))
    return envelope({"runs": summaries, "next_cursor": next_cursor})


async def _visible_manifest(
    request: Request, session: AsyncSession, ctx: ProjectContext, entity: GraphEntity
) -> RunManifest:
    """The run's manifest as the caller may read it (`run_visibility.load_visible`): what every
    route that reads a manifest answers from."""
    return await load_visible(
        session,
        request.app.state.artifact_store,
        entity,
        ctx.user.id,
        request.app.state.settings.artifact_ttl_seconds,
    )


@router.post("/compare")
async def compare_runs(
    ctx: ProjectCtx, session: SessionDep, request: Request, body: CompareIn
) -> dict[str, Any]:
    require_role(ctx, Role.MEMBER)
    result = await compare_run_pair(
        session,
        request.app.state.artifact_store,
        manager(request),
        ctx.project.id,
        ctx.user.id,
        request.app.state.settings.artifact_ttl_seconds,
        body.baseline_id,
        body.candidate_id,
        body.sim_result_id,
    )
    return envelope(result)


@router.get("/{run_id}")
async def get_run(
    ctx: ProjectCtx, session: SessionDep, request: Request, run_id: uuid.UUID
) -> dict[str, Any]:
    require_role(ctx, Role.MEMBER)
    entity = await store.record(session, ctx.project.id, run_id)
    info = await visible_summary(session, entity)
    if manager(request).lost(run_id, info.status, entity.updated_at):  # the heartbeat rule
        info.status = "interrupted"
    state = request.app.state
    ttl = state.settings.artifact_ttl_seconds
    runs = await load_visible_runs(session, state.artifact_store, [entity], ctx.user.id, ttl)
    manifest = runs.manifests[0]
    shown = await viewer_write_up(session, entity, manifest, stored_write_up(entity))
    seen = recording_seen(stored_recording(entity), runs.video_whole[0])
    recording = await robot_seen(session, ctx.project.id, seen)  # decision 17: the robot's brain
    detail = store.detail(info, manifest, recording=recording, write_up=shown)
    calls = _model_calls(entity) if runs.video_whole[0].nothing_withheld else None
    return envelope({**detail, "model_calls": calls})  # only a reader of the whole run reads them


def _model_calls(entity: GraphEntity) -> dict[str, int]:
    """The record's `model_calls`: the known kinds, whole counts above 0 (`store._call_counts`)."""
    held = entity.attrs.get("model_calls")
    pairs = held.items() if isinstance(held, dict) else ()
    return {k: n for k, n in pairs if k in store.MODEL_CALL_KINDS and type(n) is int and n > 0}


def _lost_run(request: Request, entity: GraphEntity) -> bool:
    """A run its record says is running that no capture of this process holds and whose last
    checkpoint is stale (`RunCaptureManager.lost`): lost with a failed checkpoint or the
    process, `interrupted` in the detail."""
    captures = manager(request)
    return captures.lost(entity.id, store.summary(entity).status, entity.updated_at)


async def _close_lost(
    request: Request, session: AsyncSession, ctx: ProjectContext, entity: GraphEntity
) -> None:
    """Close a lost run (`_lost_run`) as a Stop closes it, `bench.run_stopped` and its one
    write-up included, and commit, before a route marks it or writes it up (review S5.1). A run
    a capture of this process holds is left to the route's own 409 `run_active`; one another
    process checkpointed within `LOST_AFTER_SECONDS` is 409 `run_active` here (T1.2), judged
    again under the row lock (U1.3: a checkpoint that landed since this read)."""
    if not _lost_run(request, entity):
        running = store.summary(entity).status == "running"
        if running and not manager(request).contains(entity.id):
            raise APIError(409, "run_active", "Stop the run first: it is still recording")
        return
    deps, actor = _recording(request, ctx)
    await stop_recording(deps, session, actor, run_id=entity.id, heartbeat=True)
    await session.commit()


@router.post("/{run_id}/stop")
async def stop_run(
    ctx: ProjectCtx, session: SessionDep, request: Request, run_id: uuid.UUID
) -> dict[str, Any]:
    require_role(ctx, Role.MEMBER)
    deps, actor = _recording(request, ctx)
    # first the routine that filed the run, before the caller's reach is checked (Stop always
    # lands): the arm holds and the routine's end files its reason (M2-01, amendment H1)
    info = await stop_recording(deps, session, actor, run_id=run_id)
    await session.commit()  # the `bench.run_stopped` event of the call that stopped it
    hidden = await current_scope(ctx.project.id).hidden_ids(session)
    return envelope(summary_without_hidden(info, hidden).model_dump(mode="json"))


async def _has_capture(
    session: AsyncSession, ctx: ProjectContext, entity: GraphEntity, ttl_seconds: int
) -> bool:
    """Whether the run's checkpoint is still there. The caller has read `entity` through
    `store.record`; the checkpoint is looked up in the system view, as `store.load` reads it,
    since the generic artifact rule withholds a manifest the run routes would only filter."""
    checkpoint = entity.attrs.get("checkpoint_id")
    if not checkpoint:
        return False
    try:
        with system_view():
            await get_artifact_metadata(
                session,
                project_id=ctx.project.id,
                artifact_id=uuid.UUID(checkpoint),
                requester_id=ctx.user.id,
                requester_has_project_access=True,
                ttl_seconds=ttl_seconds,
            )
    except APIError:
        return False
    return True


async def _baseline_plan(
    request: Request, session: AsyncSession, ctx: ProjectContext, run_id: uuid.UUID
) -> BaselinePlan:
    """What making the run the baseline writes, over every part of its subject, read as the
    caller. A run with no qualifying channel, or whose capture is gone, is still marked: its
    plan then writes no band. Every other refusal stands (a run or a part out of reach)."""
    ttl = request.app.state.settings.artifact_ttl_seconds
    artifacts = request.app.state.artifact_store
    try:
        return await plan_baseline(
            session,
            RecordedRunReader(
                segment_fetcher(
                    session,
                    artifacts,
                    await store.record(session, ctx.project.id, run_id),
                    user_id=ctx.user.id,
                    ttl_seconds=ttl,
                )
            ),
            artifacts,
            ctx.project.id,
            ctx.user.id,
            run_id,
            None,
            ttl_seconds=ttl,
        )
    except APIError as error:
        entity = await store.record(session, ctx.project.id, run_id)
        if error.code != "no_band" and await _has_capture(session, ctx, entity, ttl):
            raise
        logger.info(
            "baseline writes no band project=%s run=%s reason=%s",
            ctx.project.id,
            run_id,
            error.code,
        )
    info = store.summary(entity)
    key = entity.attrs.get("subject_key") or store.subject_key(store.run_subject(info))
    return BaselinePlan(run=info, subject_key=key, replaces=(), parts=())


async def _publish_parts_changed(request: Request, project_id: uuid.UUID, updated: int) -> None:
    """One `graph.changed` for the parts a baseline wrote, after the commit, when the API has a
    graph hub. A failed fan-out never undoes the change."""
    hub = getattr(request.app.state, "graph_hub", None)
    if hub is None or not updated:
        return
    frame = graph_changed_frame(
        project_id=project_id,
        source_id=None,
        sync_id=None,
        counts=GraphChangeCounts(entities_updated=updated),
        at=utcnow().isoformat(),
    )
    try:
        await hub.publish(project_id, frame)
    except Exception:  # noqa: BLE001 — the baseline is committed; fan-out never undoes it
        logger.exception("graph fan-out failed project=%s (the baseline stands)", project_id)


@router.post("/{run_id}/baseline")
async def mark_baseline(
    ctx: ProjectCtx, session: SessionDep, request: Request, run_id: uuid.UUID
) -> dict[str, Any]:
    """Make the run the baseline of its subject (SOLUSDEV-330 P1): its measured bands are
    written onto its parts and it is marked, the previous baseline of the same subject unmarked
    in the same commit. A run a capture still holds is refused, since its next checkpoint
    rewrites the whole record and the mark with it; a lost run is closed first (`_close_lost`)."""
    require_role(ctx, Role.MEMBER)
    await _close_lost(request, session, ctx, await store.record(session, ctx.project.id, run_id))
    plan = await _baseline_plan(request, session, ctx, run_id)
    written = await apply_baseline(session, ctx.project.id, ctx.user, ctx.team.id, plan)
    await session.commit()
    await _publish_parts_changed(request, ctx.project.id, written)
    entity = await store.record(session, ctx.project.id, run_id)  # read again: now the baseline
    return envelope((await visible_summary(session, entity)).model_dump(mode="json"))


@router.post("/{run_id}/pin")
async def pin_run(
    ctx: ProjectCtx, session: SessionDep, request: Request, run_id: uuid.UUID
) -> dict[str, Any]:
    """Keep the run (SOLUSDEV-322 P5-T4): `attrs.pinned` is what sim-run retention reads to
    leave a run alone. Idempotent; a run a capture still holds is refused, since its next
    checkpoint rewrites the whole record and the mark with it. A lost run (no capture holds it,
    `interrupted` in the detail) is closed first (`_close_lost`), then pinned."""
    require_role(ctx, Role.MEMBER)
    await _close_lost(request, session, ctx, await store.record(session, ctx.project.id, run_id))
    await lock_project(session, ctx.project.id)
    # the row lock too: narrate counts a model call under it alone, and this write keeps it
    entity = await store.record(session, ctx.project.id, run_id, lock=True)
    if store.summary(entity).status == "running" and manager(request).contains(run_id):
        raise APIError(409, "run_active", "Stop the run before pinning it")
    entity.attrs = {**entity.attrs, "pinned": True}
    await session.commit()
    logger.info("run pinned project=%s run=%s", ctx.project.id, run_id)
    return envelope((await visible_summary(session, entity)).model_dump(mode="json"))


@router.get("/{run_id}/findings")
async def get_findings(
    ctx: ProjectCtx, session: SessionDep, request: Request, run_id: uuid.UUID
) -> dict[str, Any]:
    require_role(ctx, Role.MEMBER)
    entity = await store.record(session, ctx.project.id, run_id)
    manifest = await _visible_manifest(request, session, ctx, entity)
    result = await asyncio.to_thread(analysis.findings, manifest)
    result["evidence_origin"] = store.summary(entity).origin
    return envelope(result)


@router.post("/{run_id}/narrate")
async def narrate_run(
    ctx: ProjectCtx, session: SessionDep, request: Request, run_id: uuid.UUID
) -> dict[str, Any]:
    """Write the session up again as the caller (P4 spec 1.10, "Regenerate"), metered on them:
    the recorder's write-up replaces the stored one, a teammate's is answered and never stored.
    A failed call answers the fixed lines and stores nothing. A lost run (its record `running`,
    no capture holding it, `interrupted` in the detail) is closed first as a Stop closes it, then
    written up as a stopped session. 409 `not_a_session` for a run that is not a recorded live
    session, 409 `run_active` for a run a capture holds, 409 `write_up_busy` while the caller
    already has one in flight for the run."""
    require_role(ctx, Role.MEMBER)
    writer: WriteUpWriter = request.app.state.write_ups
    entity = await store.record(session, ctx.project.id, run_id)
    refuse_not_a_session(entity)  # review S4.3: 409 `not_a_session` before any close or call
    recorder = entity.attrs.get(store.RECORDED_BY) == str(ctx.user.id)
    # review S4.8: a lost run is closed (`_close_lost`), then written up as a stopped session;
    # its recorder's write is the stop's own (stored as a stop stores it, the stop's scheduled
    # write skipped)
    regenerated = not (_lost_run(request, entity) and recorder)
    with writer.regenerating(ctx.user.id, run_id, stop_write=not regenerated):
        await _close_lost(request, session, ctx, entity)
        written = await writer.write(
            session, ctx.project.id, run_id, ctx.user, store_it=recorder, regenerated=regenerated
        )
    entity = await store.record(session, ctx.project.id, run_id)
    manifest = await _visible_manifest(request, session, ctx, entity)
    shown = await viewer_write_up(session, entity, manifest, written)
    stored = write_up_kept(written, store_it=recorder, regenerated=regenerated)
    return envelope({"write_up": shown, "stored": stored})
