"""SOLUSDEV-330 Y3 (M2 review r3, finding 1): a stop of a Run, or a close of its session, that
arrives while the routine is ending for ANY other cause (a warning finding, the routine card's
Stop, the timeout sweep, its own finish) waits for that end, which files the Run with its reason.

The registry is the REAL one; its handle's `join` blocks until the test lets it go and its end
files the Run as onboarding's does. Nothing moves.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable
from typing import Any

import pytest
from guided_rig import FakeClock
from solus_api.hardware import routines
from solus_api.hardware.routines import GRACE_S, RoutineOperation, RoutineRegistry
from solus_api.livebench.runs import routine_stop, run_recording_service
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_session_close_routine import _tm3_close, _tm3_routine_run
from test_bench_session_close_routine_end import _Ty1Filing, _ty2_session_stops
from test_routine_stop_retry import _ty2_stop
from test_routine_stop_shield import _Ty1Callbacks, _Ty1Handle
from test_run_recording_service import _loaded, _RrsRig
from test_run_recording_service import rig as rig

_TY3_WAIT_S = 10.0
_TY3_PLAN = {"kind": "sweep", "duration_s": 4.0}
_TY3_PROJECT, _TY3_RUN = uuid.UUID(int=41), uuid.UUID(int=42)
_TY3_LOGGER = "solus_api.livebench.runs.routine_stop"
#: Each origin of a routine's end that is not a stop of its Run, and the reason it files.
_TY3_ORIGINS = {"finding": "finding", "card": "stopped", "timeout": "timeout", "done": "done"}


@pytest.fixture
async def _ty3_clock(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FakeClock]:
    clock = FakeClock()
    registry = RoutineRegistry(clock)
    monkeypatch.setattr(routines, "ROUTINES", registry)
    yield clock
    await registry.end_all("restart")


def _ty3_registry() -> RoutineRegistry:
    return routines.ROUTINES


async def _ty3_moving(
    handle: _Ty1Handle, callbacks: Any, run: uuid.UUID, project: uuid.UUID
) -> RoutineOperation:
    return await _ty3_registry().start(
        handle, _TY3_PLAN, project_id=str(project), user_id="alice", conversation_id="c1",
        robot_id="r1", device_ref="dev-1", run_id=str(run), callbacks=callbacks,
    )  # fmt: skip


def _ty3_ending(origin: str, op: RoutineOperation, handle: _Ty1Handle, clock: FakeClock) -> Any:
    """Start the routine's end from `origin`: the task that runs it (None: its own poll does)."""
    registry = _ty3_registry()
    if origin == "finding":
        return asyncio.create_task(registry.on_raised(op.project_id, op.robot_id, ["warning-1"]))
    if origin == "card":  # `on_declined`'s one registry call
        return asyncio.create_task(registry.stop(op.id, "stopped"))
    if origin == "timeout":
        clock.advance(op.duration_s + GRACE_S + 1)
        return asyncio.create_task(registry.sweep())
    handle.finish("done")  # the poll task sees the motion ended and stops it
    return None


def _ty3_entered(monkeypatch: pytest.MonkeyPatch, module: Any) -> asyncio.Event:
    """Set when `module`'s call of `stop_routines_of` is reached."""
    real, entered = routine_stop.stop_routines_of, asyncio.Event()

    async def spy(run_id: uuid.UUID, project_id: uuid.UUID) -> int:
        entered.set()
        return await real(run_id, project_id)

    monkeypatch.setattr(module, "stop_routines_of", spy)
    return entered


async def _ty3_in_window(
    handle: _Ty1Handle, entered: asyncio.Event, stopper: Awaitable[Any]
) -> asyncio.Task[Any]:
    """With the routine in its join, run `stopper` until it reaches the routine stop."""
    assert await asyncio.to_thread(handle.joining.wait, _TY3_WAIT_S)
    task = asyncio.ensure_future(stopper)
    await asyncio.wait_for(entered.wait(), timeout=_TY3_WAIT_S)
    for _ in range(20):  # let it run on as far as it goes without the routine's end
        await asyncio.sleep(0)
    return task


async def _ty3_settle(task: Any) -> None:
    if task is not None:
        await asyncio.wait_for(task, timeout=_TY3_WAIT_S)


@pytest.mark.parametrize("origin", sorted(_TY3_ORIGINS))
async def test_a_runs_stop_while_its_routine_ends_from_another_origin_files_that_reason(
    rig: _RrsRig,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    _ty3_clock: FakeClock,
    origin: str,
) -> None:
    _, _bench, info = await _tm3_routine_run(rig, db)
    handle, callbacks = _Ty1Handle(), _Ty1Filing(rig, info.id)
    op = await _ty3_moving(handle, callbacks, info.id, rig.project)
    entered = _ty3_entered(monkeypatch, run_recording_service)
    ended_first: list[bool] = []

    async def stop() -> Any:
        done = await _ty2_stop(rig, info.id)
        ended_first.append(callbacks.ended.is_set())
        return done

    ending = _ty3_ending(origin, op, handle, _ty3_clock)
    try:
        stopper = await _ty3_in_window(handle, entered, stop())
    finally:
        handle.let_go.set()
    await asyncio.wait_for(stopper, timeout=_TY3_WAIT_S)
    await _ty3_settle(ending)

    assert ended_first == [True]
    assert callbacks.ends == [(_TY3_ORIGINS[origin], None)]
    routine = (await _loaded(db, rig, info.id)).routine
    assert routine is not None and routine.end_reason == _TY3_ORIGINS[origin]


