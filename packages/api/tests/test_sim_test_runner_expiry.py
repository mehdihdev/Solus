"""An expired running mark (SOLUSDEV-330 P9-11, spec 1.9 start step 5; P9 review finding 3).

A start over an expired mark judges it `not_finished` and clears it; only the starter's own
expiry stops what that start opened. A cleanup closes a session and stops a recording only when
no other unexpired test of the project runs on that session: a test that attached to the session
since then keeps it (and the cleanup says so in one log line of ids and a fixed reason)."""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.bench_subject_types import BenchActor
from solus_api.livebench.sim_tests import sim_test_runner
from solus_api.livebench.sim_tests.sim_test_runner import SESSION_BUSY, judge_test_run
from solus_api.models import User
from solus_api.simulation.sessions_ledger import SessionsLedger
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_sim_test_runner import (
    PROVIDER,
    SIM_SESSION,
    Maker,
    TstrBench,
    TstrWorld,
    tstr_events,
    tstr_owned_world,
    tstr_refused,
    tstr_save,
    tstr_seed,
    tstr_spec,
    tstr_start,
    tstr_stored,
)
from test_sim_test_runner_judge import TstrjBench, tstrj_judge

SKIPPED = "reason=session_in_use"


@pytest.fixture
def maker(engine: AsyncEngine) -> Maker:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def world(maker: Maker) -> TstrWorld:
    return await tstr_seed(maker)


@pytest.fixture
def ledger(maker: Maker) -> SessionsLedger:
    return SessionsLedger(maker)


