"""`bench.run_test`'s service halves (SOLUSDEV-330 P9-11, spec 1.9): a saved test runs IN
SIMULATION, in the caller's own world Solus started. `start_test` opens a listening session on it
(or uses the caller's own), records it, arms the look seam, marks the test running and answers the
routine call SOL makes next, from the STORED routine; it calls no tool and moves nothing, and a
failure after the open undoes only what it opened. `judge_test_run` (the starter's only) finds the
sim Run that call filed, waits the settle and lets the verdict FILTER the window evaluator's
findings of that session (no rule runs here). Every read is the member's bound scope (decision 17).
Refusals are fixed sentences with one log line of ids and a fixed reason. No simulator is named
here: the provider is the ledger row's word."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final, get_args
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import single_line
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.agent.turn_context import current_action_mode
from solus_api.contracts.action_gate import SCENE_NODE_KINDS
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.live import graph_changed_frame
from solus_api.graph.read_scope import current_scope
from solus_api.hardware.store import PART_KINDS, robot_root
from solus_api.livebench.bench_session_service import close_bench_session, open_bench_session
from solus_api.livebench.bench_subject_types import BenchActor, BenchDeps
from solus_api.livebench.findings.rules import SIGNAL_RULES
from solus_api.livebench.findings.session_check_types import PartCheck, SessionChecks
from solus_api.livebench.findings.session_checks import rule_applies, visible_checks
from solus_api.livebench.runs.models import SimRunInfo
from solus_api.livebench.runs.run_recording_service import start_recording, stop_recording
from solus_api.livebench.runs.store import RUN_KIND
from solus_api.livebench.sessions import SessionNotFoundError
from solus_api.livebench.sim_runs import robot_of_part
from solus_api.livebench.sim_tests import sim_test_types as stt
from solus_api.livebench.sim_tests.look_cadence import look_cadence, set_cadence
from solus_api.livebench.sim_tests.sim_test_attached import SIM_TEST_SEATS, SimTestSeat
from solus_api.livebench.sim_tests.sim_test_store import ALREADY_RUNNING as ALREADY_RUNNING
from solus_api.livebench.sim_tests.sim_test_store import (
    TEST_CHANGED,
    TEST_NOT_FOUND,
    LoadedTest,
    load_test,
    mark_running,
    tests_running_on,
    write_result,
)
from solus_api.livebench.sim_tests.sim_test_verdict import JudgeInput, SessionFinding, judge_test
from solus_api.models import GraphEntity, utcnow
from solus_api.services.events import emit_event
from solus_api.services.physical_robots import GraphChangeCounts
from solus_api.simulation.providers.external_providers import ROUTINE_TOOL
from solus_api.simulation.sessions_ledger import SessionsLedger, SimSessionRecord

if TYPE_CHECKING:
    from solus_api.livebench.bench_router import BenchSessionIn

logger = logging.getLogger("solus.livebench.sim_tests.runner")

PART_HIDDEN: Final = "This test names a part you cannot see; it cannot run for you."
NOT_VALID: Final = "This test is not valid any more; save it again."
NEED_WORLD: Final = (
    "No world Solus started for you is running here. Start one with your simulator tools (list "
    "your worlds, open one, put the model in it), then call bench.run_test again."
)
TEAMMATE_WORLD: Final = (
    "A world Solus started for a teammate is running in this project; a test runs in your own "
    "world."
)
NO_STREAM: Final = "This simulator cannot stream to the bench."
SESSION_BUSY: Final = "Another test is running in this simulation. Wait for it to finish."
UNMAPPED: Final = (
    "A part of this test has no joint in this world; map it with sim.map_to_parts first."
)
SEVERAL_MODELS: Final = (
    "The parts of this test answer to more than one model in this world; map them to one model."
)
NOT_RUNNING: Final = "This test is not running."
NOT_YOURS: Final = "This test was started by a teammate; they judge it."
NOT_YET: Final = (
    "The routine has not filed its run yet; call bench.run_test with step judge again when it "
    "returns. If the routine has ended without filing a run, the test ends not judged when its "
    "time is up."
)
NO_ROBOT_TO_FILE: Final = (
    "A test's run can be filed only for a robot: neither this simulation model nor a part the "
    "test drives belongs to one. Nothing was started."
)
NO_WORLD_NAME: Final = (
    "The world Solus started has no name Solus can read; open it again with your simulator tools."
)
CHANGED_WHILE_STARTING: Final = TEST_CHANGED  # the store's refusal of an edit since the load
GUIDE_REFUSED: Final = (
    "bench.run_test acts on the bench and this turn only explains: describe the step instead of "
    "running it."
)
JUDGE_NEXT: Final = "Call bench.run_test with step judge when it returns."
JUDGE_SETTLE_SECONDS: Final = 3.0  # the default 1 s window closes and its tick commits
JUDGE_LIST_RUNS: Final = 16  # sim Runs read per judge
JUDGE_FINDINGS: Final = 512  # findings read per judge
TEST_STARTED_EVENT: Final = "bench.test_started"
TEST_JUDGED_EVENT: Final = "bench.test_judged"
_STR_ALIASES: Final = "sim_aliases"  # = agent/tools/sim_mapping.ALIASES (a test pins it)
_STR_NAME: Final = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")  # a world, model or joint
_STR_SEVERITIES: Final = frozenset({"info", "warning", "critical"})
_STR_ANSWERED: Final = {"verdict", "reason", "failing", "failing_count", "run_id", "sim_run_id"}
_STR_EVENT_KEYS: Final = {"verdict", "failing_count", "reason", "where"}
_Code = ToolErrorCode
#: A refusal's code by its sentence (spec 1.9); every other sentence is UNAVAILABLE.
_STR_CODE_OF: Final = {
    **dict.fromkeys((TEST_NOT_FOUND, PART_HIDDEN), _Code.NOT_FOUND),
    **dict.fromkeys((NOT_VALID, SEVERAL_MODELS, NOT_RUNNING, NOT_YOURS), _Code.INVALID_ARGS),
    GUIDE_REFUSED: _Code.UNAUTHORIZED,
    SESSION_BUSY: _Code.UNAVAILABLE,
}
_STR_STATUS_CODE: Final = {404: _Code.NOT_FOUND, 422: _Code.INVALID_ARGS}

Clock = Callable[[], datetime]
Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class _StrOpened:
    """What a start opened, so a failure, an expiry or a judge undoes exactly that."""

    session_id: UUID
    opened_session: bool
    expires_at: datetime  # the mark's: with the entry, the test's seat on the session
    run_id: UUID | None = None  # the recording THIS test started
    armed: bool = False


@dataclass(frozen=True)
class _StrRoute:
    """The world a test runs in, the one model its driven parts move, and the routed call."""

    record: SimSessionRecord
    model: str
    call: dict[str, Any]


@dataclass(frozen=True)
class _StrCall:
    """One call: the bench's services, the member's database session, the member, the test."""

    deps: BenchDeps
    db: AsyncSession
    actor: BenchActor
    entry_id: UUID

    def refused(self, sentence: str, reason: str, code: _Code | None = None) -> Exception:
        user, entry = self.actor.user.id, self.entry_id
        logger.info("sim test refused entry_id=%s user_id=%s reason=%s", entry, user, reason)
        return ToolException(sentence, code=code or _STR_CODE_OF.get(sentence, _Code.UNAVAILABLE))

    def service_refused(self, exc: APIError) -> Exception:
        """A bench service's refusal: its own author-written sentence, on one line."""
        code = _STR_STATUS_CODE.get(exc.status_code, _Code.UNAVAILABLE)
        return self.refused(single_line(exc.message, 300), exc.code, code)

    def emit(self, event_type: str, payload: dict[str, Any]) -> None:
        actor = self.actor
        ids = {"team_id": actor.team_id, "project_id": actor.project_id}
        emit_event(self.db, user=actor.user, event_type=event_type, payload=payload, **ids)

    async def publish(self) -> None:
        """`graph.changed` for the test's node, after the commit; a failed send is logged."""
        hub, project_id = self.deps.hub, self.actor.project_id
        counts, at = GraphChangeCounts(entities_updated=1), utcnow().isoformat()
        frame = graph_changed_frame(
            project_id=project_id, source_id=None, sync_id=None, counts=counts, at=at
        )
        try:
            if hub is not None:
                await hub.publish(project_id, frame)
        except Exception as exc:  # noqa: BLE001 — the result is committed; a refresh is not
            logger.warning("sim test publish failed error=%s", type(exc).__name__)

    def guide(self) -> None:
        """A Guide turn only explains: a tool that acts with no card refuses it itself."""
        if current_action_mode() == "guide":
            raise self.refused(GUIDE_REFUSED, "guide")

    async def load(self) -> LoadedTest:
        try:
            return await load_test(self.db, self.actor.project_id, self.entry_id)
        except APIError as exc:
            missing = exc.status_code == 404
            raise self.refused(TEST_NOT_FOUND if missing else NOT_VALID, exc.code) from None

    async def cleanup(self, opened: _StrOpened, now: datetime) -> None:
        """Stop the recording THIS test started (no other test uses it: the judge leaves every
        session recording out), then leave the session's seats (`sim_test_attached`), which
        decide in the same step whether this test closes it: the last unexpired test to end on
        a session a test opened closes it, unless a person attached to it. The transaction ends
        first, quietly: a recording's stop waits for its final save, which takes the project's
        lock elsewhere, and no lock is held at the stop or the close."""
        deps, db, actor, session_id = self.deps, self.db, self.actor, opened.session_id
        if not await _str_quietly("commit", session_id, db.commit):  # no lock is kept either
            await self.reset(session_id)
        if (run_id := opened.run_id) is not None:
            stop = lambda: stop_recording(deps, db, actor, run_id=run_id)  # noqa: E731
            await _str_quietly("stop_recording", session_id, stop)
        seat = SimTestSeat(self.entry_id, opened.expires_at)
        left = SIM_TEST_SEATS.leave(
            deps.manager, actor.project_id, session_id, seat, now, opened=opened.opened_session
        )
        if left == "in_use":
            logger.info(
                "sim test close skipped entry_id=%s session_id=%s reason=session_in_use",
                self.entry_id,
                session_id,
            )
        if left != "close":
            return
        try:
            close = lambda: close_bench_session(deps, db, actor, session_id)  # noqa: E731
            await _str_quietly("close_session", session_id, close)
        finally:
            SIM_TEST_SEATS.closed(actor.project_id, session_id)

    async def reset(self, session_id: UUID) -> None:
        """Roll the transaction back (it may be unusable, it may hold a lock) and read the member
        again: a rollback expires them, and a stop's or a close's events read them."""
        db, user = self.db, self.actor.user
        await _str_quietly("rollback", session_id, db.rollback)
        if user in db:
            await _str_quietly("refresh", session_id, lambda: db.refresh(user))

    async def disarm(self, opened: _StrOpened, now: datetime) -> None:
        """Once THIS test's own mark is cleared (or rolled back): the seam is switched off only
        when no other test of the project runs on the session (a shared one stays on)."""
        if not opened.armed:
            return
        project_id, session_id = self.actor.project_id, opened.session_id
        if await tests_running_on(self.db, project_id, session_id, now) == 0:
            set_cadence(look_cadence(self.deps), project_id, session_id, False)

    async def store_result(
        self, loaded: LoadedTest, result: stt.JudgedResult, ran: _StrOpened | None, now: datetime
    ) -> stt.JudgedResult:
        """Under a fresh lock, for the mark `loaded` holds: a test edited since it ran is
        answered `test_changed` (verdict rule 1) and stamped nothing; the seam is disarmed only
        when this mark was the one cleared. Answers the result as it is answered."""
        project_id, entry_id = self.actor.project_id, self.entry_id
        written = await write_result(self.db, project_id, entry_id, loaded.test, result)
        if written == "changed":
            result = _str_changed(result)
        if ran is not None and written != "replaced":
            await self.disarm(ran, now)
        judged = result.model_dump(mode="json", include=_STR_EVENT_KEYS)
        self.emit(TEST_JUDGED_EVENT, {"entry_id": str(self.entry_id), **judged})
        await self.db.commit()
        await self.publish()
        return result


