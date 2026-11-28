"""`bench.run_test` never holds the project's lock across a step that waits on another connection
(SOLUSDEV-330 P9 review, findings 1, 13, 15 and 16).

A recording's stop waits for its final save, which takes the project's row lock on a connection
of its own; a session's close and open wait on the companion. So the runner ends its transaction
before each of them, on every path: the judge, the take-over of an expired mark and a start's
undo. Each step is probed from a SECOND connection with `FOR UPDATE NOWAIT`: the lock is free
when the step runs. A start cancelled after its open undoes exactly what it opened, shielded
from the cancel, and re-raises it."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from solus_api.core.errors import APIError
from solus_api.livebench.bench_session_service import close_bench_session
from solus_api.livebench.sim_tests import sim_test_runner
from solus_api.livebench.sim_tests.sim_test_runner import CHANGED_WHILE_STARTING
from solus_api.models import Project
from solus_api.simulation.sessions_ledger import SessionsLedger
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_sim_test_runner import (
    Maker,
    TstrBench,
    TstrWorld,
    tstr_owned_world,
    tstr_refused,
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
    tstrj_judge,
    tstrj_sim_run,
    tstrj_started,
)

WAIT_S = 10.0  # every wait below waits for the thing itself, bounded by this


async def tstrl_lock_free(maker: Maker, project: uuid.UUID) -> bool:
    """Whether the project's row lock is free right now, asked from a second connection."""
    async with maker() as db:
        try:
            await db.execute(
                select(Project.id).where(Project.id == project).with_for_update(nowait=True)
            )
        except DBAPIError:
            return False
        finally:
            await db.rollback()
        return True


