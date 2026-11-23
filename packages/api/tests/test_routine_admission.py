"""Routine admission happens before anything moves: reserve, start off-loop, attach."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from typing import Any

import pytest
from guided_rig import FakeClock
from routine_rig import FakeCallbacks, FakeRoutineHandle
from solus_api.hardware import routines
from solus_api.hardware.guided import ROUTINE_MOVING_WORDS
from solus_api.hardware.routines import RoutineOperation, RoutineRefused, RoutineRegistry

PLAN = {"kind": "sweep", "duration_s": 4.0}


@pytest.fixture
async def reg() -> AsyncIterator[RoutineRegistry]:
    registry = RoutineRegistry(FakeClock())
    yield registry
    await registry.end_all("restart")


async def reserve(
    reg: RoutineRegistry, cb: FakeCallbacks, user: str, device: str
) -> RoutineOperation:
    return await reg.reserve(
        PLAN, project_id="p1", user_id=user, conversation_id="c1", robot_id="r",
        device_ref=device, run_id="run", callbacks=cb,
    )  # fmt: skip


async def test_a_reservation_blocks_the_same_person_and_the_same_adapter(
    reg: RoutineRegistry,
) -> None:
    cb = FakeCallbacks(FakeClock())
    await reserve(reg, cb, "alice", "dev-1")
    with pytest.raises(RoutineRefused) as person:
        await reserve(reg, cb, "alice", "dev-2")
    with pytest.raises(RoutineRefused) as adapter:
        await reserve(reg, cb, "bob", "dev-1")
    assert person.value.words == routines.PERSON_BUSY_WORDS
    assert adapter.value.words == routines.ADAPTER_BUSY_WORDS


async def test_a_released_reservation_frees_the_person_and_adapter(reg: RoutineRegistry) -> None:
    cb = FakeCallbacks(FakeClock())
    op = await reserve(reg, cb, "alice", "dev-1")
    reg.release(op)
    await reserve(reg, cb, "alice", "dev-1")


async def test_reserve_counts_runs_and_parks_nothing(reg: RoutineRegistry) -> None:
    cb = FakeCallbacks(FakeClock())
    cb.runs = routines.MAX_ACTIVE_RUNS
    with pytest.raises(RoutineRefused) as e:
        await reserve(reg, cb, "alice", "dev-1")
    assert e.value.words == routines.RUNS_FULL_WORDS and cb.parks == []


async def test_attach_registers_parks_and_keeps_the_person_blocked(reg: RoutineRegistry) -> None:
    cb = FakeCallbacks(FakeClock())
    op = await reserve(reg, cb, "alice", "dev-1")
    await reg.attach(op, FakeRoutineHandle())
    assert reg.get(op.id) is op and op.row is not None
    with pytest.raises(RoutineRefused):
        await reserve(reg, cb, "alice", "dev-2")


async def test_a_failed_attach_stops_the_handle_and_frees_the_reservation(
    reg: RoutineRegistry,
) -> None:
    cb = FakeCallbacks(FakeClock())
    cb.park_error = RuntimeError("db down")
    op = await reserve(reg, cb, "alice", "dev-1")
    handle = FakeRoutineHandle()
    with pytest.raises(RuntimeError):
        await reg.attach(op, handle)
    assert handle.stops == ["stopped"] and reg.get(op.id) is None
    cb.park_error = None
    await reserve(reg, cb, "alice", "dev-1")


async def test_stop_is_called_on_the_loop_not_queued_in_a_thread(reg: RoutineRegistry) -> None:
    seen: list[bool] = []
    loop_thread = threading.get_ident()

    class OnLoop(FakeRoutineHandle):
        def stop(self, reason: str) -> None:
            seen.append(threading.get_ident() == loop_thread)
            super().stop(reason)

    op = await reserve(reg, FakeCallbacks(FakeClock()), "alice", "dev-1")
    await reg.attach(op, OnLoop())
    await reg.stop(op.id, "stopped")
    await asyncio.sleep(0)
    assert seen == [True]


# ---- P8 re-review 2B: held bus exclusion, cancelled reservations, sweep isolation


async def test_a_held_bus_refuses_a_reservation_until_released(reg: RoutineRegistry) -> None:
    cb = FakeCallbacks(FakeClock())
    release = reg.hold_bus("dev-1")
    with pytest.raises(RoutineRefused) as busy:
        await reserve(reg, cb, "alice", "dev-1")
    assert busy.value.words == routines.BUS_BUSY_WORDS
    await reserve(reg, cb, "bob", "dev-2")  # another adapter is unaffected
    release()
    release()  # idempotent
    await reserve(reg, cb, "alice", "dev-1")


async def test_two_holds_on_one_adapter_release_independently(reg: RoutineRegistry) -> None:
    first, second = reg.hold_bus("dev-1"), reg.hold_bus("dev-1")
    first()
    with pytest.raises(RoutineRefused):
        await reserve(reg, FakeCallbacks(FakeClock()), "alice", "dev-1")
    second()
    await reserve(reg, FakeCallbacks(FakeClock()), "alice", "dev-1")


async def test_a_hold_is_refused_while_a_routine_is_reserved(reg: RoutineRegistry) -> None:
    await reserve(reg, FakeCallbacks(FakeClock()), "alice", "dev-1")
    with pytest.raises(RoutineRefused) as moving:
        reg.hold_bus("dev-1")
    assert moving.value.words == ROUTINE_MOVING_WORDS
    reg.hold_bus("dev-2")()  # an idle adapter can be held


async def test_run_stop_in_the_reservation_window_means_the_routine_never_attaches(
    reg: RoutineRegistry,
) -> None:
    cb = FakeCallbacks(FakeClock())
    op = await reserve(reg, cb, "alice", "dev-1")
    assert reg.by_run("run", "p1") == [op]
    await reg.stop(op.id, "stopped")
    handle = FakeRoutineHandle()
    with pytest.raises(RoutineRefused):
        await reg.attach(op, handle)
    assert handle.stops == ["stopped"] and reg.get(op.id) is None and cb.parks == []
    assert not reg.running_on("dev-1")  # released: the adapter is free again


async def test_one_failing_still_wanted_does_not_skip_the_other_timeouts(
    reg: RoutineRegistry,
) -> None:
    cb = FakeCallbacks(FakeClock())
    kw: dict[str, Any] = dict(project_id="p1", conversation_id="c", robot_id="r", callbacks=cb)
    first = await reg.start(
        FakeRoutineHandle(), PLAN, user_id="a", device_ref="d1", run_id="r1", **kw
    )
    second = await reg.start(
        FakeRoutineHandle(), PLAN, user_id="b", device_ref="d2", run_id="r2", **kw
    )
    calls: list[str] = []

    async def wanted(op: RoutineOperation) -> bool:
        calls.append(op.id)
        if op is first:
            raise RuntimeError("db down")
        return False

    cb.still_wanted = wanted  # type: ignore[method-assign]
    await reg.sweep()
    assert calls == [first.id, second.id] and reg.get(second.id) is None
