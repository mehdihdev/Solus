"""A guided step whose write loses the link says the write may have landed (SOLUSDEV-330 G1).

While a press holds the operation's lock the status poll does not end the operation: the press
is in flight and reports the end itself. DB-free; the handle's write and close block on events the
test releases.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from typing import Any, cast

import pytest
from guided_rig import TABLE, FakeCallbacks, FakeClock, bus_uncertain
from livebench.hardware.bus_ops import FieldRule
from solus_api.hardware import guided
from solus_api.hardware.guided import (
    GONE_WORDS,
    HARD_CAP_S,
    LIMP_LINE,
    STEP_DEADLINE_S,
    WRITE_UNKNOWN_WORDS,
    GuidedRegistry,
    OperationOver,
    StepAdvanced,
    StepEnded,
)
from solus_api.hardware.guided_plan import GuidedPlan, derive_plan

WAIT_S = 5.0
LANDED = "ID 6 may have landed. It was not retried."
RULES = {
    "id": FieldRule("id", "eeprom", None, 1, 253, frozenset({777}), "sole_responder", "x"),
    "torque_enable": FieldRule(
        "torque_enable", "ram", frozenset({0}), None, None, frozenset({777}), None, "y"
    ),
}


class _Tg1Handle:
    """A bus whose check fails once `cut` is set, whose write blocks until `release`."""

    def __init__(self) -> None:
        self.cut = threading.Event()
        self.writing = threading.Event()
        self.release = threading.Event()
        self.closing = threading.Event()
        self.close_release = threading.Event()
        self.close_release.set()
        self.write_error: Exception | None = None
        self.block_write = False
        self.writes: list[tuple[Any, ...]] = []
        self.closes = 0

    def check(self, name: str, params: dict[str, Any]) -> dict[str, Any]:
        if self.cut.is_set():
            raise OSError("link lost")
        ids = [1, 2, 3, 4, 5, 6] if name == "responders_equal" else [1]
        responders = [{"id": i, "model": 777, "label": None} for i in ids]
        return {"ok": True, "line": "ok", "done": 1, "total": 1, "responders": responders}

    def record(self, kind: str, ids: Any) -> dict[str, object]:
        return {"kind": kind}

    def write(self, servo_id: int | None, field: str, value: int) -> dict[str, Any]:
        self.writes.append((servo_id, field, value))
        if self.block_write:
            self.writing.set()
            assert self.release.wait(WAIT_S)
        if self.write_error is not None:
            raise self.write_error
        return {"id": servo_id or 0, "field": field, "verified": True}

    def calibration(self) -> dict[str, Any]:
        return {}

    def close(self) -> None:
        self.closes += 1
        self.closing.set()
        assert self.close_release.wait(WAIT_S)


def _tg1_set_id_plan() -> GuidedPlan:
    steps = [
        {"title": "Set", "say": "Set it.", "primary": "Done", "write": "set_id", "motor": "gripper"}
    ]
    return derive_plan(steps, TABLE, RULES, device_label="adapter")


def _tg1_torque_plan() -> GuidedPlan:
    raw = {"title": "Off", "say": "Turn it off.", "primary": "Done"}
    steps = [{**raw, "write": "torque_off"}, {**raw, "record": "middle"}]
    return derive_plan(steps, TABLE, RULES, device_label="adapter")


class _Tg1Rig:
    def __init__(self) -> None:
        self.clock = FakeClock()
        self.registry = GuidedRegistry(self.clock)
        self.callbacks = FakeCallbacks(self.clock)
        self.handle = _Tg1Handle()

    async def start(self, plan: GuidedPlan) -> Any:
        op = await self.registry.start(
            plan,
            self.handle,
            project_id="p",
            user_id="alice",
            conversation_id="c",
            device_ref="dev-1",
            callbacks=self.callbacks,
        )
        async with asyncio.timeout(WAIT_S):  # the poll task's first read lands before any cut
            while op.status is None:
                await asyncio.sleep(0)
        return op

    def press(self, op: Any, step: int) -> asyncio.Task[Any]:
        return asyncio.create_task(self.registry.advance(op.id, step, user_id="alice"))

    async def wait(self, event: threading.Event) -> None:
        assert await asyncio.to_thread(event.wait, WAIT_S)


@pytest.fixture(autouse=True)
def _tg1_slow_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guided, "POLL_S", 3600.0)
    monkeypatch.setattr(guided, "RANGE_POLL_S", 3600.0)


@pytest.fixture
async def tg1() -> AsyncIterator[_Tg1Rig]:
    r = _Tg1Rig()
    yield r
    r.handle.release.set()
    r.handle.close_release.set()
    await r.registry.end_all("restart")


def _tg1_ended(op: Any) -> str | None:
    """`op.ended`, read afresh: a type checker would carry an `is None` narrowing of the attribute
    past the awaits that end the operation."""
    return cast("str | None", op.ended)


async def _tg1_cut_mid_write(tg1: _Tg1Rig, op: Any) -> asyncio.Task[Any]:
    """Press step 0, cut the link while its write is in flight, and let the poll see it."""
    tg1.handle.block_write = True
    press = tg1.press(op, 0)
    await tg1.wait(tg1.handle.writing)
    tg1.handle.cut.set()
    await tg1.registry.poll_once(op)
    return press


async def test_a_write_that_lost_the_link_says_it_may_have_landed(tg1: _Tg1Rig) -> None:
    op = await tg1.start(_tg1_set_id_plan())
    tg1.handle.write_error = bus_uncertain(LANDED)
    press = await _tg1_cut_mid_write(tg1, op)
    assert _tg1_ended(op) is None  # the poll leaves the end to the press in flight
    tg1.handle.release.set()
    with pytest.raises(StepEnded) as err:
        await asyncio.wait_for(press, WAIT_S)
    assert (err.value.reason, err.value.words) == ("uncertain", LANDED)
    assert op.ended == "uncertain" and op.detail == LANDED and tg1.handle.closes == 1
    assert tg1.callbacks.ends == []  # the press reports; the poll did not
    await tg1.registry.poll_once(op)  # the poll's next tick does nothing
    assert tg1.callbacks.ends == [] and tg1.handle.closes == 1


async def test_a_torque_off_that_lost_the_link_says_limp_and_may_have_landed(
    tg1: _Tg1Rig,
) -> None:
    op = await tg1.start(_tg1_torque_plan())
    tg1.handle.write_error = bus_uncertain(LANDED)
    press = await _tg1_cut_mid_write(tg1, op)
    tg1.handle.release.set()
    with pytest.raises(StepEnded) as err:
        await asyncio.wait_for(press, WAIT_S)
    assert (err.value.reason, err.value.words) == ("uncertain", f"{LANDED} {LIMP_LINE}")
    assert GONE_WORDS not in err.value.words
    assert tg1.callbacks.ends == []


async def test_a_poll_that_fails_between_presses_ends_with_gone(tg1: _Tg1Rig) -> None:
    op = await tg1.start(_tg1_set_id_plan())
    tg1.handle.cut.set()
    await tg1.registry.poll_once(op)
    assert op.ended == "mismatch" and tg1.handle.closes == 1
    assert tg1.callbacks.ends == [("mismatch", GONE_WORDS)]


async def test_a_press_that_succeeds_after_the_poll_failed_goes_on(tg1: _Tg1Rig) -> None:
    op = await tg1.start(_tg1_torque_plan())
    press = await _tg1_cut_mid_write(tg1, op)
    tg1.handle.release.set()
    assert await asyncio.wait_for(press, WAIT_S) == StepAdvanced(1)
    assert _tg1_ended(op) is None and tg1.callbacks.ends == []
    await tg1.registry.poll_once(op)  # the next tick decides: the adapter is really gone
    assert op.ended == "mismatch" and tg1.handle.closes == 1
    assert tg1.callbacks.ends == [("mismatch", f"{GONE_WORDS} {LIMP_LINE}")]


async def test_a_press_after_the_poll_began_ending_writes_nothing(tg1: _Tg1Rig) -> None:
    op = await tg1.start(_tg1_set_id_plan())
    tg1.handle.close_release.clear()
    tg1.handle.cut.set()
    poll = asyncio.create_task(tg1.registry.poll_once(op))
    await tg1.wait(tg1.handle.closing)  # the poll's end is closing the handle
    with pytest.raises(OperationOver):
        await asyncio.wait_for(tg1.press(op, 0), WAIT_S)
    tg1.handle.close_release.set()
    await asyncio.wait_for(poll, WAIT_S)
    assert tg1.handle.writes == [] and op.ended == "mismatch"
    assert tg1.callbacks.ends == [("mismatch", GONE_WORDS)]  # true: nothing was written


# --- the timer sweep and a cancelled press, while a step's write is in flight (W4c B and H) ------

CARD_EXPIRED_S = 31 * 60  # a step's card lasts 30 minutes (FakeCallbacks.park)
PAST_BACKSTOP_S = HARD_CAP_S + STEP_DEADLINE_S + 1


async def _tg1_mid_write(tg1: _Tg1Rig, plan: GuidedPlan) -> tuple[Any, asyncio.Task[Any]]:
    """Start `plan`, press step 0 and hold its write in flight."""
    op = await tg1.start(plan)
    tg1.handle.block_write = True
    press = tg1.press(op, 0)
    await tg1.wait(tg1.handle.writing)
    return op, press


async def test_a_card_expiring_mid_write_is_left_to_the_press_that_wrote(tg1: _Tg1Rig) -> None:
    op, press = await _tg1_mid_write(tg1, _tg1_torque_plan())
    tg1.clock.advance(CARD_EXPIRED_S)
    await tg1.registry.sweep()
    assert op.ended is None and tg1.callbacks.ends == []  # no "Nothing more was written." yet
    tg1.handle.release.set()
    assert await asyncio.wait_for(press, WAIT_S) == StepAdvanced(1)
    await tg1.registry.sweep()  # step 1's card is new: nothing is due
    assert op.ended is None and tg1.callbacks.ends == []


async def test_a_card_expiring_mid_write_then_a_lost_link_says_it_may_have_landed(
    tg1: _Tg1Rig,
) -> None:
    op, press = await _tg1_mid_write(tg1, _tg1_torque_plan())
    tg1.handle.write_error = bus_uncertain(LANDED)
    tg1.clock.advance(CARD_EXPIRED_S)
    await tg1.registry.sweep()
    tg1.handle.release.set()
    with pytest.raises(StepEnded) as err:
        await asyncio.wait_for(press, WAIT_S)
    assert (err.value.reason, err.value.words) == ("uncertain", f"{LANDED} {LIMP_LINE}")
    assert tg1.callbacks.ends == [] and op.ended == "uncertain"


async def test_a_conversation_deleted_mid_write_ends_only_after_the_press(tg1: _Tg1Rig) -> None:
    op, press = await _tg1_mid_write(tg1, _tg1_torque_plan())
    tg1.callbacks.wanted = False
    await tg1.registry.sweep()
    assert op.ended is None
    tg1.handle.release.set()
    assert await asyncio.wait_for(press, WAIT_S) == StepAdvanced(1)
    await tg1.registry.sweep()
    assert op.ended == "conversation_deleted"


async def test_a_press_hung_past_the_hard_cap_is_ended_by_the_backstop_and_says_it_wrote(
    tg1: _Tg1Rig,
) -> None:
    op, press = await _tg1_mid_write(tg1, _tg1_set_id_plan())
    tg1.clock.advance(PAST_BACKSTOP_S)
    await tg1.registry.sweep()
    assert op.ended == "timeout" and tg1.callbacks.ends == [("timeout", None)]
    tg1.handle.release.set()  # the write then confirms
    with pytest.raises(StepEnded) as err:
        await asyncio.wait_for(press, WAIT_S)
    assert err.value.wrote is True and err.value.reason == "timeout"
    assert "Nothing" not in err.value.words and "confirmed" in err.value.words


async def test_an_uncertain_write_after_the_backstop_keeps_its_own_words(tg1: _Tg1Rig) -> None:
    op, press = await _tg1_mid_write(tg1, _tg1_torque_plan())
    tg1.handle.write_error = bus_uncertain(LANDED)
    tg1.clock.advance(PAST_BACKSTOP_S)
    await tg1.registry.sweep()
    assert tg1.callbacks.ends == [("timeout", LIMP_LINE)]
    tg1.handle.release.set()
    with pytest.raises(StepEnded) as err:
        await asyncio.wait_for(press, WAIT_S)
    assert (err.value.reason, err.value.words) == ("uncertain", f"{LANDED} {LIMP_LINE}")
    assert err.value.wrote is False and op.ended == "timeout"


async def test_a_press_cancelled_mid_write_ends_as_may_have_landed_before_a_lost_link(
    tg1: _Tg1Rig,
) -> None:
    op, press = await _tg1_mid_write(tg1, _tg1_torque_plan())
    press.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(press, WAIT_S)
    assert op.ended == "uncertain" and tg1.handle.closes == 1
    assert tg1.callbacks.ends == [("uncertain", f"{WRITE_UNKNOWN_WORDS} {LIMP_LINE}")]
    tg1.handle.cut.set()
    await tg1.registry.poll_once(op)  # the link is lost after: it says nothing more
    assert len(tg1.callbacks.ends) == 1 and tg1.handle.closes == 1
    tg1.handle.release.set()
