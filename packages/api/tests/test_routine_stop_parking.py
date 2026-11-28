"""SOLUSDEV-330 Y5 (M2 review r5, finding 1): a Stop that lands while `attach` awaits the running
card's `park` stops the routine: its motion is halted and joined, its end runs once as `stopped`
(the card just parked is settled), nothing is left listed, and `attach` refuses with the stopped
words. The routine registry is the REAL one; the handle records its stops and joins. Nothing moves.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime
from typing import Any

import pytest
from guided_rig import FakeClock
from routine_rig import FakeCallbacks, FakeRoutineHandle
from solus_api.hardware import routines
from solus_api.hardware.routines import (
    STOPPED_WORDS,
    RoutineOperation,
    RoutineRefused,
    RoutineRegistry,
)
from solus_api.livebench.runs import routine_stop

_TY5_WAIT_S = 10.0
_TY5_PROJECT, _TY5_RUN = uuid.UUID(int=51), uuid.UUID(int=52)
_TY5_PLAN = {"kind": "sweep", "duration_s": 4.0}


class _Ty5Parking(FakeCallbacks):
    """`park` says it was reached, then waits for `let_park` (bounded)."""

    def __init__(self) -> None:
        super().__init__(FakeClock())
        self.parking = asyncio.Event()
        self.let_park = asyncio.Event()

    async def park(self, op: Any) -> tuple[str, datetime]:
        self.parking.set()
        await asyncio.wait_for(self.let_park.wait(), timeout=_TY5_WAIT_S)
        return await super().park(op)


@pytest.fixture
async def _ty5_registry(monkeypatch: pytest.MonkeyPatch) -> Any:
    registry = RoutineRegistry(FakeClock())
    monkeypatch.setattr(routines, "ROUTINES", registry)
    yield registry
    await registry.end_all("restart")


async def _ty5_reserved(registry: RoutineRegistry, callbacks: Any) -> RoutineOperation:
    return await registry.reserve(
        _TY5_PLAN, project_id=str(_TY5_PROJECT), user_id="alice", conversation_id="c1",
        robot_id="r1", device_ref="dev-1", run_id=str(_TY5_RUN), callbacks=callbacks,
    )  # fmt: skip


async def _ty5_by_registry(registry: RoutineRegistry, op: RoutineOperation) -> None:
    await registry.stop(op.id, "stopped")


async def _ty5_by_run(registry: RoutineRegistry, op: RoutineOperation) -> None:
    await routine_stop.stop_routines_of(_TY5_RUN, _TY5_PROJECT)


@pytest.mark.parametrize("stop", [_ty5_by_registry, _ty5_by_run], ids=["registry", "run"])
async def test_a_stop_while_the_running_card_is_parked_stops_the_routine(
    _ty5_registry: RoutineRegistry, stop: Any
) -> None:
    registry, handle, callbacks = _ty5_registry, FakeRoutineHandle(), _Ty5Parking()
    op = await _ty5_reserved(registry, callbacks)
    attaching = asyncio.create_task(registry.attach(op, handle))
    try:
        await asyncio.wait_for(callbacks.parking.wait(), timeout=_TY5_WAIT_S)
        await stop(registry, op)
    finally:
        callbacks.let_park.set()
    with pytest.raises(RoutineRefused) as refused:
        await asyncio.wait_for(attaching, timeout=_TY5_WAIT_S)

    assert refused.value.words == STOPPED_WORDS
    # Y6: halted at the Stop and again by attach's re-check (idempotent); joined once
    assert set(handle.stops) == {"stopped"} and handle.joins == 1
    assert callbacks.ends == [("stopped", None)]
    assert registry.get(op.id) is None and registry.by_run(str(_TY5_RUN), str(_TY5_PROJECT)) == []
    assert registry.ending() == {}
    assert op.poll_task is None or op.poll_task.done()


async def _ty6_by_registry(registry: RoutineRegistry, op: RoutineOperation) -> None:
    await registry.stop(op.id, "finding")


def _ty6_assert_stopped_once(
    registry: RoutineRegistry, op: RoutineOperation, handle: Any, callbacks: Any
) -> None:
    assert handle.joins == 1 and callbacks.ends == [("stopped", None)]
    assert registry.get(op.id) is None and registry.by_run(str(_TY5_RUN), str(_TY5_PROJECT)) == []
    assert registry.ending() == {} and routine_stop._in_flight(None, None) == {}
    assert op.poll_task is None


@pytest.mark.parametrize(
    ("stop", "reason"),
    [(_ty6_by_registry, "finding"), (_ty5_by_run, "stopped")],
    ids=["registry", "run"],
)
async def test_a_stop_during_the_park_halts_the_arm_before_the_park_returns(
    _ty5_registry: RoutineRegistry, stop: Any, reason: str
) -> None:
    """Y6 (M2 review r6): the Stop halts the handle at once; the join and the end wait for park."""
    registry, handle, callbacks = _ty5_registry, FakeRoutineHandle(), _Ty5Parking()
    op = await _ty5_reserved(registry, callbacks)
    attaching = asyncio.create_task(registry.attach(op, handle))
    try:
        await asyncio.wait_for(callbacks.parking.wait(), timeout=_TY5_WAIT_S)
        await stop(registry, op)
        halted_while_parked, joins_while_parked = list(handle.stops), handle.joins
        ends_while_parked = list(callbacks.ends)
    finally:
        callbacks.let_park.set()
    with pytest.raises(RoutineRefused) as refused:
        await asyncio.wait_for(attaching, timeout=_TY5_WAIT_S)

    assert halted_while_parked == [reason]
    assert joins_while_parked == 0 and ends_while_parked == []
    assert refused.value.words == STOPPED_WORDS and handle.reason == reason
    _ty6_assert_stopped_once(registry, op, handle, callbacks)


async def test_two_stops_during_one_park_halt_the_arm_and_end_it_once(
    _ty5_registry: RoutineRegistry,
) -> None:
    registry, handle, callbacks = _ty5_registry, FakeRoutineHandle(), _Ty5Parking()
    op = await _ty5_reserved(registry, callbacks)
    attaching = asyncio.create_task(registry.attach(op, handle))
    try:
        await asyncio.wait_for(callbacks.parking.wait(), timeout=_TY5_WAIT_S)
        await registry.stop(op.id, "stopped")
        await _ty5_by_run(registry, op)
        halted_while_parked = list(handle.stops)
    finally:
        callbacks.let_park.set()
    with pytest.raises(RoutineRefused):
        await asyncio.wait_for(attaching, timeout=_TY5_WAIT_S)

    assert len(halted_while_parked) >= 1 and set(handle.stops) == {"stopped"}
    _ty6_assert_stopped_once(registry, op, handle, callbacks)


async def test_guard_a_stop_before_the_handle_is_set_halts_nothing_until_attach(
    _ty5_registry: RoutineRegistry,
) -> None:
    """Guard (passes before Y6): no handle yet, so `stop` only marks; `attach` halts and refuses."""
    registry, handle, callbacks = _ty5_registry, FakeRoutineHandle(), _Ty5Parking()
    op = await _ty5_reserved(registry, callbacks)
    await registry.stop(op.id, "finding")
    assert op.handle is None and op.cancelled and handle.stops == []

    with pytest.raises(RoutineRefused) as refused:
        await asyncio.wait_for(registry.attach(op, handle), timeout=_TY5_WAIT_S)

    assert refused.value.words == STOPPED_WORDS
    assert handle.stops == ["stopped"] and handle.joins == 1 and callbacks.ends == []
    assert registry.by_run(str(_TY5_RUN), str(_TY5_PROJECT)) == []


async def test_guard_a_stop_before_attach_refuses_without_an_end(
    _ty5_registry: RoutineRegistry,
) -> None:
    """Guard (as before Y5): the reservation's own branch; no card was parked, no end runs."""
    registry, handle, callbacks = _ty5_registry, FakeRoutineHandle(), _Ty5Parking()
    op = await _ty5_reserved(registry, callbacks)
    await registry.stop(op.id, "stopped")

    with pytest.raises(RoutineRefused) as refused:
        await asyncio.wait_for(registry.attach(op, handle), timeout=_TY5_WAIT_S)

    assert refused.value.words == STOPPED_WORDS
    assert handle.stops == ["stopped"] and handle.joins == 1
    assert callbacks.ends == [] and not callbacks.parking.is_set()
    assert registry.by_run(str(_TY5_RUN), str(_TY5_PROJECT)) == []


