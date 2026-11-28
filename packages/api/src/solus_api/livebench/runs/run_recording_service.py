"""SOLUSDEV-330 P1-12: the one service that starts and stops a recording
(docs/api/bench-runs.md, "Recording" and "Model calls on a run").

`POST /bench/runs`, `POST /bench/runs/{id}/stop` and SOL's `bench.record` all go through it, so
a recording starts, is refused and is saved the same way whoever asked.

`start_recording` only sequences its parts:

- `_capture_limits`: the project's run cap.
- `_recordable_sessions`: every named session exists, is the caller's to see, is active and is
  in no running run.
- `_run_subject`: what the run is of (a robot, a lone part, some parts) and the manifest it
  starts from, whose `subject` the summary copies, so both state one subject.
- `_recorded_roots` and `_raw_opener`: who may see the run, the most restrictive of everything
  it records (docs/api/bench-runs.md, "Per viewer"). The record also states its recorder and
  whether a real session is recorded: a real session's unresolved devices stay their owner's.

Order of refusals: the count of sessions, the run cap, the sessions, the subject. Nothing is
recorded before a refusal.

Every graph read is the caller's: `current_scope` is whatever the route or the tool bound, and
nothing bound hides nothing, so a tool binds its member's scope first. Who sees a session takes
its viewer as an argument (`session_hidden`). A start commits the run's record with its data
event (a capture's checkpoints read the record from their own sessions); a stop leaves the
commit of what it added to the caller.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Final, Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.livebench.bench_subject_types import BenchActor, BenchDeps
from solus_api.livebench.bench_subjects import (
    _hardware_of,
    recording_of,
    recording_shown_to,
    session_hidden,
)
from solus_api.livebench.runs import recording_writer, store
from solus_api.livebench.runs.capture import RUN_STOPPED, Capture, RunCaptureManager
from solus_api.livebench.runs.models import (
    MAX_RUN_SESSIONS,
    RoutineRecord,
    RunManifest,
    RunSubject,
    RunSummary,
    SensorReference,
    SimRunInfo,
    SubjectSource,
    encode_manifest,
)
from solus_api.livebench.runs.recording_types import (
    PROJECT_RECORDING_CAP,
    OverviewOnlyReason,
    RecordingMode,
    RunRecording,
)
from solus_api.livebench.runs.routine_stop import stop_routines_of
from solus_api.livebench.runs.run_recorder import RECORDING_CAP_REACHED, recording_bytes_used
from solus_api.livebench.runs.run_revisions import record_revisions
from solus_api.livebench.runs.snapshot import _session_root, snapshot_subject, subject_of_sessions
from solus_api.livebench.runs.video_device_totals import lost_device_stops
from solus_api.livebench.runs.write_up import stored_recording
from solus_api.livebench.sessions import BenchSessionOut, SessionManager, SessionNotFoundError
from solus_api.models import GraphEntity, utcnow
from solus_api.services.events import emit_event
from solus_api.services.solus_graph import lock_project
from solus_api.storage import ArtifactStore

logger = logging.getLogger(__name__)

#: A project captures at most this many runs at once; one API process this many in all.
MAX_ACTIVE_RUNS: Final = 4
MAX_CAPTURES: Final = 64
RUN_STARTED_EVENT: Final = "bench.run_started"
RECORDER_ABSENT: Final = "Recording is not available on this server"
SESSION_NOT_FOUND: Final = "Session not found"
RUN_NOT_FOUND: Final = "Run not found"
SESSION_COUNT: Final = f"Name 1 to {MAX_RUN_SESSIONS} sessions to record."
SUBJECT_MISMATCH: Final = "The robot named is not what these sessions are of."
ALREADY_RECORDING: Final = "A session is already being recorded. Stop that recording first."
RUN_ACTIVE: Final = "Stop the run first: it is still recording"
RecordingOrigin = Literal["live", "sim"]


def _capture_manager(deps: BenchDeps) -> RunCaptureManager:
    """The capture manager; `503 source_unavailable` on an API that has none."""
    if deps.captures is None:
        raise APIError(503, "source_unavailable", RECORDER_ABSENT)
    return deps.captures


def _artifact_store(deps: BenchDeps) -> ArtifactStore:
    """The artifact store a run's checkpoints go to; `503 source_unavailable` without one."""
    if deps.artifacts is None:
        raise APIError(503, "source_unavailable", RECORDER_ABSENT)
    return deps.artifacts


