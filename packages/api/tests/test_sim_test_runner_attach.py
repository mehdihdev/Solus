"""A test started on a world its starter already listens to uses that session (SOLUSDEV-330
P9-11b, amendment D2).

Right after a scene turn's `bench.start_session` the member already has a session on the world
and model. `start_test` then attaches to it through the session service's real open (no
stand-in): one session is listed, a finding the evaluator raises on that session after the
test's start counts in the verdict, and the runner closes nothing it did not open."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.bench_subject_types import BenchActor
from solus_api.livebench.sim_tests import sim_test_runner
from solus_api.livebench.sim_tests.sim_test_attached import SIM_TEST_SEATS, SimTestSeat
from solus_api.livebench.sim_tests.sim_test_runner import (
    ALREADY_RUNNING,
    SESSION_BUSY,
    judge_test_run,
)
from solus_api.models import User
from solus_api.simulation.sessions_ledger import SessionsLedger
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_sim_test_runner import (
    SCENE_REF,
    Maker,
    TstrBench,
    TstrWorld,
    tstr_open_own,
    tstr_owned_world,
    tstr_save,
    tstr_seed,
    tstr_spec,
    tstr_start,
    tstr_stored,
)
from test_sim_test_runner_judge import ROUTINE, tstrj_finding, tstrj_sim_run

_TSTRA_SETTLED = timedelta(seconds=10)  # the judge runs well past the settle: it sleeps nothing


@pytest.fixture
def maker(engine: AsyncEngine) -> Maker:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def world(maker: Maker) -> TstrWorld:
    return await tstr_seed(maker)


@pytest.fixture
async def bench(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[TstrBench]:
    made = TstrBench()
    monkeypatch.setattr(sim_test_runner, "start_recording", made.recorder.start)
    monkeypatch.setattr(sim_test_runner, "stop_recording", made.recorder.stop)
    try:
        yield made
    finally:
        await made.manager.aclose_all()


@pytest.fixture
def ledger(maker: Maker) -> SessionsLedger:
    return SessionsLedger(maker)


def _tstra_checks(session_id: uuid.UUID, part: uuid.UUID) -> Any:
    from solus_api.livebench.findings.session_check_types import (
        CheckChannel,
        PartCheck,
        SessionChecks,
    )

    check = PartCheck(part_id=part, root_id=part, channels=[CheckChannel(name="motor.current")])
    return SessionChecks(session_id=session_id, parts=[check], assessed_at=datetime.now(UTC))


async def _tstra_judge(
    maker: Maker, bench: TstrBench, world: TstrWorld, entry_id: uuid.UUID, at: datetime
) -> dict[str, Any]:
    async def no_sleep(seconds: float) -> None:
        return None

    async with maker() as db:
        user = await db.get(User, world.member)
        assert user is not None
        actor = BenchActor(project_id=world.project, team_id=world.team, user=user, via="sol")
        with bind_scope(GraphReadScope(world.project, viewer_id=world.member)):
            return await judge_test_run(
                bench.deps, db, actor, entry_id, clock=lambda: at, sleep=no_sleep
            )


async def test_a_start_on_the_world_of_the_callers_session_attaches_to_it(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    own = await tstr_open_own(maker, bench, world)

    answer = await tstr_start(maker, bench, ledger, world, entry_id)

    assert answer["session_id"] == str(own.id)
    assert bench.active(world.project) == [own.id]  # one session listed
    assert len(bench.manager.started) == 1 and len(bench.local.opened) == 1
    running = (await tstr_stored(maker, world, entry_id)).running
    assert running is not None and running.opened_session is False
    assert running.session_id == own.id


async def test_a_finding_on_the_attached_session_counts_and_the_session_stays_open(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    own = await tstr_open_own(maker, bench, world)
    started_at = datetime.now(UTC) - timedelta(minutes=1)
    await tstr_start(maker, bench, ledger, world, entry_id, clock=lambda: started_at)

    await tstrj_finding(maker, world, own.id)  # raised after the start, on the attached session
    bench.manager.note_checks(world.project, own.id, _tstra_checks(own.id, world.arm))
    filed = started_at + timedelta(seconds=5)
    await tstrj_sim_run(maker, world, ROUTINE, filed, scene_ref=SCENE_REF)  # the routed world's
    answer = await _tstra_judge(maker, bench, world, entry_id, filed + _TSTRA_SETTLED)

    assert answer["verdict"] == "failed" and answer["failing_count"] == 1
    assert bench.manager.get(world.project, own.id).status == "active"  # closed nothing
    assert bench.active(world.project) == [own.id]
    assert bench.recorder.stopped == [{"run_id": bench.recorder.started[0]["run_id"]}]
    assert bench.looks.calls == [(world.project, own.id, True), (world.project, own.id, False)]
    stored = await tstr_stored(maker, world, entry_id)
    assert stored.running is None
    assert stored.last_result is not None and stored.last_result.verdict == "failed"


async def test_a_session_the_test_opened_and_the_person_then_attached_to_stays_open(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    """P9 review finding 27: the person's own open attached to the test's session, so from then
    on it is theirs. The judge stops the test's recording and closes nothing."""
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    started_at = datetime.now(UTC) - timedelta(minutes=1)
    answer = await tstr_start(maker, bench, ledger, world, entry_id, clock=lambda: started_at)
    session_id = uuid.UUID(answer["session_id"])
    person = await tstr_open_own(maker, bench, world)  # a scene turn's `bench.start_session`
    assert person.id == session_id

    filed = started_at + timedelta(seconds=5)
    await tstrj_sim_run(maker, world, ROUTINE, filed, scene_ref=SCENE_REF)  # the routed world's
    await _tstra_judge(maker, bench, world, entry_id, filed + _TSTRA_SETTLED)

    assert bench.manager.get(world.project, session_id).status == "active"
    assert bench.recorder.stopped == [{"run_id": bench.recorder.started[0]["run_id"]}]
    assert (await tstr_stored(maker, world, entry_id)).running is None