async def test_guard_a_park_that_raises_stops_the_motion_and_raises(
    _ty5_registry: RoutineRegistry,
) -> None:
    registry, handle, callbacks = _ty5_registry, FakeRoutineHandle(), FakeCallbacks(FakeClock())
    callbacks.park_error = RuntimeError("db down")
    op = await _ty5_reserved(registry, callbacks)

    with pytest.raises(RuntimeError):
        await asyncio.wait_for(registry.attach(op, handle), timeout=_TY5_WAIT_S)

    assert handle.stops == ["stopped"] and handle.joins == 1 and callbacks.ends == []
    assert registry.by_run(str(_TY5_RUN), str(_TY5_PROJECT)) == []


async def test_guard_a_normal_attach_lists_the_routine_and_polls_it(
    _ty5_registry: RoutineRegistry,
) -> None:
    registry, handle, callbacks = _ty5_registry, FakeRoutineHandle(), _Ty5Parking()
    callbacks.let_park.set()
    op = await _ty5_reserved(registry, callbacks)

    attached = await asyncio.wait_for(registry.attach(op, handle), timeout=_TY5_WAIT_S)

    assert attached is op and registry.get(op.id) is op
    assert op.poll_task is not None and not op.poll_task.done()
    assert handle.stops == [] and callbacks.ends == []