async def _str_quietly(step: str, session_id: UUID, act: Callable[[], Awaitable[object]]) -> bool:
    """One cleanup step; answers whether it went through."""
    try:
        await act()
    except Exception as exc:  # noqa: BLE001 — a cleanup step never stops the others
        error, code = type(exc).__name__, getattr(exc, "code", None)
        logger.warning("sim test %s refused session_id=%s %s %s", step, session_id, error, code)
        return False
    return True


def _str_changed(result: stt.JudgedResult) -> stt.JudgedResult:
    """The answer for a test edited while it was judged: not judged, `test_changed`."""
    changed = {"verdict": "not_judged", "reason": "test_changed", "failing": [], "failing_count": 0}
    return stt.JudgedResult.model_validate({**result.model_dump(), **changed})


def _str_of_mark(running: stt.RunningMark) -> _StrOpened:
    run_id = running.run_id if running.opened_recording else None
    opened = running.opened_session
    return _StrOpened(running.session_id, opened, running.expires_at, run_id, armed=True)


def _str_joint(attrs: Mapping[str, Any], provider: str, world: str) -> tuple[str, str] | None:
    """The first alias of this provider naming `<world>/<model>/<joint>`: (model, joint)."""
    rows = attrs.get(_STR_ALIASES)
    for row in rows if isinstance(rows, list) else ():
        device = row.get("device_id") if isinstance(row, Mapping) else None
        if not isinstance(device, str) or row.get("provider") != provider:
            continue
        pieces = device.split("/")
        named = len(pieces) == 3 and all(_STR_NAME.fullmatch(piece) for piece in pieces)
        if named and pieces[0] == world:
            return pieces[1], pieces[2]
    return None


