"""SOLUSDEV-330 P10-20 — the leftovers read (R1), a run's robot copy's pull (R2), cancel (R3) and
delete (R4) (P10 spec 1.13; bench-sessions.md §17.12). R1 names the caller's own readable runs of
its session's live links' hello leftovers and counts the rest; R2 and R3 map `RobotPulls`' words;
R4 sends `rec_delete` over its own control-only streamer after the gate. Member role, 404 alike
for unknown and hidden, owner-only per robot computer, 503 where no ports are watched."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any, Final, NoReturn
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.connectors.live import LiveStatus
from solus_api.core.errors import APIError
from solus_api.core.responses import envelope
from solus_api.deps import ProjectContext, ProjectCtx, SessionDep, require_role, require_verified
from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.hardware import ssh_hosts
from solus_api.hardware.device_watch import watcher_wanted
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link.link_planning import LinkStarts
from solus_api.livebench.robot_link.link_recording import PULL_SEAMS, PullOutcome, RobotPulls
from solus_api.livebench.robot_link.pull_filing import PullFiling, PullTarget
from solus_api.livebench.runs import store
from solus_api.livebench.runs.recording_types import RobotPullOut
from solus_api.livebench.runs.write_up import stored_recording
from solus_api.livebench.session_link_types import MAX_SESSION_LINKS
from solus_api.livebench.sessions import SessionNotFoundError
from solus_api.models import GraphEntity, Role
from solus_api.services.events import emit_event

logger = logging.getLogger(__name__)

PR_ASKS_PER_MINUTE: Final = 30  # R3 and R4 together, a person (1.16)
PR_ASK_BUDGET: Final = "robot_recording"  # `rate_limit.exceeded`'s budget word for R3 and R4
PR_DELETED_EVENT: Final = "bench.robot_recording_deleted"  # 1.15
_PR_DELETED_MAX: Final = 1024  # copies R4 deleted that R1 remembers, in this process
_PR_LOCAL_ONLY: Final = "Robot computers are reached only from Solus running on your computer."
_PR_SAID: Final[Mapping[str, tuple[int, str]]] = {
    "no_robot_link": (409, "This session has no live link to a robot computer."),
    "no_robot_recording": (409, "No robot computer holds a recording of this run."),
    "pull_in_flight": (409, "A recording is already being pulled. Try again when it ends."),
    "not_pulling": (409, "This run's recording is not being pulled."),
    "rate_limited": (429, "Too many robot recording requests. Try again shortly."),
    "streamer_missing": (503, "Live Bench streaming is not set up there. Ask SOL to set it up."),
    "source_unavailable": (503, "The robot computer could not be reached."),
}  # fmt: skip

pull_router = APIRouter(
    prefix="/api/v1/projects/{project_id}/bench", dependencies=[Depends(require_verified)]
)


class _PrHeld:
    """In this process: R3's and R4's limiter, the deletes in flight (a Pull waits), and the
    copies R4 deleted (R1 no longer names them: the hello that listed them is older)."""

    def __init__(self) -> None:
        self.asks = LinkStarts(PR_ASKS_PER_MINUTE)
        self.deleting: set[UUID] = set()
        self.deleted: dict[tuple[UUID, UUID], None] = {}

    def remember(self, brain_id: UUID, run_id: UUID) -> None:
        self.deleted = dict.fromkeys([*self.deleted, (brain_id, run_id)][-_PR_DELETED_MAX:])


def _pr_held(request: Request) -> _PrHeld:
    state = request.app.state
    held = getattr(state, "robot_recording_routes", None)
    if not isinstance(held, _PrHeld):
        held = state.robot_recording_routes = _PrHeld()
    return held


def _pr_refuse(word: str, retry_after_seconds: int | None = None) -> NoReturn:
    status, said = _PR_SAID[word]
    headers = {"Retry-After": str(retry_after_seconds)} if retry_after_seconds else None
    raise APIError(status, word, said, headers=headers)


def _pr_not_found(what: str, row: UUID, reason: str) -> NoReturn:
    logger.info("robot copy route refused: %s=%s reason=%s", what, row, reason)
    raise APIError(404, "not_found", f"{what.capitalize()} not found")


def _pr_local(request: Request) -> None:
    """503 on an API that watches no ports (a hosted or production one), before any read."""
    state = request.app.state
    if not watcher_wanted(state.settings.app_env, getattr(state, "bench_local", None)):
        raise APIError(503, "source_unavailable", _PR_LOCAL_ONLY)


def _pr_pulls(request: Request) -> RobotPulls:
    _pr_local(request)
    pulls = getattr(request.app.state, "robot_pulls", None)
    if not isinstance(pulls, RobotPulls):
        raise APIError(503, "source_unavailable", _PR_LOCAL_ONLY)
    return pulls


def _pr_in_flight(pulls: object, run_id: UUID) -> bool:
    """Whether `RobotPulls` holds the run (recording, waiting, pulling): no public read of it."""
    return run_id in getattr(pulls, "_runs", {})


async def _pr_asked(request: Request, ctx: ProjectContext) -> None:
    """R3's and R4's 30 a minute a person; past it the event is committed, then the 429."""
    retry = _pr_held(request).asks.take(ctx.user.id)
    if retry is None:
        return
    payload = {"budget": PR_ASK_BUDGET, "retry_after_seconds": retry}
    async with request.app.state.sessionmaker() as session:
        emit_event(session, user=ctx.user, event_type="rate_limit.exceeded", team_id=ctx.team.id,
                   project_id=ctx.project.id, payload=payload)  # fmt: skip
        await session.commit()
    logger.info("robot copy route rate limited: user=%s retry_after=%s", ctx.user.id, retry)
    _pr_refuse("rate_limited", retry)


async def _pr_copy(session: AsyncSession, ctx: ProjectContext, run_id: UUID) -> RobotPullOut | None:
    """The run's stored robot copy, for its recorder only: 404 for an unknown, a hidden (the
    bound scope) and another member's run alike. A copy R4 deleted is none."""
    entity = await store.record(session, ctx.project.id, run_id)
    if entity.attrs.get(store.RECORDED_BY) != str(ctx.user.id):
        _pr_not_found("run", run_id, "not_recorder")
    recording = stored_recording(entity)
    robot = recording.robot if recording is not None else None
    return robot if robot is not None and robot.state != "deleted" else None


