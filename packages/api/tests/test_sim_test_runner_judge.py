"""`bench.run_test`'s judge, the service half (SOLUSDEV-330 P9-11, spec 1.9 judge).

The judge finds the sim Run the routed routine filed, waits the settle, reads what the session's
checks could judge and the findings the window evaluator raised in that session, and lets the
verdict FILTER them. It adds no rule. Only the starter judges; once a verdict is reached it stops
the recording and closes the session the test itself opened, disarms the seam and stores the
result. Before a verdict nothing is touched. A fake clock, a fake `sleep`, a fake session
manager's checks; the closer and the recorder are fakes."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.sim_mapping import ALIASES
from solus_api.agent.tools.tool import ToolException
from solus_api.agent.turn_context import bind_action_mode
from solus_api.checkers.interface import Severity
from solus_api.graph.findings import FindingSpec, raise_finding
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.bench_subject_types import BenchActor, BenchDeps
from solus_api.livebench.findings.session_check_types import (
    CheckChannel,
    PartCheck,
    SessionChecks,
)
from solus_api.livebench.sessions import SessionNotFoundError
from solus_api.livebench.sim_tests import sim_test_runner
from solus_api.livebench.sim_tests.sim_test_runner import (
    JUDGE_SETTLE_SECONDS,
    NOT_RUNNING,
    NOT_YET,
    NOT_YOURS,
    judge_test_run,
)
from solus_api.livebench.sim_tests.sim_test_store import (
    TEST_NOT_FOUND,
    load_test,
    mark_running,
)
from solus_api.livebench.sim_tests.sim_test_types import (
    RUN_GRACE_SECONDS,
    RunningMark,
    merged_test,
    routed_digest,
)
from solus_api.models import Domain, GraphEntity, SolusEntry, User
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_sim_test_runner import (
    MODEL,
    RULE,
    Maker,
    TstrDeps,
    TstrHub,
    TstrLooks,
    TstrRecorder,
    TstrWorld,
    tstr_events,
    tstr_save,
    tstr_seed,
    tstr_spec,
    tstr_stored,
)

ROUTINE: dict[str, Any] = {
    "model": MODEL,
    "routine": "joint_trajectory",
    "duration_s": 2.0,
    "joints": ["shoulder"],
    "waypoints": [
        {"t_s": 1.0, "positions": {"shoulder": 0.5}},
        {"t_s": 2.0, "positions": {"shoulder": 0.5}},
    ],
    "sweep": None,
}
#: the same routine as a companion files it back: whole numbers where the call had floats
ROUTINE_AS_INTS: dict[str, Any] = {
    **ROUTINE,
    "duration_s": 2,
    "waypoints": [
        {"t_s": 1, "positions": {"shoulder": 0.5}},
        {"t_s": 2, "positions": {"shoulder": 0.5}},
    ],
}
OTHER_ROUTINE: dict[str, Any] = {**ROUTINE, "duration_s": 3.0}


class TstrjManager:
    """The session manager as the judge reads it: one session's checks, or a session gone."""

    def __init__(self) -> None:
        self.held: SessionChecks | None = None
        self.gone = False

    def checks(self, project_id: uuid.UUID, session_id: uuid.UUID) -> SessionChecks | None:
        if self.gone:
            raise SessionNotFoundError(str(session_id))
        return self.held

    def get(self, project_id: uuid.UUID, session_id: uuid.UUID) -> SimpleNamespace:
        """The session as the seats read it: active, or gone."""
        if self.gone:
            raise SessionNotFoundError(str(session_id))
        return SimpleNamespace(status="active")

    def person_attached(
        self, project_id: uuid.UUID, session_id: uuid.UUID, *, mark: bool = False
    ) -> bool:
        """No person attached to a session in these tests (finding 27 has its own)."""
        if self.gone:
            raise SessionNotFoundError(str(session_id))
        return False


