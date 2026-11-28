"""SOLUSDEV-330 Y1b: a close that waited for another close decides again after its wait, as a
first close does. When the first close was cancelled before it ended the session (inside the
routine's stop, say), the waiter ends it and writes the one `bench.session_stopped`; when the
first close ended it, the waiter answers the ended session and writes nothing. One session, at
most one event.

The bench is the recording service's rig; every step is ordered by events, never by sleeps.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from guided_rig import FakeClock
from solus_api.hardware import routines
from solus_api.hardware.routines import RoutineRegistry
from solus_api.livebench import bench_session_service
from solus_api.livebench.bench_subject_types import BenchActor
from solus_api.livebench.runs import routine_stop
from solus_api.livebench.sessions import BenchSessionOut
from solus_api.models import DataEvent
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_session_close_routine import (
    _tm3_close,
    _tm3_op,
    _tm3_patch,
    _tm3_routine_run,
    _Tm3Registry,
)
from test_bench_session_close_routine_end import _Ty1Filing, _ty2_session_stops
from test_routine_stop_shield import _Ty1Handle
from test_run_recording_service import _loaded, _RrsRig
from test_run_recording_service import rig as rig
from test_run_subject import _attrs

_TY1B_WAIT_S = 30.0


@pytest.fixture
async def _ty1b_registry(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[RoutineRegistry]:
    registry = RoutineRegistry(FakeClock())
    monkeypatch.setattr(routines, "ROUTINES", registry)
    yield registry
    await registry.end_all("restart")


async def _ty1b_wait(awaitable: Any) -> Any:
    return await asyncio.wait_for(awaitable, timeout=_TY1B_WAIT_S)


def _ty1b_reads(monkeypatch: pytest.MonkeyPatch, count: int) -> list[asyncio.Event]:
    """Each close's read of its session sets the next event, in the order the closes read."""
    read = bench_session_service.visible_session
    reads = [asyncio.Event() for _ in range(count)]

    async def visible(*args: Any) -> BenchSessionOut:
        shown = await read(*args)
        next(event for event in reads if not event.is_set()).set()
        return shown

    monkeypatch.setattr(bench_session_service, "visible_session", visible)
    return reads


def _ty1b_bob(rig: _RrsRig, monkeypatch: pytest.MonkeyPatch) -> BenchActor:
    """Bob, a teammate who sees the session, consenting so his events are kept: who wrote the
    one event is then told by its user."""
    monkeypatch.setattr(rig.bob, "data_collection_consent", True)
    return rig.actor(rig.bob)


async def _ty1b_stoppers(db: AsyncSession, rig: _RrsRig, session_id: uuid.UUID) -> list[Any]:
    """Who wrote each `bench.session_stopped` of the session."""
    rows = await db.execute(
        select(DataEvent.user_id, DataEvent.payload).where(
            DataEvent.project_id == rig.project, DataEvent.event_type == "bench.session_stopped"
        )
    )
    return [user for user, payload in rows if payload.get("session_id") == str(session_id)]


async def _ty1b_cancel(task: asyncio.Task[Any]) -> None:
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await _ty1b_wait(task)


async def test_a_waiter_behind_a_cancelled_first_close_ends_the_session_and_says_so_once(
    rig: _RrsRig,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    _ty1b_registry: RoutineRegistry,
) -> None:
    _, bench, info = await _tm3_routine_run(rig, db)
    handle, callbacks = _Ty1Handle(), _Ty1Filing(rig, info.id)
    await _ty1b_registry.start(
        handle, {"kind": "sweep", "duration_s": 4.0}, project_id=str(rig.project),
        user_id=str(rig.alice.id), conversation_id="c1", robot_id="r1", device_ref="dev-1",
        run_id=str(info.id), callbacks=callbacks,
    )  # fmt: skip
    reads = _ty1b_reads(monkeypatch, 2)
    # Y2: an order spy, no wait: the waiter's own code waits for the routine's end
    session_stops = _ty2_session_stops(monkeypatch, rig, callbacks.ended)

    first = asyncio.create_task(_tm3_close(rig, bench.id))
    try:
        assert await asyncio.to_thread(handle.joining.wait, _TY1B_WAIT_S)
        second = asyncio.create_task(_tm3_close(rig, bench.id, _ty1b_bob(rig, monkeypatch)))
        await _ty1b_wait(reads[1].wait())
        await _ty1b_cancel(first)
    finally:
        handle.let_go.set()
    closed = await _ty1b_wait(second)

    assert session_stops == [True]  # the routine's own end ran before the waiter's session stop
    assert await _ty1b_stoppers(db, rig, bench.id) == [rig.bob.id]
    assert first.cancelled() and closed.status == "ended"
    assert (rig.project, bench.id) not in routine_stop._STOPPING  # noqa: SLF001
    assert callbacks.ends == [("stopped", None)]
    assert (await _attrs(db, info.id))["summary"]["status"] == "completed"
    routine = (await _loaded(db, rig, info.id)).routine
    assert routine is not None and routine.end_reason == "stopped"


async def test_a_waiter_behind_a_first_close_that_ended_the_session_says_nothing(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, bench, info = await _tm3_routine_run(rig, db)
    registry = _tm3_patch(monkeypatch, _Tm3Registry(_tm3_op("op-1", rig.project, info.id)))
    registry.gate = asyncio.Event()
    reads = _ty1b_reads(monkeypatch, 2)

    first = asyncio.create_task(_tm3_close(rig, bench.id))
    second: asyncio.Task[Any] | None = None
    try:
        await _ty1b_wait(registry.entered.wait())
        second = asyncio.create_task(_tm3_close(rig, bench.id, _ty1b_bob(rig, monkeypatch)))
        await _ty1b_wait(reads[1].wait())
    finally:
        registry.gate.set()
        done = await _ty1b_wait(first)
        again = await _ty1b_wait(second) if second is not None else None

    assert again is not None and (done.status, again.status) == ("ended", "ended")
    assert await _ty1b_stoppers(db, rig, bench.id) == [rig.alice.id]
    assert registry.stopped == [("op-1", "stopped")]
    assert (rig.project, bench.id) not in routine_stop._STOPPING  # noqa: SLF001


async def test_three_closes_with_the_first_cancelled_say_so_once(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, bench, info = await _tm3_routine_run(rig, db)
    registry = _tm3_patch(monkeypatch, _Tm3Registry(_tm3_op("op-1", rig.project, info.id)))
    registry.gate = asyncio.Event()
    reads = _ty1b_reads(monkeypatch, 3)

    first = asyncio.create_task(_tm3_close(rig, bench.id))
    waiters: list[asyncio.Task[Any]] = []
    try:
        await _ty1b_wait(registry.entered.wait())
        for who in (_ty1b_bob(rig, monkeypatch), rig.actor()):
            waiters.append(asyncio.create_task(_tm3_close(rig, bench.id, who)))
        await _ty1b_wait(reads[2].wait())
        await _ty1b_cancel(first)
    finally:
        registry.gate.set()
    answers = [await _ty1b_wait(waiter) for waiter in waiters]

    assert [answer.status for answer in answers] == ["ended", "ended"]
    assert len(await _ty1b_stoppers(db, rig, bench.id)) == 1
    assert registry.stopped == [("op-1", "stopped")]
    assert rig.manager.get(rig.project, bench.id).status == "ended"
    assert (rig.project, bench.id) not in routine_stop._STOPPING  # noqa: SLF001
