"""`bench.run_test` on hardware (SOLUSDEV-330 P9H, spec 1.4 to 1.8): a saved test runs in the
member's OWN live real session of its robot, through `hardware.run_routine`'s own card.

`start_on_hardware` maps the STORED routine (radians) to the exact routine call (degrees, read as
"the sim zero is this joint's calibrated middle") and answers it for SOL to make next; the routine
parks its own card each time, re-derives every bound, files its own Run and is the only thing that
moves. This start opens no session, starts no recording, calls no tool and touches no device: it
refuses with one fixed sentence when the member has no live session of the robot, when a driven
joint cannot take degrees on that session's adapter, when the session does not listen to every
driven joint or is being recorded, and (decision 17, D1 (a)) when the robot or a part of the test
is not in the graph. The model supplies only the test id: the robot, the session and the call come
from the stored test and the server's own state. Every read is the member's bound scope.
`judge_on_hardware` finds the routine's Run by the member's own card for exactly that call (the
earliest such Run since the start), waits for it within one budget and filters the window
evaluator's findings from the Run's own start to its end plus the settle; it closes and stops
nothing, and holds no lock or transaction across a file read or a wait.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from sqlalchemy import cast, func, not_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.tools.hardware_bus_names import RUN_ROUTINE
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import current_scope, visible_to
from solus_api.hardware.config import HardwareConfig, unit_for_mode
from solus_api.hardware.routines import MANIFEST_END_REASONS
from solus_api.hardware.runtime import brains_of, resolve_runtime_config
from solus_api.livebench.bench_subject_types import BenchActor, BenchDeps
from solus_api.livebench.bench_subjects import recording_of
from solus_api.livebench.runs import store as runs_store
from solus_api.livebench.runs.models import RoutineRecord
from solus_api.livebench.sessions import SessionNotFoundError
from solus_api.livebench.sim_runs import robot_of_part
from solus_api.livebench.sim_tests import sim_test_types as stt
from solus_api.livebench.sim_tests.look_cadence import look_cadence, set_cadence
from solus_api.livebench.sim_tests.sim_test_runner import (
    _STR_ANSWERED,
    JUDGE_SETTLE_SECONDS,
    NOT_VALID,
    NOT_YET,
    TEST_STARTED_EVENT,
    Clock,
    Sleep,
    _str_of_mark,
    _StrJudge,
    _StrStart,
)
from solus_api.livebench.sim_tests.sim_test_store import LoadedTest, mark_running, tests_running_on
from solus_api.livebench.sim_tests.sim_test_verdict import (
    ROUTINE_UNLIMITED,
    JudgedRoutine,
    JudgeInput,
    judge_test,
)
from solus_api.models import ConfirmationStatus, GraphEntity, SolMode, ToolConfirmation, utcnow

if TYPE_CHECKING:
    from solus_api.livebench.runs.capture import RunCaptureManager
    from solus_api.storage import ArtifactStore

logger = logging.getLogger("solus.livebench.sim_tests.hardware")
_Code = ToolErrorCode
HARDWARE_DEGREE_PLACES: Final = 3
_STH_WHERE: Final = "hardware"  # the mark's and the answer's `where`
_STH_RANGE: Final = ("range_min", "range_max")  # a calibrated joint's span, as the routine reads it

HW_ROUTINES_OFF: Final = (
    "Hardware routines are off on this Solus, so this test can run in sim only."
)
HW_GUIDE: Final = (  # = hardware_routine.GUIDE_WORDS (a test pins it)
    "This turn only explains: Solus does not move hardware here. "
    "Describe the routine and its steps instead."
)
HW_NO_ROBOT: Final = (
    "The parts this test drives do not belong to one robot you can see, so it cannot run on "
    "hardware."
)
HW_NOT_IN_GRAPH: Final = (
    "This test's robot or one of its parts is not in the project graph yet, and a test's result "
    "is shared with the team. Add it to the graph first, then run the test on hardware."
)
HW_TOO_LONG: Final = (
    "A routine on hardware lasts at most 5 seconds and this test's lasts longer. Save a shorter "
    "routine to run it on hardware."
)
HW_TOO_MANY: Final = "A routine on hardware moves at most 8 joints and this test drives more."
HW_JOINT_SETS: Final = (
    "On hardware every waypoint must give the same joints, and this test's waypoints do not."
)
HW_NO_SESSION: Final = (
    "A test runs on hardware only in your own live session of its robot on Live Bench. Connect "
    "the robot there (or start its session with bench.start_session), then call bench.run_test "
    "again."
)
HW_UNMAPPABLE: Final = (
    "A part this test drives has no joint calibrated in degrees on the adapter of your session, "
    "so its radians cannot be sent there."
)
HW_EVERY_JOINT: Final = (  # = hardware_routine.EVERY_JOINT (a test pins it; amendment H7)
    "Put every joint this routine moves on Live Bench first."
)
HW_RECORDING: Final = (
    "Your session of this robot is being recorded. Stop that recording first: a routine on "
    "hardware files its own run."
)
HW_SESSION_BUSY: Final = "Another test is running in this session. Wait for it to finish."
HW_STILL_FILING: Final = (
    "The routine's run is still being filed; call bench.run_test with step judge again in a moment."
)
HW_JUDGE_NEXT: Final = (
    "Call bench.run_test with step judge when the routine has ended, or at once if the routine's "
    "call was refused."
)
HW_NOTE: Final = (
    "The test's radians are sent as degrees, assuming the sim zero is each joint's calibrated "
    "middle; the card shows the degrees."
)
HARDWARE_FILE_SECONDS: Final = 30.0  # = RunHardwareRoutine.timeout: an approved card files its Run
HW_WAIT_SECONDS: Final = 10.0  # ONE wait budget per judge call, shared by every poll
HW_POLL_SECONDS: Final = 0.5
HW_REASON_READS: Final = 2  # extra manifest reads for an end reason written late (M2 H1b)
HW_RUNS_READ: Final = 4  # Runs read per tick, oldest first from the start (= MAX_ACTIVE_RUNS)
HW_CARDS_READ: Final = 64  # the member's routine cards of the mark's robot read, newest first
#: Runs are read from a matched card's approval less this (H9 b): the decision and the Run's
#: record are both stamped by the app's clock (`utcnow`); this covers skew between API hosts
HW_DECIDED_SLACK_SECONDS: Final = 5.0
_STH_REASON_GAP: Final = 1.0  # seconds between two reads of a late end reason
_STH_CARD_TTL: Final = timedelta(minutes=30)  # = confirmations.CONFIRMATION_TTL (a test pins it)
_STH_NOT_ASKED: Final = ("robot_id", "shown")  # a card row's keys that never digest


def _sth_degrees(rad: float) -> float:
    return round(math.degrees(rad), HARDWARE_DEGREE_PLACES)


def _sth_waypoint(point: stt.SimWaypoint, order: Sequence[UUID]) -> dict[str, Any]:
    rad = {target.part_id: target.rad for target in point.targets}
    positions = [{"joint": str(p), "position": _sth_degrees(rad[p])} for p in order if p in rad]
    return {"t_s": float(point.t_s), "positions": positions}


def _sth_call(spec: stt.BenchTestSpec, robot_id: UUID) -> dict[str, Any]:
    """Spec 1.4: the routine call from the STORED routine; units converted, nothing clamped or
    scaled (the routine's planner limits, and its card shows `requested -> used`)."""
    routine = spec.routine
    head = {"robot_id": str(robot_id), "routine": routine.kind}
    if (sweep := routine.sweep) is not None:
        swept = {
            "joint": str(sweep.part_id),
            "lower": _sth_degrees(sweep.lower_rad),
            "upper": _sth_degrees(sweep.upper_rad),
            "speed": _sth_degrees(sweep.speed_rad_s),
        }
        return {**head, "sweep": swept, "duration_s": float(routine.duration_s)}
    points = [_sth_waypoint(point, spec.part_ids) for point in routine.waypoints or ()]
    return {**head, "duration_s": float(routine.duration_s), "waypoints": points}


def _sth_structural(spec: stt.BenchTestSpec) -> str | None:
    """The routine's structural caps, before any session is read; pose-dependent ones are the
    planner's."""
    from livebench.recognition.active import (  # lazy, as hardware_routine._start_moved
        MAX_DURATION_SECONDS,
        MAX_ROUTINE_JOINTS,
    )

    if spec.routine.duration_s > MAX_DURATION_SECONDS:
        return HW_TOO_LONG
    if len(stt.driven_parts(spec)) > MAX_ROUTINE_JOINTS:
        return HW_TOO_MANY
    sets = {frozenset(t.part_id for t in point.targets) for point in spec.routine.waypoints or ()}
    return HW_JOINT_SETS if len(sets) > 1 else None


async def _sth_out_of_graph(db: AsyncSession, project_id: UUID, ids: Sequence[UUID]) -> bool:
    """Whether any of `ids` is hardware kept out of the graph (whoever onboarded it)."""
    found = await db.scalar(
        select(GraphEntity.id)
        .where(
            GraphEntity.project_id == project_id,
            GraphEntity.id.in_(list(ids)),
            not_(visible_to(None)),
        )
        .limit(1)
    )
    return found is not None


def _sth_in_degrees(brain: HardwareConfig, part: UUID) -> bool:
    config = brain.parts.get(str(part))
    calibration = config.calibration if config is not None else None
    if calibration is None or unit_for_mode(calibration.mode) != "deg":
        return False
    return all(calibration.values.get(key) is not None for key in _STH_RANGE)


def _sth_unmappable(brain: HardwareConfig, parts: Sequence[UUID]) -> list[UUID]:
    """The parts with no bus row on this brain (the routine builds joints only from those) or no
    joint calibrated in degrees, in part order."""
    rows = {row.part_entity_id for row in brain.bus_map}
    return [part for part in parts if part not in rows or not _sth_in_degrees(brain, part)]


def _sth_brain(
    brains: Sequence[HardwareConfig], live: Mapping[str, UUID]
) -> tuple[HardwareConfig, UUID] | None:
    """As the routine's `_arm`: the first bound brain with a live session on its device."""
    for brain in brains:
        if brain.identity is not None and brain.identity.device_ref in live:
            return brain, live[brain.identity.device_ref]
    return None


class _SthStart(_StrStart):
    """Spec 1.5's steps, in the member's bound scope; nothing is written before `store_mark`."""

    def check_mode(self) -> None:
        self.guide()
        if self.actor.user.sol_mode is not SolMode.EXPERT:
            raise self.refused(HW_GUIDE, "not_expert", _Code.UNAUTHORIZED)

    async def loaded(self) -> LoadedTest:
        loaded = await self.load()
        if stt.unknown_rules(loaded.test.spec):
            raise self.refused(NOT_VALID, "unknown_rule")
        await self.parts(loaded.test.spec)
        return loaded

    def structural(self, spec: stt.BenchTestSpec) -> None:
        if (sentence := _sth_structural(spec)) is not None:
            raise self.refused(sentence, "structural", _Code.INVALID_ARGS)

    async def robot(self, spec: stt.BenchTestSpec) -> UUID:
        """The one robot of every driven part, in scope (one sentence for hidden, unknown and two
        robots), in the graph with every part of the test (D1 (a))."""
        project_id = self.actor.project_id
        found = [await robot_of_part(self.db, project_id, p) for p in stt.driven_parts(spec)]
        robot_id = found[0]
        if robot_id is None or any(robot != robot_id for robot in found):
            raise self.refused(HW_NO_ROBOT, "no_robot", _Code.NOT_FOUND)
        if await _sth_out_of_graph(self.db, project_id, [robot_id, *spec.part_ids]):
            raise self.refused(HW_NOT_IN_GRAPH, "not_in_graph", _Code.UNAVAILABLE)
        return robot_id

    def owns(self, session_id: UUID) -> bool:
        try:
            owner = self.deps.manager.owner_of(self.actor.project_id, session_id)
        except SessionNotFoundError:
            return False
        return owner == self.actor.user.id

    async def session_of(self, robot_id: UUID) -> tuple[UUID, HardwareConfig]:
        """The session and brain the routine's `_arm` will choose; another member's (or none)
        is one sentence."""
        project_id = self.actor.project_id
        try:
            brains = brains_of(await resolve_runtime_config(self.db, project_id, robot_id))
        except APIError as exc:
            raise self.service_refused(exc) from None
        listed = self.deps.manager.list(project_id, status="active", mode="real")
        live = {
            str((s.device or {}).get("device_ref")): s.id
            for s in listed
            if s.robot_entity_id == robot_id and s.status == "active"
        }
        chosen = _sth_brain(brains, live)
        if chosen is None or not self.owns(chosen[1]):
            raise self.refused(HW_NO_SESSION, "no_session", _Code.UNAVAILABLE)
        brain, session_id = chosen
        return session_id, brain

    def wired(self, brain: HardwareConfig, session_id: UUID, spec: stt.BenchTestSpec) -> None:
        """Every driven joint takes degrees on the session's adapter and is heard by the session;
        the session is not being recorded (the routine files its own Run)."""
        driven = stt.driven_parts(spec)
        if missing := ", ".join(str(part) for part in _sth_unmappable(brain, driven)):
            sentence = f"{HW_UNMAPPABLE} Part ids: {missing}."
            raise self.refused(sentence, "unmappable", _Code.INVALID_ARGS)
        try:
            heard = self.deps.manager.roots_of(self.actor.project_id, session_id)
        except SessionNotFoundError:
            raise self.refused(HW_NO_SESSION, "no_session", _Code.UNAVAILABLE) from None
        if any(part not in heard for part in driven):
            raise self.refused(HW_EVERY_JOINT, "every_joint", _Code.UNAVAILABLE)
        if recording_of(self.deps.captures, session_id) is not None:
            raise self.refused(HW_RECORDING, "recording", _Code.UNAVAILABLE)

    async def claim(self, session_id: UUID, now: datetime) -> None:
        project_id, entry_id = self.actor.project_id, self.entry_id
        if await tests_running_on(self.db, project_id, session_id, now, excluding=entry_id):
            raise self.refused(HW_SESSION_BUSY, "session_busy", _Code.UNAVAILABLE)

    def hardware_mark(
        self, loaded: LoadedTest, session_id: UUID, robot_id: UUID, routed: Mapping[str, Any],
        now: datetime,
    ) -> stt.RunningMark:  # fmt: skip
        grace = loaded.test.spec.routine.duration_s + stt.HARDWARE_GRACE_SECONDS
        asked = {key: value for key, value in routed.items() if key != "robot_id"}
        return stt.RunningMark(
            session_id=session_id,
            run_id=None,
            started_by=self.actor.user.id,
            started_at=now,
            expires_at=now + timedelta(seconds=grace),
            fingerprint=loaded.test.fingerprint,
            routed_digest=stt.hardware_args_digest(asked),
            provider=stt.HARDWARE_TARGET,
            opened_session=False,
            opened_recording=False,
            scene_ref=None,
            where=_STH_WHERE,
            robot_id=robot_id,
        )

    async def store_mark(self, mark: stt.RunningMark, now: datetime) -> None:
        """Step 11 and 12: the reads end, then claim, mark and the event in one transaction (a
        failure rolls it back: nothing else was done); the seam is armed after the commit."""
        project_id, session_id, db = self.actor.project_id, mark.session_id, self.db
        ids = {"entry_id": str(self.entry_id), "session_id": str(session_id), "where": _STH_WHERE}
        await db.commit()
        try:
            await self.claim(session_id, now)
            await mark_running(db, project_id, self.entry_id, mark, now)
            self.emit(TEST_STARTED_EVENT, ids)
            await db.commit()
        except APIError as exc:
            await self.reset(session_id)
            raise self.service_refused(exc) from None
        except Exception:
            await self.reset(session_id)
            raise
        set_cadence(look_cadence(self.deps), project_id, session_id, True, until=mark.expires_at)
        await self.publish()


async def start_on_hardware(
    deps: BenchDeps,
    db: AsyncSession,
    actor: BenchActor,
    entry_id: UUID,
    *,
    clock: Clock = utcnow,
) -> dict[str, Any]:
    """Spec 1.5 start, in order, in the member's bound scope (as SOL's, `via="sol"`). Answers
    the exact routine call SOL makes next; commits only the test's mark and its event."""
    call = _SthStart(deps, db, replace(actor, via="sol"), entry_id)
    if deps.captures is None or deps.artifacts is None:  # the routine could file no Run here
        raise call.refused(HW_ROUTINES_OFF, "routines_off", _Code.UNAVAILABLE)
    call.check_mode()
    loaded = await call.loaded()
    spec, now = loaded.test.spec, clock()
    await call.take_over_expired(loaded, now)
    call.structural(spec)
    robot_id = await call.robot(spec)
    session_id, brain = await call.session_of(robot_id)
    call.wired(brain, session_id, spec)
    routed = _sth_call(spec, robot_id)
    await call.store_mark(call.hardware_mark(loaded, session_id, robot_id, routed, now), now)
    return {
        "test_id": str(entry_id),
        "session_id": str(session_id),
        "run_id": None,
        "where": _STH_WHERE,
        "routed": True,
        "next_tool": RUN_ROUTINE,
        "next_args": routed,
        "then": HW_JUDGE_NEXT,
        "note": HW_NOTE,
    }


# ----------------------------------------------------------------------------- judge (spec 1.6)
@dataclass(frozen=True)
class _SthCards:
    """Step 1: the member's kept cards for exactly the routed call."""

    ids: frozenset[str]
    pending: bool  # one still waits for the person
    filing: bool  # one was approved since the start, under `HARDWARE_FILE_SECONDS` ago
    approved: bool  # one was approved since the start
    since: datetime  # Runs are read from here: the start, or the first approval less the slack


@dataclass(frozen=True)
class _SthRun:
    """A routine Run of the member on the session: its record's state and its routine's end."""

    entity: GraphEntity
    status: str
    started_at: datetime
    ended_at: datetime | None
    lost: bool
    readable: bool = False
    end_reason: str | None = None
    limited: bool = True  # unreadable bounds (or no routine read) are limited
    routine: RoutineRecord | None = None  # what was read of it, once readable


#: Step 2's answer: the test's Run, another routine Run since the start, the oldest unreadable one
_SthFound = tuple[_SthRun | None, bool, _SthRun | None]


class _SthBudget:
    """The one wait budget of a judge call: every poll takes its sleep from it."""

    def __init__(self, sleep: Sleep) -> None:
        self.left, self.sleep = HW_WAIT_SECONDS, sleep

    async def wait(self, seconds: float) -> bool:
        if self.left < seconds:
            return False
        self.left -= seconds
        await self.sleep(seconds)
        return True


def _sth_digest(args: object) -> str | None:
    try:
        return stt.hardware_args_digest(args) if isinstance(args, Mapping) else None
    except ValueError:
        return None


def _sth_kept(args: object, running: stt.RunningMark) -> bool:
    """A card row of the routed call by its digest (`robot_id`, `shown` left out): positions in
    any order and a joint id in either case are the same call (spec 1.4)."""
    if not isinstance(args, Mapping):
        return False
    asked = {key: value for key, value in args.items() if key not in _STH_NOT_ASKED}
    return _sth_digest(asked) == running.routed_digest


def _sth_cards(
    rows: Sequence[ToolConfirmation], running: stt.RunningMark, now: datetime
) -> _SthCards:
    kept = [row for row in rows if _sth_kept(row.args, running)]
    approved, pending = ConfirmationStatus.APPROVED, ConfirmationStatus.PENDING
    decided = [
        r.decided_at
        for r in kept
        if r.status == approved and r.decided_at is not None and r.decided_at >= running.started_at
    ]
    files_by = timedelta(seconds=HARDWARE_FILE_SECONDS)
    slack = timedelta(seconds=HW_DECIDED_SLACK_SECONDS)
    since = max(running.started_at, min(decided) - slack) if decided else running.started_at
    return _SthCards(
        frozenset(str(row.id) for row in kept),
        any(row.status == pending and row.expires_at > now for row in kept),
        any(at + files_by > now for at in decided), bool(decided), since,
    )  # fmt: skip


def _sth_limited(bounds: Mapping[str, Any]) -> bool:
    """Whether the planner limited a joint (a `bound` other than the request), or is unreadable."""
    joints = bounds.get("joints")
    if not isinstance(joints, list) or not joints:
        return True
    return any(not isinstance(j, Mapping) or j.get("bound") != ROUTINE_UNLIMITED for j in joints)


def _sth_read(run: _SthRun, routine: RoutineRecord | None) -> _SthRun:
    end = routine.end_reason if routine is not None else None
    limited = _sth_limited(routine.bounds) if routine is not None else True
    held = end if end in MANIFEST_END_REASONS else None
    return replace(run, readable=True, end_reason=held, limited=limited, routine=routine)


def _sth_pick(found: _SthFound, cards: _SthCards) -> tuple[_SthRun | None, bool]:
    """Step 3: the test's Run; else an unreadable one if the member approved this very call."""
    run, other, unreadable = found
    if run is not None or unreadable is None:
        return run, other
    return (unreadable, other) if cards.approved else (None, True)


async def _sth_finish(
    call: _StrJudge, loaded: LoadedTest, running: stt.RunningMark, window: stt.RunningMark,
    now: datetime, routine: JudgedRoutine | None, other: bool, until: datetime,
) -> dict[str, Any]:  # fmt: skip
    """Steps 8 to 10: the verdict on the findings first seen by `until` (H9 a), stored; no
    cleanup (a hardware test opened nothing)."""
    spec, checkable = loaded.test.spec, await call.checkable(running.session_id)
    found = await call.findings(window, spec, until)
    given = JudgeInput(
        spec, running.fingerprint, window, now, found, checkable, None, other,
        loaded.test.fingerprint, routine,
    )  # fmt: skip
    await call.db.commit()
    result = await call.store_result(loaded, judge_test(given), _str_of_mark(running), now)
    dropped = {"failing": {"__all__": {"finding_id"}}}
    answer = result.model_dump(mode="json", include=_STR_ANSWERED, exclude=dropped)
    hardware = {"sim_run_id": None, "where": _STH_WHERE, "routine_end": result.routine_end}
    return {"test_id": str(call.entry_id), **answer, **hardware}


@dataclass(frozen=True)
class _SthJudge(_StrJudge):
    """Spec 1.6's reads and waits in the member's scope: nothing written before the verdict."""

    running: stt.RunningMark
    captures: RunCaptureManager
    artifacts: ArtifactStore
    budget: _SthBudget
    #: H9 (d): what one call loaded of a Run's routine, by run id: (readable, routine)
    memo: dict[UUID, tuple[bool, RoutineRecord | None]] = field(default_factory=dict)

    async def cards(self, now: datetime) -> _SthCards:
        """Step 1 (H9 b): the member's routine cards of the mark's robot, narrowed in SQL (no
        card older than `CONFIRMATION_TTL` before the start can be this attempt's; one still
        pending from an earlier start can, `_pending_duplicate`), newest first, then matched by
        the digest. A card approved after the mark expired still ran this test's call."""
        actor, card, running = self.actor, ToolConfirmation, self.running
        robot = func.lower(cast(card.args, JSONB)["robot_id"].astext)
        rows = await self.db.scalars(select(card).where(
            card.project_id == actor.project_id, card.team_id == actor.team_id,
            card.user_id == actor.user.id, card.tool == RUN_ROUTINE,
            robot == str(running.robot_id).lower(),
            card.created_at >= running.started_at - _STH_CARD_TTL,
        ).order_by(card.created_at.desc(), card.id.desc()).limit(HW_CARDS_READ))  # fmt: skip
        return _sth_cards(list(rows), running, now)

    def state(self, entity: GraphEntity, held: _SthRun | None = None) -> _SthRun | None:
        """The record's status and whether it is lost, keeping what `held` read of its routine."""
        try:
            info = runs_store.summary(entity)
        except ValueError:
            return None
        lost = self.captures.lost(entity.id, info.status, entity.updated_at)
        run = held or _SthRun(entity, info.status, info.started_at, info.ended_at, lost)
        return replace(run, status=info.status, ended_at=info.ended_at, lost=lost)

    async def routine(self, entity: GraphEntity) -> RoutineRecord | None:
        """The Run's routine: its live capture's, else its checkpoint's; raises when unreadable."""
        if self.captures.contains(entity.id):
            return self.captures.active[entity.id].manifest.routine
        ttl, member = self.deps.settings.artifact_ttl_seconds, self.actor.user.id
        return (await runs_store.load(self.db, self.artifacts, entity, member, ttl)).routine

    async def reread(self, run: _SthRun) -> _SthRun:
        """The routine read again, quietly: one still unreadable leaves `run` as it was."""
        try:
            return _sth_read(run, await self.routine(run.entity))
        except (APIError, ValueError):
            return run

    async def known(self, entity: GraphEntity) -> tuple[bool, RoutineRecord | None]:
        """The Run's routine, loaded at most once per call (H9 d): a live capture's is read from
        memory each time and not kept; a load that fails is logged once and kept unreadable."""
        if self.captures.contains(entity.id):
            return True, self.captures.active[entity.id].manifest.routine
        if entity.id not in self.memo:
            try:
                self.memo[entity.id] = (True, await self.routine(entity))
            except (APIError, ValueError):
                logger.warning("sim test hardware manifest unreadable run_id=%s", entity.id)
                self.memo[entity.id] = (False, None)
        return self.memo[entity.id]

    def is_test(self, routine: RoutineRecord | None, ids: frozenset[str]) -> bool:
        if routine is None:
            return False
        member, digest = self.actor.user.id, _sth_digest(routine.args)
        kept = routine.confirmation_id in ids and routine.approver_id == member
        return kept and digest == self.running.routed_digest

    async def runs(self, cards: _SthCards) -> _SthFound:
        """Step 2 (H9 b): the member's live Runs of the session filed since `cards.since` (the
        start, or a matched card's first approval less the slack), OLDEST first, so a newer Run
        never pushes the test's out (the routine's card is only in the manifest: this ascending
        read is the bound). The read ends before any manifest loads, and the loads' reads end
        before the caller waits (H9 c, f)."""
        held, running, member = GraphEntity.attrs, self.running, str(self.actor.user.id)
        oldest = (GraphEntity.created_at.asc(), GraphEntity.id.asc())
        rows = list(await self.db.scalars(select(GraphEntity).where(
            current_scope(self.actor.project_id).entity_predicate(),
            GraphEntity.kind == runs_store.RUN_KIND, GraphEntity.deleted_at.is_(None),
            held["summary"]["origin"].astext == "live", held["created_by"].astext == member,
            held["summary"]["session_ids"].contains([str(running.session_id)]),
            GraphEntity.created_at >= cards.since,
        ).order_by(*oldest).limit(HW_RUNS_READ)))  # fmt: skip
        await self.db.commit()
        found = await self.scan(rows, cards.ids)
        await self.db.commit()
        return found

    async def scan(self, rows: Sequence[GraphEntity], ids: frozenset[str]) -> _SthFound:
        """The earliest Run that is the test's; no routine, no Run (a person's recording)."""
        other, unreadable = False, None
        for entity in rows:
            if (run := self.state(entity)) is None:
                continue
            readable, routine = await self.known(entity)
            if not readable:
                unreadable = unreadable or run
            elif self.is_test(routine, ids):
                return _sth_read(run, routine), other, unreadable
            else:
                other = other or routine is not None
        return None, other, unreadable

    async def no_run(
        self, cards: _SthCards, other: bool, clock: Clock
    ) -> tuple[_SthRun | None, bool]:
        """Step 4: a card waits (not yet), one was just approved (polled for), or no Run."""
        if clock() >= self.running.expires_at or not (cards.pending or cards.filing):
            return None, other
        if cards.pending:
            raise self.refused(NOT_YET, "not_yet")
        await self.db.commit()
        while await self.budget.wait(HW_POLL_SECONDS):
            run, other = _sth_pick(await self.runs(cards), cards)
            if run is not None:
                return run, other
        raise self.refused(NOT_YET, "not_yet")

    async def polled(self, run: _SthRun) -> _SthRun:
        """Step 5: polled, no lock held, until it ends or is lost; then its routine read again."""
        await self.db.commit()
        while run.status == "running" and not run.lost and await self.budget.wait(HW_POLL_SECONDS):
            await self.db.refresh(run.entity, ["attrs", "updated_at"])
            run = self.state(run.entity, run) or run
            await self.db.commit()  # H9 (f): the tick's read ends before the next wait
        return run if run.status == "running" and not run.lost else await self.reread(run)

    async def late(self, run: _SthRun) -> _SthRun:
        """A late end reason (M2 H1b) read again, no lock held: its writer saves under it."""
        for _ in range(HW_REASON_READS):
            if run.end_reason is not None or not run.readable:
                break
            await self.db.commit()
            if not await self.budget.wait(_STH_REASON_GAP):
                break
            await self.db.refresh(run.entity, ["attrs", "updated_at"])
            run = await self.reread(run)
        return run

    async def ended(
        self, run: _SthRun, ids: frozenset[str], clock: Clock
    ) -> tuple[_SthRun | None, bool]:
        """Step 5: still running after the budget is still filing, after expiry no end reason.
        An unreadable candidate read at last is the test's Run only if it matches (H9 e):
        another routine's is `other`, a plain recording neither."""
        blind = not run.readable
        if run.status == "running" and not run.lost:
            run = await self.polled(run)
            if run.status == "running" and not run.lost:
                if clock() < self.running.expires_at:
                    raise self.refused(HW_STILL_FILING, "still_filing", _Code.UNAVAILABLE)
                return replace(run, end_reason=None), False
        if blind and run.readable and not self.is_test(run.routine, ids):
            return None, run.routine is not None
        return await self.late(run), False

    async def verdict(
        self, loaded: LoadedTest, run: _SthRun | None, other: bool, clock: Clock, sleep: Sleep
    ) -> dict[str, Any]:
        """Steps 6 and 7: the window from the Run's start to its end plus the settle (H9 a: by a
        finding's `first_seen`; no end yet: now), the settle, decision 17 read again."""
        running, now = self.running, clock()
        window, until = running, now
        if run is not None:
            started = max(running.started_at, run.started_at)
            window = running.model_copy(update={"started_at": started})
            now = until = await self.settle(run.ended_at or now, now, sleep, clock)
            if run.ended_at is not None:
                until = run.ended_at + timedelta(seconds=JUDGE_SETTLE_SECONDS)
        ids = [*filter(None, [running.robot_id]), *loaded.test.spec.part_ids]
        left = await _sth_out_of_graph(self.db, self.actor.project_id, ids)
        judged = JudgedRoutine(None, None, left_graph=left)
        if run is not None:
            judged = JudgedRoutine(run.entity.id, run.end_reason, run.limited, left)
        return await _sth_finish(self, loaded, running, window, now, judged, other, until)


async def judge_on_hardware(
    deps: BenchDeps, db: AsyncSession, actor: BenchActor, entry_id: UUID, loaded: LoadedTest,
    running: stt.RunningMark, *, clock: Clock, sleep: Sleep,
) -> dict[str, Any]:  # fmt: skip
    """Spec 1.6, from `judge_test_run` after its starter check: the test's routine Run, found by
    the member's own cards for exactly the routed call, waited for within one budget, then the
    verdict. Every write comes after the waits, so a call the timeout cuts writes nothing."""
    captures, artifacts = deps.captures, deps.artifacts
    if captures is None or artifacts is None:  # step 0: no Run can be read on this API
        bare, now = _StrJudge(deps, db, actor, entry_id), clock()
        if now < running.expires_at:
            raise bare.refused(NOT_YET, "not_yet")
        return await _sth_finish(bare, loaded, running, running, now, None, False, now)
    await db.commit()  # H9 (c): the mark is loaded; no project lock across a file read or a wait
    call = _SthJudge(deps, db, actor, entry_id, running, captures, artifacts, _SthBudget(sleep))
    cards = await call.cards(clock())
    run, other = _sth_pick(await call.runs(cards), cards)
    if run is None:
        run, other = await call.no_run(cards, other, clock)
    if run is not None:
        run, also = await call.ended(run, cards.ids, clock)
        other = other or also
    return await call.verdict(loaded, run, other, clock, sleep)