def _str_call(
    record: SimSessionRecord, model: str, spec: stt.BenchTestSpec, joint_of: Mapping[UUID, str]
) -> dict[str, Any]:
    """Step 9: the routed call from the STORED routine, every routine key present (an unused
    one null), numbers as floats, the joints of the DRIVEN parts in part order."""
    routine, sweep = spec.routine, spec.routine.sweep
    waypoints = [
        {"t_s": float(p.t_s), "positions": {joint_of[t.part_id]: float(t.rad) for t in p.targets}}
        for p in routine.waypoints or ()
    ]
    swept = sweep and {
        "joint": joint_of[sweep.part_id],
        "lower": float(sweep.lower_rad),
        "upper": float(sweep.upper_rad),
        "speed_rad_s": float(sweep.speed_rad_s),
    }
    return {
        "session_id": record.session_id,
        "model": model,
        "routine": routine.kind,
        "duration_s": float(routine.duration_s),
        "joints": [joint_of[part] for part in stt.driven_parts(spec)],
        "waypoints": None if routine.waypoints is None else waypoints,
        "sweep": swept or None,
    }


def _str_streamable() -> frozenset[str]:
    """The providers the bench can open a session of: the tags of the session body's configs."""
    from solus_api.livebench.bench_router import BenchSessionIn  # it imports the service

    configs = get_args(BenchSessionIn.model_fields["config"].annotation)
    tags = (get_args(config.model_fields["provider"].annotation) for config in configs)
    return frozenset(tag for found in tags for tag in found if isinstance(tag, str))