def _run_read(info: RunSummary, entity: GraphEntity) -> store.RunRead:
    """A summary as every run read answers it: with the record's own `baseline`, `pinned` and
    `recording_mode` (P4: the start answer says an overview-only Record)."""
    return store.RunRead.model_validate(
        {
            **info.model_dump(exclude=store.FLAGS),
            "baseline": entity.attrs.get("baseline") is True,
            "pinned": entity.attrs.get("pinned") is True,
            "recording_mode": store.recording_mode_of(entity),
        }
    )


async def _recording_mode(
    db: AsyncSession, actor: BenchActor, run_id: UUID, spool_dir: Path
) -> tuple[RecordingMode, OverviewOnlyReason | None]:
    """How a Record records (decision 21, K5): overview-only once the project's live run records
    hold `PROJECT_RECORDING_CAP` bytes of segments, said with `bench.recording_cap_reached` in
    the start's commit, or when the spool is refused (P4-SEC1, claimed before the start save so
    the answer and the record say so; reason `spool_unavailable`, T1.6); else full."""
    used = await recording_bytes_used(db, actor.project_id)
    if used < PROJECT_RECORDING_CAP:
        try:
            await asyncio.to_thread(recording_writer.claim_spool, spool_dir)
        except OSError as exc:
            logger.error("run spool unavailable: run=%s error=%s", run_id, type(exc).__name__)
            return "overview_only", "spool_unavailable"
        return "full", None
    reached = {"run_id": str(run_id), "cap": "project", "bytes": used}
    _emit_run(db, actor, RECORDING_CAP_REACHED, reached)
    logger.warning("recording overview only: project=%s run=%s", actor.project_id, run_id)
    return "overview_only", "project_cap"


async def _sweep_leftovers(db: AsyncSession, captures: RunCaptureManager) -> None:
    """At this process's first Record, delete a crash's spool files (6.B15): never those of a
    run any process may still record (its record says `running` and it is not lost by the
    heartbeat rule, `RunCaptureManager.lost`; processes of one user share the default spool),
    and the sweep keeps every file written within a segment's age too."""
    if captures.swept:
        return
    captures.swept = True
    running = await db.execute(
        select(GraphEntity.id, GraphEntity.updated_at).where(
            GraphEntity.kind == store.RUN_KIND,
            GraphEntity.deleted_at.is_(None),
            GraphEntity.attrs["summary"]["status"].astext == "running",
        )
    )
    live = [run_id for run_id, at in running if not captures.lost(run_id, "running", at)]
    keep = {*live, *captures.active}
    await asyncio.to_thread(recording_writer.sweep_spool, captures.spool_dir, keep)


def _emit_run(
    db: AsyncSession, actor: BenchActor, event_type: str, payload: dict[str, Any]
) -> None:
    """One data event for a recording that started or stopped: identifiers only."""
    emit_event(
        db,
        user=actor.user,
        event_type=event_type,
        team_id=actor.team_id,
        project_id=actor.project_id,
        payload=payload,
    )


def _known[Held](
    read: Callable[[UUID, UUID], Held], project_id: UUID, session_id: UUID, absent: Held
) -> Held:
    """What the session manager holds for one session, `absent` for a session it does not
    know. A session the caller just read is always known to a real manager, so `absent` is
    what a session nobody owns, with no part rooted and no model call counted, reads as."""
    try:
        return read(project_id, session_id)
    except SessionNotFoundError:
        return absent


def _named_sessions(session_ids: Sequence[UUID]) -> list[UUID]:
    """The sessions named, each once, in the order given; `422` for none or more than four."""
    named = list(dict.fromkeys(session_ids))
    if not 0 < len(named) <= MAX_RUN_SESSIONS:
        raise APIError(422, "validation_error", SESSION_COUNT)
    return named


