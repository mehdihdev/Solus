"""SOLUSDEV-330 P9H-04: `bench.run_test` step judge on hardware (P9H spec 1.3, 1.6, 1.7, 1.9).

Each test starts a saved test through `start_on_hardware`, then plays SOL's routine call as
onboarding does: through the real confirmation gate (the Rig's `park` and `approved`, so the row
carries `shown` and `_file_run` files the Run with that row's id), or with rows and Runs written
as the gate and the recording service write them. A Run is the store's record and checkpoint
(`runs/store.py`), so the judge reads it exactly as it reads one the recording service filed.
Findings are raised through `raise_finding`, as the window evaluator raises them. No device is
opened, nothing moves; the clock and the sleep are fakes (the sleeps are summed).
"""

# ruff: noqa: F401, F811 — the rigs' fixtures are imported into this namespace for pytest to find

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from hardware_host_rig import hc_identity, hc_room
from solus_api.agent.confirmations import CONFIRMATION_TTL, request_confirmation
from solus_api.agent.tools.bench_test_tools import RunTest
from solus_api.agent.tools.hardware_bus_names import RUN_ROUTINE
from solus_api.agent.tools.hardware_routine import RunHardwareRoutine
from solus_api.agent.tools.shapes import ToolCall
from solus_api.agent.tools.tool import ToolException
from solus_api.checkers.interface import Severity
from solus_api.graph.findings import FindingSpec, raise_finding
from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.livebench.bench_subject_types import BenchActor, BenchDeps
from solus_api.livebench.findings.session_check_types import CheckChannel, PartCheck, SessionChecks
from solus_api.livebench.runs import service as runs_service
from solus_api.livebench.runs import store as runs_store
from solus_api.livebench.runs.capture import LOST_AFTER_SECONDS
from solus_api.livebench.runs.models import RoutineRecord, RunManifest, RunSummary
from solus_api.livebench.runs.run_recording_service import MAX_ACTIVE_RUNS
from solus_api.livebench.sim_tests import sim_test_hardware as sth
from solus_api.livebench.sim_tests import sim_test_runner as runner
from solus_api.livebench.sim_tests import sim_test_store as store
from solus_api.livebench.sim_tests import sim_test_types as stt
from solus_api.models import (
    ConfirmationStatus,
    DataEvent,
    Domain,
    GraphEntity,
    Project,
    SolMode,
    ToolConfirmation,
    User,
    utcnow,
)
from solus_api.storage.artifact_store import LocalArtifactStore
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_hardware_cards import _factory
from test_hardware_run_routine import (
    Rig,
    _approve,
    _clean_registry,
    approved,
    build_rig,
    conversation_of,
    park,
    rig,
    rlocal,
)
from test_sim_test_hardware import (
    RULE,
    TsthBench,
    TsthManager,
    spies,
    tsth_bench,
    tsth_contains,
    tsth_save,
    tsth_session,
    tsth_start,
    tsth_stored,
    tsth_sweep,
)
from test_ssh_hosts import World, _team_project

JUDGED = "bench.test_judged"
_S = ConfirmationStatus


# ----------------------------------------------------------------------------- the rig
class TshjManager(TsthManager):
    """P9H-03's session fake, plus the session's checks (`held`) the verdict reads."""

    held: SessionChecks | None = None

    def checks(self, project_id: uuid.UUID, session_id: uuid.UUID) -> SessionChecks | None:
        self._known(session_id)
        return self.held


class TshjCaptures:
    """The capture manager as the judge reads it: `active`, `contains` and `lost` (its rule)."""

    def __init__(self) -> None:
        self.active: dict[uuid.UUID, Any] = {}

    def contains(self, run_id: uuid.UUID) -> bool:
        return run_id in self.active

    def lost(self, run_id: uuid.UUID, status: str, checkpointed_at: datetime) -> bool:
        if status != "running" or run_id in self.active:
            return False
        return utcnow() - checkpointed_at > timedelta(seconds=LOST_AFTER_SECONDS)


