"""SOLUSDEV-330 M2-03b: of two closes of one session at the same moment, the second waits for
the first's routine stop before it stops the session, so the routine's own end files its Run
before the session ends under it. The wait is bounded, and a first close that is cancelled
still frees the second and the claim.

Each step is ordered without real-time sleeps: `visible_session` is wrapped so the test knows
when the second close has read its session; from there to its first await (the wait for the
first close, or the manager's stop) nothing else runs. The routine registry is a fake.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from typing import Any

import pytest
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.hardware import routines
from solus_api.livebench import bench_session_service
from solus_api.livebench.runs import routine_stop
from solus_api.livebench.sessions import BenchSessionOut
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_session_close_routine import (
    _tm3_close,
    _tm3_op,
    _tm3_patch,
    _tm3_routine_run,
    _tm3_stopped_events,
    _Tm3Registry,
)
from test_run_recording_service import _loaded, _RrsRig
from test_run_recording_service import rig as rig
from test_run_subject import _attrs
from test_runs_service_recording import _TrsrRoutines

_TM3B_WAIT_S = 30.0


class _Tm3bRoutines(_TrsrRoutines):
    """M2-01's end-to-end routine (its end files the Run with the reason), held at a gate the
    test opens; `order` is told when its stop has returned."""

    def __init__(self, rig: _RrsRig, run_id: uuid.UUID, order: list[str]) -> None:
        super().__init__(rig, run_id)
        self.order = order
        self.entered = asyncio.Event()
        self.gate = asyncio.Event()

    async def stop(self, operation_id: str, reason: str, detail: str | None = None) -> None:
        self.entered.set()
        await asyncio.wait_for(self.gate.wait(), timeout=_TM3B_WAIT_S)
        await super().stop(operation_id, reason, detail)
        self.order.append("routine stopped")


def _tm3b_spies(
    monkeypatch: pytest.MonkeyPatch, rig: _RrsRig, order: list[str]
) -> list[asyncio.Event]:
    """The manager's stop says when it is reached; each close's read of its session sets the
    next event in the list returned (the first close's, then the second's)."""
    stop_session = rig.manager.stop
    read = bench_session_service.visible_session
    reads = [asyncio.Event(), asyncio.Event()]

    async def manager_stop(project_id: uuid.UUID, session_id: uuid.UUID) -> BenchSessionOut:
        order.append("session stop")
        return await stop_session(project_id, session_id)

    async def visible(*args: Any) -> BenchSessionOut:
        shown = await read(*args)
        next(event for event in reads if not event.is_set()).set()
        return shown

    monkeypatch.setattr(rig.manager, "stop", manager_stop)
    monkeypatch.setattr(bench_session_service, "visible_session", visible)
    return reads


async def _tm3b_wait(awaitable: Any) -> Any:
    return await asyncio.wait_for(awaitable, timeout=_TM3B_WAIT_S)


async def test_the_second_of_two_closes_waits_for_the_first_closes_routine_stop(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, bench, info = await _tm3_routine_run(rig, db)
    order: list[str] = []
    fake = _Tm3bRoutines(rig, info.id, order)
    monkeypatch.setattr(routines, "ROUTINES", fake)
    reads = _tm3b_spies(monkeypatch, rig, order)

    first = asyncio.create_task(_tm3_close(rig, bench.id))
    second: asyncio.Task[Any] | None = None
    try:
        await _tm3b_wait(fake.entered.wait())
        second = asyncio.create_task(_tm3_close(rig, bench.id))
        await _tm3b_wait(reads[1].wait())  # the second close is at its wait, or past it
        reached = list(order)
    finally:
        fake.gate.set()
        done = await _tm3b_wait(first)
        again = await _tm3b_wait(second) if second is not None else None

    assert reached == []
    assert order == ["routine stopped", "session stop", "session stop"]
    assert again is not None and (done.status, again.status) == ("ended", "ended")
    assert fake.ends == ["stopped"]
    summary = (await _attrs(db, info.id))["summary"]
    assert summary == fake.filed and summary["status"] == "completed"
    routine = (await _loaded(db, rig, info.id)).routine
    assert routine is not None and routine.end_reason == "stopped"
    assert await _tm3_stopped_events(db, rig, bench.id) == 1


async def test_a_first_close_cancelled_at_the_routine_frees_the_second_and_the_claim(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, bench, info = await _tm3_routine_run(rig, db)
    registry = _tm3_patch(monkeypatch, _Tm3Registry(_tm3_op("op-1", rig.project, info.id)))
    registry.gate = asyncio.Event()
    reads = _tm3b_spies(monkeypatch, rig, [])

    first = asyncio.create_task(_tm3_close(rig, bench.id))
    try:
        await _tm3b_wait(registry.entered.wait())
        second = asyncio.create_task(_tm3_close(rig, bench.id))
        await _tm3b_wait(reads[1].wait())
    finally:
        first.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _tm3b_wait(first)
        # Y2: the second close now waits for the routine stop the first left running; let it end
        registry.gate.set()
    closed = await _tm3b_wait(second)

    assert first.cancelled()
    assert closed.status == "ended"
    assert rig.manager.get(rig.project, bench.id).status == "ended"
    assert (rig.project, bench.id) not in routine_stop._STOPPING  # noqa: SLF001
    assert registry.stopped == [("op-1", "stopped")]


async def _ty1_close_on(rig: _RrsRig, db: AsyncSession, session_id: uuid.UUID) -> Any:
    """`close_bench_session` on the caller's own `db`, as `_tm3_close` runs it."""
    who = rig.actor()
    close = bench_session_service.close_bench_session
    with bind_scope(GraphReadScope(who.project_id, viewer_id=who.user.id)):
        closed = await _tm3b_wait(close(rig.deps, db, who, session_id))
    await db.commit()
    return closed


