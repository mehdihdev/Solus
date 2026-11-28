"""SOLUSDEV-330 Y1 (M2 review r1, findings 1, 3 and 6): a caller of `stop_routines_of` that is
cancelled while the registry stops a routine (SOL's tool timeout, a cancelled close, a client
that went away) never cuts the routine's own end short. The registry pops the routine first, so
an end skipped then would never run: its card stays pending and its Run is not filed by it.

The registry is the REAL one (`hardware/routines.py`); its handle is a fake whose `join` blocks
until the test lets it go, and its callbacks record `on_end`. Nothing moves.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from guided_rig import FakeClock
from routine_rig import FakeCallbacks, FakeRoutineHandle
from solus_api.hardware import routines
from solus_api.hardware.routines import RoutineOperation, RoutineRegistry
from solus_api.livebench.runs import routine_stop
from solus_api.livebench.runs.routine_stop import stop_routines_of

_TY1_PROJECT = uuid.UUID(int=31)
_TY1_RUN = uuid.UUID(int=32)
_TY1_WAIT_S = 10.0
_TY1_PLAN = {"kind": "sweep", "duration_s": 4.0}
_TY2_LOGGER = "solus_api.livebench.runs.routine_stop"


class _Ty1Handle(FakeRoutineHandle):
    """`join` says it was reached, then blocks until `let_go` (bounded)."""

    def __init__(self) -> None:
        super().__init__()
        self.joining = threading.Event()
        self.let_go = threading.Event()

    def join(self, timeout: float | None = None) -> None:
        self.joining.set()
        self.let_go.wait(_TY1_WAIT_S)
        super().join(timeout)


class _Ty1Callbacks(FakeCallbacks):
    """`on_end` says it was reached, waits on `gate` when one is set, records, says it ended."""

    def __init__(self) -> None:
        super().__init__(FakeClock())
        self.entered = asyncio.Event()
        self.ended = asyncio.Event()
        self.gate: asyncio.Event | None = None

    async def on_end(self, op: Any, reason: str, detail: str | None) -> None:
        self.entered.set()
        if self.gate is not None:
            await asyncio.wait_for(self.gate.wait(), timeout=_TY1_WAIT_S)
        await super().on_end(op, reason, detail)
        self.ended.set()


@pytest.fixture
async def _ty1_registry(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[RoutineRegistry]:
    registry = RoutineRegistry(FakeClock())
    monkeypatch.setattr(routines, "ROUTINES", registry)
    yield registry
    await registry.end_all("restart")


async def _ty1_moving(
    registry: RoutineRegistry, handle: _Ty1Handle, callbacks: _Ty1Callbacks
) -> RoutineOperation:
    return await registry.start(
        handle, _TY1_PLAN, project_id=str(_TY1_PROJECT), user_id="alice", conversation_id="c1",
        robot_id="r1", device_ref="dev-1", run_id=str(_TY1_RUN), callbacks=callbacks,
    )  # fmt: skip


async def _ty1_cancelled(caller: asyncio.Task[int]) -> None:
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(caller, timeout=_TY1_WAIT_S)


async def test_a_caller_cancelled_during_the_join_still_lets_the_routine_end_once(
    _ty1_registry: RoutineRegistry,
) -> None:
    handle, callbacks = _Ty1Handle(), _Ty1Callbacks()
    op = await _ty1_moving(_ty1_registry, handle, callbacks)
    caller = asyncio.create_task(stop_routines_of(_TY1_RUN, _TY1_PROJECT))
    try:
        assert await asyncio.to_thread(handle.joining.wait, _TY1_WAIT_S)
        await _ty1_cancelled(caller)
    finally:
        handle.let_go.set()

    await asyncio.wait_for(callbacks.ended.wait(), timeout=_TY1_WAIT_S)
    assert caller.cancelled()
    assert callbacks.ends == [("stopped", None)]
    assert handle.stops == ["stopped"]
    assert _ty1_registry.get(op.id) is None
    assert _ty1_registry.by_run(str(_TY1_RUN), str(_TY1_PROJECT)) == []


async def test_a_caller_cancelled_inside_the_routines_end_lets_that_end_finish(
    _ty1_registry: RoutineRegistry,
) -> None:
    handle, callbacks = _Ty1Handle(), _Ty1Callbacks()
    handle.let_go.set()
    callbacks.gate = asyncio.Event()
    op = await _ty1_moving(_ty1_registry, handle, callbacks)
    caller = asyncio.create_task(stop_routines_of(_TY1_RUN, _TY1_PROJECT))
    try:
        await asyncio.wait_for(callbacks.entered.wait(), timeout=_TY1_WAIT_S)
        await _ty1_cancelled(caller)
    finally:
        callbacks.gate.set()

    await asyncio.wait_for(callbacks.ended.wait(), timeout=_TY1_WAIT_S)
    assert callbacks.ends == [("stopped", None)]
    assert _ty1_registry.get(op.id) is None


async def test_guard_a_caller_not_cancelled_counts_its_routine_after_its_end(
    _ty1_registry: RoutineRegistry,
) -> None:
    """Guard (passes on HEAD too): the routine's end has run when the call returns."""
    handle, callbacks = _Ty1Handle(), _Ty1Callbacks()
    handle.let_go.set()
    await _ty1_moving(_ty1_registry, handle, callbacks)

    count = await asyncio.wait_for(stop_routines_of(_TY1_RUN, _TY1_PROJECT), _TY1_WAIT_S)

    assert count == 1
    assert callbacks.ends == [("stopped", None)]