async def _pr_gate(
    session: AsyncSession, request: Request, ctx: ProjectContext, brain_id: UUID
) -> tuple[dict[str, Any], str]:
    """1.12's gate for the caller: owner of this machine, may see the brain, connected it (its
    own refusal reaches the caller as is); a root login is refused."""
    local, project_id = request.app.state.bench_local, ctx.project.id
    target, fingerprint = await ssh_hosts.target(session, project_id, ctx.user.id, local, brain_id)
    if target.get("user") == "root":
        logger.info("robot copy route refused: brain=%s reason=root", brain_id)
        _pr_refuse("source_unavailable")
    return target, fingerprint


def _pr_answered(outcome: PullOutcome, run_id: UUID) -> str:
    """The state of a started or cancelled pull; every other word is its refusal."""
    if outcome.word not in ("started", "cancelled"):
        logger.info("robot copy route refused: run=%s reason=%s", run_id, outcome.word)
        _pr_refuse(outcome.word, outcome.retry_after_seconds)
    return str(outcome.state)


# ── R1: the leftovers read ────────────────────────────────────────────────────────────────────
def _pr_links(request: Request, ctx: ProjectContext, session_id: UUID) -> list[Any]:
    """The caller's session's live links: its connection, else its brains' `links()` (no public
    read of a session's connection: `_find`, as the media socket)."""
    manager = request.app.state.bench_sessions
    try:
        owner = manager.owner_of(ctx.project.id, session_id)
        conn = manager._find(ctx.project.id, session_id).conn
    except SessionNotFoundError:
        _pr_not_found("session", session_id, "unknown")
    if owner != ctx.user.id:
        _pr_not_found("session", session_id, "not_owner")
    links = getattr(conn, "links", None)
    held = [conn] if getattr(conn, "robot_link", False) is True else []
    held = held or (list(links())[:MAX_SESSION_LINKS] if callable(links) else [])
    live = [link for link in held if link.status() is not LiveStatus.DISCONNECTED]
    if not live:
        logger.info("robot copy route refused: session=%s reason=no_robot_link", session_id)
        _pr_refuse("no_robot_link")
    return live


def _pr_link_facts(link: Any) -> tuple[UUID | None, Any]:
    """The link's brain (its setup's: no public read of it) and its control's hello."""
    brain_id = getattr(getattr(link, "_setup", None), "brain_id", None)
    hello = getattr(getattr(getattr(link, "transport", None), "control", None), "hello", None)
    return (brain_id if isinstance(brain_id, UUID) else None), hello


async def _pr_reachable(
    session: AsyncSession, request: Request, ctx: ProjectContext, brain_id: UUID
) -> bool:
    try:
        await _pr_gate(session, request, ctx, brain_id)
    except APIError as exc:
        logger.info("robot copy leftovers left out: brain=%s reason=%s", brain_id, exc.code)
        return False
    return True