async def _capture_limits(db: AsyncSession, deps: BenchDeps, project_id: UUID) -> None:
    """`409 run_limit` once the project captures `MAX_ACTIVE_RUNS` runs, or this process
    `MAX_CAPTURES`. A record that says `running` with no capture behind it (the API restarted)
    holds no slot. The caller holds the project lock."""
    captures = _capture_manager(deps)
    running = await db.scalars(
        select(GraphEntity.id).where(
            GraphEntity.project_id == project_id,
            GraphEntity.kind == store.RUN_KIND,
            GraphEntity.deleted_at.is_(None),
            GraphEntity.attrs["summary"]["status"].astext == "running",
        )
    )
    capturing = [run_id for run_id in running if captures.contains(run_id)]
    if len(capturing) >= MAX_ACTIVE_RUNS or len(captures.active) >= MAX_CAPTURES:
        raise APIError(409, "run_limit", "Stop an active run before starting another")


async def _visible_bench(
    deps: BenchDeps, db: AsyncSession, actor: BenchActor, session_id: UUID
) -> BenchSessionOut:
    """One session of `actor`'s project that `actor` may see; `404` for an unknown one and for
    one hidden from them, which are the same answer."""
    try:
        bench = deps.manager.get(actor.project_id, session_id)
    except SessionNotFoundError:
        raise APIError(404, "not_found", SESSION_NOT_FOUND) from None
    owner = _known(deps.manager.owner_of, actor.project_id, session_id, None)
    if await session_hidden(db, actor.project_id, actor.user.id, bench, owner):
        raise APIError(404, "not_found", SESSION_NOT_FOUND)
    return bench


async def _recordable_sessions(
    deps: BenchDeps, db: AsyncSession, actor: BenchActor, session_ids: Sequence[UUID]
) -> list[BenchSessionOut]:
    """The sessions a run records, in the order named. Each exists and is the caller's to see
    (`404`), is active (`409 session_inactive`) and is in no running run (`409
    already_recording`). The refusal names each such run the caller may read: a run hidden
    from them still refuses the start, and is not named."""
    benches = [await _visible_bench(deps, db, actor, session_id) for session_id in session_ids]
    if any(bench.status != "active" for bench in benches):
        raise APIError(409, "session_inactive", "Run capture requires an active session")
    if any(recording_of(deps.captures, bench.id) is not None for bench in benches):
        project_id, viewer_id = actor.project_id, actor.user.id
        shown = [
            await recording_shown_to(db, deps.captures, project_id, viewer_id, bench.id)
            for bench in benches
        ]
        runs = dict.fromkeys(str(found.run_id) for found in shown if found is not None)
        details = [{"run_id": run_id} for run_id in runs]
        raise APIError(409, "already_recording", ALREADY_RECORDING, details=details)
    return benches


def _subject_named(benches: Sequence[BenchSessionOut], robot_id: UUID | None) -> RunSubject:
    """What a run of these sessions is of. With no `robot_id` the sessions say
    (`subject_of_sessions`; `409 nothing_to_record` when nothing resolved). A `robot_id` must be
    the root of every session that states one (`422 subject_mismatch`): the sessions' own
    subject stands when it has that root, and sessions that state no root are recorded as that
    robot, which the snapshot's identity check then holds them to."""
    if robot_id is None:
        return subject_of_sessions(benches)
    stated = {root for bench in benches if (root := _session_root(bench)) is not None}
    if stated - {robot_id}:
        raise APIError(422, "subject_mismatch", SUBJECT_MISMATCH)
    try:
        subject = subject_of_sessions(benches)
    except APIError as error:
        if error.code != "nothing_to_record":
            raise
    else:
        if subject.root_id == robot_id:
            return subject
    source: SubjectSource = "sim_session" if any(b.mode == "sim" for b in benches) else "live"
    return RunSubject(kind="robot", root_id=robot_id, source=source)


async def _run_subject(
    db: AsyncSession, actor: BenchActor, benches: Sequence[BenchSessionOut], robot_id: UUID | None
) -> RunManifest:
    """The manifest the run starts from, read as the caller: its `subject` is what the run is
    of (`_subject_named`) and lists exactly the manifest's parts (`snapshot_subject`)."""
    subject = _subject_named(benches, robot_id)
    return await snapshot_subject(db, actor.project_id, subject, benches)