def _str_filed(routed: Mapping[str, Any]) -> dict[str, Any]:
    """The routed call as the sim branch files it on the Run (`attrs.sim.routine`)."""
    return {key: value for key, value in routed.items() if key != "session_id"}


class _StrStart(_StrCall):
    """Spec 1.9 start's steps, in the member's bound scope."""

    async def parts(self, spec: stt.BenchTestSpec) -> dict[UUID, dict[str, Any]]:
        """Every part of the test (driven and watched), live and in the member's scope, with its
        attrs; else `PART_HIDDEN`, which names no part."""
        wanted = set(spec.part_ids)
        rows = await self.db.execute(
            select(GraphEntity.id, GraphEntity.attrs).where(
                current_scope(self.actor.project_id).entity_predicate(),
                GraphEntity.id.in_(wanted),
                GraphEntity.kind.in_(PART_KINDS),
                GraphEntity.deleted_at.is_(None),
            )
        )
        found = {part_id: dict(attrs or {}) for part_id, attrs in rows}
        if set(found) != wanted:
            raise self.refused(PART_HIDDEN, "part_hidden")
        return found

    async def take_over_expired(self, loaded: LoadedTest, now: datetime) -> None:
        """Step 5: a running mark refuses; an expired one is judged `not_finished` (verdict rule
        3) and cleared. Only the starter's own expiry stops what that start opened; the seam is
        disarmed whoever takes it over (`disarm`'s guard: no other unexpired test on it)."""
        test = loaded.test
        if (running := test.running) is None:
            return
        if stt.is_running(test, now):
            raise self.refused(ALREADY_RUNNING, "running")
        own = _str_of_mark(running) if running.started_by == self.actor.user.id else None
        if own is not None:
            await self.cleanup(own, now)
        fingerprint = running.fingerprint  # what ran: the verdict answers `not_finished` for it
        unrun = JudgeInput(test.spec, fingerprint, running, now, (), {}, None, False, fingerprint)
        await self.store_result(loaded, judge_test(unrun), _str_of_mark(running), now)

    async def world(self, ledger: SessionsLedger) -> SimSessionRecord | None:
        """Step 6: the caller's own live world Solus started, the first the bench can stream
        (`NO_STREAM` when they own only others); a teammate's refuses; none routes."""
        rows = await ledger.running(project_id=self.actor.project_id)
        owned = [row for row in rows if row.owner == "sol" and row.ended_at is None]
        mine = [row for row in owned if row.created_by == self.actor.user.id]
        if not mine:
            if owned:
                raise self.refused(TEAMMATE_WORLD, "teammate_world")
            return None
        streams = _str_streamable()
        own = next((row for row in mine if row.provider in streams), None)
        if own is None:
            raise self.refused(NO_STREAM, "no_stream")
        return own

    def route(
        self, record: SimSessionRecord, spec: stt.BenchTestSpec, parts: Mapping[UUID, Any]
    ) -> _StrRoute:
        """Steps 7 and 8: the world's name first (aliases are keyed by it), then the DRIVEN
        parts' joints (a watched part needs none) on one model."""
        if (world := record.scene_name) is None:
            raise self.refused(NO_WORLD_NAME, "no_world_name")
        joints = {p: _str_joint(parts[p], record.provider, world) for p in stt.driven_parts(spec)}
        named = {part: found for part, found in joints.items() if found is not None}
        if unmapped := ", ".join(str(part) for part in joints if part not in named):
            sentence = f"{UNMAPPED} Unmapped part ids: {unmapped}."
            raise self.refused(sentence, "unmapped", _Code.INVALID_ARGS)
        if len(models := {model for model, _ in named.values()}) != 1:
            raise self.refused(SEVERAL_MODELS, "several_models")
        model = models.pop()
        joint_of = {part: joint for part, (_, joint) in named.items()}
        return _StrRoute(record, model, _str_call(record, model, spec, joint_of))

    async def fileable(self, spec: stt.BenchTestSpec) -> None:
        """The run hook files a Run only for a robot: the model the routine ran on is bound to
        one, or a part it moved belongs to one (`sim_runs.record_sim_run`). Which model the
        routine tool names is not known here, so any live simulation model of the project bound
        to a live robot counts; else a driven part must belong to one."""
        project_id, db = self.actor.project_id, self.db
        bound = await db.scalars(
            select(GraphEntity.attrs["robot_id"].astext)
            .where(
                GraphEntity.project_id == project_id,
                GraphEntity.kind.in_(SCENE_NODE_KINDS),
                GraphEntity.deleted_at.is_(None),
                GraphEntity.attrs["robot_id"].astext.is_not(None),
            )
            .limit(JUDGE_LIST_RUNS)
        )
        for robot in bound:
            with contextlib.suppress(ValueError, APIError):
                await robot_root(db, project_id, UUID(robot))
                return
        for part in stt.driven_parts(spec):
            if await robot_of_part(db, project_id, part) is not None:
                return
        raise self.refused(NO_ROBOT_TO_FILE, "no_robot")

    def body(self, route: _StrRoute) -> BenchSessionIn:
        from solus_api.livebench.bench_router import BenchSessionIn  # it imports the service

        record = route.record
        config = {"provider": record.provider, "world": record.scene_name, "model": route.model}
        try:
            return BenchSessionIn.model_validate({"mode": "sim", "config": config})
        except ValidationError:
            raise self.refused(NO_STREAM, "no_stream") from None

    async def record(self, session_id: UUID, name: str, route: _StrRoute) -> UUID | None:
        """Step 12: a recording of the session, no card. No recorder, or a session that already
        records, leaves it None and the test still runs (logged by its code, never its text)."""
        record, routine = route.record, _str_filed(route.call)
        sim = SimRunInfo(
            provider=record.provider, scene_ref=record.scene_ref or None, routine=routine
        )
        title, held = single_line(f"Test · {name}", 120), [session_id]
        try:
            run = await start_recording(
                self.deps, self.db, self.actor, held, title, origin="sim", sim=sim
            )
        except APIError as exc:
            logger.info("sim test recording refused session_id=%s code=%s", session_id, exc.code)
            return None
        run_id: UUID = run.id
        return run_id

    def mark(
        self, loaded: LoadedTest, route: _StrRoute, opened: _StrOpened, now: datetime
    ) -> stt.RunningMark:
        return stt.RunningMark(
            session_id=opened.session_id,
            run_id=opened.run_id,
            started_by=self.actor.user.id,
            started_at=now,
            expires_at=opened.expires_at,
            fingerprint=loaded.test.fingerprint,
            routed_digest=stt.routed_digest(_str_filed(route.call)),
            provider=route.record.provider,
            opened_session=opened.opened_session,
            opened_recording=opened.run_id is not None,
            scene_ref=route.record.scene_ref or None,
        )

    async def claim(self, session_id: UUID, now: datetime) -> None:
        """One test at a time on a session: counted under the project's lock in the transaction
        that then stores this test's mark, so two racing starts cannot both pass."""
        project_id, entry_id = self.actor.project_id, self.entry_id
        if await tests_running_on(self.db, project_id, session_id, now, excluding=entry_id):
            raise self.refused(SESSION_BUSY, "session_busy")

    async def undo(self, opened: _StrOpened, now: datetime) -> None:
        """After a failure (or a cancel) past the open, what this start did is undone and
        committed. The open and the recording are committed already, so the transaction is
        rolled back (it may hold this start's mark and the lock) and the member read again
        (`reset`). The seam is disarmed only if this start armed it."""
        session_id, db = opened.session_id, self.db
        await self.reset(session_id)
        await self.cleanup(opened, now)  # leaves this start's seat, entered at its open
        await _str_quietly("disarm", session_id, lambda: self.disarm(opened, now))
        await _str_quietly("commit", session_id, db.commit)

    async def undone(self, opened: _StrOpened, now: datetime) -> None:
        """`undo`, shielded: a cancel that arrives meanwhile waits for it and is raised after."""
        task = asyncio.ensure_future(self.undo(opened, now))
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError

    async def launch(self, loaded: LoadedTest, route: _StrRoute, now: datetime) -> dict[str, Any]:
        """Steps 11 to 15: open (or use the caller's own session), record, mark, arm, answer. The
        seam is armed only once the mark is stored, under the project's lock until the commit."""
        body, project_id = self.body(route), self.actor.project_id
        grace = timedelta(seconds=loaded.test.spec.routine.duration_s + stt.RUN_GRACE_SECONDS)
        seat = SimTestSeat(self.entry_id, now + grace)  # entered as the open returns
        try:
            started = await open_bench_session(self.deps, self.db, self.actor, body, for_test=seat)
        except APIError as exc:
            raise self.service_refused(exc) from None
        opened = _StrOpened(started.record.id, not started.attached, seat.expires_at)
        ids = {"entry_id": str(self.entry_id), "session_id": str(opened.session_id)}
        try:
            await self.db.commit()  # the open is kept (its event pairs the undo's close's)
            opened = replace(
                opened, run_id=await self.record(opened.session_id, loaded.name, route)
            )
            await self.db.commit()  # the recording is kept: an undo stops it
            mark = self.mark(loaded, route, opened, now)
            await self.claim(opened.session_id, now)
            await mark_running(self.db, project_id, self.entry_id, mark, now)
            cadence, until = look_cadence(self.deps), opened.expires_at
            set_cadence(cadence, project_id, opened.session_id, True, until=until)
            opened = replace(opened, armed=True)
            self.emit(TEST_STARTED_EVENT, ids)
            await self.db.commit()
        except APIError as exc:
            await self.undone(opened, now)
            raise self.service_refused(exc) from None
        except (Exception, asyncio.CancelledError):
            await self.undone(opened, now)
            raise
        await self.publish()
        next_tool = ROUTINE_TOOL.format(target=route.record.provider)
        run_id = None if opened.run_id is None else str(opened.run_id)
        routed = {
            "routed": True,
            "next_tool": next_tool,
            "next_args": route.call,
            "then": JUDGE_NEXT,
        }
        return {
            "test_id": ids["entry_id"],
            "session_id": ids["session_id"],
            "run_id": run_id,
            **routed,
        }