@dataclass
class TstrjBench:
    manager: TstrjManager = field(default_factory=TstrjManager)
    looks: TstrLooks = field(default_factory=TstrLooks)
    recorder: TstrRecorder = field(default_factory=TstrRecorder)
    hub: TstrHub = field(default_factory=TstrHub)
    closed: list[uuid.UUID] = field(default_factory=list)
    slept: list[float] = field(default_factory=list)

    @property
    def deps(self) -> BenchDeps:
        return TstrDeps(
            local=None,
            settings=SimpleNamespace(),
            manager=cast(Any, self.manager),
            captures=None,
            artifacts=None,
            hub=cast(Any, self.hub),
            looks=self.looks,
        )

    async def close(
        self, deps: BenchDeps, db: Any, actor: BenchActor, session_id: uuid.UUID
    ) -> Any:
        self.closed.append(session_id)
        return SimpleNamespace(id=session_id)

    def untouched(self) -> bool:
        return not (self.closed or self.recorder.stopped or self.looks.calls or self.hub.frames)


@dataclass(frozen=True)
class TstrjRun:
    """A started test as the judge meets it: its entry, its session, its own recording."""

    entry_id: uuid.UUID
    session_id: uuid.UUID
    run_id: uuid.UUID
    started_at: datetime
    expires_at: datetime


@pytest.fixture
def maker(engine: AsyncEngine) -> Maker:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def world(maker: Maker) -> TstrWorld:
    return await tstr_seed(maker)


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch) -> TstrjBench:
    made = TstrjBench()
    monkeypatch.setattr(sim_test_runner, "stop_recording", made.recorder.stop)
    monkeypatch.setattr(sim_test_runner, "close_bench_session", made.close)
    return made


async def tstrj_started(
    maker: Maker, world: TstrWorld, *, opened_session: bool = True, scene_ref: str | None = None
) -> TstrjRun:
    """A test of the shoulder, marked running as start step 13 marks it, a minute ago."""
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    started_at = datetime.now(UTC) - timedelta(minutes=1)
    expires_at = started_at + timedelta(seconds=2.0 + RUN_GRACE_SECONDS)
    session_id, run_id = uuid.uuid4(), uuid.uuid4()
    async with maker() as db:
        loaded = await load_test(db, world.project, entry_id)
        mark = RunningMark(
            session_id=session_id,
            run_id=run_id,
            started_by=world.member,
            started_at=started_at,
            expires_at=expires_at,
            fingerprint=loaded.test.fingerprint,
            routed_digest=routed_digest(ROUTINE),
            provider="gazebo",
            opened_session=opened_session,
            opened_recording=True,
            scene_ref=scene_ref,
        )
        await mark_running(db, world.project, entry_id, mark, started_at)
        await db.commit()
    return TstrjRun(entry_id, session_id, run_id, started_at, expires_at)


async def tstrj_sim_run(
    maker: Maker,
    world: TstrWorld,
    routine: dict[str, Any],
    created_at: datetime,
    *,
    run_id: uuid.UUID | None = None,
    provider: str = "gazebo",
    scene_ref: str | None = None,
    session_ids: tuple[uuid.UUID, ...] = (),
) -> uuid.UUID:
    """A sim Run as `record_sim_run` files it for the member: origin sim, the routine on it, no
    session (a recording names the sessions it records: `session_ids`)."""
    sessions = [str(session_id) for session_id in session_ids]
    sim = {"provider": provider, "scene_ref": scene_ref, "routine": routine}
    async with maker() as db:
        row = GraphEntity(
            id=run_id or uuid.uuid4(),
            project_id=world.project,
            kind="bench_run",
            domain=Domain.PROJECT,
            origin="system",
            name="sim run",
            attrs={
                "summary": {"origin": "sim", "status": "complete", "session_ids": sessions},
                "created_by": str(world.member),
                "sim": sim,
            },
            created_at=created_at,
        )
        db.add(row)
        await db.commit()
        return row.id