@pytest.fixture
async def bench(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[TstrBench]:
    made = TstrBench()
    monkeypatch.setattr(sim_test_runner, "start_recording", made.recorder.start)
    monkeypatch.setattr(sim_test_runner, "stop_recording", made.recorder.stop)
    try:
        yield made
    finally:
        await made.manager.aclose_all()


async def test_an_expired_mark_of_the_caller_is_cleared_and_its_session_stopped(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    long_ago = datetime.now(UTC) - timedelta(hours=1)
    first = await tstr_start(maker, bench, ledger, world, entry_id, clock=lambda: long_ago)
    first_session, first_run = uuid.UUID(first["session_id"]), uuid.UUID(first["run_id"])

    second = await tstr_start(maker, bench, ledger, world, entry_id)
    stored = await tstr_stored(maker, world, entry_id)
    assert stored.last_result is not None
    assert (stored.last_result.verdict, stored.last_result.reason) == ("not_judged", "not_finished")
    assert stored.last_result.session_id == first_session
    assert bench.manager.get(world.project, first_session).status == "ended"
    assert bench.recorder.stopped == [{"run_id": first_run}]
    assert (world.project, first_session, False) in bench.looks.calls
    assert stored.running is not None and str(stored.running.session_id) == second["session_id"]
    judged = await tstr_events(maker, world.project, "bench.test_judged")
    assert judged == [
        {
            "entry_id": str(entry_id),
            "verdict": "not_judged",
            "failing_count": 0,
            "reason": "not_finished",
            "where": "sim",
        }
    ]


async def test_an_expired_mark_of_a_teammate_is_cleared_and_their_session_left_running(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    await tstr_owned_world(ledger, world, world.mate)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    long_ago = datetime.now(UTC) - timedelta(hours=1)
    theirs = await tstr_start(
        maker, bench, ledger, world, entry_id, by=world.mate, clock=lambda: long_ago
    )
    await ledger.end_session(project_id=world.project, provider=PROVIDER, session_id=SIM_SESSION)
    await tstr_owned_world(ledger, world, world.member)
    armed = list(bench.looks.calls)

    mine = await tstr_start(maker, bench, ledger, world, entry_id)
    their_session = uuid.UUID(theirs["session_id"])
    assert bench.manager.get(world.project, their_session).status == "active"
    assert bench.recorder.stopped == []
    # W3 (P9H review round 2, finding 6): a teammate's take-over disarms the expired mark's
    # session too (before W3 only the starter's own take-over did), then the new start arms
    mine_session = uuid.UUID(mine["session_id"])
    disarmed, rearmed = (world.project, their_session, False), (world.project, mine_session, True)
    assert bench.looks.calls == [*armed, disarmed, rearmed]
    stored = await tstr_stored(maker, world, entry_id)
    assert stored.last_result is not None and stored.last_result.reason == "not_finished"
    assert stored.running is not None and stored.running.started_by == world.member


async def tstre_expired_then_attached(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """Test A started an hour ago (its mark expired); test B then started and attached to A's
    session. Answers A's entry, A's session and A's own recording."""
    await tstr_owned_world(ledger, world, world.member)
    first = await tstr_save(maker, world, tstr_spec([world.arm]))
    long_ago = datetime.now(UTC) - timedelta(hours=1)
    started = await tstr_start(maker, bench, ledger, world, first, clock=lambda: long_ago)
    other = await tstr_save(maker, world, tstr_spec([world.wrist]), name="Wrist check")
    attached = await tstr_start(maker, bench, ledger, world, other)
    assert attached["session_id"] == started["session_id"]
    return first, uuid.UUID(started["session_id"]), uuid.UUID(started["run_id"])


async def test_a_take_over_leaves_a_session_another_running_test_attached_to(
    maker: Maker,
    bench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    caplog: pytest.LogCaptureFixture,
) -> None:
    first, session_id, first_run = await tstre_expired_then_attached(maker, bench, ledger, world)

    with caplog.at_level(logging.INFO, logger="solus.livebench.sim_tests.runner"):
        refused = await tstr_refused(tstr_start(maker, bench, ledger, world, first))

    assert refused.message == SESSION_BUSY  # B still runs there
    assert bench.manager.get(world.project, session_id).status == "active"
    # A's own recording is stopped at A's cleanup (B recorded nothing: the session already
    # recorded); the refused retry's own recording is undone too
    retry_run = bench.recorder.started[-1]["run_id"]
    assert retry_run != first_run
    assert bench.recorder.stopped == [{"run_id": first_run}, {"run_id": retry_run}]
    assert (world.project, session_id, False) not in bench.looks.calls
    stored = await tstr_stored(maker, world, first)
    assert stored.last_result is not None and stored.last_result.reason == "not_finished"
    skipped = [r.getMessage() for r in caplog.records if SKIPPED in r.getMessage()]
    line = f"sim test close skipped entry_id={first} session_id={session_id} {SKIPPED}"
    assert skipped == [line, line]  # the take-over's cleanup, then the retry's undo


async def test_a_late_judge_stops_its_recording_and_leaves_a_session_another_test_runs_on(
    maker: Maker,
    bench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, session_id, first_run = await tstre_expired_then_attached(maker, bench, ledger, world)
    judge = TstrjBench()
    monkeypatch.setattr(sim_test_runner, "stop_recording", judge.recorder.stop)
    monkeypatch.setattr(sim_test_runner, "close_bench_session", judge.close)

    answer = await tstrj_judge(maker, judge, world, first, datetime.now(UTC))

    assert (answer["verdict"], answer["reason"]) == ("not_judged", "not_finished")
    assert judge.closed == [] and judge.recorder.stopped == [{"run_id": first_run}]
    assert judge.looks.calls == []  # B runs on the session: its cadence stays on
    assert (await tstr_stored(maker, world, first)).running is None


async def _tr2_judge(
    maker: Maker, bench: TstrBench, world: TstrWorld, entry_id: uuid.UUID, at: datetime
) -> dict[str, Any]:
    """`judge_test_run` on the real session manager, the member's scope bound, no settle."""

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


@pytest.mark.parametrize("person_attached", [False, True], ids=["no_person", "person_attached"])
async def test_the_last_test_to_end_on_a_session_a_test_opened_closes_it(
    maker: Maker,
    bench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    person_attached: bool,
) -> None:
    """P9 round 2 findings 2-4: A expires on S; B attaches to S (its recording is refused: A's
    still captures S); A is judged late; B is judged. A's recording is stopped at A's cleanup
    and S, which a test opened and no person attached to, is closed at B's."""
    await tstr_owned_world(ledger, world, world.member)
    first = await tstr_save(maker, world, tstr_spec([world.arm]))
    long_ago = datetime.now(UTC) - timedelta(hours=1)
    started = await tstr_start(maker, bench, ledger, world, first, clock=lambda: long_ago)
    session_id, first_run = uuid.UUID(started["session_id"]), uuid.UUID(started["run_id"])
    second = await tstr_save(maker, world, tstr_spec([world.wrist]), name="Wrist check")
    attached = await tstr_start(maker, bench, ledger, world, second)
    assert attached["session_id"] == str(session_id)
    marked = (await tstr_stored(maker, world, second)).running
    assert marked is not None and marked.run_id is None and marked.opened_session is False

    await _tr2_judge(maker, bench, world, first, datetime.now(UTC))
    assert bench.recorder.stopped == [{"run_id": first_run}]
    assert bench.manager.get(world.project, session_id).status == "active"  # B runs on it
    if person_attached:
        bench.manager.person_attached(world.project, session_id, mark=True)

    later = datetime.now(UTC) + timedelta(hours=1)  # B's mark has expired: not_finished
    answer = await _tr2_judge(maker, bench, world, second, later)

    assert answer["reason"] == "not_finished"
    assert bench.recorder.stopped == [{"run_id": first_run}]  # B recorded nothing
    status = bench.manager.get(world.project, session_id).status
    assert status == ("active" if person_attached else "ended")