async def start_test(
    deps: BenchDeps,
    db: AsyncSession,
    actor: BenchActor,
    ledger: SessionsLedger,
    entry_id: UUID,
    *,
    clock: Clock = utcnow,
) -> dict[str, Any]:
    """Spec 1.9 start, in order, in the member's bound scope; the session is opened as SOL's
    (`via="sol"`). Commits what it writes."""
    call = _StrStart(deps, db, replace(actor, via="sol"), entry_id)
    call.guide()
    loaded = await call.load()
    if stt.unknown_rules(loaded.test.spec):
        raise call.refused(NOT_VALID, "unknown_rule")
    parts = await call.parts(loaded.test.spec)
    now = clock()
    await call.take_over_expired(loaded, now)
    if (record := await call.world(ledger)) is None:
        return {"routed": True, "say": NEED_WORLD}
    route = call.route(record, loaded.test.spec, parts)
    await call.fileable(loaded.test.spec)
    await db.commit()  # the reads end: the project's lock is not held while a session opens
    return await call.launch(loaded, route, now)


def _str_filed_digest(attrs: object) -> str | None:
    """The digest of a Run's filed routine; None when it files none or one that does not digest."""
    sim = attrs.get("sim") if isinstance(attrs, Mapping) else None
    routine = sim.get("routine") if isinstance(sim, Mapping) else None
    try:
        return stt.routed_digest(routine) if isinstance(routine, Mapping) else None
    except ValueError:
        return None