@dataclass
class TshjTime:
    """The judge's fake clock and sleep: each sleep advances the clock and may run a hook."""

    at: datetime = field(default_factory=lambda: datetime.now(UTC))
    slept: list[float] = field(default_factory=list)
    hooks: dict[int, Callable[[], Awaitable[Any]]] = field(default_factory=dict)

    def now(self) -> datetime:
        return self.at + timedelta(seconds=sum(self.slept))

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        if (hook := self.hooks.get(len(self.slept))) is not None:
            await hook()


@dataclass
class TshjBench:
    b: TsthBench
    artifacts: LocalArtifactStore
    filed: list[uuid.UUID] = field(default_factory=list)

    @property
    def deps(self) -> BenchDeps:
        return replace(self.b.deps, artifacts=cast(Any, self.artifacts))

    @property
    def project(self) -> uuid.UUID:
        return self.b.w.project.id


def tshj_wrap(b: TsthBench, tmp_path: Path) -> TshjBench:
    """P9H-03's bench with the checks of every part of the arm and the capture fake."""
    manager = TshjManager()
    manager.sessions, manager.owners = b.manager.sessions, b.manager.owners
    manager.roots, channels = b.manager.roots, [CheckChannel(name="motor.current")]
    parts = [PartCheck(part_id=p.id, root_id=b.robot.id, channels=channels) for p in b.parts]
    manager.held = SessionChecks(session_id=b.session.id, parts=parts, assessed_at=utcnow())
    made = replace(b, manager=manager, captures=TshjCaptures())
    return TshjBench(made, LocalArtifactStore(str(tmp_path / "artifacts")))


@pytest.fixture
async def jb(engine: AsyncEngine, hc_room: World, tmp_path: Path) -> TshjBench:
    return tshj_wrap(await tsth_bench(engine, hc_room), tmp_path)