async def _pr_leftovers(
    session: AsyncSession, request: Request, ctx: ProjectContext, links: Iterable[Any]
) -> list[tuple[UUID, lt.HelloLeftover]]:
    """Each reachable link's leftovers, but the copies R4 deleted since its hello."""
    deleted, out = _pr_held(request).deleted, list[tuple[UUID, lt.HelloLeftover]]()
    for link in links:
        brain_id, hello = _pr_link_facts(link)
        if brain_id is None or hello is None:
            continue
        if await _pr_reachable(session, request, ctx, brain_id):
            kept = [left for left in hello.leftovers if (brain_id, left.run) not in deleted]
            out = [*out, *((brain_id, left) for left in kept)]
    return out


async def _pr_mine(
    session: AsyncSession, ctx: ProjectContext, runs: set[UUID]
) -> dict[UUID, str | None]:
    """Of `runs`, those the caller recorded and may read, with their stored copy's state."""
    if not runs:
        return {}
    rows = await session.scalars(
        select(GraphEntity).where(
            GraphEntity.project_id == ctx.project.id, GraphEntity.id.in_(runs),
            GraphEntity.kind == store.RUN_KIND, GraphEntity.origin == "system",
            GraphEntity.deleted_at.is_(None),
            GraphEntity.attrs[store.RECORDED_BY].astext == str(ctx.user.id),
        )
    )  # fmt: skip
    mine: dict[UUID, str | None] = {}
    for entity in rows.all():
        if await store.readable_by(session, ctx.project.id, entity.id, ctx.user.id):
            recording = stored_recording(entity)
            robot = recording.robot if recording is not None else None
            mine[entity.id] = robot.state if robot is not None else None
    return mine


def _pr_row(brain_id: UUID, left: lt.HelloLeftover, pulling: bool) -> lt.RobotRecordingOut | None:
    """None: the robot's start time is one no date can hold (its row is counted, not named)."""
    try:
        started_at = datetime.fromtimestamp(left.started_us / 1_000_000, tz=UTC)
    except (ValueError, OverflowError, OSError):
        return None
    return lt.RobotRecordingOut(
        brain_id=brain_id, run_id=left.run, started_at=started_at, bytes=left.bytes,
        segments=left.segments, complete=left.complete, state="pulling" if pulling else "left",
    )  # fmt: skip


def _pr_partition(
    left: list[tuple[UUID, lt.HelloLeftover]], mine: Mapping[UUID, str | None], pulls: object
) -> lt.RobotRecordingsOut:
    """The caller's runs named (at most 64), the rest counted; a copy pulled whole or deleted by
    R4 is gone. A copy whose pull ended `done` that the robot still lists with no closed segment
    holds only what no pull takes (a crash's unfinished segment, never copied; or nothing): it
    stays on the robot, so it stays listed, for Delete. A row whose start no date
    can hold is counted; the sums stop at their bound."""
    rows: list[lt.RobotRecordingOut] = []
    others = others_bytes = 0
    for brain_id, one in left:
        state = mine.get(one.run)
        if state == "deleted" or (state == "done" and one.segments > 0):
            continue
        named = one.run in mine and len(rows) < lt.ROBOT_RECORDINGS_MAX
        row = _pr_row(brain_id, one, _pr_in_flight(pulls, one.run)) if named else None
        if row is not None:
            rows = [*rows, row]
        else:
            others = min(others + 1, MAX_SAFE_INT)
            others_bytes = min(others_bytes + one.bytes, MAX_SAFE_INT)
    return lt.RobotRecordingsOut(recordings=rows, others=others, others_bytes=others_bytes)


@pull_router.get("/sessions/{session_id}/robot-recordings")
async def list_robot_recordings(
    ctx: ProjectCtx, session: SessionDep, request: Request, session_id: UUID
) -> dict[str, Any]:
    """R1: the recordings the session's robot computers still hold, the caller's named."""
    require_role(ctx, Role.MEMBER)
    _pr_local(request)
    links = _pr_links(request, ctx, session_id)
    left = await _pr_leftovers(session, request, ctx, links)
    mine = await _pr_mine(session, ctx, {one.run for _brain, one in left})
    pulls = getattr(request.app.state, "robot_pulls", None)
    return envelope(_pr_partition(left, mine, pulls).model_dump(mode="json"))