def _recorded_roots(
    manager: SessionManager, project_id: UUID, benches: Sequence[BenchSessionOut], of: RunSubject
) -> list[UUID]:
    """The roots of everything a run records, as its sessions say at the start. For a rootless
    run, the root of each subject part (its robot, else the part itself; a part no session
    rooted is its own root). For every run, each session's stated root, also of a session that
    has resolved nothing yet, and the root of every part a session resolved. So the run is
    never without the visibility of what it records; the record puts a subject's root first."""
    stated = [root for bench in benches if (root := _session_root(bench)) is not None]
    rooted: dict[UUID, UUID] = {}
    unrooted: dict[UUID, UUID] = {}
    for bench in benches:
        rooted.update(_known(manager.roots_of, project_id, bench.id, unrooted))
    own = [rooted.get(part, part) for part in of.part_ids] if of.root_id is None else []
    return list(dict.fromkeys([*own, *stated, *rooted.values()]))


def _raw_opener(
    manager: SessionManager, project_id: UUID, benches: Sequence[BenchSessionOut]
) -> UUID | None:
    """The member a run of these sessions is visible to alone: the opener of a raw device
    session (a real session that names no hardware yet is its opener's alone,
    `session_hidden`) recorded together with other sessions. Its packets are in the run, so
    the run takes its visibility, for good. None otherwise: a session recorded alone is
    recorded as a robot, which the snapshot's identity check holds it to."""
    if len(benches) < 2:
        return None
    for bench in benches:
        owner = _known(manager.owner_of, project_id, bench.id, None)
        if owner is not None and bench.mode == "real" and not _hardware_of(bench):
            return owner
    return None


def _calls_at_start(
    manager: SessionManager, project_id: UUID, session_ids: Sequence[UUID]
) -> dict[UUID, dict[str, int]]:
    """Each session's model calls per kind as the recording begins: what its final save
    subtracts. A session the manager does not know is left out, and counts nothing."""
    held = {
        session_id: _known(manager.model_calls, project_id, session_id, None)
        for session_id in session_ids
    }
    return {session_id: calls for session_id, calls in held.items() if calls is not None}


async def start_recording(
    deps: BenchDeps,
    db: AsyncSession,
    actor: BenchActor,
    session_ids: Sequence[UUID],
    name: str,
    *,
    robot_id: UUID | None = None,
    origin: RecordingOrigin = "live",
    sim: SimRunInfo | None = None,
    routine: RoutineRecord | None = None,
) -> store.RunRead:
    """Start one capture over the named active sessions of `actor`'s project (at most four) and
    answer its summary. No motion, and no session is started. Commits the run's record and its
    `bench.run_started` event. `routine`: the hardware routine the run is filed under (M2-01)."""
    captures, artifacts = _capture_manager(deps), _artifact_store(deps)
    named = _named_sessions(session_ids)
    await lock_project(db, actor.project_id)
    await _capture_limits(db, deps, actor.project_id)
    benches = await _recordable_sessions(deps, db, actor, named)
    if all(bench.mode == "sim" for bench in benches):
        origin = "sim"  # simulated data is never filed as a live run, whoever starts it
    manifest = await _run_subject(db, actor, benches, robot_id)
    revisions = await record_revisions(db, actor.project_id, manifest, benches)
    started_from = {"revisions": revisions, "sim": sim or manifest.sim, "routine": routine}
    manifest = manifest.model_copy(update=started_from)
    data = await asyncio.to_thread(encode_manifest, manifest)
    subject = store.run_subject(manifest)
    info = RunSummary(
        id=uuid.uuid4(),
        subject=subject.model_copy(),
        session_ids=named,
        name=name,
        origin=origin,
        status="running",
        started_at=manifest.started_at,
    )
    # the run takes the most restrictive visibility of everything it records (§1a)
    roots = _recorded_roots(deps.manager, actor.project_id, benches, subject)
    only_for = _raw_opener(deps.manager, actor.project_id, benches)
    # a real session's unresolved devices are their session owner's alone, in the run too
    real = any(bench.mode == "real" for bench in benches)
    entity = store.new_record(
        actor.project_id, info, actor.user.id, roots=roots, only_for=only_for, real=real
    )
    db.add(entity)
    await db.flush()
    sessions = [str(session_id) for session_id in named]
    started = {"run_id": str(info.id), "session_ids": sessions, "subject_kind": subject.kind}
    _emit_run(db, actor, RUN_STARTED_EVENT, started)
    await _sweep_leftovers(db, captures)
    mode, reason = await _recording_mode(db, actor, info.id, captures.spool_dir)
    recording = RunRecording(mode=mode, overview_only_reason=reason)
    await store.save(
        db, artifacts, entity, info, manifest, actor.user.id, final=False, recording=recording
    )
    at_start = _calls_at_start(deps.manager, actor.project_id, named)
    captures.add(
        Capture(
            actor.project_id,
            actor.user.id,
            info,
            manifest,
            len(data),
            calls_at_start=at_start,
            recording_mode=mode,
            overview_only_reason=reason,
        )
    )
    logger.info(
        "recording started project=%s run=%s subject=%s sessions=%s",
        actor.project_id,
        info.id,
        subject.kind,
        sessions,
    )
    return _run_read(info, entity)


