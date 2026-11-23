"""Guided runtime: one operation walks a plan against a scripted bus (P7-T6). DB-free."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import pytest
from guided_rig import (
    NAMES,
    TABLE,
    FakeCallbacks,
    FakeClock,
    FakeHandle,
    bus_refused,
    bus_uncertain,
)
from livebench.hardware.bus_ops import FieldRule
from solus_api.hardware import guided
from solus_api.hardware.guided import (
    LIMP_LINE,
    GuidedRegistry,
    OperationOver,
    StartRefused,
    StepAdvanced,
    StepDone,
    StepEnded,
    StepRepeat,
)
from solus_api.hardware.guided_plan import GuidedPlan, derive_plan

RULES = {
    "id": FieldRule("id", "eeprom", None, 1, 253, frozenset({777}), "sole_responder", "x"),
    "torque_enable": FieldRule(
        "torque_enable", "ram", frozenset({0}), None, None, frozenset({777}), None, "y"
    ),
}
ALICE, BOB = "alice", "bob"


def raw_step(**kw: Any) -> dict[str, Any]:
    return {"title": "Do it", "say": "Please do it.", "primary": "Done", **kw}


def id_plan() -> GuidedPlan:
    steps = [raw_step(title="Connect one motor")]
    steps += [raw_step(write="set_id", motor=n) for n in reversed(NAMES)]  # highest ID first
    return derive_plan(steps, TABLE, RULES, device_label="adapter")


def torque_plan(*, calibrate: bool = True) -> GuidedPlan:
    steps = [raw_step(write="torque_off")]
    if calibrate:
        steps += [raw_step(record="middle"), raw_step(record="range")]
    return derive_plan(steps, TABLE, RULES, device_label="adapter")


def ended_of(op: Any) -> str | None:
    return op.ended  # type: ignore[no-any-return]


def six(device_ref: str = "dev-1") -> FakeHandle:
    handle = FakeHandle(device_ref)
    handle.responders = [1, 2, 3, 4, 5, 6]
    return handle


def check_plan() -> GuidedPlan:
    return derive_plan([raw_step(write="set_id", motor="gripper")], TABLE, RULES, device_label="a")


class Rig:
    def __init__(self) -> None:
        self.clock = FakeClock()
        self.registry = GuidedRegistry(self.clock)
        self.callbacks = FakeCallbacks(self.clock)

    async def start(
        self, plan: GuidedPlan, handle: FakeHandle | None = None, user: str = ALICE
    ) -> tuple[Any, FakeHandle]:
        handle = handle or FakeHandle()
        op = await self.registry.start(
            plan,
            handle,
            project_id="p",
            user_id=user,
            conversation_id="c",
            device_ref=handle.device_ref,
            callbacks=self.callbacks,
        )
        return op, handle

    async def press(self, op: Any, step: int, user: str = ALICE) -> Any:
        return await self.registry.advance(op.id, step, user_id=user)


@pytest.fixture(autouse=True)
def _slow_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guided, "POLL_S", 3600.0)
    monkeypatch.setattr(guided, "RANGE_POLL_S", 3600.0)


@pytest.fixture
async def rig() -> AsyncIterator[Rig]:
    r = Rig()
    yield r
    await r.registry.end_all("restart")


async def test_seven_step_six_motor_plan_runs_to_done(rig: Rig) -> None:
    op, handle = await rig.start(id_plan())
    results = [await rig.press(op, i) for i in range(6)]
    assert results == [StepAdvanced(i + 1) for i in range(6)]
    assert await rig.press(op, 6) == StepDone("6 motor IDs set")
    assert handle.writes() == [("write", 1, "id", n) for n in range(6, 0, -1)]
    assert rig.callbacks.parks == list(range(7))
    assert rig.callbacks.ends == []  # a press reports its own end
    assert op.ended == "done" and handle.closes == 1
    assert rig.registry.status(op.id, 0) is None


async def test_every_press_reruns_the_check_fresh(rig: Rig) -> None:
    op, handle = await rig.start(id_plan())
    await rig.press(op, 0)
    handle.responders = [1]
    before = len(handle.calls)
    await rig.press(op, 1)
    assert ("check", "exactly_one_responder") in handle.calls[before:]
    assert handle.calls.index(("write", 1, "id", 6)) > before


async def test_out_of_order_press_ends_with_mismatch_and_no_write(rig: Rig) -> None:
    op, handle = await rig.start(id_plan())
    with pytest.raises(StepEnded) as err:
        await rig.press(op, 3)
    assert err.value.reason == "mismatch"
    assert handle.writes() == [] and handle.closes == 1
    with pytest.raises(OperationOver):
        await rig.press(op, 0)


@pytest.mark.parametrize("responders", [[], [1, 2]])
async def test_wrong_responder_count_on_a_write_step_ends_without_writing(
    rig: Rig, responders: list[int]
) -> None:
    op, handle = await rig.start(id_plan())
    await rig.press(op, 0)
    handle.responders = responders
    with pytest.raises(StepEnded) as err:
        await rig.press(op, 1)
    assert err.value.reason == "check_failed"
    assert str(len(responders)) in err.value.words
    assert handle.writes() == [] and handle.closes == 1
    assert rig.callbacks.ends == []


async def test_a_failed_check_on_a_plain_step_repeats_it(rig: Rig) -> None:
    plan = derive_plan(
        [raw_step(check="responders_equal"), raw_step(check="responders_equal")],
        TABLE,
        RULES,
        device_label="adapter",
    )
    op, handle = await rig.start(plan)
    handle.responders = [1]
    repeat = await rig.press(op, 0)
    assert isinstance(repeat, StepRepeat) and "1 of 6" in repeat.line
    assert op.current == 0 and op.ended is None and handle.closes == 0
    handle.responders = [1, 2, 3, 4, 5, 6]
    assert await rig.press(op, 0) == StepAdvanced(1)


async def test_a_failed_check_on_a_recording_step_repeats_the_step(rig: Rig) -> None:
    op, handle = await rig.start(torque_plan(), six())
    await rig.press(op, 0)
    handle.torque_off = False
    repeat = await rig.press(op, 1)
    assert isinstance(repeat, StepRepeat) and op.current == 1 and op.ended is None
    assert [c for c in handle.calls if c[0] == "record"] == []


async def test_a_step_with_no_check_reads_ok(rig: Rig) -> None:
    op, handle = await rig.start(id_plan())
    assert await rig.press(op, 0) == StepAdvanced(1)
    assert [c for c in handle.calls if c[0] == "check"] == []


async def test_an_uncertain_write_is_never_retried(rig: Rig) -> None:
    op, handle = await rig.start(id_plan())
    await rig.press(op, 0)
    handle.write_error = bus_uncertain("ID 1 may have landed.")
    with pytest.raises(StepEnded) as err:
        await rig.press(op, 1)
    assert err.value.reason == "uncertain" and "may have landed" in err.value.words
    with pytest.raises(OperationOver):
        await rig.press(op, 1)
    assert len(handle.writes()) == 1 and handle.closes == 1


async def test_a_refused_write_ends_as_check_failed(rig: Rig) -> None:
    op, handle = await rig.start(id_plan())
    await rig.press(op, 0)
    handle.write_error = bus_refused("Nope.")
    with pytest.raises(StepEnded) as err:
        await rig.press(op, 1)
    assert (err.value.reason, err.value.words) == ("check_failed", "Nope.")


async def test_an_unknown_handle_error_ends_as_mismatch(rig: Rig) -> None:
    op, handle = await rig.start(id_plan())
    await rig.press(op, 0)
    handle.check_error = OSError("unplugged")
    with pytest.raises(StepEnded) as err:
        await rig.press(op, 1)
    assert err.value.reason == "mismatch"


async def test_a_slow_write_past_the_deadline_is_uncertain(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(guided, "STEP_DEADLINE_S", 0.05)
    op, handle = await rig.start(id_plan())
    await rig.press(op, 0)
    handle.write_delay = 0.3
    with pytest.raises(StepEnded) as err:
        await rig.press(op, 1)
    assert err.value.reason == "uncertain"
    await asyncio.sleep(0.4)  # let the worker thread finish; nothing retries
    assert len(handle.writes()) == 1


async def test_stop_ends_once_and_closes_once(rig: Rig) -> None:
    op, handle = await rig.start(id_plan())
    await asyncio.gather(
        rig.registry.end(op.id, "stopped", pressed=True), rig.registry.end(op.id, "stopped")
    )
    await rig.registry.end(op.id, "stopped")
    assert handle.closes == 1 and op.ended == "stopped"
    assert rig.callbacks.ends in ([], [("stopped", None)])  # a press-less duplicate may report once
    assert len(rig.callbacks.ends) <= 1


async def test_unreported_ends_call_on_end_exactly_once(rig: Rig) -> None:
    op, _ = await rig.start(id_plan())
    await rig.registry.end(op.id, "timeout")
    await rig.registry.end(op.id, "timeout")
    assert rig.callbacks.ends == [("timeout", None)]


async def test_timeout_by_the_rows_deadline(rig: Rig) -> None:
    op, handle = await rig.start(id_plan())
    rig.clock.advance(1799)
    await rig.registry.sweep()
    assert op.ended is None
    rig.clock.advance(2)
    await rig.registry.sweep()
    assert ended_of(op) == "timeout" and handle.closes == 1
    assert rig.callbacks.ends == [("timeout", None)]


async def test_each_step_row_has_its_own_idle_deadline(rig: Rig) -> None:
    op, _ = await rig.start(id_plan())
    rig.clock.advance(1700)
    await rig.press(op, 0)  # parks step 1 with a fresh 30 minutes
    rig.clock.advance(1700)
    await rig.registry.sweep()
    assert op.ended is None


async def test_timeout_by_the_hard_cap_from_approval(rig: Rig) -> None:
    op, _ = await rig.start(id_plan())
    rig.clock.advance(3599)
    rig.registry.parked(op.id, 0, "conf-x", rig.clock() + timedelta(hours=5))
    await rig.registry.sweep()
    assert op.ended is None
    rig.clock.advance(2)
    await rig.registry.sweep()
    assert op.ended == "timeout"


async def test_conversation_deleted(rig: Rig) -> None:
    op, handle = await rig.start(id_plan())
    rig.callbacks.wanted = False
    await rig.registry.sweep()
    assert op.ended == "conversation_deleted" and handle.closes == 1
    assert rig.callbacks.ends == [("conversation_deleted", None)]


async def test_the_timer_loop_runs_the_sweep(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guided, "TIMER_S", 0.01)
    op, _ = await rig.start(id_plan())
    rig.callbacks.wanted = False
    for _ in range(100):
        if op.ended:
            break
        await asyncio.sleep(0.01)
    assert op.ended == "conversation_deleted"


async def test_one_operation_per_person_and_per_adapter(rig: Rig) -> None:
    op, _ = await rig.start(id_plan())
    with pytest.raises(StartRefused) as err:
        await rig.start(id_plan(), FakeHandle("dev-2"))
    assert err.value.words == "Finish or stop your running guided steps first."
    with pytest.raises(StartRefused):
        await rig.start(id_plan(), FakeHandle("dev-1"), user=BOB)
    other, _ = await rig.start(id_plan(), FakeHandle("dev-2"), user=BOB)
    assert other.ended is None
    await rig.registry.end(op.id, "stopped", pressed=True)
    again, _ = await rig.start(id_plan(), FakeHandle("dev-1"))
    assert again.ended is None


async def test_a_press_from_another_person_is_over(rig: Rig) -> None:
    op, handle = await rig.start(id_plan())
    with pytest.raises(OperationOver):
        await rig.press(op, 0, user=BOB)
    with pytest.raises(OperationOver):
        await rig.registry.advance("nope", 0, user_id=ALICE)
    assert op.ended is None and handle.calls.count(("close",)) == 0


async def test_a_failing_park_ends_the_operation(rig: Rig) -> None:
    async def boom(op: Any, index: int) -> Any:
        raise RuntimeError("db down")

    rig.callbacks.park = boom  # type: ignore[method-assign]
    handle = FakeHandle()
    with pytest.raises(RuntimeError):
        await rig.start(id_plan(), handle)
    assert handle.closes == 1
    rig.callbacks = FakeCallbacks(rig.clock)
    await rig.start(id_plan(), FakeHandle("dev-1"))  # the adapter is free again


async def test_calibration_readings_kept_then_expire(rig: Rig) -> None:
    op, handle = await rig.start(torque_plan(), six())
    await rig.press(op, 0)
    await rig.press(op, 1)
    assert await rig.press(op, 2) == StepDone("calibration readings taken")
    assert ("record", "middle", (1, 2, 3, 4, 5, 6)) in handle.calls
    assert ("record", "range", (1, 2, 3, 4, 5, 6)) in handle.calls
    kept = rig.registry.readings(op.id, ALICE)
    assert kept is not None and (kept.project_id, kept.device_ref) == ("p", "dev-1")
    assert kept.at == rig.clock()
    assert rig.registry.readings(op.id, BOB) is None
    rig.registry.discard(op.id)
    assert rig.registry.readings(op.id, ALICE) is None
    op, _ = await rig.start(torque_plan(), six())
    for step in range(3):
        await rig.press(op, step)
    rig.clock.advance(1801)
    assert rig.registry.readings(op.id, ALICE) is None


async def test_readings_are_not_kept_without_calibration(rig: Rig) -> None:
    op, handle = await rig.start(torque_plan(calibrate=False), six())
    await rig.press(op, 0)
    assert rig.registry.readings(op.id, ALICE) is None
    assert ("calibration",) not in handle.calls


async def test_at_most_sixteen_readings_are_kept(rig: Rig) -> None:
    first: Any = None
    last: Any = None
    for i in range(17):
        op, _ = await rig.start(torque_plan(), six(f"d{i}"))
        for step in range(3):
            await rig.press(op, step)
        first = first or op
        last = op
    assert first is not None and last is not None
    assert rig.registry.readings(first.id, ALICE) is None
    assert rig.registry.readings(last.id, ALICE) is not None


async def test_the_limp_line_follows_any_torque_off_write(rig: Rig) -> None:
    op, _ = await rig.start(torque_plan(), six())
    await rig.press(op, 0)
    await rig.registry.end(op.id, "stopped", "You stopped.", pressed=True)
    assert op.detail is not None and op.detail.endswith(LIMP_LINE)

    op2, handle = await rig.start(torque_plan(), six("d2"), user=BOB)
    handle.write_error = bus_uncertain("It may have landed.")
    with pytest.raises(StepEnded) as err:
        await rig.press(op2, 0, user=BOB)
    assert err.value.words.endswith(LIMP_LINE)


async def test_no_limp_line_when_nothing_turned_torque_off(rig: Rig) -> None:
    op, _ = await rig.start(id_plan())
    await rig.registry.end(op.id, "stopped", "You stopped.", pressed=True)
    assert op.detail == "You stopped."
    op2, _ = await rig.start(torque_plan(), six("d2"), user=BOB)
    await rig.registry.end(op2.id, "stopped", pressed=True)  # stopped before the write
    assert op2.detail is None


async def test_status_changes_only_when_the_reading_changes(rig: Rig) -> None:
    op, handle = await rig.start(check_plan())
    await asyncio.sleep(0.05)  # the poll task's first read
    assert op.status_changes == 1
    for _ in range(3):
        await rig.registry.poll_once(op)
    assert op.status_changes == 1
    assert rig.registry.status(op.id, 0) == {
        "line": "1 motor answers at ID 1.",
        "ok": True,
        "done": 1,
        "total": 1,
    }
    assert rig.registry.status(op.id, 1) is None
    handle.responders = [1, 2]
    await rig.registry.poll_once(op)
    assert op.status_changes == 2
    status = rig.registry.status(op.id, 0)
    assert status is not None and status["ok"] is False


async def test_the_poll_loop_never_writes_and_joint_moved_polls_fast(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(guided, "RANGE_POLL_S", 0.01)
    plan = derive_plan([raw_step(check="joint_moved")], TABLE, RULES, device_label="adapter")
    op, handle = await rig.start(plan)
    await asyncio.sleep(0.15)
    assert len([c for c in handle.calls if c[0] == "check"]) >= 3
    assert handle.writes() == [] and not [c for c in handle.calls if c[0] == "record"]
    assert op.ended is None


async def test_a_poll_error_ends_the_operation(rig: Rig) -> None:
    op, handle = await rig.start(check_plan())
    await asyncio.sleep(0.05)
    handle.check_error = OSError("gone")
    await rig.registry.poll_once(op)
    assert op.ended == "mismatch" and handle.closes == 1
    assert rig.callbacks.ends == [("mismatch", guided.GONE_WORDS)]


async def test_a_step_without_a_check_has_no_status(rig: Rig) -> None:
    plan = derive_plan([raw_step(), raw_step()], None, RULES, device_label="adapter")
    op, _ = await rig.start(plan)
    await rig.registry.poll_once(op)
    assert rig.registry.status(op.id, 0) is None


async def test_end_all_ends_and_closes_every_operation(rig: Rig) -> None:
    a, ha = await rig.start(id_plan(), FakeHandle("d1"))
    b, hb = await rig.start(id_plan(), FakeHandle("d2"), user=BOB)
    await rig.registry.end_all("restart")
    assert (a.ended, b.ended) == ("restart", "restart")
    assert (ha.closes, hb.closes) == (1, 1)
    assert sorted(r for r, _ in rig.callbacks.ends) == ["restart", "restart"]
    await rig.registry.end_all("restart")
    assert (ha.closes, hb.closes) == (1, 1)


async def test_a_sole_write_targets_the_responder_its_own_check_found(rig: Rig) -> None:
    op, handle = await rig.start(id_plan())
    handle.responders = [3]
    await rig.press(op, 0)
    await rig.press(op, 1)
    assert handle.writes() == [("write", 3, "id", 6)]  # never None: a poll cannot retarget it


async def test_a_step_parked_for_an_operation_the_poll_ended_is_expired(rig: Rig) -> None:
    registry = rig.registry

    class EndsDuringPark(FakeCallbacks):
        rows: list[Any] = []  # noqa: RUF012

        async def park(self, op: Any, index: int) -> tuple[str, Any]:
            if index == 1:
                await registry.end(op.id, "mismatch", "The adapter went away.")
            return await super().park(op, index)

        async def on_end(self, op: Any, reason: str, detail: str | None) -> None:
            self.rows.append(op.row)
            await super().on_end(op, reason, detail)

    rig.callbacks = EndsDuringPark(rig.clock)
    op, _ = await rig.start(id_plan())
    with pytest.raises(OperationOver):
        await rig.press(op, 0)
    assert EndsDuringPark.rows[-1] is not None and EndsDuringPark.rows[-1][1] == "conf-1"


async def test_wrote_steps_counts_only_pressed_writes(rig: Rig) -> None:
    op, _ = await rig.start(torque_plan(), six())
    assert op.wrote_steps == 0
    await rig.press(op, 0)
    assert op.wrote_steps == 1


async def test_guided_steps_are_refused_while_a_routine_moves_the_adapter(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from solus_api.hardware.routines import ROUTINES

    monkeypatch.setitem(ROUTINES._ops, "r1", SimpleNamespace(device_ref="dev-1"))  # noqa: SLF001
    with pytest.raises(StartRefused) as err:
        await rig.start(id_plan())
    assert err.value.words == (
        "A routine is moving this arm: press Stop first. Nothing was written."
    )
    other, _ = await rig.start(id_plan(), FakeHandle("dev-2"))  # another adapter is unaffected
    assert other.ended is None