def _str_is_routed(attrs: object, running: stt.RunningMark) -> bool:
    """The routed routine's Run: its digest, and the provider and scene of the world it was
    routed to (no scene on either side is equal)."""
    sim = attrs.get("sim") if isinstance(attrs, Mapping) else None
    if not isinstance(sim, Mapping) or _str_filed_digest(attrs) != running.routed_digest:
        return False
    return (sim.get("provider"), sim.get("scene_ref") or None) == (
        running.provider,
        running.scene_ref,
    )


def _str_judgeable(part: PartCheck) -> frozenset[str]:
    """The signal rules that apply to the part's channels and lack nothing for it; none for a
    cut check (a truncated list cannot show a rule is judged)."""
    if part.truncated:
        return frozenset()
    names, lacking = {c.name: () for c in part.channels}, {row.rule_id for row in part.unmet}
    applies = (rule for rule in SIGNAL_RULES if rule_applies(rule.needs, names))
    return frozenset(rule.rule_id for rule in applies if rule.rule_id not in lacking)


def _str_finding(finding_id: UUID, attrs: Mapping[str, Any]) -> SessionFinding | None:
    """A finding as `raise_finding` stored it: its rule plus `evidence.also`, its subjects."""
    try:
        evidence, severity = attrs["evidence"], attrs["severity"]
        if severity not in _STR_SEVERITIES:
            raise ValueError("severity")
        also = [rule for rule in evidence.get("also") or () if isinstance(rule, str)]
        seen = datetime.fromisoformat(str(attrs["last_seen"]))
        return SessionFinding(
            finding_id=finding_id,
            rule_ids=frozenset({str(attrs["rule_id"]), *also}),
            part_ids=frozenset(UUID(str(subject)) for subject in attrs.get("subjects") or ()),
            severity=severity,
            source=str(attrs.get("source")),
            session_id=UUID(str(evidence["session_id"])),
            last_seen=seen if seen.tzinfo is not None else seen.replace(tzinfo=UTC),
        )
    except (AttributeError, KeyError, TypeError, ValueError):
        logger.warning("sim test finding unreadable finding_id=%s", finding_id)
        return None