async def tshj_on_rig(
    engine: AsyncEngine, rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> TshjBench:
    """The Rig's arm as a test's bench: one session list for the start and the routine tool; the
    routine's Run is filed by `_file_run` through the store, with the card's id."""
    for part in rig.parts:
        await tsth_contains(rig.w, rig.robot.id, part.id)
    await rig.w.db.commit()
    maker = async_sessionmaker(engine, expire_on_commit=False)
    b = TsthBench(rig.w, maker, rig.robot, rig.parts, datetime.now(UTC))
    b.manager.roots = {part.id: rig.robot.id for part in rig.parts}
    live = tsth_session(rig.robot.id).model_copy(update={"id": rig.session_id})
    b.session = b.manager.add(live, rig.w.owner.id)
    made = tshj_wrap(b, tmp_path)
    rig.sessions, rig.captures, built = made.b.manager.sessions, made.b.captures, rig.tool

    def tool(engine: AsyncEngine, user: User | None = None) -> RunHardwareRoutine:
        routine = built(engine, user)
        routine.bench_sessions = cast(Any, made.b.manager)  # one manager for the start and it
        return routine

    async def start_run(db: AsyncSession, **kw: Any) -> RunSummary:
        info = tshj_info(kw["robot_id"], kw["session_id"], utcnow())
        await tshj_save(db, made, info, kw["routine"], kw["user_id"])
        made.filed.append(info.id)
        return info

    monkeypatch.setattr(runs_service, "start_run", start_run)
    monkeypatch.setattr(rig, "tool", tool)
    return made


# ----------------------------------------------------------------------------- the calls
def tshj_info(
    robot: uuid.UUID, session: uuid.UUID, at: datetime, status: str = "running"
) -> RunSummary:
    ended = at if status != "running" else None
    return RunSummary(
        id=uuid.uuid4(), robot_id=robot, session_ids=[session], name="Routine: sweep",
        origin="live", status=cast(Any, status), started_at=at, ended_at=ended,
    )  # fmt: skip


async def tshj_save(
    db: AsyncSession, jb: TshjBench, info: RunSummary, routine: RoutineRecord | None,
    user: uuid.UUID, checkpoint: bool = True,
) -> None:  # fmt: skip
    """A Run's record and (`checkpoint`) its checkpoint, as the recording service writes them."""
    record = runs_store.new_record(jb.project, info, user)
    db.add(record)
    await db.flush()
    manifest = RunManifest(robot_id=info.robot_id, started_at=info.started_at, routine=routine)
    if checkpoint:
        await runs_store.save(db, jb.artifacts, record, info, manifest, user, final=False)
    await db.commit()


def tshj_record(
    jb: TshjBench, args: dict[str, Any], conf: object, *, approver: uuid.UUID | None = None,
    bounds: dict[str, Any] | None = None,
) -> RoutineRecord:  # fmt: skip
    joints = [{"part_id": args["sweep"]["joint"], "bound": "request"}]
    held = {"duration_s": args["duration_s"], "joints": joints} if bounds is None else bounds
    return RoutineRecord(
        kind=args["routine"], args={k: v for k, v in args.items() if k != "robot_id"},
        bounds=held, torque_limit_fraction=0.5, approver_id=approver or jb.b.w.owner.id,
        confirmation_id=str(conf),
    )  # fmt: skip


async def tshj_file(
    jb: TshjBench, routine: RoutineRecord | None, *, user: User | None = None,
    session: uuid.UUID | None = None, at: datetime | None = None, status: str = "running",
    checkpoint: bool = True,
) -> uuid.UUID:  # fmt: skip
    info = tshj_info(jb.b.robot.id, session or jb.b.session.id, at or utcnow(), status)
    async with jb.b.maker() as db:
        await tshj_save(db, jb, info, routine, (user or jb.b.w.owner).id, checkpoint)
    return info.id


async def tshj_close(
    jb: TshjBench, run_id: uuid.UUID, end: str | None, *, status: str = "completed",
    aged: float = 0.0,
) -> None:  # fmt: skip
    """The routine's end on its Run: the status and `end`, written as a stop writes them."""
    owner = jb.b.w.owner.id
    async with jb.b.maker() as db:
        entity = await db.get(GraphEntity, run_id)
        assert entity is not None
        manifest = await runs_store.load(db, jb.artifacts, entity, owner, 60)
        assert manifest.routine is not None
        routine = manifest.routine.model_copy(update={"end_reason": end})
        ended = utcnow() if status != "running" else None
        closed = {**entity.attrs["summary"], "status": status, "ended_at": ended}
        info, manifest = (
            RunSummary.model_validate(closed),
            manifest.model_copy(update={"routine": routine}),
        )
        await runs_store.save(db, jb.artifacts, entity, info, manifest, owner, final=False)
        if aged:
            entity.updated_at = utcnow() - timedelta(seconds=aged)
            await db.commit()


async def tshj_card(
    jb: TshjBench, args: dict[str, Any], status: ConfirmationStatus, *, created: datetime,
    decided: datetime | None = None, expires: datetime | None = None, user: User | None = None,
    project: Project | None = None,
) -> uuid.UUID:  # fmt: skip
    """A routine card as the gate parks it (`args` plus `shown`)."""
    where = project or jb.b.w.project
    row = ToolConfirmation(
        project_id=where.id, team_id=where.team_id, user_id=(user or jb.b.w.owner).id,
        tool="hardware.run_routine", args={**args, "shown": {"asked": args}}, summary="card",
        status=status, created_at=created, decided_at=decided,
        expires_at=expires or created + timedelta(minutes=30),
    )  # fmt: skip
    async with jb.b.maker() as db:
        db.add(row)
        await db.commit()
        return row.id


async def tshj_started(
    jb: TshjBench, *, at: datetime | None = None
) -> tuple[uuid.UUID, dict[str, Any]]:
    entry = await tsth_save(jb.b, tsth_sweep(jb.b.parts[0].id, watched=(jb.b.parts[1].id,)))
    return entry, await tsth_start(jb.b, entry, at=at or datetime.now(UTC))


async def tshj_own(jb: TshjBench, args: dict[str, Any], start: datetime, **run: Any) -> uuid.UUID:
    """SOL's call, approved a second after the start, and the Run it filed."""
    card = await tshj_card(
        jb, args, _S.APPROVED, created=start, decided=start + timedelta(seconds=1)
    )
    return await tshj_file(jb, tshj_record(jb, args, card), **run)


async def tshj_approved(
    engine: AsyncEngine, rig: Rig, jb: TshjBench, args: dict[str, Any]
) -> uuid.UUID:
    parked, result = await approved(engine, rig, args)
    assert "shown" in parked.args and result.error is None, result.error
    return jb.filed[-1]


async def tshj_judge(jb: TshjBench, entry: uuid.UUID, time: TshjTime, *, user: User | None = None,
                     deps: BenchDeps | None = None) -> dict[str, Any]:  # fmt: skip
    who = (user or jb.b.w.owner).id
    async with jb.b.maker() as db:
        member = await db.get(User, who)
        assert member is not None
        actor = BenchActor(
            project_id=jb.project, team_id=jb.b.w.project.team_id, user=member, via="sol"
        )
        with bind_scope(GraphReadScope(jb.project, viewer_id=who)):
            return await runner.judge_test_run(
                deps or jb.deps, db, actor, entry, clock=time.now, sleep=time.sleep
            )


async def tshj_refused(jb: TshjBench, entry: uuid.UUID, time: TshjTime, **kw: Any) -> str:
    with pytest.raises(ToolException) as caught:
        await tshj_judge(jb, entry, time, **kw)
    return caught.value.message


async def tshj_finding(
    jb: TshjBench, *, session: uuid.UUID | None = None, part: int = 0, source: str = "observer",
    severity: Severity = Severity.WARNING,
) -> None:  # fmt: skip
    on = session or jb.b.session.id
    spec = FindingSpec(
        rule_id=RULE, severity=severity, source=cast(Any, source), headline="Current over",
        subjects=[jb.b.parts[part].id], evidence={"session_id": str(on)}, domain=Domain.ELECTRICAL,
        bucket=f"{source}:{on}:{part}:{severity}",
    )  # fmt: skip
    async with jb.b.maker() as db:
        await raise_finding(db, jb.project, spec)
        await db.commit()


async def tshj_judged(jb: TshjBench) -> list[dict[str, Any]]:
    async with jb.b.maker() as db:
        rows = await db.scalars(select(DataEvent).where(
            DataEvent.project_id == jb.project, DataEvent.event_type == JUDGED))  # fmt: skip
        return [dict(row.payload) for row in rows]


async def tshj_untouched(jb: TshjBench, entry: uuid.UUID) -> None:
    stored = await tsth_stored(jb.b, entry)
    assert stored.running is not None and stored.last_result is None
    assert await tshj_judged(jb) == []


async def tshj_other_project(jb: TshjBench, member: User) -> Project:
    """A project of another team, `member` in it."""
    project = await _team_project(jb.b.w.db, uuid.uuid4().hex[:8], member)
    await jb.b.w.db.commit()
    return project


def tshj_reason(answer: dict[str, Any]) -> tuple[str, str | None]:
    return answer["verdict"], answer["reason"]


# ----------------------------------------------------------------------------- 1. passed
async def test_a_done_routine_with_no_finding_passes_and_nothing_is_closed(
    engine: AsyncEngine, rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spies: list[str]
) -> None:
    jb = await tshj_on_rig(engine, rig, tmp_path, monkeypatch)
    entry, started = await tshj_started(jb)
    run_id = await tshj_approved(engine, rig, jb, started["next_args"])
    await tshj_close(jb, run_id, "done")
    cleaned: list[str] = []

    async def cleanup(*_: Any) -> None:
        cleaned.append("cleanup")

    monkeypatch.setattr(runner._StrCall, "cleanup", cleanup)
    answer = await tshj_judge(jb, entry, TshjTime())

    assert answer == {
        "test_id": str(entry), "verdict": "passed", "reason": None, "failing": [],
        "failing_count": 0, "run_id": str(run_id), "sim_run_id": None, "where": "hardware",
        "routine_end": "done",
    }  # fmt: skip
    stored = await tsth_stored(jb.b, entry)
    assert stored.running is None and stored.last_result is not None
    assert (stored.last_result.run_id, stored.last_result.routine_end) == (run_id, "done")
    payload = {"entry_id": str(entry), "verdict": "passed", "failing_count": 0, "reason": None}
    assert await tshj_judged(jb) == [{**payload, "where": "hardware"}]
    assert jb.b.looks.calls[-1] == (jb.project, jb.b.session.id, False)
    assert cleaned == [] and set(spies) <= {"invoke"}  # the gate's own calls only
    assert jb.b.session in jb.b.manager.sessions and not jb.b.manager.gone


def test_the_judges_figures_are_the_routines_and_the_gates() -> None:
    assert sth._STH_CARD_TTL == CONFIRMATION_TTL
    assert sth.HARDWARE_FILE_SECONDS == RunHardwareRoutine.timeout
    assert sth.HW_RUNS_READ == MAX_ACTIVE_RUNS
    assert sth.HW_WAIT_SECONDS + runner.JUDGE_SETTLE_SECONDS <= 13.0
    assert runner._STR_EVENT_KEYS == {"verdict", "failing_count", "reason", "where"}


# ----------------------------------------------------------------------------- 2. the findings
@pytest.mark.parametrize(
    ("case", "verdict"),
    [("own", "failed"), ("other_session", "passed"), ("other_source", "passed"),
     ("other_part", "passed"), ("before_run", "passed")],
)  # fmt: skip
async def test_only_the_sessions_observer_findings_on_a_test_part_during_the_run_count(
    jb: TshjBench, case: str, verdict: str
) -> None:
    entry, started = await tshj_started(jb)
    where = {"other_session": {"session": uuid.uuid4()}, "other_source": {"source": "sol"},
             "other_part": {"part": 2}}.get(case, {})  # fmt: skip
    later = utcnow() + timedelta(seconds=2) if case == "before_run" else None  # the card waited
    run_id = await tshj_own(jb, started["next_args"], jb.b.now, at=later)
    await tshj_finding(jb, **cast(Any, where))  # after the test's start, before `later`
    await tshj_close(jb, run_id, "done")
    answer = await tshj_judge(jb, entry, TshjTime(at=utcnow() + timedelta(seconds=10)))
    assert (answer["verdict"], answer["failing_count"]) == (verdict, int(verdict == "failed"))
    if verdict == "failed":
        assert answer["failing"][0]["rule_id"] == RULE and "finding_id" not in answer["failing"][0]


# ----------------------------------------------------------------------------- 3. the routine's end
@pytest.mark.parametrize(
    ("end", "finding", "expected"),
    [("stopped", None, ("not_judged", "routine_ended")),
     ("stopped", Severity.WARNING, ("failed", None)),
     ("finding", Severity.INFO, ("not_judged", "routine_ended")),
     ("not_started", None, ("not_judged", "not_started"))],
)  # fmt: skip
async def test_the_routines_end_reason_decides_after_the_findings(
    engine: AsyncEngine, rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    end: str, finding: Severity | None, expected: tuple[str, str | None],
) -> None:  # fmt: skip
    jb = await tshj_on_rig(engine, rig, tmp_path, monkeypatch)
    entry, started = await tshj_started(jb)
    run_id = await tshj_approved(engine, rig, jb, started["next_args"])
    if finding is not None:
        await tshj_finding(jb, severity=finding)
    await tshj_close(jb, run_id, end)
    answer = await tshj_judge(jb, entry, TshjTime())
    assert tshj_reason(answer) == expected
    assert (answer["routine_end"], answer["run_id"]) == (end, str(run_id))


async def test_a_routine_the_config_limited_cannot_pass(
    engine: AsyncEngine,
    hc_room: World,
    rlocal: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limited = await build_rig(hc_room, rlocal, monkeypatch, limits={"position_max_deg": 4})
    jb = await tshj_on_rig(engine, limited, tmp_path, monkeypatch)
    entry, started = await tshj_started(jb)
    run_id = await tshj_approved(engine, limited, jb, started["next_args"])
    await tshj_close(jb, run_id, "done")
    answer = await tshj_judge(jb, entry, TshjTime())
    assert tshj_reason(answer) == ("not_judged", "routine_limited")


async def test_unreadable_bounds_are_limited(jb: TshjBench) -> None:
    entry, started = await tshj_started(jb)
    args = started["next_args"]
    card = await tshj_card(jb, args, _S.APPROVED, created=jb.b.now, decided=jb.b.now)
    run_id = await tshj_file(jb, tshj_record(jb, args, card, bounds={"joints": "x"}))
    await tshj_close(jb, run_id, "done")
    answer = await tshj_judge(jb, entry, TshjTime())
    assert tshj_reason(answer) == ("not_judged", "routine_limited")


# ----------------------------------------------------------------------------- 4. the cards
@pytest.mark.parametrize(
    ("status", "decided_ago", "expires_in", "expired", "expected"),
    [(None, None, None, False, "not_started"), (_S.REJECTED, 5.0, None, False, "not_started"),
     (_S.EXPIRED, 5.0, None, False, "not_started"), (_S.STALE, 5.0, None, False, "not_started"),
     (_S.PENDING, None, -1.0, False, "not_started"), (_S.PENDING, None, 60.0, False, "not_yet"),
     (_S.APPROVED, 31.0, None, False, "not_started"), (_S.PENDING, None, 60.0, True, "not_started"),
     (_S.APPROVED, 5.0, None, True, "not_started")],
    ids=["none", "rejected", "expired", "stale", "pending_past", "pending", "approved_31",
         "pending_mark_expired", "approved_mark_expired"],
)  # fmt: skip
async def test_a_card_that_cannot_file_a_run_ends_the_test_at_once(
    jb: TshjBench, status: ConfirmationStatus | None, decided_ago: float | None,
    expires_in: float | None, expired: bool, expected: str,
) -> None:  # fmt: skip
    now = utcnow()
    start = now - timedelta(seconds=400 if expired else 60)
    entry, started = await tshj_started(jb, at=start)
    if status is not None:
        decided = now - timedelta(seconds=decided_ago) if decided_ago is not None else None
        expires = now + timedelta(seconds=expires_in) if expires_in is not None else None
        await tshj_card(
            jb, started["next_args"], status, created=start, decided=decided, expires=expires
        )
    time = TshjTime(at=now)
    if expected == "not_yet":
        assert await tshj_refused(jb, entry, time) == runner.NOT_YET
        await tshj_untouched(jb, entry)
    else:
        assert tshj_reason(await tshj_judge(jb, entry, time)) == ("not_judged", expected)
    assert time.slept == []


@pytest.mark.parametrize(("decided_ago", "files"), [(5.0, True), (29.0, False)])
async def test_an_approved_card_is_polled_for_its_run_within_the_budget(
    jb: TshjBench, decided_ago: float, files: bool
) -> None:
    now = utcnow()
    entry, started = await tshj_started(jb, at=now - timedelta(seconds=60))
    args = started["next_args"]
    card = await tshj_card(jb, args, _S.APPROVED, created=now - timedelta(seconds=60),
                           decided=now - timedelta(seconds=decided_ago))  # fmt: skip

    async def file() -> None:
        await tshj_close(jb, await tshj_file(jb, tshj_record(jb, args, card)), "done")

    time = TshjTime(at=now, hooks={1: file} if files else {})
    if files:
        assert tshj_reason(await tshj_judge(jb, entry, time)) == ("passed", None)
        assert time.slept[0] == sth.HW_POLL_SECONDS
    else:
        assert await tshj_refused(jb, entry, time) == runner.NOT_YET
        assert sum(time.slept) == sth.HW_WAIT_SECONDS
        await tshj_untouched(jb, entry)


async def test_an_identical_card_still_pending_from_an_earlier_start_is_this_tests_card(
    engine: AsyncEngine, rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jb = await tshj_on_rig(engine, rig, tmp_path, monkeypatch)
    entry, first = await tshj_started(jb, at=utcnow() - timedelta(seconds=400))
    chat = (await conversation_of(rig.w)).id

    async def sols_call(args: dict[str, Any]) -> Any:  # the gate, as SOL's turn parks a call
        async with _factory(engine)() as db:
            parked = await request_confirmation(
                db, rig.registry(engine), ToolCall(tool=RUN_ROUTINE, args=args),
                project_id=jb.project, team_id=jb.b.w.project.team_id, user_id=jb.b.w.owner.id,
                sol_mode=SolMode.EXPERT, conversation_id=chat,
            )  # fmt: skip
            await db.commit()
            return parked

    parked = await sols_call(first["next_args"])  # never decided; the mark expires
    second = await tsth_start(jb.b, entry, at=utcnow())
    again = await sols_call(second["next_args"])  # `_pending_duplicate` restores it
    assert parked.confirmation_id is not None
    assert again.confirmation_id == parked.confirmation_id
    result = await _approve(engine, rig.registry(engine), again, rig.w.project.id, rig.w.owner.id)
    assert result.error is None, result.error
    await tshj_close(jb, jb.filed[-1], "done")
    answer = await tshj_judge(jb, entry, TshjTime())
    assert tshj_reason(answer) == ("passed", None) and answer["run_id"] == str(jb.filed[-1])


# ----------------------------------------------------------------------------- 5 and 6
# The waits and the settle: test_sim_test_hardware_judge_wait.py.


# ----------------------------------------------------------------------------- 7. other routines
async def test_a_call_with_other_args_is_another_routine(
    engine: AsyncEngine, rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jb = await tshj_on_rig(engine, rig, tmp_path, monkeypatch)
    entry, started = await tshj_started(jb)
    args = started["next_args"]
    other = {**args, "sweep": {**args["sweep"], "upper": 10.0}}
    await tshj_close(jb, await tshj_approved(engine, rig, jb, other), "done")
    answer = await tshj_judge(jb, entry, TshjTime())
    assert tshj_reason(answer) == ("not_judged", "other_routine") and answer["run_id"] is None


@pytest.mark.parametrize(
    ("case", "reason"),
    [("unkept_card", "other_routine"), ("before_start", "not_started"), ("plain", "not_started")],
)
async def test_runs_that_are_not_the_tests(jb: TshjBench, case: str, reason: str) -> None:
    start = utcnow() + timedelta(seconds=1) if case == "before_start" else utcnow()
    if case == "before_start":
        args = (await tshj_started(jb, at=utcnow() - timedelta(seconds=400)))[1]["next_args"]
        await tshj_own(jb, args, utcnow() - timedelta(seconds=30))
    entry, started = await tshj_started(jb, at=start)
    args = started["next_args"]
    if case == "unkept_card":
        await tshj_file(jb, tshj_record(jb, args, uuid.uuid4()))
    if case == "plain":
        await tshj_file(jb, None)
    answer = await tshj_judge(jb, entry, TshjTime(at=utcnow() + timedelta(seconds=2)))
    assert tshj_reason(answer) == ("not_judged", reason)


# ----------------------------------------------------------------------------- 8. unreadable
@pytest.mark.parametrize("card", [True, False])
async def test_a_run_whose_manifest_cannot_be_read(
    jb: TshjBench, card: bool, caplog: pytest.LogCaptureFixture
) -> None:
    entry, started = await tshj_started(jb, at=jb.b.now)  # the decision after it, however slow
    if card:
        await tshj_card(jb, started["next_args"], _S.APPROVED, created=jb.b.now,
                        decided=jb.b.now + timedelta(seconds=1))  # fmt: skip
    run_id = await tshj_file(jb, None, status="completed", checkpoint=False)
    with caplog.at_level(logging.WARNING):
        answer = await tshj_judge(jb, entry, TshjTime())
    expected = ("routine_ended", str(run_id)) if card else ("other_routine", None)
    assert (answer["reason"], answer["run_id"]) == expected and answer["routine_end"] is None
    line = f"sim test hardware manifest unreadable run_id={run_id}"
    assert [r.getMessage() for r in caplog.records].count(line) == 1


# ----------------------------------------------------------------------------- 9. who
@pytest.mark.parametrize("case", ["approver", "user", "project", "robot"])
async def test_a_run_or_card_of_someone_or_something_else_is_never_the_tests(
    jb: TshjBench, case: str
) -> None:
    now = utcnow()
    start = now - timedelta(seconds=60)
    entry, started = await tshj_started(jb, at=start)
    args = started["next_args"]
    project = await tshj_other_project(jb, jb.b.w.owner) if case == "project" else None
    card = await tshj_card(
        jb, {**args, "robot_id": str(uuid.uuid4())} if case == "robot" else args, _S.APPROVED,
        created=start, decided=now - timedelta(seconds=40), project=project,
        user=jb.b.w.mate if case == "user" else None,
    )  # fmt: skip
    approver = jb.b.w.mate.id if case == "approver" else None
    await tshj_close(
        jb, await tshj_file(jb, tshj_record(jb, args, card, approver=approver)), "done"
    )
    answer = await tshj_judge(jb, entry, TshjTime(at=now))
    assert tshj_reason(answer) == ("not_judged", "other_routine")


async def test_a_teammate_and_another_team_judge_nothing(jb: TshjBench) -> None:
    entry, _ = await tshj_started(jb)
    assert await tshj_refused(jb, entry, TshjTime(), user=jb.b.w.mate) == runner.NOT_YOURS
    await tshj_untouched(jb, entry)
    project = await tshj_other_project(jb, jb.b.w.mate)
    async with jb.b.maker() as db:
        spec = tsth_sweep(jb.b.parts[0].id)
        theirs, _ = await store.save_test(
            db, project.id, name="t", spec=spec, created_by=None, now=jb.b.now
        )
        await db.commit()
    assert await tshj_refused(jb, theirs.id, TshjTime()) == store.TEST_NOT_FOUND


async def test_a_sim_mark_judged_with_where_hardware_takes_the_sim_path(
    jb: TshjBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = await tsth_save(jb.b, tsth_sweep(jb.b.parts[0].id))
    stored = await tsth_stored(jb.b, entry)
    sim = stt.RunningMark(
        session_id=uuid.uuid4(), run_id=None, started_by=jb.b.w.owner.id, started_at=utcnow(),
        expires_at=utcnow() + timedelta(seconds=60), fingerprint=stored.fingerprint,
        routed_digest="0" * 64, provider="simulator", opened_session=False, opened_recording=False,
    )  # fmt: skip
    async with jb.b.maker() as db:
        await store.mark_running(db, jb.project, entry, sim, utcnow())
        await db.commit()
    called: list[str] = []

    async def spy(*_: Any, **__: Any) -> dict[str, Any]:
        called.append("hardware")
        return {}

    monkeypatch.setattr(sth, "judge_on_hardware", spy)
    tool = RunTest(jb.b.maker, jb.project, jb.b.w.owner.id, jb.deps)
    with pytest.raises(ToolException) as caught:
        await tool.invoke({"test_id": str(entry), "step": "judge", "where": "hardware"})
    assert caught.value.message == runner.NOT_YET and called == []


async def test_with_no_capture_manager_it_is_not_yet_then_not_finished(jb: TshjBench) -> None:
    entry, _ = await tshj_started(jb, at=utcnow() - timedelta(seconds=60))
    deps = replace(jb.deps, captures=None)
    assert await tshj_refused(jb, entry, TshjTime(), deps=deps) == runner.NOT_YET
    later = TshjTime(at=utcnow() + timedelta(seconds=400))
    answer = await tshj_judge(jb, entry, later, deps=deps)
    assert tshj_reason(answer) == ("not_judged", "not_finished") and later.slept == []


# ----------------------------------------------------------------------------- 10. decision 17
async def test_a_robot_removed_from_the_graph_before_the_judge_names_nothing(jb: TshjBench) -> None:
    entry, started = await tshj_started(jb)
    await tshj_close(jb, await tshj_own(jb, started["next_args"], jb.b.now), "done")
    async with jb.b.maker() as db:
        robot = await db.get(GraphEntity, jb.b.robot.id)
        assert robot is not None
        robot.attrs = {
            **robot.attrs,
            **visibility_attrs(in_graph=False, onboarded_by=jb.b.w.owner.id),
        }
        await db.commit()
    answer = await tshj_judge(jb, entry, TshjTime())
    assert tshj_reason(answer) == ("not_judged", "not_in_graph")
    assert (answer["run_id"], answer["routine_end"]) == (None, None)
    result = (await tsth_stored(jb.b, entry)).last_result
    assert (
        result is not None and (result.session_id, result.run_id, result.routine_end) == (None,) * 3
    )


async def test_the_lazy_expiry_of_a_hardware_mark_says_where(jb: TshjBench) -> None:
    entry, _ = await tshj_started(jb, at=utcnow() - timedelta(seconds=400))
    await tsth_start(jb.b, entry, at=utcnow())
    (judged,) = await tshj_judged(jb)
    assert (judged["reason"], judged["where"]) == ("not_finished", "hardware")