async def test_a_sessions_close_while_its_routine_ends_on_a_finding_ends_the_session_after(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, _ty3_clock: FakeClock
) -> None:
    _, bench, info = await _tm3_routine_run(rig, db)
    handle, callbacks = _Ty1Handle(), _Ty1Filing(rig, info.id)
    op = await _ty3_moving(handle, callbacks, info.id, rig.project)
    entered = _ty3_entered(monkeypatch, routine_stop)
    session_stops = _ty2_session_stops(monkeypatch, rig, callbacks.ended)

    ending = _ty3_ending("finding", op, handle, _ty3_clock)
    try:
        closer = await _ty3_in_window(handle, entered, _tm3_close(rig, bench.id))
    finally:
        handle.let_go.set()
    closed = await asyncio.wait_for(closer, timeout=_TY3_WAIT_S)
    await _ty3_settle(ending)

    assert session_stops == [True]  # the routine's own end ran before the session stopped
    assert closed.status == "ended"
    routine = (await _loaded(db, rig, info.id)).routine
    assert routine is not None and routine.end_reason == "finding"


async def test_an_end_from_another_origin_that_never_finishes_holds_a_stopper_to_the_bound(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, _ty3_clock: FakeClock
) -> None:
    monkeypatch.setattr(routine_stop, "IN_FLIGHT_WAIT_S", 0.2)
    handle, callbacks = _Ty1Handle(), _Ty1Callbacks()
    handle.let_go.set()
    callbacks.gate = asyncio.Event()
    op = await _ty3_moving(handle, callbacks, _TY3_RUN, _TY3_PROJECT)
    ending = _ty3_ending("finding", op, handle, _ty3_clock)
    try:
        await asyncio.wait_for(callbacks.entered.wait(), timeout=_TY3_WAIT_S)
        with caplog.at_level(logging.WARNING, logger=_TY3_LOGGER):
            stop = routine_stop.stop_routines_of(_TY3_RUN, _TY3_PROJECT)
            count = await asyncio.wait_for(stop, timeout=_TY3_WAIT_S)
    finally:
        callbacks.gate.set()
    await _ty3_settle(ending)

    assert count == 0
    said = [r.getMessage() for r in caplog.records if r.name == _TY3_LOGGER]
    assert said == [f"a run's routine stop still running past the wait run={_TY3_RUN}"]
    assert callbacks.ends == [("finding", None)]


async def _ty4_let_go_later(handle: _Ty1Handle) -> None:
    """Let the join go only well after the routine reached it (a stopper that did not wait for
    it has long returned by then)."""
    assert await asyncio.to_thread(handle.joining.wait, _TY3_WAIT_S)
    for _ in range(20):
        await asyncio.sleep(0)
    handle.let_go.set()


async def test_a_stop_of_another_origin_scheduled_just_before_a_runs_stop_files_its_reason(
    caplog: pytest.LogCaptureFixture, _ty3_clock: FakeClock
) -> None:
    """Y4 (review r4, finding 1): the other origin's stop task is ahead of this module's in the
    ready queue; it pops the routine first. The Run's stop still returns after its end, counts 0."""
    registry, handle, callbacks = _ty3_registry(), _Ty1Handle(), _Ty1Callbacks()
    op = await _ty3_moving(handle, callbacks, _TY3_RUN, _TY3_PROJECT)
    releaser = asyncio.create_task(_ty4_let_go_later(handle))
    other = asyncio.ensure_future(registry.stop(op.id, "finding"))
    try:
        with caplog.at_level(logging.INFO, logger=_TY3_LOGGER):
            stop = routine_stop.stop_routines_of(_TY3_RUN, _TY3_PROJECT)  # no yield before it
            count = await asyncio.wait_for(stop, timeout=_TY3_WAIT_S)
        ended = callbacks.ended.is_set()
    finally:
        handle.let_go.set()
    await asyncio.wait_for(asyncio.gather(releaser, other), timeout=_TY3_WAIT_S)

    assert (count, ended) == (0, True)
    assert callbacks.ends == [("finding", None)]
    assert [r.getMessage() for r in caplog.records if r.name == _TY3_LOGGER] == []


