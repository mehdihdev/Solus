"""SOLUSDEV-326 P8 review M1 (calibration part): save_calibration never writes to an adapter a
motion routine is moving. The guided, bus_write and firmware halves live in their own test files."""
# ruff: noqa: F401, F811 — the rig's fixtures are imported into this namespace for pytest to find

from __future__ import annotations

from types import SimpleNamespace

import pytest
from hardware_host_rig import hc_fake, hc_identity, hc_room
from solus_api.hardware.routines import ROUTINES
from sqlalchemy.ext.asyncio import AsyncEngine
from test_hardware_cards import _approve
from test_hardware_save_calibration import (
    REF,
    CalLocal,
    _park_operation,
    bound_robot,
    cal_tools,
    kept_readings,
    local,
    part_config,
)
from test_ssh_hosts import World

MOVING = "A routine is moving this arm: press Stop first. Nothing was written."


async def test_a_moving_routine_refuses_the_calibration_write(
    engine: AsyncEngine, hc_room: World, local: CalLocal, monkeypatch: pytest.MonkeyPatch
) -> None:
    robot, parts = await bound_robot(hc_room)
    registry = cal_tools(engine, hc_room, local)
    parked = await _park_operation(engine, hc_room, robot, registry)
    monkeypatch.setitem(ROUTINES._ops, "r1", SimpleNamespace(device_ref=REF))  # noqa: SLF001
    result = await _approve(engine, registry, parked, hc_room.project.id, hc_room.owner.id)
    assert result.error is not None and MOVING in result.error.message
    assert local.opened == [] and local.handle.calls == []
    assert await part_config(engine, hc_room, parts[0]) == (0, None)


async def test_a_routine_cannot_reserve_between_the_calibration_check_and_its_write(
    engine: AsyncEngine, hc_room: World, local: CalLocal
) -> None:
    import asyncio
    import threading
    from typing import Any

    from guided_rig import FakeClock
    from routine_rig import FakeCallbacks
    from solus_api.hardware import routines

    robot, _ = await bound_robot(hc_room)
    registry = cal_tools(engine, hc_room, local)
    parked = await _park_operation(engine, hc_room, robot, registry)
    entered, go = threading.Event(), threading.Event()
    real = local.open_bus

    def slow(*a: Any, **kw: Any) -> Any:
        entered.set()
        go.wait(5)
        return real(*a, **kw)

    local.open_bus = slow  # type: ignore[method-assign]
    task = asyncio.ensure_future(
        _approve(engine, registry, parked, hc_room.project.id, hc_room.owner.id)
    )
    for _ in range(300):
        if entered.is_set():
            break
        await asyncio.sleep(0.01)
    assert entered.is_set()
    try:
        with pytest.raises(routines.RoutineRefused) as busy:
            await ROUTINES.reserve(
                {"duration_s": 1.0}, project_id="p1", user_id="u1", conversation_id="c",
                robot_id="r", device_ref=REF, run_id="run", callbacks=FakeCallbacks(FakeClock()),
            )  # fmt: skip
    finally:
        go.set()
    await task
    assert busy.value.words == routines.BUS_BUSY_WORDS
