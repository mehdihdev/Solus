"""A failed or cancelled start's undo on a broken transaction (SOLUSDEV-330 P9 review round 2,
finding 10).

The undo's commit (the one that ends the transaction before any stop or close) goes through the
runner's quiet helper: when it fails, the recording this start opened is still stopped and the
session it opened still closed, and the start's own error (or its cancel) is what surfaces."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
from solus_api.livebench.sim_tests import sim_test_runner
from solus_api.simulation.sessions_ledger import SessionsLedger
from sqlalchemy.exc import PendingRollbackError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_sim_test_runner import (
    Maker,
    TstrBench,
    TstrWorld,
    tstr_owned_world,
    tstr_save,
    tstr_seed,
    tstr_spec,
    tstr_start,
    tstr_stored,
)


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


def _tr2_break_commits(db: AsyncSession) -> None:
    """From now on every commit of this member's session fails, as on a dead connection."""

    async def broken_commit() -> None:
        raise PendingRollbackError("the transaction is broken")

    db.commit = broken_commit  # type: ignore[method-assign]


def _tr2_cleaned_up(bench: TstrBench, world: TstrWorld) -> None:
    [opened] = bench.manager.list(world.project)
    assert opened.status == "ended"
    assert bench.recorder.stopped == [{"run_id": bench.recorder.started[0]["run_id"]}]


async def test_a_failed_commit_in_the_undo_still_stops_and_closes_and_keeps_the_error(
    maker: Maker,
    bench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))

    async def broken(db: AsyncSession, *args: Any, **kwargs: Any) -> Any:
        _tr2_break_commits(db)
        raise RuntimeError("the store failed")

    monkeypatch.setattr(sim_test_runner, "mark_running", broken)
    with pytest.raises(RuntimeError, match="the store failed"):
        await tstr_start(maker, bench, ledger, world, entry_id)
    _tr2_cleaned_up(bench, world)
    assert (await tstr_stored(maker, world, entry_id)).running is None


async def test_a_cancelled_start_whose_undo_commit_fails_still_surfaces_the_cancel(
    maker: Maker,
    bench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    reached, never = asyncio.Event(), asyncio.Event()

    async def blocked(db: AsyncSession, *args: Any, **kwargs: Any) -> Any:
        _tr2_break_commits(db)
        reached.set()
        await never.wait()  # released only by the test's cancel

    monkeypatch.setattr(sim_test_runner, "mark_running", blocked)
    task = asyncio.ensure_future(tstr_start(maker, bench, ledger, world, entry_id))
    await asyncio.wait_for(reached.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 30)
    assert task.cancelled()
    _tr2_cleaned_up(bench, world)
    assert (await tstr_stored(maker, world, entry_id)).running is None
