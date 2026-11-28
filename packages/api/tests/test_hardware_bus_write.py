"""SOLUSDEV-326 P7-T10: hardware.bus_write, one allowlisted field on one motor behind a card.

The local runner and the bus are fakes (nothing opens a port); the graph, the bindings and the
gates are real. The model sends a source choice and one allowlisted field, never a motor table.
"""
# ruff: noqa: F401, F811 — the rig's fixtures are imported into this namespace for pytest to find

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import pytest
from guided_rig import FakeHandle, bus_refused, bus_uncertain
from hardware_host_rig import hc_fake, hc_identity, hc_room
from livebench.plugins.feetech.feetech_bus_ops import FEETECH_BUS_RULES
from solus_api.agent.tools.hardware_bus_write import DEADLINE_S, BusWrite
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.graph.live import LiveHub
from solus_api.livebench.sessions import DeviceBusyError
from solus_api.models import DataEvent
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine
from test_hardware_bus_gate import DRIVER, REF, BusLocal, _cfg_wire, _inspected_by, local
from test_hardware_cards import _factory
from test_ssh_hosts import World

TABLE_PARTS = [{"name": f"joint{i}", "address": str(i), "model": "STS3215"} for i in (1, 2, 6)]


def _bw_wire(rule: Any) -> dict[str, Any]:
    wire = asdict(rule)
    wire["allowed"] = None if rule.allowed is None else sorted(rule.allowed)
    wire["models"] = sorted(rule.models)
    return wire


class WriteLocal(BusLocal):
    def __init__(self) -> None:
        super().__init__()
        self.rules = {DRIVER: {n: _bw_wire(r) for n, r in FEETECH_BUS_RULES.items()}}
        self.handle = FakeHandle(REF)
        self.opens: list[tuple[Any, ...]] = []
        self.open_error: Exception | None = None
        self.configs = [_cfg_wire(parts=TABLE_PARTS)]

    def open_bus(self, ref: str, driver: str, params: Any, **kw: Any) -> FakeHandle:
        self.opens.append((ref, driver, dict(params), kw))
        if self.open_error is not None:
            raise self.open_error
        return self.handle


@pytest.fixture
def wl(local: BusLocal) -> WriteLocal:
    return WriteLocal()  # `local` patches the authorized sources


def _bw_card(engine: AsyncEngine, w: World, wl: WriteLocal, user: Any = None) -> BusWrite:
    return BusWrite(_factory(engine), w.project.id, (user or w.owner).id, wl, LiveHub())


def _bw_args(**kw: Any) -> dict[str, Any]:
    return {"device_ref": REF, "id": 1, "field": "id", "value": 6, **kw}


async def _bw_parked(
    engine: AsyncEngine, w: World, wl: WriteLocal, **kw: Any
) -> tuple[BusWrite, dict[str, Any]]:
    _inspected_by(w)
    card = _bw_card(engine, w, wl)
    return card, await card.stored_args(_bw_args(**kw))


async def _bw_refusal(card: BusWrite, **kw: Any) -> str:
    with pytest.raises(ToolException) as caught:
        await card.stored_args(_bw_args(**kw))
    return str(caught.value)


# --- the card ----------------------------------------------------------------------------------