# --- Y2 (review r2, findings 1 and 2): the next stopper waits for an end still in flight ---


async def _ty2_cancelled_in_join(
    registry: RoutineRegistry, handle: _Ty1Handle, callbacks: _Ty1Callbacks
) -> None:
    """A first stopper cancelled during the routine's join: its shielded stop goes on."""
    await _ty1_moving(registry, handle, callbacks)
    first = asyncio.create_task(stop_routines_of(_TY1_RUN, _TY1_PROJECT))
    assert await asyncio.to_thread(handle.joining.wait, _TY1_WAIT_S)
    await _ty1_cancelled(first)


async def _ty2_second(callbacks: _Ty1Callbacks, seen: list[bool]) -> int:
    """A second stop of the Run; `seen` says whether the routine's end had run when it returned."""
    count = await stop_routines_of(_TY1_RUN, _TY1_PROJECT)
    seen.append(callbacks.ended.is_set())
    return count


async def test_a_second_stop_returns_only_after_the_end_a_cancelled_stop_left_running(
    _ty1_registry: RoutineRegistry,
) -> None:
    handle, callbacks = _Ty1Handle(), _Ty1Callbacks()
    seen: list[bool] = []
    try:
        await _ty2_cancelled_in_join(_ty1_registry, handle, callbacks)
        second = asyncio.create_task(_ty2_second(callbacks, seen))
        await asyncio.sleep(0)  # the second stopper reaches its wait before the join is let go
        assert not second.done()
    finally:
        handle.let_go.set()
    count = await asyncio.wait_for(second, _TY1_WAIT_S)

    assert seen == [True]
    assert count == 0  # nothing was left for it to stop: the registry had already popped it
    assert callbacks.ends == [("stopped", None)]


async def test_an_end_that_never_finishes_holds_the_next_stopper_only_to_the_bound(
    _ty1_registry: RoutineRegistry,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(routine_stop, "IN_FLIGHT_WAIT_S", 0.2)
    handle, callbacks = _Ty1Handle(), _Ty1Callbacks()
    seen: list[bool] = []
    try:
        await _ty2_cancelled_in_join(_ty1_registry, handle, callbacks)
        with caplog.at_level(logging.WARNING, logger=_TY2_LOGGER):
            count = await asyncio.wait_for(_ty2_second(callbacks, seen), _TY1_WAIT_S)
    finally:
        handle.let_go.set()
    await asyncio.wait_for(callbacks.ended.wait(), timeout=_TY1_WAIT_S)

    assert (count, seen) == (0, [False])
    said = [r.getMessage() for r in caplog.records if r.name == _TY2_LOGGER]
    assert said == [f"a run's routine stop still running past the wait run={_TY1_RUN}"]


async def test_draining_waits_for_every_stop_still_in_flight(
    _ty1_registry: RoutineRegistry,
) -> None:
    handle, callbacks = _Ty1Handle(), _Ty1Callbacks()
    try:
        await _ty2_cancelled_in_join(_ty1_registry, handle, callbacks)
        drained = asyncio.create_task(routine_stop.drain_routine_stops())
        await asyncio.sleep(0)
        assert not drained.done()
    finally:
        handle.let_go.set()
    await asyncio.wait_for(drained, _TY1_WAIT_S)

    assert callbacks.ends == [("stopped", None)]