# ── R2 to R4: the run's robot copy ────────────────────────────────────────────────────────────
@pull_router.post("/runs/{run_id}/robot-recording/pull", status_code=202)
async def pull_robot_recording(
    ctx: ProjectCtx, session: SessionDep, request: Request, run_id: UUID
) -> dict[str, Any]:
    """R2: pull the run's robot copy now (the gate, one pull a person, the rate: `pull_now`)."""
    require_role(ctx, Role.MEMBER)
    pulls, project_id = _pr_pulls(request), ctx.project.id
    robot = await _pr_copy(session, ctx, run_id)
    if run_id in _pr_held(request).deleting:
        _pr_refuse("pull_in_flight")
    outcome = await pulls.pull_now(project_id=project_id, run_id=run_id, user_id=ctx.user.id,
                                   robot=robot)  # fmt: skip
    state = _pr_answered(outcome, run_id)
    logger.info("robot copy pull started: run=%s project=%s", run_id, project_id)
    return envelope({"state": state})


@pull_router.post("/runs/{run_id}/robot-recording/cancel")
async def cancel_robot_pull(
    ctx: ProjectCtx, session: SessionDep, request: Request, run_id: UUID
) -> dict[str, Any]:
    """R3: stop the run's pull; the robot keeps the rest, the laptop its parts for a Pull."""
    require_role(ctx, Role.MEMBER)
    pulls = _pr_pulls(request)
    await _pr_asked(request, ctx)
    robot = await _pr_copy(session, ctx, run_id)
    if robot is not None and robot.brain_id is not None:
        await _pr_gate(session, request, ctx, robot.brain_id)
    state = _pr_answered(pulls.cancel(run_id), run_id)
    logger.info("robot copy pull cancelled: run=%s project=%s", run_id, ctx.project.id)
    return envelope({"state": state})


async def _pr_ask_delete(control: Any, run_id: UUID) -> int:
    try:
        await control.start()
        ask = lt.LinkRunAsk(op="rec_delete", run=run_id)
        got = await control.ask(ask, lt.StreamerRecDeleted)
        if got.run != run_id:
            raise ValueError("another run")
    except Exception as exc:  # the link ended, timed out, refused or lied: nothing said deleted
        logger.info("robot copy delete failed: run=%s error=%s", run_id, type(exc).__name__)
        _pr_refuse("source_unavailable")
    return int(got.removed)


async def _pr_rec_delete(
    pulls: RobotPulls, local: Any, gated: tuple[dict[str, Any], str], run_id: UUID
) -> int:
    """`rec_delete` over a streamer spawned by `RobotPulls`' control seam, always closed."""
    seams = getattr(pulls, "_seams", PULL_SEAMS)
    try:
        control = await seams.control(local, *gated)
    except Exception as exc:
        missing = getattr(exc, "outcome", None) == "streamer_missing"
        logger.info("robot copy delete not spawned: run=%s error=%s", run_id, type(exc).__name__)
        _pr_refuse("streamer_missing" if missing else "source_unavailable")
    try:
        return await _pr_ask_delete(control, run_id)
    finally:
        await control.aclose()


@pull_router.delete("/runs/{run_id}/robot-recording")
async def delete_robot_recording(
    ctx: ProjectCtx, session: SessionDep, request: Request, run_id: UUID
) -> dict[str, Any]:
    """R4: delete the run's copy on its robot computer, on the person's request only."""
    require_role(ctx, Role.MEMBER)
    pulls, held = _pr_pulls(request), _pr_held(request)
    await _pr_asked(request, ctx)
    robot = await _pr_copy(session, ctx, run_id)
    if robot is None or robot.brain_id is None:
        _pr_refuse("no_robot_recording")
    if run_id in held.deleting or _pr_in_flight(pulls, run_id):
        _pr_refuse("pull_in_flight")
    held.deleting.add(run_id)
    try:
        gated = await _pr_gate(session, request, ctx, robot.brain_id)
        removed = await _pr_rec_delete(pulls, request.app.state.bench_local, gated, run_id)
    finally:
        held.deleting.discard(run_id)
    held.remember(robot.brain_id, run_id)
    payload = {"run_id": str(run_id), "brain_id": str(robot.brain_id), "removed": removed}
    emit_event(session, user=ctx.user, event_type=PR_DELETED_EVENT, team_id=ctx.team.id,
               project_id=ctx.project.id, payload=payload)  # fmt: skip
    await session.commit()
    target = PullTarget(ctx.project.id, run_id, ctx.user.id, robot.brain_id)
    await PullFiling.write_deleted(request.app.state.sessionmaker, target, robot)
    logger.info("robot copy deleted: run=%s brain=%s removed=%s", run_id, robot.brain_id, removed)
    return envelope({"removed": removed})
