"""A thin layer over the recording service (`run_recording_service`), kept so onboarding's motion
tool (`hardware.run_routine`, SOLUSDEV-326 P8) has one stable seam (SOLUSDEV-330 M2-01).

A routine's Run is started and stopped by `start_recording` and `stop_recording`, as a person's
Record is: it carries its subject, its viewer scope (decision 17), its recording mode and its
`bench.run_started` / `bench.run_stopped` events, and the manifest holds the routine. Both calls
read as the routine's member, whichever request's context ends the routine (a teammate's Stop
ends it too, amendment H1). Neither commits what it adds: the tool does.

`stop_routines_of` (`routine_stop.py`) is re-exported for the tool's callers; the recording
service's own stop calls it, never `stop_run` (the routine's end calls that).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope, current_scope
from solus_api.livebench.bench_subject_types import BenchActor, BenchDeps
from solus_api.livebench.runs.capture import RunCaptureManager
from solus_api.livebench.runs.models import RoutineRecord, RunSummary
from solus_api.livebench.runs.routine_stop import stop_routines_of
from solus_api.livebench.runs.run_recording_service import (
    MAX_ACTIVE_RUNS,
    MAX_CAPTURES,
    start_recording,
    stop_recording,
)
from solus_api.livebench.sessions import SessionManager
from solus_api.models import Membership, Project, User
from solus_api.storage import ArtifactStore

__all__ = ["MAX_APP_RUNS", "MAX_PROJECT_RUNS", "start_run", "stop_routines_of", "stop_run"]

#: The recording service's own limits: one source of truth.
MAX_PROJECT_RUNS: Final = MAX_ACTIVE_RUNS
MAX_APP_RUNS: Final = MAX_CAPTURES
NOT_FOUND: Final = "Project not found"


@dataclass(frozen=True)
class _StopSettings:
    """The one setting a stop reads: how long a run's stored manifest is fetched for."""

    artifact_ttl_seconds: int


def _as_member(project_id: uuid.UUID, user_id: uuid.UUID) -> GraphReadScope:
    """The bound view of the project (its source branches), always as the routine's member."""
    bound = current_scope(project_id)
    return bound if bound.viewer_id == user_id else replace(bound, viewer_id=user_id)


async def _is_member(session: AsyncSession, team_id: uuid.UUID, user_id: uuid.UUID) -> bool:
    found = await session.scalar(
        select(Membership.id).where(
            Membership.team_id == team_id,
            Membership.user_id == user_id,
            Membership.deleted_at.is_(None),
        )
    )
    return found is not None


async def _actor(
    session: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID, *, member: bool = True
) -> BenchActor:
    """The routine's member as a `hardware` actor; `404 not_found` for a project or a user that
    does not exist, or (`member`) a user who is no member of the project's team (one answer for
    all). Y1: a stop passes `member=False`: a member removed while their routine moves still has
    its Run filed (stopping is the safe direction); the Run must be the project's (`404`)."""
    project = await session.get(Project, project_id)
    user = await session.get(User, user_id)
    if project is None or project.deleted_at is not None or user is None:
        raise APIError(404, "not_found", NOT_FOUND)
    if member and not await _is_member(session, project.team_id, user_id):
        raise APIError(404, "not_found", NOT_FOUND)
    return BenchActor(project_id=project_id, team_id=project.team_id, user=user, via="hardware")


def _deps(
    bench_sessions: SessionManager,
    captures: RunCaptureManager,
    artifacts: ArtifactStore,
    settings: _StopSettings | None = None,
) -> BenchDeps:
    return BenchDeps(
        local=None,
        settings=settings,
        manager=bench_sessions,
        captures=captures,
        artifacts=artifacts,
        hub=None,
    )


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
    """Record `session_id` as `robot_id`, filed under `routine`: `start_recording`'s answer and
    refusals (`409 already_recording` while the session is recorded, `409 run_limit`)."""
    with bind_scope(_as_member(project_id, user_id)):
        actor = await _actor(session, project_id, user_id)
        deps = _deps(bench_sessions, captures, artifacts)
        return await start_recording(
            deps, session, actor, [session_id], name, robot_id=robot_id, routine=routine
        )


async def _end_on_capture(
    captures: RunCaptureManager, project_id: uuid.UUID, run_id: uuid.UUID, end_reason: str
) -> None:
    """The routine's `end_reason` on the manifest its capture is about to file; a reason already
    there stays."""
    capture = captures.active.get(run_id)
    if capture is None or capture.project_id != project_id:
        return
    async with capture.lock:
        routine = capture.manifest.routine
        if routine is not None and routine.end_reason is None:
            capture.manifest.routine = routine.model_copy(update={"end_reason": end_reason})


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
    """The routine's own end: stop its Run idempotently with `end_reason` on its routine (a Run
    no routine filed ignores it). Never stops a routine: the routine is ending."""
    with bind_scope(_as_member(project_id, user_id)):
        actor = await _actor(session, project_id, user_id, member=False)
        if end_reason:
            await _end_on_capture(captures, project_id, run_id, end_reason)
        # the capture manager's own sessions: a stop reads none of them
        deps = _deps(captures.bench_sessions, captures, artifacts, _StopSettings(ttl))
        return await stop_recording(
            deps, session, actor, run_id=run_id, routine_end=end_reason or None
        )