async def test_a_stop_that_never_ends_holds_a_second_stopper_to_one_bound_and_one_line(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, _ty3_clock: FakeClock
) -> None:
    """Y5 (review r5, finding 2): the second stopper's first wait holds the first stopper's stop
    task before it ran; the registry's future it creates later is in neither wait's past. Both
    waits share one deadline, and the Run's late line is said once."""
    bound = 0.3
    monkeypatch.setattr(routine_stop, "IN_FLIGHT_WAIT_S", bound)
    handle, callbacks = _Ty1Handle(), _Ty1Callbacks()
    handle.let_go.set()
    callbacks.gate = asyncio.Event()
    await _ty3_moving(handle, callbacks, _TY3_RUN, _TY3_PROJECT)
    first = asyncio.create_task(routine_stop.stop_routines_of(_TY3_RUN, _TY3_PROJECT))
    await asyncio.sleep(0)  # the first stopper schedules its stop task, which has not run yet
    loop = asyncio.get_running_loop()
    try:
        with caplog.at_level(logging.WARNING, logger=_TY3_LOGGER):
            began = loop.time()
            second = routine_stop.stop_routines_of(_TY3_RUN, _TY3_PROJECT)
            count = await asyncio.wait_for(second, timeout=_TY3_WAIT_S)
            held = loop.time() - began
    finally:
        callbacks.gate.set()
    await asyncio.wait_for(first, timeout=_TY3_WAIT_S)

    assert count == 0 and held < 1.5 * bound
    said = [r.getMessage() for r in caplog.records if r.name == _TY3_LOGGER]
    assert said == [f"a run's routine stop still running past the wait run={_TY3_RUN}"]


# --- the registry alone: which stops are in flight ------------------------------------------------


async def test_a_waiter_that_cancels_an_in_flight_future_never_breaks_the_stop(
    _ty3_clock: FakeClock,
) -> None:
    """Y4: `ending()` hands out the registry's own futures; one cancelled by its waiter (a
    `wait_for` that timed out) leaves the stop to end and clear as before."""
    registry, handle, callbacks = _ty3_registry(), _Ty1Handle(), _Ty1Callbacks()
    op = await _ty3_moving(handle, callbacks, _TY3_RUN, _TY3_PROJECT)
    stopping = asyncio.create_task(registry.stop(op.id, "stopped"))
    try:
        assert await asyncio.to_thread(handle.joining.wait, _TY3_WAIT_S)
        for future in registry.ending():
            future.cancel()
    finally:
        handle.let_go.set()
    await asyncio.wait_for(stopping, timeout=_TY3_WAIT_S)

    assert callbacks.ends == [("stopped", None)]
    assert registry.ending() == {}


async def test_the_registry_holds_a_stop_in_flight_from_its_pop_until_its_end_returned(
    _ty3_clock: FakeClock,
) -> None:
    registry, handle, callbacks = _ty3_registry(), _Ty1Handle(), _Ty1Callbacks()
    callbacks.gate = asyncio.Event()
    op = await _ty3_moving(handle, callbacks, _TY3_RUN, _TY3_PROJECT)
    run, project = str(_TY3_RUN), str(_TY3_PROJECT)
    assert registry.ending() == {}

    stopping = asyncio.create_task(registry.stop(op.id, "stopped"))
    try:
        assert await asyncio.to_thread(handle.joining.wait, _TY3_WAIT_S)
        in_join = registry.ending()
        assert list(in_join.values()) == [run]
        assert registry.ending(run, project) == in_join
        assert registry.ending(run, str(uuid.UUID(int=99))) == {}  # another project's
        assert registry.ending(str(uuid.UUID(int=98)), project) == {}  # another Run's
        await registry.stop("no-such-routine", "stopped")
        assert registry.ending() == in_join
        handle.let_go.set()
        await asyncio.wait_for(callbacks.entered.wait(), timeout=_TY3_WAIT_S)
        assert registry.ending() == in_join  # still in flight during its end
    finally:
        handle.let_go.set()
        callbacks.gate.set()
    await asyncio.wait_for(stopping, timeout=_TY3_WAIT_S)

    assert registry.ending() == {}
    assert all(future.done() for future in in_join)


class _Ty3FailingEnd(_Ty1Callbacks):
    async def on_end(self, op: Any, reason: str, detail: str | None) -> None:
        raise RuntimeError("the end failed")


async def test_the_registry_clears_a_stop_whose_end_raised(_ty3_clock: FakeClock) -> None:
    registry, handle = _ty3_registry(), _Ty1Handle()
    handle.let_go.set()
    op = await _ty3_moving(handle, _Ty3FailingEnd(), _TY3_RUN, _TY3_PROJECT)

    await asyncio.wait_for(registry.stop(op.id, "stopped"), timeout=_TY3_WAIT_S)

    assert registry.ending() == {}


async def test_the_registry_clears_a_stop_cancelled_in_its_join(_ty3_clock: FakeClock) -> None:
    registry, handle = _ty3_registry(), _Ty1Handle()
    op = await _ty3_moving(handle, _Ty1Callbacks(), _TY3_RUN, _TY3_PROJECT)
    stopping = asyncio.create_task(registry.stop(op.id, "stopped"))
    try:
        assert await asyncio.to_thread(handle.joining.wait, _TY3_WAIT_S)
        in_join = registry.ending()
        stopping.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(stopping, timeout=_TY3_WAIT_S)
    finally:
        handle.let_go.set()

    assert stopping.cancelled()
    assert len(in_join) == 1 and all(future.done() for future in in_join)
    assert registry.ending() == {}