async def test_a_waiting_close_holds_no_transaction_while_it_waits(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Y1 (review r1, finding 4): a parked waiter holds no pooled connection, which the routine's
    # own end (filing its Run on another connection) may need
    _, bench, info = await _tm3_routine_run(rig, db)
    registry = _tm3_patch(monkeypatch, _Tm3Registry(_tm3_op("op-1", rig.project, info.id)))
    registry.gate = asyncio.Event()
    key, parked, seen = (rig.project, bench.id), asyncio.Event(), []
    real_wait = asyncio.wait

    async with rig.maker() as waiter:

        async def spy_wait(fs: Any, *args: Any, **kw: Any) -> Any:
            if routine_stop._STOPPING.get(key) in fs:  # noqa: SLF001
                seen.append(waiter.in_transaction())
                parked.set()
            return await real_wait(fs, *args, **kw)

        monkeypatch.setattr(asyncio, "wait", spy_wait)
        first = asyncio.create_task(_tm3_close(rig, bench.id))
        second: asyncio.Task[Any] | None = None
        try:
            await _tm3b_wait(registry.entered.wait())
            second = asyncio.create_task(_ty1_close_on(rig, waiter, bench.id))
            await _tm3b_wait(parked.wait())
        finally:
            registry.gate.set()
            done = await _tm3b_wait(first)
            again = await _tm3b_wait(second) if second is not None else None

    assert seen == [False]
    assert again is not None and (done.status, again.status) == ("ended", "ended")
    assert again.id == bench.id
    assert await _tm3_stopped_events(db, rig, bench.id) == 1


async def test_a_routine_stop_that_never_returns_holds_the_second_close_only_to_the_bound(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, bench, info = await _tm3_routine_run(rig, db)
    monkeypatch.setattr(routine_stop, "FIRST_STOP_WAIT_S", 0.2)
    registry = _tm3_patch(monkeypatch, _Tm3Registry(_tm3_op("op-1", rig.project, info.id)))
    registry.gate = asyncio.Event()  # never opened before the second close is answered

    first = asyncio.create_task(_tm3_close(rig, bench.id))
    try:
        await _tm3b_wait(registry.entered.wait())
        closed = await asyncio.wait_for(_tm3_close(rig, bench.id), timeout=10.0)
    finally:
        registry.gate.set()
        done = await _tm3b_wait(first)

    assert (closed.status, done.status) == ("ended", "ended")
    assert await _tm3_stopped_events(db, rig, bench.id) == 1
    assert (rig.project, bench.id) not in routine_stop._STOPPING  # noqa: SLF001