async def tstrj_finding(
    maker: Maker,
    world: TstrWorld,
    session_id: uuid.UUID,
    *,
    source: str = "observer",
    severity: Severity = Severity.WARNING,
    subject: uuid.UUID | None = None,
    **evidence: Any,
) -> None:
    """A finding on the shoulder (or `subject`), raised through `raise_finding` as the
    evaluator raises it."""
    spec = FindingSpec(
        rule_id=RULE,
        severity=severity,
        source=cast(Any, source),
        headline="Current over the rating",
        subjects=[subject or world.arm],
        evidence={"session_id": str(session_id), **evidence},
        domain=Domain.ELECTRICAL,
        bucket=f"{source}:{session_id}:{sorted(evidence)}",
    )
    async with maker() as db:
        await raise_finding(db, world.project, spec)
        await db.commit()


def tstrj_checks(
    run: TstrjRun, part: uuid.UUID, channel: str = "motor.current", *, truncated: bool = False
) -> SessionChecks:
    check = PartCheck(
        part_id=part, root_id=part, channels=[CheckChannel(name=channel)], truncated=truncated
    )
    return SessionChecks(session_id=run.session_id, parts=[check], assessed_at=datetime.now(UTC))


async def tstrj_judge(
    maker: Maker,
    bench: TstrjBench,
    world: TstrWorld,
    entry_id: uuid.UUID,
    at: datetime,
    *,
    by: uuid.UUID | None = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    user_id = by or world.member

    async def recorded_sleep(seconds: float) -> None:
        bench.slept.append(seconds)

    async with maker() as db:
        user = await db.get(User, user_id)
        assert user is not None
        actor = BenchActor(project_id=world.project, team_id=world.team, user=user, via="sol")
        with bind_scope(GraphReadScope(world.project, viewer_id=user_id)):
            return await judge_test_run(
                bench.deps,
                db,
                actor,
                entry_id,
                clock=lambda: at,
                sleep=sleep or recorded_sleep,
            )


async def tstrj_refused(call: Awaitable[Any]) -> ToolException:
    with pytest.raises(ToolException) as caught:
        await call
    return caught.value


def tstrj_cleaned(bench: TstrjBench, world: TstrWorld, run: TstrjRun, *, closed: bool) -> None:
    assert bench.closed == ([run.session_id] if closed else [])
    assert bench.recorder.stopped == [{"run_id": run.run_id}]
    assert bench.looks.calls == [(world.project, run.session_id, False)]


# ----------------------------------------------------------------------------- verdicts


async def test_a_matching_sim_run_and_no_finding_pass_and_clean_up(
    maker: Maker, bench: TstrjBench, world: TstrWorld
) -> None:
    run = await tstrj_started(maker, world)
    filed = run.started_at + timedelta(seconds=5)
    sim_run = await tstrj_sim_run(maker, world, ROUTINE, filed)
    bench.manager.held = tstrj_checks(run, world.arm)
    answer = await tstrj_judge(maker, bench, world, run.entry_id, filed + timedelta(seconds=10))
    assert answer == {
        "test_id": str(run.entry_id),
        "verdict": "passed",
        "reason": None,
        "failing": [],
        "failing_count": 0,
        "run_id": str(run.run_id),
        "sim_run_id": str(sim_run),
    }
    assert bench.slept == []
    tstrj_cleaned(bench, world, run, closed=True)
    stored = await tstr_stored(maker, world, run.entry_id)
    assert stored.running is None
    assert stored.last_result is not None and stored.last_result.verdict == "passed"
    assert stored.last_result.sim_run_id == sim_run
    judged = await tstr_events(maker, world.project, "bench.test_judged")
    expected = {"entry_id": str(run.entry_id), "verdict": "passed", "failing_count": 0}
    assert judged == [{**expected, "reason": None, "where": "sim"}]
    assert [frame["counts"]["entities_updated"] for frame in bench.hub.frames] == [1]


async def test_an_observer_finding_of_the_session_on_a_test_part_fails_it(
    maker: Maker, bench: TstrjBench, world: TstrWorld
) -> None:
    run = await tstrj_started(maker, world)
    filed = run.started_at + timedelta(seconds=5)
    await tstrj_sim_run(maker, world, ROUTINE, filed)
    await tstrj_finding(maker, world, run.session_id)
    bench.manager.held = tstrj_checks(run, world.arm)
    answer = await tstrj_judge(maker, bench, world, run.entry_id, filed + timedelta(seconds=10))
    assert (answer["verdict"], answer["failing_count"]) == ("failed", 1)
    [row] = answer["failing"]
    assert (row["rule_id"], row["part_id"], row["severity"]) == (RULE, str(world.arm), "warning")
    assert set(row) == {"rule_id", "part_id", "severity", "at"}
    tstrj_cleaned(bench, world, run, closed=True)


async def test_the_judge_settles_after_the_run_is_filed_and_counts_what_it_raised(
    maker: Maker, bench: TstrjBench, world: TstrWorld
) -> None:
    run = await tstrj_started(maker, world)
    filed = run.started_at + timedelta(seconds=5)
    await tstrj_sim_run(maker, world, ROUTINE, filed)
    bench.manager.held = tstrj_checks(run, world.arm)

    async def evaluator_ticks(seconds: float) -> None:
        bench.slept.append(seconds)
        await tstrj_finding(maker, world, run.session_id)  # the last window's tick commits

    answer = await tstrj_judge(
        maker,
        bench,
        world,
        run.entry_id,
        filed + timedelta(seconds=0.5),
        sleep=evaluator_ticks,
    )
    assert bench.slept == [pytest.approx(JUDGE_SETTLE_SECONDS - 0.5)]
    assert answer["verdict"] == "failed"


async def test_a_sim_run_of_another_routine_is_not_judged(
    maker: Maker, bench: TstrjBench, world: TstrWorld
) -> None:
    run = await tstrj_started(maker, world)
    filed = run.started_at + timedelta(seconds=5)
    await tstrj_sim_run(maker, world, OTHER_ROUTINE, filed)
    bench.manager.held = tstrj_checks(run, world.arm)
    # with no run of the routed routine the judge waits for it until the mark expires (step 2)
    early = await tstrj_refused(
        tstrj_judge(maker, bench, world, run.entry_id, filed + timedelta(seconds=10))
    )
    assert early.message == NOT_YET and bench.untouched()
    late = run.expires_at + timedelta(seconds=1)
    answer = await tstrj_judge(maker, bench, world, run.entry_id, late)
    assert (answer["verdict"], answer["reason"]) == ("not_judged", "other_routine")
    tstrj_cleaned(bench, world, run, closed=True)


@pytest.mark.parametrize(
    ("provider", "scene_ref"),
    [("isaac", "worlds/arm_world.sdf"), ("gazebo", "worlds/other.sdf"), ("gazebo", None)],
    ids=["another_provider", "another_scene", "no_scene"],
)
async def test_a_run_of_the_routine_filed_from_another_world_is_another_routine(
    maker: Maker, bench: TstrjBench, world: TstrWorld, provider: str, scene_ref: str | None
) -> None:
    """P9 review finding 4: the digest alone is not the routed run; its provider and its scene
    reference must be the mark's too."""
    run = await tstrj_started(maker, world, scene_ref="worlds/arm_world.sdf")
    filed = run.started_at + timedelta(seconds=5)
    await tstrj_sim_run(maker, world, ROUTINE, filed, provider=provider, scene_ref=scene_ref)
    bench.manager.held = tstrj_checks(run, world.arm)
    late = run.expires_at + timedelta(seconds=1)
    answer = await tstrj_judge(maker, bench, world, run.entry_id, late)
    assert (answer["verdict"], answer["reason"]) == ("not_judged", "other_routine")


async def test_a_run_of_the_routine_in_the_routed_world_passes(
    maker: Maker, bench: TstrjBench, world: TstrWorld
) -> None:
    run = await tstrj_started(maker, world, scene_ref="worlds/arm_world.sdf")
    filed = run.started_at + timedelta(seconds=5)
    sim_run = await tstrj_sim_run(maker, world, ROUTINE, filed, scene_ref="worlds/arm_world.sdf")
    bench.manager.held = tstrj_checks(run, world.arm)
    answer = await tstrj_judge(maker, bench, world, run.entry_id, filed + timedelta(seconds=10))
    assert (answer["verdict"], answer["sim_run_id"]) == ("passed", str(sim_run))


async def test_another_tests_recording_is_not_another_routine(
    maker: Maker, bench: TstrjBench, world: TstrWorld
) -> None:
    """P9 review finding 26: every session recording is left out (a recording names sessions;
    a run a routine filed names none), not only this test's own."""
    run = await tstrj_started(maker, world)
    filed = run.started_at + timedelta(seconds=5)
    await tstrj_sim_run(maker, world, OTHER_ROUTINE, filed, session_ids=(uuid.uuid4(),))
    await tstrj_sim_run(maker, world, ROUTINE, filed, session_ids=(run.session_id,))
    answer = await tstrj_judge(
        maker, bench, world, run.entry_id, run.expires_at + timedelta(seconds=1)
    )
    assert (answer["verdict"], answer["reason"]) == ("not_judged", "not_finished")


async def test_a_filed_routine_in_whole_numbers_still_matches(
    maker: Maker, bench: TstrjBench, world: TstrWorld
) -> None:
    run = await tstrj_started(maker, world)
    filed = run.started_at + timedelta(seconds=5)
    sim_run = await tstrj_sim_run(maker, world, ROUTINE_AS_INTS, filed)
    bench.manager.held = tstrj_checks(run, world.arm)
    answer = await tstrj_judge(maker, bench, world, run.entry_id, filed + timedelta(seconds=10))
    assert (answer["verdict"], answer["sim_run_id"]) == ("passed", str(sim_run))


async def test_before_expiry_with_no_sim_run_the_judge_touches_nothing(
    maker: Maker, bench: TstrjBench, world: TstrWorld
) -> None:
    run = await tstrj_started(maker, world)
    refused = await tstrj_refused(
        tstrj_judge(maker, bench, world, run.entry_id, run.started_at + timedelta(seconds=10))
    )
    assert (refused.message, refused.code) == (NOT_YET, ToolErrorCode.UNAVAILABLE)
    assert bench.untouched()
    stored = await tstr_stored(maker, world, run.entry_id)
    assert stored.running is not None and stored.last_result is None


async def test_past_expiry_with_no_sim_run_it_is_not_finished_and_cleaned_up(
    maker: Maker, bench: TstrjBench, world: TstrWorld
) -> None:
    run = await tstrj_started(maker, world)
    answer = await tstrj_judge(
        maker, bench, world, run.entry_id, run.expires_at + timedelta(seconds=1)
    )
    assert (answer["verdict"], answer["reason"]) == ("not_judged", "not_finished")
    tstrj_cleaned(bench, world, run, closed=True)
    assert (await tstr_stored(maker, world, run.entry_id)).running is None


async def test_the_tests_own_recording_is_never_taken_for_the_sim_run(
    maker: Maker, bench: TstrjBench, world: TstrWorld
) -> None:
    run = await tstrj_started(maker, world)
    filed = run.started_at + timedelta(seconds=5)
    await tstrj_sim_run(maker, world, ROUTINE, filed, run_id=run.run_id)
    bench.manager.held = tstrj_checks(run, world.arm)
    refused = await tstrj_refused(
        tstrj_judge(maker, bench, world, run.entry_id, filed + timedelta(seconds=10))
    )
    assert refused.message == NOT_YET and bench.untouched()
    answer = await tstrj_judge(
        maker, bench, world, run.entry_id, run.expires_at + timedelta(seconds=1)
    )
    assert (answer["verdict"], answer["reason"]) == ("not_judged", "not_finished")


@pytest.mark.parametrize("held", ["another_part", "no_assessment", "session_gone"])
async def test_a_session_that_checked_no_part_of_the_test_is_not_judged(
    maker: Maker, bench: TstrjBench, world: TstrWorld, held: str
) -> None:
    run = await tstrj_started(maker, world)
    filed = run.started_at + timedelta(seconds=5)
    await tstrj_sim_run(maker, world, ROUTINE, filed)
    if held == "another_part":
        bench.manager.held = tstrj_checks(run, world.motor)
    elif held == "no_assessment":
        checks = tstrj_checks(run, world.arm)
        bench.manager.held = checks.model_copy(update={"assessed_at": None})
    else:
        bench.manager.gone = True
    answer = await tstrj_judge(maker, bench, world, run.entry_id, filed + timedelta(seconds=10))
    assert (answer["verdict"], answer["reason"]) == ("not_judged", "no_part_checked")


@pytest.mark.parametrize("held", ["position_only", "truncated"])
async def test_a_clause_no_checked_part_can_judge_is_not_judged(
    maker: Maker, bench: TstrjBench, world: TstrWorld, held: str
) -> None:
    run = await tstrj_started(maker, world)
    filed = run.started_at + timedelta(seconds=5)
    await tstrj_sim_run(maker, world, ROUTINE, filed)
    bench.manager.held = (
        tstrj_checks(run, world.arm, "joint.position")
        if held == "position_only"
        else tstrj_checks(run, world.arm, truncated=True)
    )
    answer = await tstrj_judge(maker, bench, world, run.entry_id, filed + timedelta(seconds=10))
    assert (answer["verdict"], answer["reason"]) == ("not_judged", "rules_not_checkable")


async def test_a_test_edited_while_running_is_test_changed(
    maker: Maker, bench: TstrjBench, world: TstrWorld
) -> None:
    run = await tstrj_started(maker, world)
    filed = run.started_at + timedelta(seconds=5)
    await tstrj_sim_run(maker, world, ROUTINE, filed)
    bench.manager.held = tstrj_checks(run, world.arm)
    async with maker() as db:  # a member's PATCH: another target, the running mark kept
        entry = await db.get(SolusEntry, run.entry_id)
        assert entry is not None
        previous = (await load_test(db, world.project, run.entry_id)).test
        edited = merged_test(previous, tstr_spec([world.arm, world.wrist]))
        entry.payload = edited.model_dump(mode="json")
        await db.commit()
    answer = await tstrj_judge(maker, bench, world, run.entry_id, filed + timedelta(seconds=10))
    assert (answer["verdict"], answer["reason"]) == ("not_judged", "test_changed")
    tstrj_cleaned(bench, world, run, closed=True)


async def tstrj_settling(
    maker: Maker,
    bench: TstrjBench,
    world: TstrWorld,
    during: Callable[[TstrjRun], Awaitable[None]],
) -> tuple[TstrjRun, dict[str, Any]]:
    """A judge one second after the run was filed: it settles, and `during` runs meanwhile."""
    run = await tstrj_started(maker, world)
    filed = datetime.now(UTC) - timedelta(seconds=1)
    await tstrj_sim_run(maker, world, ROUTINE, filed)
    bench.manager.held = tstrj_checks(run, world.arm)

    async def meanwhile(seconds: float) -> None:
        await during(run)

    answer = await tstrj_judge(
        maker, bench, world, run.entry_id, filed + timedelta(seconds=1), sleep=meanwhile
    )
    return run, answer


async def test_a_mark_taken_over_during_the_settle_stands_and_its_cadence_stays_on(
    maker: Maker, bench: TstrjBench, world: TstrWorld
) -> None:
    """P9 review findings 18 and 20: write_result clears only the mark this judge judged."""
    newer: list[RunningMark] = []

    async def taken_over(run: TstrjRun) -> None:
        later = run.expires_at + timedelta(seconds=1)
        async with maker() as db:
            held = (await load_test(db, world.project, run.entry_id)).test.running
            assert held is not None
            update = {"session_id": uuid.uuid4(), "started_by": world.mate, "started_at": later}
            mark = held.model_copy(update={**update, "expires_at": later + timedelta(minutes=5)})
            await mark_running(db, world.project, run.entry_id, mark, later)
            await db.commit()
        newer.append(mark)

    run, answer = await tstrj_settling(maker, bench, world, taken_over)

    assert answer["verdict"] == "passed"
    stored = await tstr_stored(maker, world, run.entry_id)
    assert (stored.running, stored.last_result) == (newer[0], None)
    assert bench.looks.calls == []  # the newer start's cadence is not switched off


async def test_a_test_edited_during_the_settle_is_answered_test_changed_and_not_stamped(
    maker: Maker, bench: TstrjBench, world: TstrWorld
) -> None:
    """P9 review finding 19: the fingerprint check is made on the test as stored after the
    settle; the old spec's verdict is never stamped on the edited one."""
    edited_spec = tstr_spec([world.arm, world.wrist])

    async def edited(run: TstrjRun) -> None:
        async with maker() as db:
            entry = await db.get(SolusEntry, run.entry_id)
            assert entry is not None
            previous = (await load_test(db, world.project, run.entry_id)).test
            entry.payload = merged_test(previous, edited_spec).model_dump(mode="json")
            await db.commit()

    run, answer = await tstrj_settling(maker, bench, world, edited)

    assert (answer["verdict"], answer["reason"]) == ("not_judged", "test_changed")
    assert answer["failing"] == [] and answer["failing_count"] == 0
    stored = await tstr_stored(maker, world, run.entry_id)
    assert (stored.running, stored.last_result) == (None, None)
    assert bench.looks.calls == [(world.project, run.session_id, False)]


async def test_findings_of_parts_outside_the_test_never_crowd_out_its_own(
    maker: Maker, bench: TstrjBench, world: TstrWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P9 review finding 17: the read is narrowed to the test's parts in SQL."""
    monkeypatch.setattr(sim_test_runner, "JUDGE_FINDINGS", 2)
    run = await tstrj_started(maker, world)
    for index in range(3):  # older findings of the session on a part not in the test
        distinct: dict[str, Any] = {f"n{index}": index}  # the helper's bucket: evidence keys
        await tstrj_finding(maker, world, run.session_id, subject=world.base, **distinct)
    await tstrj_finding(maker, world, run.session_id)  # on the shoulder: it fails the test
    filed = run.started_at + timedelta(seconds=5)
    await tstrj_sim_run(maker, world, ROUTINE, filed)
    bench.manager.held = tstrj_checks(run, world.arm)
    answer = await tstrj_judge(maker, bench, world, run.entry_id, filed + timedelta(seconds=10))
    assert (answer["verdict"], answer["failing_count"]) == ("failed", 1)


async def test_the_newest_findings_are_kept_when_the_read_is_cut(
    maker: Maker, bench: TstrjBench, world: TstrWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sim_test_runner, "JUDGE_FINDINGS", 2)
    run = await tstrj_started(maker, world)
    for index in range(2):  # older, below the clause's floor: they count for nothing
        distinct: dict[str, Any] = {f"n{index}": index}  # the helper's bucket: evidence keys
        await tstrj_finding(maker, world, run.session_id, severity=Severity.INFO, **distinct)
    await tstrj_finding(maker, world, run.session_id, newest=1)  # a warning: it fails
    filed = run.started_at + timedelta(seconds=5)
    await tstrj_sim_run(maker, world, ROUTINE, filed)
    bench.manager.held = tstrj_checks(run, world.arm)
    answer = await tstrj_judge(maker, bench, world, run.entry_id, filed + timedelta(seconds=10))
    assert (answer["verdict"], answer["failing_count"]) == ("failed", 1)


async def test_a_session_the_test_attached_to_stays_open(
    maker: Maker, bench: TstrjBench, world: TstrWorld
) -> None:
    run = await tstrj_started(maker, world, opened_session=False)
    filed = run.started_at + timedelta(seconds=5)
    await tstrj_sim_run(maker, world, ROUTINE, filed)
    bench.manager.held = tstrj_checks(run, world.arm)
    answer = await tstrj_judge(maker, bench, world, run.entry_id, filed + timedelta(seconds=10))
    assert answer["verdict"] == "passed"
    tstrj_cleaned(bench, world, run, closed=False)


async def test_a_sol_look_and_a_recorded_finding_of_the_parts_do_not_count(
    maker: Maker, bench: TstrjBench, world: TstrWorld
) -> None:
    run = await tstrj_started(maker, world)
    filed = run.started_at + timedelta(seconds=5)
    await tstrj_sim_run(maker, world, ROUTINE, filed)
    await tstrj_finding(maker, world, run.session_id, source="sol", kind="look")
    await tstrj_finding(maker, world, run.run_id, recorded=True)
    bench.manager.held = tstrj_checks(run, world.arm)
    answer = await tstrj_judge(maker, bench, world, run.entry_id, filed + timedelta(seconds=10))
    assert (answer["verdict"], answer["failing_count"]) == ("passed", 0)


# ----------------------------------------------------------------------------- refusals


async def test_a_teammates_judge_is_not_theirs_and_touches_nothing(
    maker: Maker, bench: TstrjBench, world: TstrWorld
) -> None:
    run = await tstrj_started(maker, world)
    await tstrj_sim_run(maker, world, ROUTINE, run.started_at + timedelta(seconds=5))
    refused = await tstrj_refused(
        tstrj_judge(
            maker, bench, world, run.entry_id, run.expires_at + timedelta(seconds=1), by=world.mate
        )
    )
    assert (refused.message, refused.code) == (NOT_YOURS, ToolErrorCode.INVALID_ARGS)
    assert bench.untouched()
    stored = await tstr_stored(maker, world, run.entry_id)
    assert stored.running is not None and stored.last_result is None


async def test_a_test_deleted_while_running_is_not_found_and_nothing_is_touched(
    maker: Maker, bench: TstrjBench, world: TstrWorld
) -> None:
    run = await tstrj_started(maker, world)
    async with maker() as db:
        entry = await db.get(SolusEntry, run.entry_id)
        assert entry is not None
        entry.deleted_at = datetime.now(UTC)
        await db.commit()
    refused = await tstrj_refused(
        tstrj_judge(maker, bench, world, run.entry_id, run.expires_at + timedelta(seconds=1))
    )
    assert (refused.message, refused.code) == (TEST_NOT_FOUND, ToolErrorCode.NOT_FOUND)
    assert bench.untouched()


async def test_a_test_that_is_not_running_and_a_guide_turn_touch_nothing(
    maker: Maker, bench: TstrjBench, world: TstrWorld
) -> None:
    idle = await tstr_save(maker, world, tstr_spec([world.wrist]))
    refused = await tstrj_refused(tstrj_judge(maker, bench, world, idle, datetime.now(UTC)))
    assert (refused.message, refused.code) == (NOT_RUNNING, ToolErrorCode.INVALID_ARGS)
    run = await tstrj_started(maker, world)
    with bind_action_mode("guide"):
        guided = await tstrj_refused(
            tstrj_judge(maker, bench, world, run.entry_id, run.expires_at + timedelta(seconds=1))
        )
    assert guided.code == ToolErrorCode.UNAUTHORIZED
    assert bench.untouched()


def test_the_runner_names_no_simulator_calls_no_tool_and_reads_the_mapping_tools_key() -> None:
    source = Path(sim_test_runner.__file__).read_text(encoding="utf-8").lower()
    for vendor in ("gazebo", "isaac", "mujoco", "gz."):
        assert vendor not in source
    assert ".invoke(" not in source
    assert sim_test_runner._STR_ALIASES == ALIASES