async def test_a_teammates_session_on_the_world_is_never_used(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    """The mate listens to the same world and model: the member's test opens its own session,
    and the mate's is left exactly as it was."""
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    async with maker() as db:
        mate = await db.get(User, world.mate)
        assert mate is not None
    theirs = await _tstra_open_as(maker, bench, world, mate)

    answer = await tstr_start(maker, bench, ledger, world, entry_id)

    assert answer["session_id"] != str(theirs)
    running = (await tstr_stored(maker, world, entry_id)).running
    assert running is not None and running.opened_session is True
    assert bench.manager.get(world.project, theirs).status == "active"


async def test_a_second_test_on_a_busy_session_is_refused_and_starts_once_the_first_is_judged(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    """One test at a time on a session (D5): the second attaches, finds the first running on
    that session and is refused, leaving it exactly as it was; after the judge it starts."""
    await tstr_owned_world(ledger, world, world.member)
    first = await tstr_save(maker, world, tstr_spec([world.arm]))
    second = await tstr_save(maker, world, tstr_spec([world.wrist]), name="Wrist check")
    own = await tstr_open_own(maker, bench, world)
    await tstr_start(maker, bench, ledger, world, first)
    on, off = (world.project, own.id, True), (world.project, own.id, False)

    with pytest.raises(ToolException) as caught:
        await tstr_start(maker, bench, ledger, world, second)
    assert (caught.value.message, caught.value.code) == (SESSION_BUSY, ToolErrorCode.UNAVAILABLE)
    assert bench.looks.calls == [on]
    assert bench.active(world.project) == [own.id] and len(bench.manager.started) == 1
    # the first test's recording still captures the session: the refused one recorded nothing
    assert len(bench.recorder.started) == 1 and bench.recorder.stopped == []
    assert (await tstr_stored(maker, world, second)).running is None
    running = (await tstr_stored(maker, world, first)).running
    assert running is not None and running.session_id == own.id

    await _tstra_judge(maker, bench, world, first, running.expires_at + timedelta(seconds=1))
    assert bench.looks.calls == [on, off]
    answer = await tstr_start(maker, bench, ledger, world, second)
    assert answer["session_id"] == str(own.id)
    assert bench.looks.calls == [on, off, on]
    assert bench.active(world.project) == [own.id]


async def test_two_racing_starts_of_different_tests_leave_exactly_one_mark(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    """Both attach to the member's own session at once; the count and the mark share one
    transaction under the project's lock, so the later of the two sees the earlier's mark."""
    await tstr_owned_world(ledger, world, world.member)
    first = await tstr_save(maker, world, tstr_spec([world.arm]))
    second = await tstr_save(maker, world, tstr_spec([world.wrist]), name="Wrist check")
    own = await tstr_open_own(maker, bench, world)

    answers = await asyncio.gather(
        tstr_start(maker, bench, ledger, world, first),
        tstr_start(maker, bench, ledger, world, second),
        return_exceptions=True,
    )
    refused = [a for a in answers if isinstance(a, BaseException)]
    assert len(refused) == 1 and isinstance(refused[0], ToolException)
    assert refused[0].message == SESSION_BUSY
    marks = [(await tstr_stored(maker, world, entry)).running for entry in (first, second)]
    assert len([mark for mark in marks if mark is not None]) == 1
    assert bench.active(world.project) == [own.id] and len(bench.manager.started) == 1
    assert bench.looks.calls == [(world.project, own.id, True)]


async def test_a_refused_start_leaves_a_session_it_opened_that_another_test_runs_on(
    maker: Maker,
    bench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unit-level (P9 round 2 finding 5, round 3 ruling A): another start attaches to this
    start's session as it opens (its seat entered) and stores its mark first (the count answers
    one). The undo leaves its seat: the session stays open, and only this start's own recording
    is stopped."""
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    other = SimTestSeat(uuid.uuid4(), datetime.now(UTC) + timedelta(hours=1))
    from solus_api.livebench.bench_session_service import open_bench_session as plain_open

    async def opened_then_attached(deps: Any, *args: Any, **kwargs: Any) -> Any:
        started = await plain_open(deps, *args, **kwargs)
        session_id = started.record.id
        SIM_TEST_SEATS.enter(
            deps.manager, world.project, session_id, other, datetime.now(UTC), opened=False
        )
        return started

    async def busy(*args: Any, **kwargs: Any) -> int:
        return 1

    monkeypatch.setattr(sim_test_runner, "open_bench_session", opened_then_attached)
    monkeypatch.setattr(sim_test_runner, "tests_running_on", busy)
    with pytest.raises(ToolException) as caught:
        await tstr_start(maker, bench, ledger, world, entry_id)
    assert caught.value.message == SESSION_BUSY
    [opened] = bench.manager.list(world.project)
    assert opened.status == "active"
    assert bench.recorder.stopped == [{"run_id": bench.recorder.started[0]["run_id"]}]
    assert bench.looks.calls == []
    assert (await tstr_stored(maker, world, entry_id)).running is None


@pytest.mark.parametrize("same_test", [False, True], ids=["another_test", "the_same_test"])
async def test_a_start_refused_after_another_claimed_its_session_leaves_it_to_that_test(
    maker: Maker,
    bench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
    same_test: bool,
) -> None:
    """P9 round 2 finding 5, the real flow: X opens S and records it, then waits at its claim;
    Y attaches to S, records nothing (S already records) and stores its mark first. X is
    refused: its undo stops X's own recording and leaves S open under Y's mark; Y's judge, the
    last test to end on S, closes it (a test opened it and no person attached)."""
    await tstr_owned_world(ledger, world, world.member)
    x_entry = await tstr_save(maker, world, tstr_spec([world.arm]))
    y_entry = x_entry if same_test else await tstr_save(maker, world, tstr_spec([world.wrist]))
    reached, release = asyncio.Event(), asyncio.Event()
    claim = sim_test_runner._StrStart.claim

    async def gated(self: Any, session_id: uuid.UUID, now: datetime) -> None:
        if not reached.is_set():  # X, the first to reach its claim
            reached.set()
            await release.wait()
        await claim(self, session_id, now)

    monkeypatch.setattr(sim_test_runner._StrStart, "claim", gated)
    x_task = asyncio.ensure_future(tstr_start(maker, bench, ledger, world, x_entry))
    try:
        await asyncio.wait_for(reached.wait(), 10)
        y_answer = await asyncio.wait_for(tstr_start(maker, bench, ledger, world, y_entry), 30)
    finally:
        release.set()
        x_result = await asyncio.wait_for(asyncio.gather(x_task, return_exceptions=True), 30)

    assert isinstance(x_result[0], ToolException)
    session_id = uuid.UUID(y_answer["session_id"])
    assert y_answer["run_id"] is None
    assert bench.manager.get(world.project, session_id).status == "active"
    assert bench.recorder.stopped == [{"run_id": bench.recorder.started[0]["run_id"]}]
    y_mark = (await tstr_stored(maker, world, y_entry)).running
    assert y_mark is not None and y_mark.session_id == session_id
    assert y_mark.opened_session is False

    await _tstra_judge(maker, bench, world, y_entry, y_mark.expires_at + timedelta(seconds=1))
    assert bench.manager.get(world.project, session_id).status == "ended"


async def test_a_start_that_attached_and_is_refused_under_the_lock_makes_no_cadence_call(
    maker: Maker,
    bench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    own = await tstr_open_own(maker, bench, world)

    async def refused(*args: Any, **kwargs: Any) -> Any:
        raise APIError(409, "conflict", ALREADY_RUNNING)

    monkeypatch.setattr(sim_test_runner, "mark_running", refused)
    with pytest.raises(ToolException) as caught:
        await tstr_start(maker, bench, ledger, world, entry_id)
    assert caught.value.message == ALREADY_RUNNING
    assert bench.looks.calls == []
    assert bench.manager.get(world.project, own.id).status == "active"
    assert bench.recorder.stopped == [{"run_id": bench.recorder.started[0]["run_id"]}]


async def test_a_start_that_opened_and_fails_after_arming_disarms_and_closes_its_session(
    maker: Maker,
    bench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))

    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("the event store failed")

    monkeypatch.setattr(sim_test_runner, "emit_event", broken)  # the started event, after arming
    with pytest.raises(RuntimeError):
        await tstr_start(maker, bench, ledger, world, entry_id)
    [opened] = bench.manager.list(world.project)
    assert opened.status == "ended"
    assert bench.looks.calls == [
        (world.project, opened.id, True),
        (world.project, opened.id, False),
    ]
    assert bench.recorder.stopped == [{"run_id": bench.recorder.started[0]["run_id"]}]
    assert (await tstr_stored(maker, world, entry_id)).running is None


async def _tstra_open_as(maker: Maker, bench: TstrBench, world: TstrWorld, user: User) -> uuid.UUID:
    from solus_api.livebench.bench_router import BenchSessionIn
    from solus_api.livebench.bench_session_service import open_bench_session
    from test_sim_test_runner import MODEL, PROVIDER, WORLD

    async with maker() as db:
        actor = BenchActor(project_id=world.project, team_id=world.team, user=user, via="sol")
        body = BenchSessionIn.model_validate(
            {"mode": "sim", "config": {"provider": PROVIDER, "world": WORLD, "model": MODEL}}
        )
        started = await open_bench_session(bench.deps, db, actor, body)
        await db.commit()
        return started.record.id