def _stopped_recording(
    recording: RunRecording | None, started_at: datetime, sensors: Sequence[SensorReference] = ()
) -> RunRecording | None:
    """What a lost run's full rate says at its close (U1.6): one not yet stopped stopped at the
    `to_at` of its last filed segment (its start when none was), `interrupted`, so a window
    past it reads truncated. One already stopped (the session cap) keeps its stop; an
    overview-only one never had a full rate to stop. P5 (R5): its video, judged on its own
    fields, stops the same way at the newest `to_at` of the final manifest's camera rows; and
    each camera's share at its own rows' (P5b, `lost_device_stops`)."""
    if recording is None or recording.mode != "full":
        return recording
    stopped: dict[str, object] = {}
    if recording.stopped_at is None:
        at = recording.segments[-1].to_at if recording.segments else started_at
        stopped = {"stopped_at": at, "stop_reason": "interrupted"}
    if recording.sensor_bytes > 0 and recording.sensor_stopped_at is None:
        at = max(_camera_ends(sensors), default=started_at)
        stopped = {**stopped, "sensor_stopped_at": at, "sensor_stop_reason": "interrupted"}
    devices = lost_device_stops(recording.sensor_devices, sensors, started_at)
    if devices != recording.sensor_devices:
        stopped = {**stopped, "sensor_devices": devices}
    return recording.model_copy(update=stopped) if stopped else recording


def _camera_ends(sensors: Sequence[SensorReference]) -> list[datetime]:
    """The `to_at` of every camera row with a segment (P5's video)."""
    return [row.segment.to_at for row in sensors if row.kind == "camera" and row.segment]


def _newest_data_at(recording: RunRecording | None, manifest: RunManifest) -> datetime | None:
    """The newest time a lost run's record holds data for (V1.1): the latest of its last listed
    segment's `to_at`, its camera rows' `to_at` (P5), its overview rows' `last_at`, its sample's
    last packet and its findings' `last_seen` and occurrence `to_at` (X1.2: a stream gap runs
    past the last packet); None when it holds none. No heartbeat or other write moves it."""
    held = [row.last_at for row in manifest.overview]
    held += [packet.timestamp for packet in manifest.packets]
    held += _camera_ends(manifest.sensors)
    for finding in manifest.findings:
        held += [finding.last_seen, *(seen.to_at for seen in finding.occurrences)]
    if recording is not None and recording.segments:
        held.append(recording.segments[-1].to_at)
    return max(held, default=None)


