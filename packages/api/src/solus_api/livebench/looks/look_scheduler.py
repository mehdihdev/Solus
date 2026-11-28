"""SOLUSDEV-330 P7-09: when SOL looks outside a turn (P7 spec 1.8; bench-sessions.md §16).

A finding of warning or worse, a scene-change change point on a camera, the cadence while a test
runs (the seam P9 switches on) and a watch's burst (`look_watch.py`) each hand one look to the look
function, billed to the camera session's owner, through the guards. It never judges a signal and
never calls a tool. Its hooks return at once; nothing here raises into the evaluator, the
narrator's fan-out or the event sink. A look's own finding never triggers a look (source `sol`,
rule `sol_look`, raised outside the evaluator). Records live in memory (a restart clears them);
logs name ids, counts and class names only. The record and its pure helpers live in
`look_sched_record.py`."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, Final, get_args
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.turn_context import PerceptionTurn
from solus_api.agent.vision.bench_look import LookCaller
from solus_api.graph import kinds
from solus_api.graph.buffer import TelemetryBuffer
from solus_api.graph.read_scope import system_view
from solus_api.livebench.local_media import LocalMediaRegistry
from solus_api.livebench.looks import look_types as lt
from solus_api.livebench.looks.look_evidence import keep_look
from solus_api.livebench.looks.look_guards import LookGuards
from solus_api.livebench.looks.look_live import (
    CameraSession,
    LiveCameras,
    cadence_refs,
    cadence_target,
    camera_session,
    camera_sessions_of,
    live_look_request,
    session_camera,
)
from solus_api.livebench.looks.look_sched_record import (
    LssAsk,
    LssRecord,
    LssSent,
    LssTrigger,
    lss_keep_cut,
    lss_moment,
    lss_nothing,
    lss_payload,
    lss_remember,
    lss_stale_cadence,
    lss_status,
    lss_stop_if_cut,
    lss_subjects,
    lss_team_of,
    lss_tell_routines,
    lss_timed,
    lss_triggers,
    lss_turn_counts,
)
from solus_api.livebench.looks.look_sched_record import (
    change_sink as change_sink,  # re-exported: the app imports the wrappers from here
)
from solus_api.livebench.looks.look_sched_record import (
    fan_out_raised as fan_out_raised,
)
from solus_api.livebench.looks.look_sched_record import (
    hold_looks as hold_looks,
)
from solus_api.livebench.looks.look_test_arms import (
    LookTestArms,
    look_arm_deadline,
    routine_moving_on,
    set_test_arm,
)
from solus_api.livebench.looks.look_types import LOOK_TIMEOUT_SCHEDULED_S, LOOK_TIMEOUT_TOOL_S
from solus_api.livebench.looks.look_watch import (
    LiveWatch,
    WatchLooked,
    WatchStarted,
    WatchState,
    end_watch,
    run_watch,
)
from solus_api.livebench.looks.still_broker import StillBroker
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.session_view_types import SessionView
from solus_api.livebench.sessions import SessionManager
from solus_api.models import GraphEntity, SolMode, User, utcnow
from solus_api.services.events import emit_event
from solus_api.storage import ArtifactStore

if TYPE_CHECKING:
    from solus_api.livebench.runs.capture import RunCaptureManager

logger = logging.getLogger(__name__)

_Hook = Callable[[UUID, list[UUID]], Awaitable[None]]
_Heard = tuple[UUID, UUID, UUID]  # (project, owner, root): one robot's heard finding ids
_Build = Callable[[AsyncSession, lt.StillDecoder], Awaitable[lt.LookRequest | lt.LookOutcome]]
_AfterRaise = Callable[[AsyncSession, UUID], Awaitable[None]]

#: how often a record's task checks that its session still lives
_LSC_TICK_S: Final = 1.0
_LSC_WATCHES_KEPT: Final = 256  # ended watches whose state can still be read
_LSC_HOUR: Final = 3600.0
#: how long the app's shutdown waits for looks' keeps and bookkeeping before cutting them
_LSC_CLOSE_S: Final = 10.0
#: a recorded look's build (the decode included): what the tool's timeout leaves past its call
_LSC_BUILD_S: Final = lt.LOOK_TOOL_TIMEOUT_S - LOOK_TIMEOUT_TOOL_S - 2
_LSC_NOTES: Final[Mapping[str, lt.LookNote]] = {note: note for note in get_args(lt.LookNote)}
#: the ceilings `rate_limit.exceeded` names (1.15) and the retry it states
_LSC_BUDGETS: Final[Mapping[str, tuple[str, int | None]]] = {
    "cap_reached": ("bench_look_session", None), "hourly": ("bench_look_hourly", 3600),
    "team_hourly": ("bench_look_team_hourly", 3600),
}  # fmt: skip


def _lsc_warn(what: str, ident: object, error: BaseException) -> None:
    logger.warning("%s: id=%s error=%s", what, ident, type(error).__name__)


class LookScheduler:
    """The app's one scheduler of looks outside a turn (`app.state.bench_looks`)."""

    def __init__(
        self, caller: LookCaller, sessionmaker: async_sessionmaker[AsyncSession],
        buffer: TelemetryBuffer, guards: LookGuards, *, now: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        mono: Callable[[], float] | None = None,
    ) -> None:  # fmt: skip
        """`now` (the wall clock) gives wire values only; the deadlines (the cadence, a retry,
        the spacing, a watch's end and next look) run on `mono`, by default the guards' own
        monotonic clock, so a step of the wall clock neither stretches nor cuts them."""
        self._caller, self._sessionmaker, self._clock = caller, sessionmaker, mono
        self._buffer, self._guards, self._now, self._sleep = buffer, guards, now, sleep
        self._manager: SessionManager | None = None
        self._media: LiveCameras | None = None  # the app's connections and the robots' ports
        self._broker = StillBroker()
        self._artifacts: ArtifactStore | None = None
        self._captures: RunCaptureManager | None = None
        self._decoder: lt.StillDecoder = lt.NO_DECODER
        self._records: dict[tuple[UUID, UUID], LssRecord] = {}
        self._arms = LookTestArms()  # the tests' arms of the cadence, keyed by input session
        self._heard: dict[_Heard, dict[UUID, None]] = {}
        self._drains: dict[_Heard, asyncio.Task[None]] = {}
        self._watches: dict[UUID, LiveWatch] = {}
        self._tails: dict[asyncio.Future[Any], UUID] = {}  # keeps and bookkeeping: look ids
        self._ceilings: dict[tuple[str, lt.GuardKey], float] = {}  # said at, monotonic
        self._closed = False

    def attach(
        self, *, manager: SessionManager, media: LocalMediaRegistry, broker: StillBroker,
        artifacts: ArtifactStore | None, captures: RunCaptureManager | None,
        decoder: lt.StillDecoder = lt.NO_DECODER,
    ) -> None:  # fmt: skip
        self._manager, self._media, self._broker = manager, LiveCameras(media, broker), broker
        self._artifacts, self._captures, self._decoder = artifacts, captures, decoder

    @property
    def decoder(self) -> lt.StillDecoder:
        return self._decoder

    def _mono(self) -> float:
        return (self._clock or self._guards.clock)()

    # --- the triggers and the seam ---
    def bound(self, view: SessionView) -> _Hook | None:
        """The session's `on_raised` partner: it only queues the ids and returns."""
        owner = view.owner_user_id
        if owner is None or view.sim or view.recorded:
            return None
        project = view.project_id

        async def on_raised(root_id: UUID, finding_ids: list[UUID]) -> None:
            self._hear_found((project, owner, root_id), finding_ids)

        return on_raised

    def hear_change(self, project_id: UUID, event: Mapping[str, Any], entity: UUID | None) -> None:
        """A scene-change change point on a camera; sync, never raises, never waits."""
        try:
            self._changed(project_id, event, entity)
        except Exception as error:
            _lsc_warn("look change unheard", project_id, error)

    def set_test_running(
        self, project_id: UUID, session_id: UUID, on: bool, until: datetime | None = None
    ) -> bool:
        """THE SEAM P9 calls (`look_test_arms.set_test_arm`): True when the session armed or
        disarmed is a live camera's. Only a camera's first live arm resets its 5 s clock."""
        record = set_test_arm(
            self._arms, project_id, session_id, on,
            record_of=partial(self._live_record, project_id),
            target_of=partial(cadence_target, self._manager, self._media, project_id, session_id),
            refs=cadence_refs(self._manager, project_id, session_id),
            deadline=look_arm_deadline(until, self._now(), self._mono()),
        )  # fmt: skip
        if record is not None:  # the clock is set by the camera's first live arm only
            first = on and self._arms.count(project_id, record.session_id, self._mono()) == 1
            self._rearm(record, reset=first)
        return record is not None

    def set_cadence(
        self, project: UUID, session: UUID, cadence_s: int
    ) -> lt.SessionLooksOut | None:
        if cadence_s != 0 and not lt.LOOK_CADENCE_MIN_S <= cadence_s <= lt.LOOK_CADENCE_MAX_S:
            return None
        record = self._live_record(project, session)
        if record is None:
            return None
        record.cadence_s = cadence_s
        self._rearm(record)
        return self.status(project, session)

    def _rearm(self, record: LssRecord, reset: bool = True) -> None:  # wakes the loop; `reset`:
        if reset:  # the next cadence look one period from now
            record.cadence_at = self._mono() + record.cadence_s
        record.wake.set()

    def status(self, project_id: UUID, session_id: UUID) -> lt.SessionLooksOut | None:
        try:
            cam = self.camera(project_id, session_id, None)
            if cam is None:
                return None
            key = (project_id, session_id)
            record = self._records.get(key) or LssRecord(project_id, session_id, cam.owner_id)
            armed = self._arms.armed(project_id, session_id, self._mono())
            return lss_status(record, self._guards.used(session_id), armed)
        except Exception as error:
            _lsc_warn("look status", session_id, error)
            return None

    def hold(self, project_id: UUID, user_id: UUID) -> None:
        self._guards.hold(project_id, user_id)

    def release(self, project_id: UUID, user_id: UUID) -> None:
        self._guards.release(project_id, user_id)

    # --- the tool's two looks ---
    async def look_now(
        self, project_id: UUID, session_id: UUID, *, asker: UUID, team_id: UUID,
        part_id: UUID | None, question: str | None, turn: PerceptionTurn | None,
        turn_id: UUID | None, mode: SolMode,
    ) -> lt.LookResult:  # fmt: skip
        """The tool's live look (trigger "asked"); the owner's only; never raises."""
        try:
            cam = self.camera(project_id, session_id, part_id)
            if cam is None or cam.owner_id != asker:
                return lss_nothing("not_live" if cam is None else "owner_only")
            refusal = await self._admit(session_id, asker, team_id, project_id)
            if refusal is not None:
                return lss_nothing(refusal)
            trigger = LssTrigger("asked", self._now(), cam.camera_id)
            ask = LssAsk(
                uuid4(), project_id, cam, team_id, trigger, mode, "look", LOOK_TIMEOUT_TOOL_S,
                question=question, turn=turn, turn_id=turn_id,
            )  # fmt: skip
            result, finding = await self._run_live(ask)
            return replace(result, finding_id=finding)
        except Exception as error:
            _lsc_warn("look now failed", session_id, error)
            return lss_nothing("failed")

    async def look_recording(
        self, project_id: UUID, run_id: UUID, *, asker: UUID, team_id: UUID, build: _Build,
        after_raise: _AfterRaise | None, turn: PerceptionTurn | None, turn_id: UUID | None,
        mode: SolMode,
    ) -> lt.LookResult:  # fmt: skip
        """The tool's recorded look, guarded per (run, asker); never raises (a cancel is raised
        again once the look is finished, counted and told). None starts once the app closes."""
        if self._closed:
            return lss_nothing("unavailable")
        bucket, look_id = (run_id, asker), uuid4()
        refusal = await self._admit(bucket, asker, team_id, project_id)
        if refusal is not None:
            return lss_nothing(refusal)
        sent, finding, ids = LssSent(), None, (look_id, run_id)
        try:
            finding = await self._recorded(build, after_raise, ids, sent, turn, turn_id, mode)
        except Exception as error:
            _lsc_warn(f"recorded look {look_id} failed", run_id, error)
        finally:
            result = sent.came_to()
            self._guards.finish(bucket=bucket, result=result)
            told = partial(lss_payload, look_id, "asked", result)
            counted = ids if result.called and not lss_turn_counts(turn) else None
            who, extra = (asker, team_id, project_id), {"run_id": str(run_id)}
            tail = self._told(sent, who, told, extra, counted)
            await self._after(sent, self._tail(tail, look_id))
        return replace(result, finding_id=finding)

    async def _recorded(
        self, build: _Build, after_raise: _AfterRaise | None, ids: tuple[UUID, UUID],
        sent: LssSent, turn: PerceptionTurn | None, turn_id: UUID | None, mode: SolMode,
    ) -> UUID | None:  # fmt: skip
        request = await self._built(build, ids)
        if isinstance(request, str):
            sent.result = lss_nothing(request)
            return None
        sent.entered(len(request.stills))
        sent.result = await self._caller.run_look(
            request, turn=turn, turn_id=turn_id, mode=mode, timeout_s=LOOK_TIMEOUT_TOOL_S,
            look_id=ids[0],
        )  # fmt: skip
        keeping = self._kept(request, sent.result, ids[0], after_raise)
        return await self._keeping(sent, keeping, ids[0])

    async def _built(
        self, build: _Build, ids: tuple[UUID, UUID]
    ) -> lt.LookRequest | lt.LookOutcome:
        """A recorded look's input, bounded so the whole look fits the tool's timeout."""
        try:
            async with asyncio.timeout(_LSC_BUILD_S), self._sessionmaker() as db:
                return await build(db, self._decoder)
        except TimeoutError:
            logger.warning("recorded look build too slow: look=%s run=%s", *ids)
            return "failed"

    # --- what a cancel cannot cut: a look's keeping and its bookkeeping (review 2, finding 9) ---
    def _tail[R](self, work: Coroutine[Any, Any, R], look: UUID) -> asyncio.Future[R]:
        """`work` as its own task, tracked until it ends; `aclose` awaits it, bounded."""
        task = asyncio.ensure_future(work)
        self._tails[task] = look
        task.add_done_callback(lambda done: self._tails.pop(done, None))
        return task

    async def _keeping(
        self, sent: LssSent, work: Coroutine[Any, Any, UUID | None], look: UUID
    ) -> UUID | None:
        """Once the model answered, keeping and filing run as their own task: a cancel stops
        only the waiting for it. A keep the shutdown cut is no finding for an uncancelled caller."""
        sent.keep = keep = self._tail(work, look)
        try:
            return await asyncio.shield(keep)
        except asyncio.CancelledError:
            if lss_keep_cut(keep):
                return None
            raise

    @staticmethod
    async def _after(sent: LssSent, tail: asyncio.Future[None]) -> None:
        """The caller waits for its bookkeeping (shielded) unless a cancel left the keep still
        running: then the bookkeeping waits for the keep, and the caller does not."""
        if sent.keep is None or sent.keep.done():
            await asyncio.shield(tail)

    async def _told(
        self, sent: LssSent, who: tuple[UUID, UUID, UUID],
        payload_of: Callable[[UUID | None], dict[str, Any]], extra: dict[str, Any],
        counted: tuple[UUID, UUID] | None = None,
    ) -> None:  # fmt: skip
        """A look's bookkeeping, after its keep: a recorded look's count on its run (when it was
        sent) and its one `bench.look`, with the finding the keep really came to."""
        keep, (user, team, project) = sent.keep, who
        if keep is not None:
            await asyncio.wait({keep})
            if keep.cancelled():  # only the shutdown cuts a keep: a cut look writes nothing
                return
        ok = keep is not None and keep.exception() is None
        found = keep.result() if keep is not None and ok else None
        if counted is not None:
            try:
                async with self._sessionmaker() as db:
                    await run_store.count_run_call(db, project, counted[1], "look")
                    await db.commit()
            except Exception as error:
                _lsc_warn(f"recorded look {counted[0]} uncounted", counted[1], error)
        await self._emit(user, team, project, "bench.look", extra | payload_of(found))

    # --- the watch (look_watch.py runs it; this is its host) ---
    async def start_watch(
        self, project_id: UUID, session_id: UUID, *, asker: UUID, team_id: UUID,
        part_id: UUID | None, seconds: int,
    ) -> WatchStarted | lt.LookOutcome:  # fmt: skip
        """A bounded burst of looks; returns at once (its task looks); never raises. The mode
        is read first: no await lies between the checks and the watch's start (one a record;
        none after `aclose`)."""
        try:
            mode = await self._mode_of(asker)
            cam = self.camera(project_id, session_id, part_id)
            if cam is None or cam.owner_id != asker:
                return "not_live" if cam is None else "owner_only"
            if not self._broker.has_port(project_id, session_id, cam.camera_id):
                return "no_picture"
            if lt.LOOK_SESSION_CAP - self._guards.used(session_id) < 1:
                return "cap_reached"
            record = self._record(project_id, session_id, asker)
            if record is None or (record.watch is not None and record.watch.running):
                return "failed" if record is None else "in_flight"
            span = max(1, min(lt.WATCH_SECONDS_MAX, seconds))
            ends_at = self._now() + timedelta(seconds=span)
            ids = (uuid4(), project_id, session_id, asker, team_id, cam.camera_id)
            watch = LiveWatch(*ids, ends_at, span, mode)
            self._watch_began(record, watch)
            return WatchStarted(watch.watch_id, ends_at, lt.WATCH_LOOKS_MAX)
        except Exception as error:
            _lsc_warn("watch not started", session_id, error)
            return "failed"

    def _watch_began(self, record: LssRecord, watch: LiveWatch) -> None:
        record.watch = self._watches[watch.watch_id] = watch
        while len(self._watches) > _LSC_WATCHES_KEPT:  # the oldest ended; a running one stays
            ended = next((k for k, w in self._watches.items() if not w.running), None)
            if ended is None:  # at most one running a record: bounded by LOOK_RECORDS_MAX
                break
            del self._watches[ended]
        running = run_watch(
            self, watch, broker=self._broker, guards=self._guards, now=self._now,
            sleep=self._sleep, mono=self._mono,
        )  # fmt: skip
        watch.task = asyncio.create_task(running, name=f"look-watch:{watch.watch_id}")

    def watch_state(self, project_id: UUID, watch_id: UUID, *, asker: UUID) -> WatchState | None:
        watch = self._watches.get(watch_id)
        if watch is None or watch.project_id != project_id or watch.asker != asker:
            return None
        return watch.state()

    def watch_alive(self, watch: LiveWatch) -> bool:
        return self.camera(watch.project_id, watch.session_id, watch.camera) is not None

    async def watch_look(self, watch: LiveWatch, stills: tuple[lt.LookStill, ...]) -> WatchLooked:
        cam = self.camera(watch.project_id, watch.session_id, watch.camera)
        if cam is None:
            return "not_live"
        refusal = await self._admit(watch.session_id, watch.asker, watch.team_id, watch.project_id)
        if refusal is not None:
            return refusal
        trigger = LssTrigger("watch", self._now(), watch.camera)
        ask = LssAsk(
            uuid4(), watch.project_id, cam, watch.team_id, trigger, watch.mode, "watch",
            LOOK_TIMEOUT_SCHEDULED_S, stills=stills,
        )  # fmt: skip
        return await self._run_live(ask)

    async def watch_told(self, watch: LiveWatch, kind: str, payload: dict[str, Any]) -> None:
        await self._emit(watch.asker, watch.team_id, watch.project_id, kind, payload)

    async def aclose(self) -> None:
        """Cancels every task of the scheduler (the app's shutdown); nothing raises."""
        self._closed = True
        records = [record.task for record in self._records.values()]
        tasks = (*self._drains.values(), *records, *(w.task for w in self._watches.values()))
        live = [task for task in tasks if task is not None and not task.done()]
        for task in live:
            task.cancel()
        await asyncio.gather(*live, return_exceptions=True)
        # keeps and bookkeeping are awaited, not cut, up to the bound: those that start during
        # the wait (a caller's bookkeeping after its keep) too
        deadline = (loop := asyncio.get_running_loop()).time() + _LSC_CLOSE_S
        while self._tails and (left := deadline - loop.time()) > 0:
            await asyncio.wait(set(self._tails), timeout=left)
        hung = list(self._tails)
        for tail in hung:
            logger.warning("look keeping cut at close: look=%s", self._tails.get(tail))
            tail.cancel()
        await asyncio.gather(*hung, return_exceptions=True)

    # --- finding a live camera session ---
    def camera(self, project: UUID, session: UUID, part: UUID | None) -> CameraSession | None:
        """The session's camera session (`look_live.session_camera`); none once closed."""
        if self._closed:
            return None
        return session_camera(self._manager, self._media, self._captures, project, session, part)

    def _record(self, project_id: UUID, session_id: UUID, owner: UUID) -> LssRecord | None:
        key = (project_id, session_id)
        record = self._records.get(key)
        if record is None and len(self._records) >= lt.LOOK_RECORDS_MAX:
            logger.warning("look record refused: session=%s full", session_id)
            return None
        record = record or self._records.setdefault(key, LssRecord(*key, owner))
        if record.task is None and not self._closed:
            record.task = asyncio.create_task(self._run_record(record), name=f"looks:{session_id}")
        return record

    def _live_record(self, project_id: UUID, session_id: UUID) -> LssRecord | None:
        cam = self.camera(project_id, session_id, None)
        return None if cam is None else self._record(project_id, session_id, cam.owner_id)

    @staticmethod
    def _trigger(record: LssRecord, trigger: LssTrigger) -> None:
        record.pending = trigger  # one pending at most: the newest
        record.wake.set()

    def _hear_found(self, key: _Heard, ids: list[UUID]) -> None:
        try:
            if self._closed:
                return
            lss_remember(self._heard.setdefault(key, {}), ids)
            if key not in self._drains:
                self._drains[key] = asyncio.create_task(self._drain(key), name="look-heard")
        except Exception as error:
            _lsc_warn("look findings unheard", key[2], error)

    async def _drain(self, key: _Heard) -> None:
        try:
            while ids := list(self._heard.pop(key, {})):
                try:
                    await self._found(key, ids)
                except Exception as error:
                    _lsc_warn("look findings unread", key[2], error)
        finally:
            self._drains.pop(key, None)

    async def _found(self, key: _Heard, ids: list[UUID]) -> None:
        """One trigger for the ids that may trigger a look, on the owner's camera session."""
        project, owner, root = key
        if self._manager is None or self._media is None:
            return
        find = partial(
            camera_session, self._manager, self._media, project_id=project, owner_id=owner,
            root_id=root, captures=self._captures,
        )  # fmt: skip
        if find(part_id=None) is None:
            return  # a dev replay, a serial session: the owner has no camera session here
        async with self._sessionmaker() as db:
            with system_view():  # the finding rows only; every part read is the owner's
                rows = await db.scalars(
                    select(GraphEntity).where(
                        GraphEntity.id.in_(ids), GraphEntity.project_id == project,
                        GraphEntity.kind == kinds.FINDING, GraphEntity.deleted_at.is_(None),
                    )
                )  # fmt: skip
                kept = [row for row in rows if lss_triggers(row.attrs)]
        subjects = lss_subjects(kept)
        named = (cam for s in subjects if (cam := find(part_id=s)) and cam.camera_id == s)
        cam = next(named, None) or find(part_id=None)
        record = None if cam is None else self._record(project, cam.session_id, owner)
        fresh = [] if record is None else [row for row in kept if row.id not in record.heard]
        if record is None or cam is None or not fresh:
            return
        lss_remember(record.heard, (row.id for row in fresh))
        moments = [m for row in fresh if (m := lss_moment(row.attrs.get("last_seen")))]
        moment = max(moments, default=self._now())
        self._trigger(record, LssTrigger("finding", moment, cam.camera_id, subjects))

    def _changed(self, project_id: UUID, event: Mapping[str, Any], entity: UUID | None) -> None:
        if self._closed or entity is None or self._manager is None or self._media is None:
            return
        name = str(event.get("signal")).rsplit(".", 1)[-1]
        moment = lss_moment(event.get("at"))
        if event.get("kind") != "change_point" or name != "scene_change" or moment is None:
            return
        held = camera_sessions_of(
            self._manager, self._media, project_id=project_id, camera_id=entity,
            captures=self._captures,
        )  # fmt: skip
        if len({cam.owner_id for cam in held}) > 1:
            logger.info("scene change on a camera of %d owners: camera=%s", len(held), entity)
            return
        # oldest first: the owner's newest session
        record = self._record(project_id, held[-1].session_id, held[-1].owner_id) if held else None
        if record is not None:
            self._trigger(record, LssTrigger("change", moment, entity))

    # --- a record's task ---
    async def _run_record(self, record: LssRecord) -> None:
        """The record's loop: a step that fails is logged and the loop goes on a tick later
        (its trigger stays pending; a session gone is still seen and its record dropped)."""
        try:
            while True:
                try:
                    if not await self._step(record):
                        return
                except Exception as error:
                    _lsc_warn("look step failed", record.session_id, error)
                    await self._sleep(_LSC_TICK_S)
        finally:
            record.task = None

    async def _step(self, record: LssRecord) -> bool:
        """One turn of the record's loop; False once its session no longer lives."""
        if self.camera(record.project_id, record.session_id, None) is None:
            await self._end(record)
            return False
        trigger = self._due(record)
        await (self._wait(record) if trigger is None else self._fire(record, trigger))
        return True

    def _cadence_on(self, record: LssRecord) -> bool:
        """A timed look may be due: armed, its gate open (a mapped arm's routine moves on its
        adapter, read each tick while closed), a period set and no watch running."""
        if record.cadence_s <= 0 or (record.watch is not None and record.watch.running):
            return False
        key, now = (record.project_id, record.session_id), self._mono()
        return self._arms.gate_open(*key, now, routine_moving_on)

    def _due(self, record: LssRecord) -> LssTrigger | None:
        now = self._mono()
        lss_stale_cadence(record, record.pending, self._cadence_on)  # a parked timed look too
        if record.retry_at is not None and now < record.retry_at:
            return None
        if record.pending is not None or not self._cadence_on(record):
            return record.pending
        if record.cadence_at is None:
            record.cadence_at = now + record.cadence_s
        if now < record.cadence_at:
            return None
        return lss_timed(record, now, self._now())

    async def _wait(self, record: LssRecord) -> None:
        now, wait = self._mono(), _LSC_TICK_S
        for at in (record.retry_at, record.cadence_at if self._cadence_on(record) else None):
            if at is not None and at > now:
                wait = min(wait, at - now)
        record.wake.clear()
        woken = asyncio.ensure_future(record.wake.wait())
        slept = asyncio.ensure_future(self._sleep(wait))
        try:
            await asyncio.wait({woken, slept}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            woken.cancel()
            slept.cancel()

    async def _fire(self, record: LssRecord, trigger: LssTrigger) -> None:
        team = await self._team_of(record)  # the last await before admit: the gate read again
        if lss_stale_cadence(record, trigger, self._cadence_on):
            return
        bucket, owner = record.session_id, record.owner_id
        refusal = self._guards.admit(bucket=bucket, user_id=owner, team_id=team, scheduled=True)
        if refusal in ("spacing", "in_flight"):  # merged: the newest fires when spacing allows
            now = self._mono()  # a look in flight: tried again a tick from now
            spaced = (now if record.admitted_at is None else record.admitted_at) + lt.LOOK_SPACING_S
            ready = spaced if refusal == "spacing" else now + _LSC_TICK_S
            record.pending = trigger
            record.retry_at = max(ready, now + 0.1)
            return
        record.pending = record.retry_at = None
        cam = self.camera(record.project_id, bucket, trigger.camera)
        if refusal is None and cam is None:
            self._guards.finish(bucket=bucket, result=lss_nothing("not_live"))
        elif refusal is None and cam is not None:
            record.said, record.note = set(), None
            args = (record.project_id, cam, team, trigger, None, "look", LOOK_TIMEOUT_SCHEDULED_S)
            await self._run_live(LssAsk(uuid4(), *args))
        else:
            await self._ceiling(refusal or "", bucket, owner, team, record.project_id)
        reason: str | None = self._guards.note(bucket)
        if reason is None and refusal in ("hourly", "team_hourly") and refusal not in record.said:
            reason = refusal  # the hourly ceilings have no note word: said here
        if reason is not None:
            await self._skipped(record, team, reason)

    async def _team_of(self, record: LssRecord) -> UUID:
        return await lss_team_of(record, self._sessionmaker)

    async def _skipped(self, record: LssRecord, team: UUID, reason: str) -> None:
        """A scheduled trigger refused: said once a record and reason (note, log, event)."""
        record.said.add(reason)
        record.note = _LSC_NOTES.get(reason, record.note)
        logger.info("scheduled look skipped: session=%s reason=%s", record.session_id, reason)
        payload = {"session_id": str(record.session_id), "reason": reason}
        await self._emit(record.owner_id, team, record.project_id, "bench.look_skipped", payload)

    async def _end(self, record: LssRecord) -> None:
        """The session ended: its record and bucket are forgotten, its watch ends."""
        if self._records.get((record.project_id, record.session_id)) is record:
            del self._records[(record.project_id, record.session_id)]
        self._guards.forget(record.session_id)
        self._arms.forget(record.project_id, record.session_id)
        watch = record.watch
        if watch is not None and watch.running and watch.task is not None:
            watch.task.cancel()
            await asyncio.gather(watch.task, return_exceptions=True)
            await end_watch(self, watch, "session_ended")

    # --- one admitted look ---
    async def _admit(
        self, bucket: lt.GuardKey, user: UUID, team: UUID, project: UUID
    ) -> lt.LookOutcome | None:
        """A look a person asked for (the tool's, a watch's): admitted, or refused and said."""
        refusal = self._guards.admit(bucket=bucket, user_id=user, team_id=team, scheduled=False)
        if refusal is not None:
            await self._ceiling(refusal, bucket, user, team, project)
        return refusal

    async def _run_live(self, ask: LssAsk) -> tuple[lt.LookResult, UUID | None]:
        """An admitted look: built as the owner, sent, kept, counted, finished, told (a cancel
        is raised again once that is done)."""
        session_id = ask.cam.session_id
        record = self._record(ask.project_id, session_id, ask.cam.owner_id)
        if record is not None:
            record.in_flight, record.admitted_at = ask.cam.camera_id, self._mono()
        sent, finding = LssSent(), None
        try:
            finding = await self._live(ask, sent)
        except Exception as error:
            _lsc_warn(f"look {ask.look_id} failed", session_id, error)
        finally:
            result = sent.came_to()
            self._guards.finish(bucket=session_id, result=result)
            if record is not None:
                record.in_flight, record.last_at = None, self._now()
            self._live_counted(ask, result)
            told = partial(lss_payload, ask.look_id, ask.trigger.kind, result)
            who = (ask.cam.owner_id, ask.team_id, ask.project_id)
            tail = self._told(sent, who, told, {"session_id": str(session_id)})
            await self._after(sent, self._tail(tail, ask.look_id))
        return result, finding

    def _live_counted(self, ask: LssAsk, result: lt.LookResult) -> None:
        """A sent live look on its session's ledger (a turn that counts its calls counts it)."""
        if not result.called or lss_turn_counts(ask.turn) or self._manager is None:
            return
        try:
            self._manager.note_model_call(ask.project_id, ask.cam.session_id, ask.kind)
        except Exception as error:
            _lsc_warn(f"look {ask.look_id} uncounted", ask.cam.session_id, error)

    async def _live(self, ask: LssAsk, sent: LssSent) -> UUID | None:
        async with self._sessionmaker() as db:
            request = await live_look_request(
                db, ask.cam, team_id=ask.team_id, buffer=self._buffer, broker=self._broker,
                project_id=ask.project_id, moment=ask.trigger.moment, trigger=ask.trigger.kind,
                subjects=ask.trigger.subjects, question=ask.question, watch_stills=ask.stills,
            )  # fmt: skip
            owner = await db.get(User, ask.cam.owner_id) if ask.mode is None else None
        if isinstance(request, str):
            sent.result = lss_nothing(request)
            return None
        mode = ask.mode or (SolMode.GUIDE if owner is None else owner.sol_mode)
        sent.entered(len(request.stills))
        sent.result = await self._caller.run_look(
            request, turn=ask.turn, turn_id=ask.turn_id, mode=mode, timeout_s=ask.timeout_s,
            look_id=ask.look_id,
        )  # fmt: skip
        keeping = self._kept(request, sent.result, ask.look_id)
        return await self._keeping(sent, keeping, ask.look_id)

    async def _kept(
        self, request: lt.LookRequest, result: lt.LookResult, look: UUID,
        after_raise: _AfterRaise | None = None,
    ) -> UUID | None:  # fmt: skip
        """The look's finding kept (and filed in its run); a failure here is logged and never
        throws away the result already obtained."""
        if result.outcome != "raised" or self._artifacts is None:
            return None
        try:
            async with self._sessionmaker() as db:  # keep_look commits the session it is given
                finding = await keep_look(db, self._artifacts, request, result, look_id=look)
        except Exception as error:
            _lsc_warn(f"look {look} not kept", request.bucket, error)
            return None
        lss_stop_if_cut(look)
        if finding is not None and not request.recorded:
            await lss_tell_routines(request, finding)
        if finding is not None and after_raise is not None:
            try:
                async with self._sessionmaker() as db:
                    await after_raise(db, finding)
                    await db.commit()
            except Exception as error:
                _lsc_warn(f"look {look} finding {finding} not filed", request.bucket, error)
        return finding

    async def _mode_of(self, user_id: UUID) -> SolMode:
        async with self._sessionmaker() as db:
            user = await db.get(User, user_id)
        return SolMode.GUIDE if user is None else user.sol_mode

    async def _ceiling(
        self, why: str, bucket: lt.GuardKey, user: UUID, team: UUID, project: UUID
    ) -> None:
        """`rate_limit.exceeded` for a look refused by the cap or a ceiling, once an hour for
        each: the cap's bucket (a session; a recording's run and person), the person, the team.
        The hour runs on the monotonic clock, as every deadline here."""
        named = _LSC_BUDGETS.get(why)
        if named is None:
            return
        whose: dict[str, lt.GuardKey] = {"cap_reached": bucket, "hourly": user}
        key, now = (named[0], whose.get(why, team)), self._mono()
        said = self._ceilings.get(key)
        if said is not None and now - said < _LSC_HOUR:
            return
        self._ceilings = {k: at for k, at in self._ceilings.items() if now - at < _LSC_HOUR}
        self._ceilings[key] = now
        payload = {"budget": named[0], "retry_after_seconds": named[1]}
        await self._emit(user, team, project, "rate_limit.exceeded", payload)

    async def _emit(
        self, user_id: UUID, team: UUID, project: UUID, kind: str, payload: dict[str, Any]
    ) -> None:
        """One data event in its own short transaction, as the billed person; never raises."""
        try:
            async with self._sessionmaker() as db:
                user = await db.get(User, user_id)
                if user is not None:
                    emit_event(
                        db, user=user, event_type=kind, team_id=team, project_id=project,
                        payload=payload,
                    )  # fmt: skip
                    await db.commit()
        except Exception as error:
            _lsc_warn(f"look event {kind} unsaved", project, error)