@dataclass
class TstrlProbe:
    """Wraps a step: before it runs, the lock is asked for from another connection."""

    maker: Maker
    project: uuid.UUID
    seen: list[tuple[str, bool]] = field(default_factory=list)

    def wrap(self, step: str, act: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        async def probed(*args: Any, **kwargs: Any) -> Any:
            self.seen.append((step, await tstrl_lock_free(self.maker, self.project)))
            return await act(*args, **kwargs)

        return probed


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
async def sbench(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[TstrBench]:
    made = TstrBench()
    monkeypatch.setattr(sim_test_runner, "start_recording", made.recorder.start)
    monkeypatch.setattr(sim_test_runner, "stop_recording", made.recorder.stop)
    try:
        yield made
    finally:
        await made.manager.aclose_all()


def tstrl_probe_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    maker: Maker,
    world: TstrWorld,
    stop: Callable[..., Awaitable[Any]],
    close: Callable[..., Awaitable[Any]],
) -> TstrlProbe:
    probe = TstrlProbe(maker, world.project)
    monkeypatch.setattr(sim_test_runner, "stop_recording", probe.wrap("stop", stop))
    monkeypatch.setattr(sim_test_runner, "close_bench_session", probe.wrap("close", close))
    return probe


async def test_the_judge_holds_no_project_lock_while_it_stops_and_closes(
    maker: Maker, world: TstrWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = TstrjBench()
    probe = tstrl_probe_cleanup(monkeypatch, maker, world, bench.recorder.stop, bench.close)
    run = await tstrj_started(maker, world)
    filed = run.started_at + timedelta(seconds=5)
    await tstrj_sim_run(maker, world, ROUTINE, filed)
    bench.manager.held = tstrj_checks(run, world.arm)

    answer = await tstrj_judge(maker, bench, world, run.entry_id, filed + timedelta(seconds=10))

    assert answer["verdict"] == "passed"
    assert probe.seen == [("stop", True), ("close", True)]
    assert bench.closed == [run.session_id]
    stored = await tstr_stored(maker, world, run.entry_id)
    assert stored.running is None and stored.last_result is not None


async def test_taking_over_an_expired_mark_holds_no_lock_while_it_stops_and_closes(
    maker: Maker,
    sbench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    long_ago = datetime.now(UTC) - timedelta(hours=1)
    first = await tstr_start(maker, sbench, ledger, world, entry_id, clock=lambda: long_ago)
    probe = tstrl_probe_cleanup(
        monkeypatch, maker, world, sbench.recorder.stop, close_bench_session
    )

    second = await tstr_start(maker, sbench, ledger, world, entry_id)

    assert probe.seen == [("stop", True), ("close", True)]
    first_session = uuid.UUID(first["session_id"])
    assert sbench.manager.get(world.project, first_session).status == "ended"
    stored = await tstr_stored(maker, world, entry_id)
    assert stored.last_result is not None and stored.last_result.reason == "not_finished"
    assert stored.running is not None and str(stored.running.session_id) == second["session_id"]


async def test_a_refused_start_holds_no_lock_while_it_undoes_its_open(
    maker: Maker,
    sbench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refused under the lock (the claim and the store's read hold it): the undo ends the
    transaction first, then stops the recording and closes the session the start opened."""
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))

    async def changed(*args: Any, **kwargs: Any) -> Any:
        raise APIError(409, "conflict", CHANGED_WHILE_STARTING)

    monkeypatch.setattr(sim_test_runner, "mark_running", changed)
    probe = tstrl_probe_cleanup(
        monkeypatch, maker, world, sbench.recorder.stop, close_bench_session
    )

    refused = await tstr_refused(tstr_start(maker, sbench, ledger, world, entry_id))

    assert refused.message == CHANGED_WHILE_STARTING
    assert probe.seen == [("stop", True), ("close", True)]
    assert sbench.active(world.project) == []
    assert (await tstr_stored(maker, world, entry_id)).running is None


# ----------------------------------------------------------------------------- a cancelled start


async def tstrl_cancel_at_the_mark(
    maker: Maker,
    sbench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> asyncio.Task[Any]:
    """A start that hangs at its mark (past the open and the recording), then is cancelled."""
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    reached, never = asyncio.Event(), asyncio.Event()

    async def hangs(*args: Any, **kwargs: Any) -> Any:
        reached.set()
        await never.wait()

    monkeypatch.setattr(sim_test_runner, "mark_running", hangs)
    task = asyncio.create_task(tstr_start(maker, sbench, ledger, world, entry_id))
    await asyncio.wait_for(reached.wait(), WAIT_S)
    task.cancel()
    return task


async def test_a_start_cancelled_after_its_open_undoes_the_open_and_re_raises(
    maker: Maker,
    sbench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = await tstrl_cancel_at_the_mark(maker, sbench, ledger, world, monkeypatch)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, WAIT_S)
    [opened] = sbench.manager.list(world.project)
    assert opened.status == "ended"
    assert sbench.recorder.stopped == [{"run_id": sbench.recorder.started[0]["run_id"]}]
    assert sbench.looks.calls == []


async def test_a_second_cancel_during_the_undo_does_not_stop_it(
    maker: Maker,
    sbench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stopping, go_on = asyncio.Event(), asyncio.Event()
    plain_stop = sbench.recorder.stop

    async def slow_stop(*args: Any, **kwargs: Any) -> Any:
        stopping.set()
        await go_on.wait()
        return await plain_stop(*args, **kwargs)

    monkeypatch.setattr(sim_test_runner, "stop_recording", slow_stop)
    task = await tstrl_cancel_at_the_mark(maker, sbench, ledger, world, monkeypatch)
    await asyncio.wait_for(stopping.wait(), WAIT_S)
    task.cancel()  # again, while the undo stops the recording
    go_on.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, WAIT_S)
    [opened] = sbench.manager.list(world.project)
    assert opened.status == "ended"
    assert len(sbench.recorder.stopped) == 1


async def test_a_retry_after_a_cancelled_start_opens_afresh_and_attaches_to_no_orphan(
    maker: Maker,
    sbench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = await tstrl_cancel_at_the_mark(maker, sbench, ledger, world, monkeypatch)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, WAIT_S)
    monkeypatch.undo()
    monkeypatch.setattr(sim_test_runner, "start_recording", sbench.recorder.start)
    monkeypatch.setattr(sim_test_runner, "stop_recording", sbench.recorder.stop)
    [orphan] = sbench.manager.list(world.project)
    entry_id = (await tstrl_only_entry(maker, world)).entry.id

    answer = await tstr_start(maker, sbench, ledger, world, entry_id)

    assert answer["session_id"] != str(orphan.id)
    assert sbench.active(world.project) == [uuid.UUID(answer["session_id"])]


async def tstrl_only_entry(maker: Maker, world: TstrWorld) -> Any:
    from solus_api.livebench.sim_tests.sim_test_store import find_by_name
    from test_sim_test_runner import NAME

    async with maker() as db:
        found = await find_by_name(db, world.project, NAME)
        assert found is not None
        return found