class _StrJudge(_StrCall):
    """Spec 1.9 judge's reads, in the member's bound scope; none of them writes."""

    async def sim_run(self, running: stt.RunningMark) -> tuple[UUID | None, datetime | None, bool]:
        """Step 2: the member's sim Runs filed since the start, newest first, every session
        RECORDING left out (one names the sessions it records; a Run a routine filed names none;
        the test's own holds the same routine, and no routine ran in it). Answers the routed
        routine's Run (its id, when it was filed) and whether another was filed."""
        own = [GraphEntity.id != running.run_id] if running.run_id is not None else []
        summary = GraphEntity.attrs["summary"]
        rows = await self.db.execute(
            select(GraphEntity.id, GraphEntity.created_at, GraphEntity.attrs)
            .where(
                current_scope(self.actor.project_id).entity_predicate(),
                GraphEntity.kind == RUN_KIND,
                GraphEntity.deleted_at.is_(None),
                summary["origin"].astext == "sim",
                func.coalesce(func.jsonb_array_length(summary["session_ids"]), 0) == 0,
                GraphEntity.attrs["created_by"].astext == str(self.actor.user.id),
                GraphEntity.created_at >= running.started_at,
                *own,
            )
            .order_by(GraphEntity.created_at.desc(), GraphEntity.id.desc())
            .limit(JUDGE_LIST_RUNS)
        )
        other = False
        for run_id, filed_at, attrs in rows:
            if _str_is_routed(attrs, running):
                return run_id, filed_at, other
            other = True
        return None, None, other

    async def settle(
        self, filed_at: datetime, now: datetime, sleep: Sleep, clock: Clock
    ) -> datetime:
        """Step 3: wait until `JUDGE_SETTLE_SECONDS` after the run was filed. The reads so far
        end first: they hold the project's lock (`load_test`), which the evaluator's tick takes
        to raise a finding, so the settle would otherwise only delay it. Nothing is written."""
        wait = (filed_at + timedelta(seconds=JUDGE_SETTLE_SECONDS) - now).total_seconds()
        if wait <= 0:
            return now
        await self.db.commit()
        await sleep(min(wait, JUDGE_SETTLE_SECONDS))
        return clock()

    async def checkable(self, session_id: UUID) -> dict[UUID, frozenset[str]]:
        """Step 4: per part the session checked (a channel at least), as the member may see the
        checks; empty for a session that is gone or not assessed yet."""
        project_id = self.actor.project_id
        try:
            checks = self.deps.manager.checks(project_id, session_id)
        except SessionNotFoundError:
            return {}
        if not isinstance(checks, SessionChecks) or checks.assessed_at is None:
            return {}
        shown = visible_checks(checks, await current_scope(project_id).hidden_ids(self.db))
        return {part.part_id: _str_judgeable(part) for part in shown.parts if part.channels}

    async def findings(
        self, running: stt.RunningMark, spec: stt.BenchTestSpec, until: datetime | None = None
    ) -> list[SessionFinding]:
        """Step 5: the window evaluator's findings of the test's own session since the start on
        a part of the test, any status, the NEWEST `JUDGE_FINDINGS` (stamps are UTC ISO text, so
        text order is time order); with `until` (hardware, H9 a) only those FIRST seen by then."""
        attrs, since = GraphEntity.attrs, running.started_at.astimezone(UTC).isoformat()
        parts = array([str(part) for part in spec.part_ids])
        last = until.astimezone(UTC).isoformat() if until is not None else None
        ends = [] if last is None else [attrs["first_seen"].astext <= last]
        rows = await self.db.execute(
            select(GraphEntity.id, attrs)
            .where(
                current_scope(self.actor.project_id).entity_predicate(),
                GraphEntity.kind == kinds.FINDING,
                GraphEntity.deleted_at.is_(None),
                attrs["source"].astext == "observer",
                attrs["evidence"]["session_id"].astext == str(running.session_id),
                attrs["last_seen"].astext >= since,
                attrs["subjects"].has_any(parts),
                *ends,
            )
            .order_by(attrs["last_seen"].astext.desc(), GraphEntity.id.desc())
            .limit(JUDGE_FINDINGS)
        )
        parsed = (_str_finding(finding_id, held or {}) for finding_id, held in rows)
        return [finding for finding in parsed if finding is not None]