async def _lost(
    deps: BenchDeps,
    db: AsyncSession,
    actor: BenchActor,
    entity: GraphEntity,
    *,
    heartbeat: bool = False,
    routine_end: str | None = None,
) -> store.RunRead:
    """A run no capture holds, as its record says it; one still `running` there (its capture
    was lost with the process) is closed as `interrupted` and filed from its last checkpoint,
    ending at its newest data (V1.1), with its routine's `routine_end` (M2-01). With `heartbeat`
    (a pin, a baseline, a regenerate) the rule is judged again on the locked row: a checkpoint
    that landed meanwhile is 409 `run_active` (U1.3)."""
    info = store.summary(entity)
    if info.status != "running":
        return info
    # The project lock before the record's: the order Add/Remove from graph takes them.
    await lock_project(db, actor.project_id)
    entity = await store.record(db, actor.project_id, entity.id, lock=True)
    info = store.summary(entity)
    if info.status != "running":
        return info
    captures = _capture_manager(deps)
    if heartbeat and not captures.lost(entity.id, info.status, entity.updated_at):
        raise APIError(409, "run_active", RUN_ACTIVE)
    info.status = "interrupted"
    artifacts, ttl = _artifact_store(deps), deps.settings.artifact_ttl_seconds
    manifest = _routine_ended(
        await store.load(db, artifacts, entity, actor.user.id, ttl), routine_end
    )
    # K6: the segments its `recording` attr lists stay and are the final manifest's, also one
    # uploaded after the last checkpoint (S1.4); the full rate says where it stopped (U1.6)
    recording = _stopped_recording(stored_recording(entity), info.started_at, manifest.sensors)
    if recording is not None:
        manifest = manifest.model_copy(update={"segments": list(recording.segments)})
    # V1.1: the run ended at its newest data (its last write when it holds none), at least its
    # start and at most now
    newest = _newest_data_at(recording, manifest) or entity.updated_at
    info.ended_at = max(info.started_at, min(newest, utcnow()))
    # T1.4: the `writing` stamp a Stop's final save stores, in the recorder's mode (not the
    # closer's: a teammate's pin closes the run too)
    write_up = await captures.writing(db, _recorder_of(entity), info)
    await store.save(
        db,
        artifacts,
        entity,
        info,
        manifest,
        actor.user.id,
        final=True,
        recording=recording,
        write_up=write_up,
    )
    _emit_run(db, actor, RUN_STOPPED, {"run_id": str(info.id), "status": info.status})
    # review S5.3: the close is committed, its event too, before the write-up's task can read it
    await db.commit()
    logger.info("lost capture closed project=%s run=%s", actor.project_id, entity.id)
    captures.notify_stopped(actor.project_id, info)
    return info


def _routine_ended(manifest: RunManifest, routine_end: str | None) -> RunManifest:
    """The manifest with its routine's `end_reason` (M2-01); a reason already filed stays."""
    if routine_end is None or manifest.routine is None or manifest.routine.end_reason:
        return manifest
    ended = manifest.routine.model_copy(update={"end_reason": routine_end})
    return manifest.model_copy(update={"routine": ended})


def _recorder_of(entity: GraphEntity) -> UUID | None:
    """The member who recorded the run, as its record states it; None when it states none."""
    held = entity.attrs.get(store.RECORDED_BY)
    try:
        return UUID(held) if isinstance(held, str) else None
    except ValueError:
        logger.warning("run recorder unreadable: run=%s", entity.id)
        return None


def _named_run(captures: RunCaptureManager, run_id: UUID | None, session_id: UUID | None) -> UUID:
    """The run a stop names: `run_id`, or the running run that names `session_id` (`404` when
    no running run does)."""
    if run_id is not None and session_id is None:
        return run_id
    if run_id is not None or session_id is None:
        raise ValueError("name exactly one of run_id and session_id")
    recording = recording_of(captures, session_id)
    if recording is None:
        raise APIError(404, "not_found", RUN_NOT_FOUND)
    return recording.run_id


async def stop_recording(
    deps: BenchDeps,
    db: AsyncSession,
    actor: BenchActor,
    *,
    run_id: UUID | None = None,
    session_id: UUID | None = None,
    heartbeat: bool = False,
    routine_end: str | None = None,
) -> store.RunRead:
    """Finish a run idempotently, file its retained manifest and answer its summary. The run is
    named by `run_id`, or by `session_id`: the running run that records that session. `404` for
    a run out of `actor`'s reach. `bench.run_stopped` is emitted by the call that stopped it;
    the caller commits (a lost run's close commits itself, before its write-up is scheduled).
    `heartbeat` is a lost-run close's (`_lost`, U1.3); an explicit Stop passes nothing.
    `routine_end` is a hardware routine's own end (`service.stop_run`, M2-01); every other stop
    first stops the routine that filed the run, before its reach is checked (amendment H1: Stop
    always lands), and the caller holds no project or record lock."""
    captures = _capture_manager(deps)
    target = _named_run(captures, run_id, session_id)
    if routine_end is None:
        await stop_routines_of(target, actor.project_id)
    entity = await store.record(db, actor.project_id, target)
    info = await captures.stop(entity.id)
    if info is None:
        return await _lost(deps, db, actor, entity, heartbeat=heartbeat, routine_end=routine_end)
    _emit_run(db, actor, RUN_STOPPED, {"run_id": str(info.id), "status": info.status})
    logger.info(
        "recording stopped project=%s run=%s status=%s", actor.project_id, info.id, info.status
    )
    return _run_read(info, entity)
