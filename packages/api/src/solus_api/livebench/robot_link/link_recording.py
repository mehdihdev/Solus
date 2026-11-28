"""SOLUSDEV-330 P10-19 — a robot link's record poller and the pulls after a run (P10 spec 1.12).

`LinkRecording` (each link's `recording_factory`) polls `recording_of`: for a run of the person who
connected the robot computer (K34 b) the recorder skips the robot's devices, then `record`; a
refusal or a robot cap clears the skip (what it skipped since the robot last said it records is a
drop) and hands the link's H.264 to the run's video sink; at the run's stop, `record_stop` and the
hand-over. `RobotPulls` pulls a handed run (or R2's `pull_now`) under 1.16's limits and 1.12's gate
before any spawn; the write-up waits for the pull's end or `PULL_WRITE_UP_WAIT_S`, once; an entry
never handed or never stopped is pulled or left by that bound. Once closed (K34 a) it starts
nothing. Logs: ids, counts, words."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Final, Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.hardware import ssh_hosts
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link import pull_client as pc
from solus_api.livebench.robot_link.link_control import LinkControl
from solus_api.livebench.robot_link.link_planning import LINK_SEAMS, LinkStarts, _lp_end, _lp_late
from solus_api.livebench.robot_link.link_record_claims import LinkClaims, lrcl_session
from solus_api.livebench.robot_link.pull_filing import PullFiling, PullTarget
from solus_api.livebench.runs.recording_budget import RecordingBudget
from solus_api.livebench.runs.recording_types import (
    MAX_SEGMENTS,
    PROJECT_RECORDING_CAP,
    ROBOT_FILLED_GAPS,
    RobotPullOut,
)
from solus_api.livebench.runs.run_recorder import (
    RobotSpoolQuota,
    close_link_video,
    emit_run_event,
    put_link_video,
)
from solus_api.models import utcnow

logger = logging.getLogger(__name__)

LRC_POLL_S: Final = 0.5  # as the media socket asks whether a run records it
LRC_SWEEP_S: Final = 3600.0  # the laptop's partial files, swept at API start, then hourly
_LRC_STOP_S: Final = 5.0  # `record_stop` when the link closes
_LRC_CLOSE_S: Final = 5.0  # K34 (a): the wait at shutdown for the pulls to end, and each flush

_LRC_ENDS: Final[Mapping[str, tuple[str, str | None]]] = {
    "done": ("done", None), "cancelled": ("cancelled", "cancelled"), "digest": ("failed", "digest"),
    "interrupted": ("left", "unreachable"), "session_cap": ("left", "session_cap"),
    "project_cap": ("left", "project_cap"), "converter_failed": ("failed", "converter_failed"),
}  # fmt: skip
_LRC_FAILED: Final = ("failed", None)  # refused, over_budget, failed: the robot keeps its copy
_LRC_HELD: Final = {"pull_in_flight": ("left", None), "rate_limited": ("left", None)}  # 1.16
_LRC_BUDGET: Final = "robot_pull"
PullWord = Literal["started", "cancelled", "no_robot_recording", "pull_in_flight", "not_pulling",
                   "rate_limited", "streamer_missing", "source_unavailable"]  # fmt: skip


@dataclass(frozen=True, slots=True)
class PullOutcome:
    """R2's and R3's answer: P10-20 maps the word to its code, `state` to its body."""

    word: PullWord
    state: str | None = None
    retry_after_seconds: int | None = None


async def _lrc_control(local: Any, target: Mapping[str, Any], fingerprint: str) -> LinkControl:
    """The streamer launched in `pull` mode over onboarding's hardened ssh (the one spawn); a
    cancel meanwhile ends the process when it lands (K34 a: `link_planning`'s own late end)."""
    streams = local.robot_streams()
    sha = (await asyncio.to_thread(streams.build_streamer)).sha256
    spawn = partial(streams.spawn_streamer, dict(target), fingerprint, sha, "pull")
    launch = asyncio.ensure_future(asyncio.to_thread(spawn))
    try:
        started = await asyncio.shield(launch)
    except asyncio.CancelledError:
        launch.add_done_callback(_lp_late)
        raise
    try:
        process = await LINK_SEAMS.process(started)
    except BaseException:
        await _lp_end(started)
        raise
    return LinkControl(process, nonce=started.nonce, sha=sha, mode="pull")


def _lrc_clamp(count: int, cap: int) -> int:
    """A robot-supplied count within [0, cap] (a clamp states; it deletes nothing)."""
    return min(max(0, count), cap)


async def _lrc_drop(control: Any) -> None:
    """A control no pull will use (the pulls closed while it opened): its process ended."""
    try:
        await control.aclose()
    except Exception as exc:
        logger.warning("robot pull control not closed: error=%s", type(exc).__name__)


@dataclass(frozen=True, slots=True)
class PullSeams:
    """The pull's control (ssh) and client: replaced by fakes in tests."""

    control: Callable[[Any, Mapping[str, Any], str], Awaitable[Any]] = _lrc_control
    client: Callable[..., Any] = pc.RobotPull


PULL_SEAMS = PullSeams()


@dataclass(slots=True)
class _LrcPulled:
    """One run with a robot copy: who, from where, how far its pull went, its write-up."""

    target: PullTarget
    out: RobotPullOut
    reason: str | None = None  # the robot's own cap word (`counters.rec.reason`)
    pending: bool = False  # `record` went out, the robot has not answered yet
    base: tuple[int, ...] = (0, 0, 0, 0, 0)  # stored before: segments, bytes, gaps, ms, total
    handed: bool = False
    stopped: bool = False
    schedule: Callable[[UUID, UUID], None] | None = None
    timer: asyncio.TimerHandle | None = None
    written: bool = False
    flushed: RobotPullOut | None = None  # the last state written
    pull: Any = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class LinkRecording:
    """One robot link's record poller (an attachment: `aclose` before the link closes)."""

    def __init__(self, pulls: RobotPulls, link: Any, *, user_id: UUID, project_id: UUID,
                 brain_id: UUID) -> None:  # fmt: skip
        self._pulls, self._link, self._who = pulls, link, (user_id, project_id, brain_id)
        self._session: UUID | None = None
        self._run: tuple[UUID, Any] | None = None
        self._robot = False  # the robot holds a copy of the run
        self._laptop = False  # the laptop keeps the link's video for the run
        self._sinks: list[tuple[Callable[[], None], Any]] = []
        self._seen: object = None  # the robot's last `counters.rec` this poller acted on
        self._end: tuple[UUID, asyncio.Future[None]] | None = None  # the run's end, once
        self._stopping: asyncio.Future[None] | None = None  # the run's stop, once (survives a cut)
        self._claims = LinkClaims(link)  # the skip's predicate (ruling a: never a shared id)
        self._task = asyncio.create_task(self._poll())

    async def _poll(self) -> None:
        while True:
            await asyncio.sleep(LRC_POLL_S)
            try:
                await self.tick()
            except Exception as exc:
                said = "robot record poll failed: brain=%s error=%s"
                logger.warning(said, self._who[2], type(exc).__name__)

    async def tick(self) -> None:
        """One look at the run recording the session, and what follows from it."""
        if self._session is None:
            self._session = self._claims.held(self._pulls.session_of(self._who[1], self._link))
        found = None if self._session is None else self._pulls.captures.recording_of(self._session)
        if self._run is not None and (found is None or found[0] != self._run[0]):
            await self._stop()
        elif self._run is None and found is not None:
            await self._record(*found)
        elif self._robot and not self._laptop and self._run is not None:
            await self._watch(*self._run)

    async def _watch(self, run_id: UUID, recorder: Any) -> None:
        """The robot's last `counters` (once each): recording, what was skipped is its own; stopped
        on a cap, what was skipped since is a drop and the laptop keeps the rest (K34 c)."""
        state = self._link.recording_state
        if state is None or state is self._seen:
            return
        self._seen = state
        if state.state == "stopped":
            self._pulls.capped(run_id, state.reason)
            await self._fall_back()
        elif state.state == "on" and state.run == run_id:
            recorder.kept_skipped(self)

    async def _record(self, run_id: UUID, recorder: Any) -> None:
        """`record` for a run of the person who connected the robot computer only: a teammate's
        run (whom R2 and R4 refuse that copy) or one after shutdown keeps all on the laptop. The
        run has one robot copy (`RunRecording.robot`): a second computer's link in the run is
        never sent `record` and its devices are written on the laptop (ruling a)."""
        self._run, brain = (run_id, recorder), self._who[2]
        owner = getattr(self._pulls.captures.active.get(run_id), "user_id", None)
        other = self._pulls.held_by_other(run_id, brain)
        if owner != self._who[0] or self._pulls.closed or other:
            if other:
                said = "robot record not taken: run=%s brain=%s reason=other_computer"
                logger.info(said, run_id, brain)
            await self._fall_back()
            return
        answered = asyncio.Event()  # the run's final save waits for it (ruling d)
        self._pulls.expect(run_id, *self._who)  # a stop meanwhile waits for the answer
        settle = partial(self._settle, run_id, recorder, answered)
        recorder.skip_devices(self, self._claims, None, settle)  # as `record` goes out
        try:
            await self._answered(run_id, recorder, await self._ask_record(run_id))
        finally:
            answered.set()

    async def _ask_record(self, run_id: UUID) -> Any:
        try:
            return await self._link.send_record(run_id)
        except Exception as exc:
            logger.info("robot record not taken: run=%s error=%s", run_id, type(exc).__name__)
            return None

    async def _answered(self, run_id: UUID, recorder: Any, answer: Any) -> None:
        """The robot's answer to `record`. Taken: what was skipped while it was on its way the
        robot may not hold (it records only what it reads from then on), so it is a drop with
        its gap; from here a packet placed before the answer is written on the laptop."""
        self._robot = answer is not None and answer.ok and answer.run == run_id
        if not self._robot:
            self._pulls.released(run_id, self._who[2])
            await self._fall_back()
            return
        recorder.lose_skipped(self)
        recorder.skip_devices(self, self._claims, utcnow())
        self._pulls.recorded(run_id, self._who[2])

    async def _fall_back(self) -> None:
        """The laptop keeps what it has: every device written (what the robot did not keep a
        drop), the link's H.264 to the sink."""
        if self._run is None or self._session is None:
            return
        self._laptop = True
        self._run[1].lose_skipped(self)
        self._run[1].skip_devices(self, None)
        for row in self._link.streams.rows():
            if row.kind != "video" or row.codec == "vp8":
                continue
            sink = self._pulls.captures.video_sink(self._session, row)
            if sink is not None:
                undo = self._link.subscribe_stream(row.stream_id, partial(put_link_video, sink))
                self._sinks.append((undo, sink))

    async def _settle(self, run_id: UUID, recorder: Any, answered: asyncio.Event) -> None:
        """The run's final save (`RunRecorder.finish`): once the robot answered `record`, the
        run's end on the robot, so a refusal or a cap learnt then is in the final state."""
        await answered.wait()
        await asyncio.shield(self._ending(run_id, recorder))

    def _ending(self, run_id: UUID, recorder: Any) -> asyncio.Future[None]:
        """The run's end on the robot, once: the final save and the poller's stop share it."""
        if self._end is None or self._end[0] != run_id:
            end = self._robot_end(run_id, recorder, robot=self._robot)  # as it stands now
            self._end = (run_id, asyncio.ensure_future(end))
        return self._end[1]

    async def _robot_end(self, run_id: UUID, recorder: Any, *, robot: bool) -> None:
        """Never taken (or its ask cancelled): what was skipped is a drop. Taken: `record_stop`;
        a cap its answer (or the robot's last `counters`) reports makes what was skipped since
        the robot last said it records a drop, and the cap the pull's reason (ruling d)."""
        if not robot:
            recorder.lose_skipped(self)
            self._pulls.released(run_id, self._who[2])
        elif (cap := await self._record_stop(run_id)) is not None:
            self._pulls.capped(run_id, cap[0], self._who[2])
            recorder.lose_skipped(self)
        recorder.skip_devices(self, None)

    async def _record_stop(self, run_id: UUID) -> tuple[str | None] | None:
        """`record_stop`; the robot's cap word when its recording had stopped on one, else None."""
        answer = None
        try:
            answer = await asyncio.wait_for(self._link.send_record_stop(run_id), _LRC_STOP_S)
        except Exception as exc:  # the link is ending: the robot's own stop path closes the run
            logger.info("robot record_stop not taken: run=%s error=%s", run_id, type(exc).__name__)
        if answer is not None and answer.stopped is not None:
            return (answer.stopped,)
        state = self._link.recording_state
        if state is not None and state is not self._seen and state.state == "stopped":
            return (state.reason,) if state.run == run_id else None
        return None

    async def _stop(self) -> None:
        """The run stopped (or the link closes): its stop, once; a poller cut meanwhile leaves the
        run set, so `aclose` awaits the same stop (ruling c)."""
        assert self._run is not None
        if self._stopping is None:
            (run_id, recorder), sinks, self._sinks = self._run, self._sinks, []
            stop = self._stopped(run_id, recorder, self._robot, sinks)
            self._stopping = asyncio.ensure_future(stop)
        stopping = self._stopping
        try:
            await asyncio.shield(stopping)
        finally:
            if stopping.done():  # ended (or failed: never awaited again), not cut
                self._run, self._robot, self._laptop, self._stopping = None, False, False, None

    async def _stopped(self, run_id: UUID, recorder: Any, robot: bool, sinks: list[Any]) -> None:
        """The robot's end, the sinks closed, the hand-over."""
        await asyncio.shield(self._ending(run_id, recorder))
        for undo, sink in sinks:
            await close_link_video(run_id, undo, sink)
        if robot:
            offset_us = self._link.transport.link_offset_us or 0
            foreign = self._claims.refused()  # its copy's lines of these are another computer's
            self._pulls.handed(run_id, offset_us=offset_us, brain_id=self._who[2], foreign=foreign)

    async def aclose(self) -> None:
        self._task.cancel()
        await asyncio.wait({self._task})
        if self._run is not None:
            await self._stop()


class RobotPulls:
    """The app's pulls of robot copies (`state.robot_pulls`), one task a run."""

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], local: Any, captures: Any,
        artifacts: Any, *, conversions: Any, ttl_seconds: int, filing: Any = None,
        seams: PullSeams = PULL_SEAMS, clock: Callable[[], float] = time.monotonic,
    ) -> None:  # fmt: skip
        self._sessions, self._local, self.captures, self._seams = sessions, local, captures, seams
        self._starts = LinkStarts(lt.PULL_STARTS_PER_MINUTE, clock=clock)  # a person's, 1.16
        self._filing = filing or PullFiling(
            sessions, artifacts, conversions, spool=captures.spool_dir, ttl_seconds=ttl_seconds
        )
        self._runs: dict[UUID, _LrcPulled] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._sweeper: asyncio.Task[None] | None = None
        self._closed = False  # K34 (a): set first at shutdown; from then on nothing starts

    @property
    def closed(self) -> bool:
        return self._closed

    def start(self) -> None:
        """The sweep of the laptop's leftover pull files: at API start (the lifespan), hourly."""
        if self._sweeper is None and not self._closed:
            self._sweeper = asyncio.create_task(self._sweeping())

    @classmethod
    def of_app(cls, state: Any, settings: Any, conversions: Any) -> RobotPulls | None:
        """`state.robot_pulls`; None on a hosted API or where `watcher_wanted` is false."""
        from solus_api.hardware.device_watch import watcher_wanted  # imports the route stack

        if not watcher_wanted(settings.app_env, state.bench_local):
            return None
        return cls(state.sessionmaker, state.bench_local, state.bench_runs, state.artifact_store,
                   conversions=conversions, ttl_seconds=settings.artifact_ttl_seconds)  # fmt: skip

    def recording_for(self, link: Any, *, user_id: UUID, project_id: UUID,
                      brain_id: UUID) -> LinkRecording:  # fmt: skip
        """The link's `recording_factory` (P10-13, P10-14); once closed it sends no `record`."""
        return LinkRecording(self, link, user_id=user_id, project_id=project_id, brain_id=brain_id)

    def session_of(self, project_id: UUID, link: Any) -> tuple[UUID, Any] | None:
        """The active session holding `link`, and its connection (`lrcl_session`)."""
        return lrcl_session(self.captures.bench_sessions, project_id, link)

    def expect(self, run_id: UUID, user_id: UUID, project_id: UUID, brain_id: UUID) -> None:
        """`record` goes out for the run of `user_id` (who connected the computer, its recorder):
        held until the robot answers, so a stop meanwhile holds its write-up for the pull."""
        out = RobotPullOut(
            brain_id=brain_id, state="waiting", bytes_done=0, bytes_total=0, segments_done=0,
            segments_total=0, stopped_reason=None, filled_ms=0, filled_gaps=0, updated_at=utcnow(),
        )  # fmt: skip
        target = PullTarget(project_id, run_id, user_id, brain_id)
        self._runs.setdefault(run_id, _LrcPulled(target, out, pending=True))

    def held_by_other(self, run_id: UUID, brain_id: UUID) -> bool:
        """Another robot computer's link holds the run's one robot copy (ruling a)."""
        run = self._runs.get(run_id)
        return run is not None and run.target.brain_id != brain_id

    def _mine(self, run_id: UUID, brain_id: UUID | None) -> _LrcPulled | None:
        """The run's entry when it is `brain_id`'s (None: whoever's); a second computer's link
        never acts on the first's entry."""
        run = self._runs.get(run_id)
        return run if run is not None and brain_id in (None, run.target.brain_id) else None

    def recorded(self, run_id: UUID, brain_id: UUID | None = None) -> None:
        """The robot took `record`: the run has a robot copy (stored once its run stopped)."""
        if (run := self._mine(run_id, brain_id)) is None or not run.pending:
            return
        run.pending = False
        if run.stopped:
            self._spawn(self._flush(run))
        self._start(run)

    def released(self, run_id: UUID, brain_id: UUID | None = None) -> None:
        """No robot copy after all (refused, or its ask ended): a stop said is written up now."""
        if (run := self._mine(run_id, brain_id)) is not None and run.pending:
            del self._runs[run_id]
            self._write_up(run)

    def capped(self, run_id: UUID, reason: str | None, brain_id: UUID | None = None) -> None:
        if (run := self._mine(run_id, brain_id)) is not None:
            run.reason = reason

    def handed(self, run_id: UUID, *, offset_us: int, brain_id: UUID | None = None,
               foreign: frozenset[str] = frozenset()) -> None:  # fmt: skip
        """`record_stop` went out: the run may be pulled once its capture stopped (or is gone)."""
        if (run := self._mine(run_id, brain_id)) is not None:
            target = dataclasses.replace(run.target, offset_us=offset_us, foreign=foreign)
            run.handed, run.target = True, target
            if not run.stopped and not self._closed:
                self._arm(run)
            self._start(run)

    def after_pull(self, schedule: Callable[[UUID, UUID], None]) -> Callable[[UUID, UUID], None]:
        """The capture's `on_stopped`: a run with no robot copy (or after shutdown) is written up
        at once; else when its pull ends or `PULL_WRITE_UP_WAIT_S` passed."""

        def on_stopped(project_id: UUID, run_id: UUID) -> None:
            run = self._runs.get(run_id)
            if run is None:
                schedule(project_id, run_id)
                return
            run.schedule, run.stopped = schedule, True
            if self._closed:
                self._write_up(run)
                return
            self._arm(run)
            if not run.pending:
                self._spawn(self._flush(run))
            self._start(run)

        return on_stopped

    def _arm(self, run: _LrcPulled) -> None:
        if run.timer is not None:
            run.timer.cancel()
        loop = asyncio.get_running_loop()
        run.timer = loop.call_later(lt.PULL_WRITE_UP_WAIT_S, self._expired, run)

    def _expired(self, run: _LrcPulled) -> None:
        """The bound: the write-up goes; an entry whose pull never started is pulled when its
        capture is gone (no stop said), else left for a Pull when never handed (K34 c)."""
        run.timer = None
        self._write_up(run)
        if run.pull is not None or self._runs.get(run.target.run_id) is not run or self._closed:
            return
        if run.handed and run.target.run_id in self.captures.active:  # still recording
            self._arm(run)
        elif run.handed:
            run.stopped = True
            self._start(run)
        else:
            del self._runs[run.target.run_id]
            if not run.pending:
                self._set(run, state="left")
                self._spawn(self._flush(run))

    async def pull_now(self, *, project_id: UUID, run_id: UUID, user_id: UUID,
                       robot: RobotPullOut | None) -> PullOutcome:  # fmt: skip
        """R2: the caller's Pull of the stored copy `robot` via `_opened` (the gate's refusal raises
        to the route); no write-up is scheduled. Closed (K34 a): `source_unavailable`, no spawn."""
        if self.closed:  # (the property: the check after `_opened` reads the flag again)
            return PullOutcome("source_unavailable")
        if robot is None or robot.brain_id is None:
            return PullOutcome("no_robot_recording")
        if run_id in self._runs:
            return PullOutcome("pull_in_flight")
        out = robot.model_copy(update={"state": "waiting", "stopped_reason": None})
        target = PullTarget(project_id, run_id, user_id, robot.brain_id)
        run = self._runs[run_id] = _LrcPulled(target, out, handed=True, stopped=True, pull=False)
        control: Any = None
        try:
            control = await self._opened(run)
        finally:
            if control is None or isinstance(control, PullOutcome):  # refused, or it raised
                self._runs.pop(run_id, None)
        if isinstance(control, PullOutcome):
            return control
        if self._closed:  # the pulls closed while it opened: its launch ended, nothing spawned
            self._runs.pop(run_id, None)
            await _lrc_drop(control)
            return PullOutcome("source_unavailable")
        self._spawn(self._pull(run, control))
        return PullOutcome("started", state="pulling")

    def cancel(self, run_id: UUID) -> PullOutcome:
        """R3: stop a running pull; the robot keeps the rest, the laptop its parts."""
        if (run := self._runs.get(run_id)) is None or not run.pull:
            return PullOutcome("not_pulling")
        run.pull.cancel()
        return PullOutcome("cancelled", state="cancelled")

    def _spawn(self, work: Awaitable[None]) -> None:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _start(self, run: _LrcPulled) -> None:
        if self._closed or run.pending:
            return
        if run.stopped and run.handed and run.pull is None:
            run.pull = False  # started: its client is set once spawned
            self._spawn(self._pull(run))

    async def _flush(self, run: _LrcPulled) -> None:
        async with run.lock:  # nothing new since the last write: no write (K34 a: `left` once)
            out, last, run.flushed = run.out, run.flushed, run.out
            if out is not last:
                changed = last is None or out.state != last.state
                await self._filing.write_state(run.target, out, changed=changed)

    def _set(self, run: _LrcPulled, **update: Any) -> None:
        """The stored value built through validation (a count past its bound raises, never
        stored)."""
        stated = {**run.out.model_dump(), **update, "updated_at": utcnow()}
        run.out = RobotPullOut.model_validate(stated)

    @staticmethod
    def _merged(run: _LrcPulled, counts: dict[str, Any]) -> dict[str, Any]:
        """This pull's counts on top of what the run filed before it (K34 c: a resumed Pull).
        The filed bytes are the stored total less what the robot lists now (it removed each filed
        segment): the bytes this pull holds already or fetches again count once, the total stays.
        Nothing listed (the list refused): the stored bytes stand. The robot's listing is
        untrusted (L2): bytes clamped to [0, the project cap], segments to `MAX_SEGMENTS`;
        `bytes_done` never past `bytes_total` nor below what was filed before. Nothing deleted."""
        segments, done, total = run.base[0], run.base[1], run.base[4]
        listed = _lrc_clamp(counts["bytes_total"], PROJECT_RECORDING_CAP)
        filed = max(0, total - listed)
        bytes_total = (
            min(listed + filed, PROJECT_RECORDING_CAP) if counts["segments_total"] else total
        )
        fetched = _lrc_clamp(counts["bytes_done"], PROJECT_RECORDING_CAP) + filed
        bytes_done = min(max(done, fetched), bytes_total) if counts["segments_total"] else done
        seg_total = _lrc_clamp(counts["segments_total"] + segments, MAX_SEGMENTS)
        seg_done = min(_lrc_clamp(counts["segments_done"], MAX_SEGMENTS) + segments, seg_total)
        return {**counts, "segments_done": seg_done, "segments_total": seg_total,
                "bytes_done": bytes_done, "bytes_total": bytes_total}  # fmt: skip

    def _progress(self, run: _LrcPulled, progress: pc.PullProgress) -> None:
        self._set(run, state="pulling", **self._merged(run, dataclasses.asdict(progress)))
        if not run.lock.locked():
            self._spawn(self._flush(run))

    async def _pull(self, run: _LrcPulled, control: Any = None) -> None:
        try:
            state, reason = await self._pulled(run, control)
        except asyncio.CancelledError:  # past the shutdown's wait: `left` (the robot keeps it)
            logger.info("robot pull cut at shutdown: run=%s", run.target.run_id)
            await self._ended(run, "left", None, cut=True)
            raise
        except Exception as exc:
            said = "robot pull broke: run=%s error=%s"
            logger.warning(said, run.target.run_id, type(exc).__name__)
            state, reason = _LRC_FAILED
        await self._ended(run, state, run.reason if state == "done" else reason)

    async def _ended(
        self, run: _LrcPulled, state: str, reason: str | None, *, cut: bool = False
    ) -> None:
        """The pull's end state (always final), its flush (`cut` at shutdown: bounded), its
        write-up, once (ruling c). Cut by shutdown in that flush: one bounded flush of the same
        final state, then the cancel (ruling b)."""
        self._set(run, state=state, stopped_reason=reason)
        try:
            await (self._stored(run) if cut else self._flush(run))
        except asyncio.CancelledError:
            if not cut:
                run.flushed = None  # the cut write may not have landed: written again
                await self._stored(run)
            raise
        finally:
            self._write_up(run)
            self._filing.forget(run.target.run_id)
            self._runs.pop(run.target.run_id, None)

    async def _opened(self, run: _LrcPulled) -> Any:
        """Before ssh, for R2 and the automatic pull alike: one pull in flight a person (1.16),
        the gate for the puller in its own session (1.12; never root), the rate (its event
        committed first), then the spawn. The control, else the refusal's `PullOutcome`."""
        t, runs = run.target, self._runs.values()
        if any(r is not run and r.pull is not None and r.target.recorder_id == t.recorder_id
               for r in runs):  # fmt: skip
            return PullOutcome("pull_in_flight")
        async with self._sessions() as db:
            target, fp = await ssh_hosts.target(
                db, t.project_id, t.recorder_id, self._local, t.brain_id
            )
        if target.get("user") == "root":
            return PullOutcome("source_unavailable")
        if (retry := self._starts.take(t.recorder_id)) is not None:
            await self._limited(t, retry)
            return PullOutcome("rate_limited", retry_after_seconds=retry)
        try:
            return await self._seams.control(self._local, target, fp)
        except Exception as exc:
            missing = getattr(exc, "outcome", None) == "streamer_missing"
            logger.info("robot pull not spawned: run=%s error=%s", t.run_id, type(exc).__name__)
            return PullOutcome("streamer_missing" if missing else "source_unavailable")

    async def _limited(self, t: PullTarget, retry: int) -> None:
        """1.16's refusal event, committed in its own session before the refusal."""
        payload = {"budget": _LRC_BUDGET, "retry_after_seconds": retry}
        async with self._sessions() as session:
            await emit_run_event(session, user_id=t.recorder_id, project_id=t.project_id,
                                 event_type="rate_limit.exceeded", payload=payload)  # fmt: skip
            await session.commit()
        logger.info("robot pull rate limited: user=%s retry_after=%s", t.recorder_id, retry)

    async def _pulled(self, run: _LrcPulled, control: Any) -> tuple[str, str | None]:
        if control is None:  # the automatic pull
            try:
                control = await self._opened(run)
            except Exception as exc:  # the gate refused the recorder
                said = "robot pull refused at the gate: run=%s error=%s"
                logger.info(said, run.target.run_id, type(exc).__name__)
                return "failed", "unreachable"
            if isinstance(control, PullOutcome):  # 1.16's limits, root, the spawn
                return _LRC_HELD.get(control.word, ("failed", "unreachable"))
        o = run.out
        run.base = (o.segments_done, o.bytes_done, o.filled_gaps, o.filled_ms, o.bytes_total)
        self._set(run, state="pulling")
        try:
            await self._flush(run)
        except BaseException:  # its client never built (a cancel at shutdown): its process ended
            await _lrc_drop(control)
            raise
        if self._closed:  # shutdown began: the launch ended, the robot keeps its copy
            await _lrc_drop(control)
            return "left", None
        t, spool = run.target, self.captures.spool_dir
        quota = RobotSpoolQuota(self._sessions, spool, t.project_id, t.run_id, pc.pull_held_bytes)
        run.pull = self._seams.client(
            control, run_id=run.target.run_id, spool=spool, budget=RecordingBudget(),
            quota=pc.PullQuota(quota.filed, quota.held),
            filer=partial(self._file, run), on_progress=partial(self._progress, run),
        )  # fmt: skip
        result = dataclasses.asdict(await run.pull.run())
        end = result.pop("end")
        self._set(run, **self._merged(run, result))
        return _LRC_ENDS.get(end, _LRC_FAILED)

    async def _file(
        self, run: _LrcPulled, pulled: Any, confirm: Callable[[], Awaitable[None]]
    ) -> None:
        self._set(run, state="converting")
        await self._flush(run)
        done = run.out.segments_done + 1

        def robot_at(gaps: int, ms: int) -> RobotPullOut:  # added to what was filed before
            gaps, ms = min(gaps + run.base[2], ROBOT_FILLED_GAPS), ms + run.base[3]
            update = {"state": "filing", "segments_done": done, "filled_gaps": gaps}
            return run.out.model_copy(update={**update, "filled_ms": ms, "updated_at": utcnow()})

        run.out = await self._filing.file(run.target, pulled, confirm, robot_at)
        await self._flush(run)

    def _write_up(self, run: _LrcPulled) -> None:
        """Once: when the pull ends or the wait is over, whichever comes first."""
        if run.timer is not None:
            run.timer.cancel()
        if run.written or run.schedule is None:
            return
        run.written = True
        run.schedule(run.target.project_id, run.target.run_id)

    async def _leave(self, run: _LrcPulled) -> None:
        """At shutdown, a run not yet pulling: `left` (the robot keeps its copy for a Pull), one
        bounded flush, its write-up; one whose `record` was never answered is only written up.
        One gone meanwhile (released, or ended by its bound) was written up there."""
        if self._runs.pop(run.target.run_id, None) is not run:
            return
        if not run.pending:
            self._set(run, state="left")
            await self._stored(run)
        self._write_up(run)

    async def _stored(self, run: _LrcPulled) -> None:
        """At shutdown, one flush bounded by `_LRC_CLOSE_S`; an error logged, never raised."""
        try:
            await asyncio.wait_for(self._flush(run), _LRC_CLOSE_S)
        except Exception as exc:
            said = "robot pull state not stored at shutdown: run=%s error=%s"
            logger.warning(said, run.target.run_id, type(exc).__name__)

    async def _sweeping(self) -> None:
        while True:
            try:
                removed = await asyncio.to_thread(pc.sweep_pull_parts, self.captures.spool_dir)
                logger.info("robot pull parts swept: removed=%s", removed)
            except OSError as exc:  # the next pass tries again
                logger.warning("robot pull parts not swept: error=%s", type(exc).__name__)
            await asyncio.sleep(LRC_SWEEP_S)

    async def idle(self) -> None:  # until no pull and no state write is in flight
        while self._tasks:
            await asyncio.wait(set(self._tasks))

    async def aclose(self) -> None:
        """K34 (a): closed first, so nothing starts; each pull ended gracefully within a bound (its
        end state, flush, write-up), one not yet pulling left and written up; the rest cancelled."""
        self._closed = True
        for run in tuple(self._runs.values()):
            try:
                if run.pull:
                    run.pull.cancel()
                elif run.pull is None:
                    await self._leave(run)
            except Exception as exc:  # never raises: the rest is still ended
                said = "robot pull not ended at shutdown: run=%s error=%s"
                logger.warning(said, run.target.run_id, type(exc).__name__)
        if self._tasks:
            await asyncio.wait(set(self._tasks), timeout=_LRC_CLOSE_S)
        tasks = [*self._tasks, *([self._sweeper] if self._sweeper else [])]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks)
        self._sweeper = None