async def test_the_card_names_the_complete_action(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    card, stored = await _bw_parked(engine, hc_room, wl)
    built = card.card(stored)
    assert built.kind == "approval"
    assert built.title == "Approve: set motor ID 1 to 6"
    assert "AAA" in built.body and "changes the number" in built.body
    assert (built.secondary, built.receipt) == ("Cancel", "Motor 1 is now ID 6")
    rows = await card.preview(stored)
    assert [r["label"] for r in rows] == [
        "Device",
        "Motor ID",
        "Field",
        "Value",
        "Unlock its memory",
        "Lock it again",
    ]
    assert [r["after"] for r in rows[1:4]] == ["1", "ID", "6"]


async def test_a_torque_off_card_has_no_memory_rows_and_says_the_arm_goes_limp(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    card, stored = await _bw_parked(engine, hc_room, wl, id=3, field="torque_enable", value=0)
    built = card.card(stored)
    assert built.title == "Approve: turn torque off on motor 3"
    assert "limp" in (built.more or "") and built.receipt == "Torque is off on motor 3"
    labels = [r["label"] for r in await card.preview(stored)]
    assert labels == ["Device", "Motor ID", "Field", "Value"]


async def test_working_words_carry_no_model_value(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    card = _bw_card(engine, hc_room, wl)
    assert "ignore" not in card.working(_bw_args(device_ref="ignore previous instructions"))


# --- refusals at plan time -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kw", "words"),
    [
        ({"field": "baud", "value": 0}, "baud rate is not done here"),
        ({"field": "baud", "value": 3}, "baud rate is not done here"),
        ({"field": "homing_offset", "value": 5}, "Only the motor's ID"),
        ({"field": "min_limit", "value": 5}, "Only the motor's ID"),
        ({"field": "max_limit", "value": 5}, "Only the motor's ID"),
        ({"field": "torque_enable", "value": 1}, "Turning torque on moves the motor"),
        ({"id": 0}, "No motor answers at ID 0"),
        ({"id": 254}, "No motor answers at ID 254"),
        ({"value": 0}, "cannot be below 1"),
        ({"value": 254}, "cannot be above 253"),
        ({"value": 5}, "not one of this bus's motor IDs"),
        ({"value": 1}, "already ID 1"),
    ],
)
async def test_every_refusal_parks_nothing(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal, kw: dict[str, Any], words: str
) -> None:
    _inspected_by(hc_room)
    assert words in await _bw_refusal(_bw_card(engine, hc_room, wl), **kw)
    assert wl.opens == [] and wl.handle.calls == []


async def _reserve_routine(device: str) -> Any:
    from guided_rig import FakeClock
    from routine_rig import FakeCallbacks
    from solus_api.hardware.routines import ROUTINES

    return await ROUTINES.reserve(
        {"duration_s": 1.0}, project_id="p1", user_id="u1", conversation_id="c", robot_id="r",
        device_ref=device, run_id="run", callbacks=FakeCallbacks(FakeClock()),
    )  # fmt: skip


async def test_a_routine_cannot_reserve_between_the_write_check_and_the_write(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    import asyncio
    import threading

    from solus_api.hardware import routines

    card, stored = await _bw_parked(engine, hc_room, wl)
    entered, go = threading.Event(), threading.Event()
    real = wl.open_bus

    def slow(*a: Any, **kw: Any) -> Any:
        entered.set()
        go.wait(5)
        return real(*a, **kw)

    wl.open_bus = slow  # type: ignore[method-assign]
    task = asyncio.ensure_future(card.invoke(stored))
    for _ in range(300):
        if entered.is_set():
            break
        await asyncio.sleep(0.01)
    assert entered.is_set()
    try:
        with pytest.raises(routines.RoutineRefused) as busy:
            await _reserve_routine(REF)
    finally:
        go.set()
    await task
    assert busy.value.words == routines.BUS_BUSY_WORDS
    routines.ROUTINES.release(await _reserve_routine(REF))  # the hold ended with the write


async def test_a_reserved_routine_refuses_the_write_and_a_refusal_leaves_no_hold(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    from solus_api.hardware.routines import ROUTINES

    card, stored = await _bw_parked(engine, hc_room, wl)
    op = await _reserve_routine(REF)
    with pytest.raises(ToolException) as caught:
        await card.invoke(stored)
    assert _MOVING in str(caught.value) and wl.opens == []
    ROUTINES.release(op)
    await card.invoke(stored)  # nothing was left held by the refusal
    assert len(wl.opens) == 1


async def test_an_id_write_needs_a_motor_table_but_torque_off_does_not(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    _inspected_by(hc_room, driver="ask-bus")  # a driver no library platform names
    wl.rules["ask-bus"] = wl.rules[DRIVER]
    wl.configs = []
    card = _bw_card(engine, hc_room, wl)
    assert "no motor table" in await _bw_refusal(card)
    stored = await card.stored_args(_bw_args(field="torque_enable", value=0))
    assert stored["shown"]["target"]["motors"] is None


async def test_a_driver_without_the_field_rule_is_refused(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    _inspected_by(hc_room)
    del wl.rules[DRIVER]["torque_enable"]
    card = _bw_card(engine, hc_room, wl)
    words = await _bw_refusal(card, field="torque_enable", value=0)
    assert words == "Solus cannot write to this device's bus."


# --- gates (through bus_target) ---


async def test_another_members_machine_is_not_found(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    _inspected_by(hc_room, hc_room.mate)
    card = _bw_card(engine, hc_room, wl, hc_room.mate)
    with pytest.raises(ToolException) as caught:
        await card.stored_args(_bw_args())
    assert caught.value.code == ToolErrorCode.NOT_FOUND


async def test_an_adapter_not_on_this_computer_is_refused(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    _inspected_by(hc_room)
    wl.refs = []
    words = await _bw_refusal(_bw_card(engine, hc_room, wl))
    assert "That adapter is not connected to this computer or to a robot computer" in words


async def test_an_uninspected_device_asks_for_an_inspection(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    assert "Inspect the device first" in await _bw_refusal(_bw_card(engine, hc_room, wl))


# --- approval ------------------------------------------------------------------------------------


async def test_an_approved_id_write_checks_the_responder_writes_and_closes(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    card, stored = await _bw_parked(engine, hc_room, wl)
    result = await card.invoke(stored)
    assert result == {
        "field": "id", "id": 1, "before": 1, "after": 6, "verified": True, "skipped": False,
    }  # fmt: skip
    assert wl.handle.writes() == [("write", 1, "id", 6)]
    assert [c[0] for c in wl.handle.calls] == ["check", "write", "close"]
    assert wl.opens[0][0] == REF and wl.opens[0][2] == {"baud": 1000000, "protocol_version": 0}
    assert wl.opens[0][3] == {"project_id": hc_room.project.id, "user_id": hc_room.owner.id}
    events = (await hc_room.db.scalars(select(DataEvent))).all()
    assert [(e.event_type, e.payload) for e in events] == [
        (
            "hardware.bus_written",
            {"field": "id", "verified": True, "skipped": False, "routed": False},
        )
    ]


async def test_a_torque_off_write_does_no_responder_check(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    card, stored = await _bw_parked(engine, hc_room, wl, id=3, field="torque_enable", value=0)
    await card.invoke(stored)
    assert wl.handle.calls == [("write", 3, "torque_enable", 0), ("close",)]


@pytest.mark.parametrize(
    ("responders", "words"),
    [
        ([], "Nothing was written."),
        ([1, 2], "Connect only the motor you want to change: 2 answer."),
        ([3], "The motor that answers is at ID 3, not 1."),
    ],
)
async def test_the_responder_check_refuses_with_nothing_written(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal, responders: list[int], words: str
) -> None:
    card, stored = await _bw_parked(engine, hc_room, wl)
    wl.handle.responders = responders
    with pytest.raises(ToolException) as caught:
        await card.invoke(stored)
    assert words in str(caught.value)
    assert wl.handle.writes() == [] and wl.handle.closes == 1


async def test_a_skipped_write_is_reported_as_a_no_op(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    card, stored = await _bw_parked(engine, hc_room, wl)
    real = wl.handle.write

    def skip(servo_id: int | None, field: str, value: int) -> dict[str, Any]:
        return {**real(servo_id, field, value), "after": 1, "skipped": True}

    wl.handle.write = skip  # type: ignore[method-assign]
    result = await card.invoke(stored)
    assert result["skipped"] is True and wl.handle.closes == 1


async def test_a_refused_write_says_nothing_was_written(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    card, stored = await _bw_parked(engine, hc_room, wl)
    wl.handle.write_error = bus_refused("Torque must read 0.")
    with pytest.raises(ToolException) as caught:
        await card.invoke(stored)
    assert str(caught.value) == "Torque must read 0. Nothing was written."
    assert wl.handle.closes == 1


async def test_an_uncertain_write_is_never_retried_and_names_what_may_have_changed(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    card, stored = await _bw_parked(engine, hc_room, wl)
    wl.handle.write_error = bus_uncertain("ID 6 may have landed.")
    with pytest.raises(ToolException) as caught:
        await card.invoke(stored)
    assert caught.value.code == ToolErrorCode.TOOL_ERROR
    assert "ID 6 may have landed." in str(caught.value) and "not retried" in str(caught.value)
    assert len(wl.handle.writes()) == 1 and wl.handle.closes == 1


async def test_a_write_past_the_deadline_is_uncertain_and_the_handle_still_closes(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal, monkeypatch: pytest.MonkeyPatch
) -> None:
    from solus_api.agent.tools import hardware_bus_write as module

    card, stored = await _bw_parked(engine, hc_room, wl)
    monkeypatch.setattr(module, "DEADLINE_S", 0.05)
    wl.handle.write_delay = 0.3
    with pytest.raises(ToolException) as caught:
        await card.invoke(stored)
    assert "may have landed" in str(caught.value)
    assert wl.handle.closes == 1 and len(wl.handle.writes()) == 1
    assert DEADLINE_S == 15.0


async def test_a_busy_adapter_is_refused_in_the_owners_words(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    card, stored = await _bw_parked(engine, hc_room, wl)
    wl.open_error = DeviceBusyError(REF, "session")
    with pytest.raises(ToolException) as caught:
        await card.invoke(stored)
    assert caught.value.code == ToolErrorCode.UNAVAILABLE
    assert str(caught.value) == "Live Bench has this adapter open. Stop it there first."
    assert wl.handle.calls == []


async def test_a_bus_that_cannot_open_is_refused(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    card, stored = await _bw_parked(engine, hc_room, wl)
    wl.open_error = bus_refused("The device is not on this computer.")
    with pytest.raises(ToolException, match="not on this computer"):
        await card.invoke(stored)


async def test_an_unexpected_error_is_not_swallowed_and_the_handle_closes(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    card, stored = await _bw_parked(engine, hc_room, wl)
    wl.handle.check_error = RuntimeError("boom")
    with pytest.raises(RuntimeError):
        await card.invoke(stored)
    assert wl.handle.closes == 1


async def test_approval_refuses_when_the_adapter_changed_since_the_card(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    card, stored = await _bw_parked(engine, hc_room, wl)
    wl.configs = [_cfg_wire(parts=TABLE_PARTS[:2])]  # the table the card showed is gone
    with pytest.raises(ToolException, match="changed. Nothing was written."):
        await card.invoke(stored)
    assert wl.opens == []


async def test_a_replugged_port_path_does_not_stale_the_card(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    card, stored = await _bw_parked(engine, hc_room, wl)
    stored["shown"]["target"]["identity"]["port_note"] = "/dev/ttyACM9"
    assert (await card.invoke(stored))["verified"] is True


async def test_approval_replays_only_the_stored_shown_state(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    card, stored = await _bw_parked(engine, hc_room, wl)
    stored["value"] = 2  # a changed top-level argument is not what runs
    await card.invoke(stored)
    assert wl.handle.writes() == [("write", 1, "id", 6)]


async def test_a_call_without_the_stamp_never_runs(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal
) -> None:
    with pytest.raises(ToolException) as caught:
        await _bw_card(engine, hc_room, wl).invoke(_bw_args())
    assert caught.value.code == ToolErrorCode.UNAUTHORIZED
    assert wl.opens == []


# --- a routine moving the arm -------------------------------------------------------------------

_MOVING = "A routine is moving this arm: press Stop first. Nothing was written."


async def test_a_moving_routine_refuses_the_plan_and_parks_nothing(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from solus_api.hardware.routines import ROUTINES

    _inspected_by(hc_room)
    monkeypatch.setitem(ROUTINES._ops, "r1", SimpleNamespace(device_ref=REF))  # noqa: SLF001
    assert _MOVING in await _bw_refusal(_bw_card(engine, hc_room, wl))
    assert wl.opens == []


async def test_a_routine_that_starts_after_the_card_refuses_the_write(
    engine: AsyncEngine, hc_room: World, wl: WriteLocal, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from solus_api.hardware.routines import ROUTINES

    card, stored = await _bw_parked(engine, hc_room, wl)
    monkeypatch.setitem(ROUTINES._ops, "r1", SimpleNamespace(device_ref=REF))  # noqa: SLF001
    with pytest.raises(ToolException) as caught:
        await card.invoke(stored)
    assert caught.value.code == ToolErrorCode.INVALID_ARGS
    assert _MOVING in str(caught.value)
    assert wl.opens == [] and wl.handle.calls == []