async def judge_test_run(
    deps: BenchDeps,
    db: AsyncSession,
    actor: BenchActor,
    entry_id: UUID,
    *,
    clock: Clock = utcnow,
    sleep: Sleep = asyncio.sleep,
) -> dict[str, Any]:
    """Spec 1.9 judge, in order; only the starter judges. Before a verdict nothing is touched;
    once one is reached the test's own recording and session are stopped, the seam disarmed and
    the result stored."""
    call = _StrJudge(deps, db, actor, entry_id)
    call.guide()
    loaded = await call.load()
    if (running := loaded.test.running) is None:
        raise call.refused(NOT_RUNNING, "not_running")
    if running.started_by != actor.user.id:
        raise call.refused(NOT_YOURS, "not_yours")
    if running.where == "hardware":  # the hardware module imports this one: imported here
        from solus_api.livebench.sim_tests.sim_test_hardware import judge_on_hardware

        return await judge_on_hardware(
            deps, db, actor, entry_id, loaded, running, clock=clock, sleep=sleep
        )
    sim_run_id, filed_at, other = await call.sim_run(running)
    now = clock()
    if sim_run_id is None and now < running.expires_at:
        raise call.refused(NOT_YET, "not_yet")
    if filed_at is not None:
        now = await call.settle(filed_at, now, sleep, clock)
    findings = await call.findings(running, loaded.test.spec)
    checkable = await call.checkable(running.session_id)
    spec, ran, stored = loaded.test.spec, running.fingerprint, loaded.test.fingerprint
    given = JudgeInput(spec, ran, running, now, findings, checkable, sim_run_id, other, stored)
    result = judge_test(given)
    own = _str_of_mark(running)
    await call.cleanup(own, now)
    result = await call.store_result(loaded, result, own, now)
    dropped = {"failing": {"__all__": {"finding_id"}}}
    answer = result.model_dump(mode="json", include=_STR_ANSWERED, exclude=dropped)
    return {"test_id": str(entry_id), **answer}
