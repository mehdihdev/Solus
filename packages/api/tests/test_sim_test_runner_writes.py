"""What a saved test's run writes when a step of it fails (SOLUSDEV-330 P9 review round 3,
findings 7, 8 and 9).

- A judge whose cleanup commit fails still stores its result and clears its mark: the result
  write reads no ORM instance the rollback expired.
- A test that ends on a session a person already stopped writes no second
  `bench.session_stopped`.
- A start that fails while it records leaves `bench.session_started` with its
  `bench.session_stopped`: the data-collection log never holds a stop without its start."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.bench_session_service import close_bench_session
from solus_api.livebench.bench_subject_types import BenchActor
from solus_api.livebench.sim_tests import sim_test_runner
from solus_api.livebench.sim_tests.sim_test_runner import judge_test_run
from solus_api.models import User
from solus_api.simulation.sessions_ledger import SessionsLedger
from sqlalchemy.exc import PendingRollbackError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_sim_test_runner import (
    Maker,
    TstrBench,
    TstrWorld,
    tstr_events,
    tstr_owned_world,
    tstr_save,
    tstr_seed,
    tstr_spec,
    tstr_start,
    tstr_stored,
)
from test_sim_test_runner_judge import (
    ROUTINE,
    TstrjBench,
    tstrj_checks,
    tstrj_sim_run,
    tstrj_started,
)


@pytest.fixture
def tr3w_maker(engine: AsyncEngine) -> Maker:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def tr3w_world(tr3w_maker: Maker) -> TstrWorld:
    return await tstr_seed(tr3w_maker)


@pytest.fixture
def tr3w_ledger(tr3w_maker: Maker) -> SessionsLedger:
    return SessionsLedger(tr3w_maker)


@pytest.fixture
async def tr3w_bench(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[TstrBench]:
    made = TstrBench()
    monkeypatch.setattr(sim_test_runner, "start_recording", made.recorder.start)
    monkeypatch.setattr(sim_test_runner, "stop_recording", made.recorder.stop)
    try:
        yield made
    finally:
        await made.manager.aclose_all()


async def _tr3w_actor(db: Any, world: TstrWorld) -> BenchActor:
    user = await db.get(User, world.member)
    assert user is not None
    return BenchActor(project_id=world.project, team_id=world.team, user=user, via="sol")


async def test_a_judge_whose_cleanup_commit_fails_still_stores_its_result(
    tr3w_maker: Maker, tr3w_world: TstrWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 7: the cleanup's commit fails, the rollback expires every instance of the
    session; the stop and the close run, then the verdict is stored and the mark cleared."""
    maker, world, bench = tr3w_maker, tr3w_world, TstrjBench()
    monkeypatch.setattr(sim_test_runner, "stop_recording", bench.recorder.stop)
    monkeypatch.setattr(sim_test_runner, "close_bench_session", bench.close)
    run = await tstrj_started(maker, world)
    filed = run.started_at + timedelta(seconds=5)
    await tstrj_sim_run(maker, world, ROUTINE, filed)
    bench.manager.held = tstrj_checks(run, world.arm)

    async def no_sleep(seconds: float) -> None:
        return None

    async with maker() as db:
        actor, plain = await _tr3w_actor(db, world), db.commit
        failed: list[bool] = []

        async def fails_once() -> None:
            if not failed:
                failed.append(True)
                raise PendingRollbackError("the connection dropped")
            await plain()

        db.commit = fails_once  # type: ignore[method-assign]
        at = filed + timedelta(seconds=10)
        with bind_scope(GraphReadScope(world.project, viewer_id=world.member)):
            answer = await judge_test_run(
                bench.deps, db, actor, run.entry_id, clock=lambda: at, sleep=no_sleep
            )

    assert failed == [True]
    assert answer["verdict"] == "passed"
    assert bench.closed == [run.session_id]
    assert bench.recorder.stopped == [{"run_id": run.run_id}]
    stored = await tstr_stored(maker, world, run.entry_id)
    assert stored.running is None
    assert stored.last_result is not None and stored.last_result.verdict == "passed"


async def test_a_test_ending_on_a_session_a_person_stopped_writes_no_second_stop_event(
    tr3w_maker: Maker, tr3w_bench: TstrBench, tr3w_ledger: SessionsLedger, tr3w_world: TstrWorld
) -> None:
    """Finding 8: the person stops the test's session by hand; the test is judged later."""
    maker, bench, world = tr3w_maker, tr3w_bench, tr3w_world
    await tstr_owned_world(tr3w_ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    long_ago = datetime.now(UTC) - timedelta(hours=1)
    started = await tstr_start(maker, bench, tr3w_ledger, world, entry_id, clock=lambda: long_ago)
    session_id = uuid.UUID(started["session_id"])
    async with maker() as db:
        await close_bench_session(bench.deps, db, await _tr3w_actor(db, world), session_id)
        await db.commit()

    async def no_sleep(seconds: float) -> None:
        return None

    async with maker() as db:
        actor, at = await _tr3w_actor(db, world), datetime.now(UTC)
        with bind_scope(GraphReadScope(world.project, viewer_id=world.member)):
            await judge_test_run(bench.deps, db, actor, entry_id, clock=lambda: at, sleep=no_sleep)

    stopped = await tstr_events(maker, world.project, "bench.session_stopped")
    assert [event["session_id"] for event in stopped] == [str(session_id)]


async def test_a_start_that_fails_while_it_records_keeps_both_session_events(
    tr3w_maker: Maker,
    tr3w_bench: TstrBench,
    tr3w_ledger: SessionsLedger,
    tr3w_world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding 9: the recording fails with a non-API error after the open; the undo closes the
    session. Its start and its stop are both in the log, for the same session."""
    maker, bench, world = tr3w_maker, tr3w_bench, tr3w_world
    await tstr_owned_world(tr3w_ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the recorder failed")

    monkeypatch.setattr(sim_test_runner, "start_recording", broken)
    with pytest.raises(RuntimeError, match="the recorder failed"):
        await tstr_start(maker, bench, tr3w_ledger, world, entry_id)

    [opened] = bench.manager.list(world.project)
    assert opened.status == "ended"
    started = await tstr_events(maker, world.project, "bench.session_started")
    stopped = await tstr_events(maker, world.project, "bench.session_stopped")
    assert [e["session_id"] for e in started] == [e["session_id"] for e in stopped]
    assert [e["session_id"] for e in started] == [str(opened.id)]
