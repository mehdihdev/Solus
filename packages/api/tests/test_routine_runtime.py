"""Routine registry: one motion per person and adapter; every end reaches on_end once."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
from guided_rig import FakeCallbacks as GuidedCallbacks
from guided_rig import FakeClock, FakeHandle
from routine_rig import FakeCallbacks, FakeRoutineHandle
from solus_api.hardware import guided, routines
from solus_api.hardware.guided_plan import derive_plan
from solus_api.hardware.routines import (
    END_REASONS,
    GRACE_S,
    RoutineOperation,
    RoutineRefused,
    RoutineRegistry,
)

PLAN = {"kind": "sweep", "duration_s": 4.0}
ROBOT = "robot-1"


@pytest.fixture(autouse=True)
def fast_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routines, "POLL_S", 0.005)


@pytest.fixture
async def rig() -> AsyncIterator[tuple[RoutineRegistry, FakeClock, FakeCallbacks]]:
    clock = FakeClock()
    reg = RoutineRegistry(clock)
    yield reg, clock, FakeCallbacks(clock)
    await reg.end_all("restart")


async def begin(
    reg: RoutineRegistry,
    cb: FakeCallbacks,
    *,
    user: str = "alice",
    device: str = "dev-1",
    project: str = "p1",
    handle: FakeRoutineHandle | None = None,
) -> tuple[RoutineOperation, FakeRoutineHandle]:
    h = handle or FakeRoutineHandle()
    op = await reg.reserve(
        PLAN, project_id=project, user_id=user, conversation_id="c1", robot_id=ROBOT,
        device_ref=device, run_id="run-1", callbacks=cb,
    )  # fmt: skip
    await reg.attach(op, h)
    return op, h


async def settle(cb: FakeCallbacks, n: int = 1) -> None:
    for _ in range(400):
        if len(cb.ends) >= n:
            return
        await asyncio.sleep(0.005)


async def test_start_parks_and_is_found_by_id_and_by_row(rig: Any) -> None:
    reg, _, cb = rig
    op, _ = await begin(reg, cb)
    assert op.row is not None and op.row[0] == "conf-1"
    assert reg.get(op.id) is op
    assert reg.by_confirmation("conf-1") is op
    assert reg.by_confirmation("nope") is None
    assert reg.get("nope") is None


async def test_one_routine_per_person(rig: Any) -> None:
    reg, _, cb = rig
    _, first = await begin(reg, cb)
    other = FakeRoutineHandle()
    with pytest.raises(RoutineRefused) as e:
        await begin(reg, cb, device="dev-2", handle=other)
    assert e.value.words == routines.PERSON_BUSY_WORDS
    assert other.stops == [] and other.joins == 0  # refused at reserve: it never started
    assert first.stops == []


async def test_one_routine_per_adapter(rig: Any) -> None:
    reg, _, cb = rig
    await begin(reg, cb)
    with pytest.raises(RoutineRefused) as e:
        await begin(reg, cb, user="bob")
    assert e.value.words == routines.ADAPTER_BUSY_WORDS


async def test_refused_while_guided_holds_the_adapter(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    reg, _, cb = rig
    gclock = FakeClock()
    plan = derive_plan([{"title": "t", "say": "s", "primary": "Done"}], [], {}, device_label="a")
    greg = guided.GuidedRegistry(gclock)
    await greg.start(
        plan, FakeHandle(), project_id="p1", user_id="zed", conversation_id="c",
        device_ref="dev-1", callbacks=GuidedCallbacks(gclock),
    )  # fmt: skip
    monkeypatch.setattr(guided, "OPERATIONS", greg)
    try:
        with pytest.raises(RoutineRefused) as e:
            await begin(reg, cb)
        assert e.value.words == guided.BUSY_WORDS
    finally:
        await greg.end_all("restart")


async def test_four_active_runs_refuses_and_stops_the_motion(rig: Any) -> None:
    reg, _, cb = rig
    cb.runs = 4
    h = FakeRoutineHandle()
    with pytest.raises(RoutineRefused) as e:
        await begin(reg, cb, handle=h)
    assert e.value.words == routines.RUNS_FULL_WORDS
    assert h.stops == []  # refused at reserve: no motion was ever started
    cb.runs = 3
    await begin(reg, cb)  # the refusal registered nothing


async def test_starts_in_one_project_check_the_limit_one_at_a_time(rig: Any) -> None:
    reg, _, cb = rig
    inside = 0
    overlap = False

    async def runs(project_id: Any, run_id: str) -> int:
        nonlocal inside, overlap
        inside += 1
        overlap = overlap or inside > 1
        await asyncio.sleep(0.02)
        inside -= 1
        return 0

    cb.active_runs = runs
    results = await asyncio.gather(
        begin(reg, cb, user="a", device="d1"), begin(reg, cb, user="b", device="d2")
    )
    assert len(results) == 2 and not overlap


async def test_park_failure_stops_the_motion_and_registers_nothing(rig: Any) -> None:
    reg, _, cb = rig
    cb.park_error = RuntimeError("db down")
    h = FakeRoutineHandle()
    with pytest.raises(RuntimeError):
        await begin(reg, cb, handle=h)
    assert h.stops == ["stopped"] and cb.ends == []
    cb.park_error = None
    await begin(reg, cb)


async def test_stop_is_idempotent_and_reports_once(rig: Any) -> None:
    reg, _, cb = rig
    op, h = await begin(reg, cb)
    await asyncio.gather(reg.stop(op.id, "stopped"), reg.stop(op.id, "stopped"))
    await reg.stop(op.id, "finding")
    assert cb.ends == [("stopped", None)]
    assert h.stops == ["stopped"] and h.joins == 1
    assert reg.get(op.id) is None and op.ended == "stopped"


async def test_stop_while_preparing(rig: Any) -> None:
    reg, _, cb = rig
    op, h = await begin(reg, cb, handle=FakeRoutineHandle(state="preparing"))
    status = reg.status(op.id)
    assert status is not None and status["ok"] is False
    await reg.stop(op.id, "stopped")
    assert cb.ends == [("stopped", None)] and h.stops == ["stopped"]


@pytest.mark.parametrize(
    "reason", ["done", "stream_gap", "tracking", "uncertain", "prepare_failed", "session_ended"]
)
async def test_a_motion_that_ends_itself_reaches_on_end_once(rig: Any, reason: str) -> None:
    reg, _, cb = rig
    op, h = await begin(reg, cb)
    h.finish(reason)
    await settle(cb)
    await asyncio.sleep(0.05)
    assert [r for r, _ in cb.ends] == [reason]
    assert op.ended == reason and reg.get(op.id) is None and h.joins == 1


async def test_status_line_and_numbers(rig: Any) -> None:
    reg, _, cb = rig
    h = FakeRoutineHandle(total_s=4.0)
    h.elapsed_s = 1.26
    op, _ = await begin(reg, cb, handle=h)
    await asyncio.sleep(0.05)
    assert reg.status(op.id) == {
        "line": "Moving: 1.3 s of 4.0 s", "ok": False, "done": 13, "total": 40,
    }  # fmt: skip
    assert reg.status("nope") is None


async def test_poll_failure_ends_session_ended(rig: Any) -> None:
    reg, _, cb = rig
    _, h = await begin(reg, cb)
    h.status_error = OSError("port gone")
    await settle(cb)
    assert [r for r, _ in cb.ends] == ["session_ended"]


async def test_finding_of_info_is_ignored_and_warning_stops(rig: Any) -> None:
    reg, _, cb = rig
    op, _ = await begin(reg, cb)
    cb.severe = False
    await reg.on_raised("p1", ROBOT, ["f1"])
    assert cb.ends == [] and reg.get(op.id) is op
    cb.severe = True
    await reg.on_raised("p1", ROBOT, ["f2"])
    assert [r for r, _ in cb.ends] == ["finding"]


async def test_findings_of_other_robots_and_projects_are_ignored(rig: Any) -> None:
    reg, _, cb = rig
    op, _ = await begin(reg, cb)
    await reg.on_raised("p1", "robot-2", ["f"])
    await reg.on_raised("p2", ROBOT, ["f"])
    await reg.on_raised("p1", ROBOT, [])
    assert cb.ends == [] and reg.get(op.id) is op


async def test_timeout_past_duration_plus_grace(rig: Any) -> None:
    reg, clock, cb = rig
    op, _ = await begin(reg, cb)
    clock.advance(4.0 + GRACE_S - 1)
    await reg.sweep()
    assert cb.ends == []
    clock.advance(2)
    await reg.sweep()
    assert [r for r, _ in cb.ends] == ["timeout"] and op.ended == "timeout"


async def test_deleted_conversation_ends(rig: Any) -> None:
    reg, _, cb = rig
    await begin(reg, cb)
    cb.wanted = False
    await reg.sweep()
    assert [r for r, _ in cb.ends] == ["conversation_deleted"]


async def test_end_all_ends_every_routine_and_joins_every_handle(rig: Any) -> None:
    reg, _, cb = rig
    _, h1 = await begin(reg, cb)
    _, h2 = await begin(reg, cb, user="bob", device="dev-2")
    await reg.end_all("restart")
    assert sorted(r for r, _ in cb.ends) == ["restart", "restart"]
    assert h1.joins == 1 and h2.joins == 1 and h1.stops == ["restart"]
    await reg.end_all("restart")
    assert len(cb.ends) == 2


async def test_on_end_failure_is_logged_not_raised(rig: Any) -> None:
    reg, _, cb = rig

    async def boom(op: Any, reason: str, detail: str | None) -> None:
        raise RuntimeError("db")

    cb.on_end = boom
    op, _ = await begin(reg, cb)
    await reg.stop(op.id, "stopped")
    assert reg.get(op.id) is None
    await begin(reg, cb)  # the slot is free again


def test_end_reasons_match_the_route_plan() -> None:
    assert END_REASONS == frozenset(
        {"done", "stopped", "finding", "stream_gap", "tracking", "uncertain", "prepare_failed",
         "session_ended", "timeout", "restart", "conversation_deleted", "start_drift",
         "slow_link"}
    )  # fmt: skip


def test_the_end_reasons_name_a_start_drift_and_the_manifest_adds_not_started() -> None:
    from solus_api.hardware.routines import END_REASONS, MANIFEST_END_REASONS

    assert "start_drift" in END_REASONS and "not_started" not in END_REASONS
    assert MANIFEST_END_REASONS == END_REASONS | {"not_started"}
