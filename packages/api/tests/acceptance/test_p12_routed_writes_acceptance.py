"""SOLUSDEV-330 P12-09: write acceptance on the emulator, through the REAL relay.

Proof 4.8.3 items 1, 3, 7, 8, 9, 10, 12, 13 and 14. The real `BusWrite`, `RunGuided`,
`GuidedStepTool` and `SaveCalibration` are parked and approved through the confirmation flow
(`request_confirmation`, `decide_confirmation`: `registry.invoke`'s sanctioned path) against the
real graph, gates and events. The routed facade is real; the bus is `servo_pty.ServoPty` behind the
real relay over the stand-in ssh, or (`needs_sshd`, opt-in `SOLUS_LIVE_SSHD=1`) over the private
sshd on 127.0.0.1 through the TCP fault proxy. Before every approval the row's model arguments are
changed under the card: what runs is the STORED `shown`. Faults are timed by a tap on the host's
own transport registry (a public seam). No model is called (0 model calls); nothing opens a real
device or reaches a host but 127.0.0.1.
"""
# ruff: noqa: E402, F401, F811 — livebench/tests goes on the path before the rigs are imported;
# the rigs' fixtures are imported into this namespace for pytest to find

from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[4] / "livebench" / "tests"))

import asyncio
import fcntl
import importlib
import logging
import os
import re
import termios
import threading
import time
from collections.abc import Callable, Mapping
from types import SimpleNamespace
from typing import Any, Final, NamedTuple, cast

import pytest
from hardware_host_rig import _hc_logged, _hc_park, hc_identity, hc_keys, hc_room
from livebench.deploy.ssh import SshRunner
from livebench.hardware.channel import Channel, Frame, Opener
from livebench.hardware.detection import enumerate_devices
from livebench.hardware.serial_owner import Claimant, claiming
from livebench.plugins.feetech.feetech_definitions import CONTROL_TABLE_BY_PROTOCOL
from livebench.remote.host import RemoteHost
from p12_routed_rig import (
    BENCH_REF,
    LABEL,
    P12Bench,
    P12Room,
    needs_sshd,
    p12_bench,
    p12_hosts,
    p12_laptop,
    p12_leak_marks,
    p12_leaks,
    p12_no_leaks,
    p12_room,
)
from servo_bus_sim import SimServo
from servo_pty import ServoPty
from solus_api.agent.tools.hardware_bus_names import BUS_WRITE, RUN_GUIDED, SAVE_CALIBRATION
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolErrorCode, ToolResult
from solus_api.hardware import guided
from solus_api.hardware.config import TransportBinding, TransportKind
from solus_api.models import ToolConfirmation
from sqlalchemy.ext.asyncio import AsyncEngine
from test_bus_route import tbr_lap, tbr_switch_on
from test_hardware_cards import _approve, _factory
from test_hardware_guided_card import conversation_of, park_guided
from test_hardware_guided_step import message_of, press, value_of
from test_hardware_routed_writes import (
    NOT_RETRIED,
    NOTHING,
    R6,
    R6B,
    R7,
    R9,
    R11B,
    _thrw_tools,
)
from test_hardware_save_calibration import READINGS, keep

pytestmark = pytest.mark.usefixtures("switch_on")

TABLE: Final = CONTROL_TABLE_BY_PROTOCOL[0]
LOCK, ID, TORQUE = (TABLE[name].address for name in ("Lock", "ID", "Torque_Enable"))
#: What a write tool may write, as (address, size): the plugin's own table.
WRITABLE: Final = frozenset(
    (TABLE[name].address, TABLE[name].size)
    for name in ("Lock", "ID", "Torque_Enable", "Homing_Offset")
    + ("Min_Position_Limit", "Max_Position_Limit")
)
PING, READ, WRITE, BROADCAST = 0x01, 0x02, 0x03, 0xFE
STALL_S: Final = 3.0  # the proxy holds the torque-off this long: six times the relay's deadline
IDLE_S: Final = 95.0  # past the relay's own 60 s idle exit
WAIT_S: Final = 3.0
OP: Final = "op-p12-09-kept"
UNLOCKED: Final = " The motor's memory may be left unlocked; power-cycle it."
R4_WORDS: Final = re.compile(
    r"The robot computer answers too slowly for a write right now \(slowest (\d+) ms of 8 tries; "
    r"at most 100 ms\)\. Nothing was written\."
)
LOOK: Final = {"title": "Look", "say": "Is torque off?", "check": "torque_is_off", "primary": "Yes"}
TORQUE_OFF: Final = {"title": "Torque off", "say": "Hold the arm up.", "write": "torque_off"}
SET_SERVO2: Final = {
    "title": "Set servo2",
    "say": "Connect only the servo2 motor.",
    "motor": "servo2",
    "write": "set_id",
}
CALIBRATE: Final = [
    {
        "title": "Wiring",
        "say": "Both are plugged in.",
        "check": "responders_equal",
        "primary": "Ok",
    },
    TORQUE_OFF,
    {"title": "Middle", "say": "Every joint mid-range.", "record": "middle", "primary": "Middle"},
    {"title": "Range", "say": "Every joint end to end.", "record": "range", "primary": "Range"},
]
#: The model's arguments, changed in the stored row under the card before it is approved.
TAMPER: Final[dict[str, dict[str, Any]]] = {
    BUS_WRITE: {"id": 9, "value": 1},
    RUN_GUIDED: {"steps": [{"title": "Other", "say": "Not the card.", "write": "torque_off"}]},
    SAVE_CALIBRATION: {"operation_id": "op-p12-not-the-card"},
}


def _p12a_frame(body: bytes) -> bytes:
    return b"\xff\xff" + body + bytes([~sum(body) & 0xFF])


FOREIGN: Final = _p12a_frame(bytes([9, 4, READ, 56, 2]))  # another master reads an absent id


# --- the bus, as the emulator logged it ---------------------------------------------------------


def _p12a_writes(pty: ServoPty) -> list[tuple[int, int, bytes]]:
    """(id, address, data) of every write request that reached the bus."""
    return [(f[2], f[5], f[6:-1]) for f in pty.frames("in") if f[4] == WRITE]


def _p12a_allowed(frame: bytes) -> bool:
    if frame[2] == BROADCAST:
        return False
    if frame[4] in (PING, READ):
        return True
    return frame[4] == WRITE and (frame[5], frame[3] - 3) in WRITABLE


def _p12a_disallowed(pty: ServoPty) -> list[bytes]:
    """Every request on the bus that is not a PING, a READ or a write of an allowlisted register
    to one servo."""
    return [frame for frame in pty.frames("in") if not _p12a_allowed(frame)]


def _p12a_is_write(payload: bytes, register: int) -> bool:
    return len(payload) > 6 and payload[4] == WRITE and payload[5] == register


class _P12aTap:
    """A relayed channel that calls `hook(payload, sent)` before and after every send."""

    def __init__(self, inner: Channel, hook: Callable[[bytes, bool], None]) -> None:
        self.inner, self.kind, self.identity, self._hook = inner, inner.kind, inner.identity, hook

    def send(self, frame: Frame) -> None:
        self._hook(frame.payload, False)
        self.inner.send(frame)
        self._hook(frame.payload, True)

    def recv(self, max_bytes: int = 4096) -> Frame | None:
        return self.inner.recv(max_bytes)

    def flush_input(self) -> None:
        self.inner.flush_input()

    def close(self) -> None:
        self.inner.close()


def _p12a_tap(
    host: RemoteHost,
    *,
    opened: Callable[[Channel], None] | None = None,
    send: Callable[[bytes, bool], None] | None = None,
) -> Callable[[], None]:
    """Every port `host` opens from now: `opened(channel)` once open, `send` around each send.
    Returns the undo."""

    def make(previous: Opener) -> Opener:
        def tapped(binding: TransportBinding, params: Mapping[str, Any]) -> Channel:
            channel = previous(binding, params)
            if opened is not None:
                opened(channel)
            return channel if send is None else _P12aTap(channel, send)

        return tapped

    return host.registries.transports.wrap(TransportKind.USB_SERIAL, make)


# --- cards ---------------------------------------------------------------------------------------


class _P12aRan(NamedTuple):
    registry: ToolRegistry
    parked: Any
    result: ToolResult
    shown: dict[str, Any]


def _p12a_write(field: str, motor: int, value: int) -> dict[str, Any]:
    return {"device_ref": BENCH_REF, "id": motor, "field": field, "value": value}


def _p12a_guided(*steps: dict[str, Any]) -> dict[str, Any]:
    return {"device_ref": BENCH_REF, "steps": list(steps)}


def _p12a_written(field: str) -> dict[str, Any]:
    return {"field": field, "verified": True, "skipped": False, "routed": True}


def _p12a_value(result: ToolResult) -> dict[str, Any]:
    assert result.ok and result.value is not None, result.error
    return dict(result.value)


def _p12a_refused(result: ToolResult) -> tuple[str, ToolErrorCode]:
    assert not result.ok and result.error is not None
    return result.error.message, result.error.code


async def _p12a_tamper(engine: AsyncEngine, confirmation_id: Any, name: str) -> dict[str, Any]:
    """Change the stored row's model arguments under its card (`shown` untouched); its `shown`."""
    async with _factory(engine)() as session:
        row = await session.get(ToolConfirmation, confirmation_id)
        assert row is not None and "shown" in row.args, "the card stores what it showed"
        row.args = {**row.args, **TAMPER[name]}
        await session.commit()
        return dict(row.args["shown"])


async def _p12a_parked(room: P12Room, name: str, args: dict[str, Any]) -> tuple[ToolRegistry, Any]:
    registry, w = _thrw_tools(room.engine, room.w, room.laptop), room.w
    if name == RUN_GUIDED:
        conversation = await conversation_of(w)
        return registry, await park_guided(room.engine, registry, w, conversation, args)
    return registry, await _hc_park(room.engine, registry, w, name, args)


async def _p12a_approved(room: P12Room, name: str, registry: ToolRegistry, parked: Any) -> _P12aRan:
    """Change the row's model arguments under the card, then approve: the stored `shown` (in the
    result) is what runs."""
    shown = await _p12a_tamper(room.engine, parked.confirmation_id, name)
    result = await _approve(room.engine, registry, parked, room.w.project.id, room.w.owner.id)
    return _P12aRan(registry, parked, result, shown)


async def _p12a_card(room: P12Room, name: str, args: dict[str, Any]) -> _P12aRan:
    return await _p12a_approved(room, name, *await _p12a_parked(room, name, args))


async def _p12a_press(room: P12Room, ran: _P12aRan) -> ToolResult:
    return cast(ToolResult, await press(room.engine, ran.registry, room.w))


async def _p12a_events(room: P12Room, name: str) -> list[dict[str, Any]]:
    return await _hc_logged(room.w.db, name)


def _p12a_until(done: Callable[[], object], what: str) -> None:
    end = time.monotonic() + WAIT_S
    while not done():
        assert time.monotonic() < end, what
        time.sleep(0.005)


# --- 1: every write path end to end, read-backs verified, only allowlisted frames ---------------


async def test_id_change_end_to_end(room: P12Room) -> None:
    bench, _ = await room.robot([SimServo(1)])
    ran = await _p12a_card(room, BUS_WRITE, _p12a_write("id", 1, 2))
    assert (ran.shown["field"], ran.shown["from_id"], ran.shown["value"]) == ("id", 1, 2)
    assert _p12a_value(ran.result)["verified"] is True and _p12a_value(ran.result)["after"] == 2
    assert bench.pty.servo(2).current_id == 2
    assert _p12a_writes(bench.pty) == [(1, LOCK, b"\x00"), (1, ID, b"\x02"), (2, LOCK, b"\x01")]
    assert _p12a_disallowed(bench.pty) == []
    assert await _p12a_events(room, "hardware.bus_written") == [_p12a_written("id")]


async def test_torque_off_end_to_end(room: P12Room) -> None:
    bench, _ = await room.robot([SimServo(1), SimServo(2)])
    bench.pty.servo(1).poke(TORQUE, 1)
    ran = await _p12a_card(room, BUS_WRITE, _p12a_write("torque_enable", 1, 0))
    assert (ran.shown["from_id"], ran.shown["value"]) == (1, 0)  # not the changed 9 and 1
    assert _p12a_value(ran.result)["verified"] is True
    assert [bench.pty.servo(i).get(TORQUE) for i in (1, 2)] == [0, 0]
    assert _p12a_writes(bench.pty) == [(1, TORQUE, b"\x00")]
    assert _p12a_disallowed(bench.pty) == []
    assert await _p12a_events(room, "hardware.bus_written") == [_p12a_written("torque_enable")]


async def test_guided_set_id_and_torque_off(room: P12Room) -> None:
    first, later = SimServo(1), SimServo(1, connected=False)  # `later` plugs in after `first`
    for servo in (first, later):
        servo.poke(TORQUE, 1)  # held: an off servo's torque-off is skipped, not written
    bench, _ = await room.robot([first, later])
    ran = await _p12a_card(room, RUN_GUIDED, _p12a_guided(SET_SERVO2, TORQUE_OFF))
    assert len(ran.shown["plan"]["steps"]) == 2 and _p12a_value(ran.result)["operation_id"]
    assert value_of(await _p12a_press(room, ran))["wrote"] is True
    later.connected = True
    done = value_of(await _p12a_press(room, ran))
    assert (done["ended"], done["reason"]) == (True, "done")
    writes = _p12a_writes(bench.pty)
    assert writes[:3] == [(1, LOCK, b"\x00"), (1, ID, b"\x02"), (2, LOCK, b"\x01")]
    assert sorted(writes[3:]) == [(1, TORQUE, b"\x00"), (2, TORQUE, b"\x00")]
    assert [bench.pty.servo(i).get(TORQUE) for i in (1, 2)] == [0, 0]
    assert _p12a_disallowed(bench.pty) == []
    started = await _p12a_events(room, "hardware.guided_started")
    assert started == [{"steps": 2, "writes": 2, "routed": True}]  # the card's plan, not one step
    ended = await _p12a_events(room, "hardware.guided_ended")
    assert ended == [{"reason": "done", "steps_done": 2, "routed": True}]


async def test_guided_calibration_and_save(room: P12Room) -> None:
    bench, robot = await room.robot([SimServo(1, position=1500), SimServo(2, position=2600)])
    plan = await _p12a_card(room, RUN_GUIDED, _p12a_guided(*CALIBRATE))
    operation = str(_p12a_value(plan.result)["operation_id"])
    for _ in range(3):  # the wiring, torque off, the middle
        assert value_of(await _p12a_press(room, plan))["ended"] is False
    for servo_id, ticks in ((1, -400), (2, 400)):
        bench.pty.move_by_hand(servo_id, ticks, bench.pty.now())
    assert value_of(await _p12a_press(room, plan))["repeated"] is True  # one end, not the range
    for servo_id, ticks in ((1, 800), (2, -800)):
        bench.pty.move_by_hand(servo_id, ticks, bench.pty.now())
    assert value_of(await _p12a_press(room, plan))["reason"] == "done"
    args = {"robot_id": str(robot.id), "operation_id": operation}
    saved = await _p12a_card(room, SAVE_CALIBRATION, args)
    assert str(saved.shown["source"]).endswith(operation)  # not the changed operation id
    assert _p12a_value(saved.result) == {"robot_id": str(robot.id), "joints": 2, "written": 2}
    assert _p12a_disallowed(bench.pty) == []
    assert await _p12a_events(room, "hardware.calibration_saved") == [
        {"joints": 2, "written": 2, "failed": 0, "routed": True}
    ]


# --- 3: one frame in flight ---------------------------------------------------------------------


async def test_one_frame_in_flight(room: P12Room) -> None:
    bench, _ = await room.robot([SimServo(1)])
    bench.pty.reply_delay_s = 0.03  # a slow servo: a frame sent before its answer would show
    ran = await _p12a_card(room, BUS_WRITE, _p12a_write("torque_enable", 1, 0))
    assert _p12a_value(ran.result)["verified"] is True and ran.shown["value"] == 0
    ways = [entry.way for entry in bench.pty.log]
    assert ways and ways == ["in", "out"] * (len(ways) // 2), ways


# --- 7: the relay's deadline, its control, and a wrong clock offset ------------------------------


def _p12a_hold_torque_off(bench: P12Bench) -> list[float]:
    """The proxy stalls STALL_S as the torque-off leaves; the emulator times of the stall."""
    stalled: list[float] = []
    proxy = bench.proxy
    assert proxy is not None

    def hold(payload: bytes, sent: bool) -> None:
        if not sent and not stalled and _p12a_is_write(payload, TORQUE):
            stalled.append(bench.pty.now())
            proxy.stall(STALL_S)

    _p12a_tap(bench.host, send=hold)
    return stalled


@needs_sshd
async def test_late_write_is_dropped_by_the_relay(room: P12Room) -> None:
    bench, _ = await room.robot([SimServo(1)], ssh=True)
    bench.pty.servo(1).poke(TORQUE, 1)
    stalled = _p12a_hold_torque_off(bench)
    ran = await _p12a_card(room, BUS_WRITE, _p12a_write("torque_enable", 1, 0))
    assert _p12a_refused(ran.result) == (R9 + NOT_RETRIED, ToolErrorCode.TOOL_ERROR)
    assert len(stalled) == 1 and _p12a_writes(bench.pty) == []
    assert bench.pty.servo(1).get(TORQUE) == 1


@needs_sshd
async def test_without_the_deadline_a_held_write_lands_late(
    room: P12Room, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(importlib.import_module("livebench.remote.host"), "LATE_S", None)
    bench, _ = await room.robot([SimServo(1)], ssh=True)
    bench.pty.servo(1).poke(TORQUE, 1)
    stalled = _p12a_hold_torque_off(bench)
    await _p12a_card(room, BUS_WRITE, _p12a_write("torque_enable", 1, 0))
    landed = [e.at_s for e in bench.pty.log if e.way == "in" and _p12a_is_write(e.data, TORQUE)]
    assert len(stalled) == len(landed) == 1 and landed[0] - stalled[0] >= STALL_S - 0.1
    assert bench.pty.servo(1).get(TORQUE) == 0


async def test_offset_error_drops_every_write_until_relearned(room: P12Room) -> None:
    bench, _ = await room.robot([SimServo(1)])
    bench.pty.servo(1).poke(TORQUE, 1)
    host: Any = bench.host  # the test reaches the clock offset the host learned

    def skew(channel: Channel) -> None:  # after the approval's own re-measure
        host._mono_offset_ns -= 10_000_000_000  # noqa: SLF001 - the robot's clock seems 10 s behind

    undo = _p12a_tap(bench.host, opened=skew)
    for _ in range(2):  # every frame is a port write: the first read is dropped, nothing lands
        ran = await _p12a_card(room, BUS_WRITE, _p12a_write("torque_enable", 1, 0))
        assert _p12a_refused(ran.result) == (R11B + NOTHING, ToolErrorCode.INVALID_ARGS)
    assert bench.pty.frames("in") == [] and bench.pty.servo(1).get(TORQUE) == 1
    undo()  # the next card's measure re-learns the offset
    ran = await _p12a_card(room, BUS_WRITE, _p12a_write("torque_enable", 1, 0))
    assert _p12a_value(ran.result)["verified"] is True
    assert _p12a_writes(bench.pty) == [(1, TORQUE, b"\x00")]


# --- 8: busy and exclusive holders ---------------------------------------------------------------


class _P12aElsewhere:
    """A second relay session on the same robot computer, holding the port."""

    def __init__(self, bench: P12Bench) -> None:
        assert bench.bin_dir is not None and bench.laptop_home is not None
        runner = SshRunner(home=bench.laptop_home, bin_dir=bench.bin_dir)
        self.host = RemoteHost(bench.host.target, bench.host.fingerprint, runner=runner)
        bench.watch(self.host)
        found = enumerate_devices(list_devices=self.host.list_devices)
        assert len(found) == 1 and found[0].identity is not None
        with claiming(Claimant.of("bus_operation", None, None)):
            self.port = self.host.registries.transports.open(found[0].identity, {"baud": 1000000})

    def close(self) -> None:
        self.port.close()
        self.host.close()


async def test_second_session_gets_busy(room: P12Room) -> None:
    bench, _ = await room.robot([SimServo(1)])
    registry, parked = await _p12a_parked(room, BUS_WRITE, _p12a_write("torque_enable", 1, 0))
    other = await asyncio.to_thread(_P12aElsewhere, bench)
    try:
        ran = await _p12a_approved(room, BUS_WRITE, registry, parked)
    finally:
        await asyncio.to_thread(other.close)
    assert _p12a_refused(ran.result) == (R7 + NOTHING, ToolErrorCode.INVALID_ARGS)
    assert bench.pty.frames("in") == []


async def test_exclusive_holder_reads_r7(room: P12Room) -> None:
    if os.geteuid() == 0:
        pytest.skip("root opens a TIOCEXCL tty anyway")
    bench, _ = await room.robot([SimServo(1)])
    registry, parked = await _p12a_parked(room, BUS_WRITE, _p12a_write("torque_enable", 1, 0))
    other = os.open(bench.pty.slave_path, os.O_RDWR | os.O_NOCTTY)
    try:
        fcntl.ioctl(other, termios.TIOCEXCL)
        ran = await _p12a_approved(room, BUS_WRITE, registry, parked)
    finally:
        fcntl.ioctl(other, termios.TIOCNXCL)
        os.close(other)
    assert _p12a_refused(ran.result) == (R7 + NOTHING, ToolErrorCode.INVALID_ARGS)
    assert bench.pty.frames("in") == []


# --- 9: a foreign master -------------------------------------------------------------------------


async def test_foreign_master_refused_at_open(room: P12Room) -> None:
    bench, _ = await room.robot([SimServo(1)])
    registry, parked = await _p12a_parked(room, BUS_WRITE, _p12a_write("torque_enable", 1, 0))
    _p12a_tap(bench.host, opened=lambda _: bench.pty.foreign(bench.pty.now(), FOREIGN))
    ran = await _p12a_approved(room, BUS_WRITE, registry, parked)
    assert _p12a_refused(ran.result) == (R6 + NOTHING, ToolErrorCode.INVALID_ARGS)
    assert bench.pty.frames("in") == [] and bench.pty.frames("foreign") == [FOREIGN]


async def test_foreign_master_mid_write_r6b(room: P12Room) -> None:
    bench, _ = await room.robot([SimServo(1)])
    pty, fired = bench.pty, threading.Event()

    def talk_over(payload: bytes, sent: bool) -> None:  # once the unlock is acked
        if sent and not fired.is_set() and _p12a_is_write(payload, LOCK):
            fired.set()
            answered = len(pty.frames("out"))
            _p12a_until(lambda: len(pty.frames("out")) > answered, "the unlock was never acked")
            pty.foreign(pty.now(), FOREIGN)

    _p12a_tap(bench.host, send=talk_over)
    ran = await _p12a_card(room, BUS_WRITE, _p12a_write("id", 1, 2))
    # the unlock was sent and not undone (c225c9f7): R6b says the memory may be left unlocked
    assert _p12a_refused(ran.result) == (R6B + UNLOCKED + NOT_RETRIED, ToolErrorCode.TOOL_ERROR)
    assert _p12a_writes(pty) == [(1, LOCK, b"\x00")] and pty.servo(1).current_id == 1


async def test_foreign_frame_overlapping_a_read_fails_it(room: P12Room) -> None:
    bench, _ = await room.robot([SimServo(1), SimServo(2)])
    pty, armed = bench.pty, threading.Event()

    def overlap(payload: bytes, sent: bool) -> None:  # inside the held answer to the check's read
        if sent and armed.is_set() and payload[4] == READ:
            armed.clear()
            pty.foreign(pty.now() + 0.02, FOREIGN)

    _p12a_tap(bench.host, send=overlap)
    plan = await _p12a_card(room, RUN_GUIDED, _p12a_guided(LOOK, TORQUE_OFF))
    pty.reply_delay_s = 0.06
    armed.set()
    pressed = await _p12a_press(room, plan)
    ways = [(e.way, e.data[4]) for e in pty.log]
    assert ("foreign", READ) in ways
    at = ways.index(("foreign", READ))
    assert ways[at - 1] == ("in", READ)  # it came before that read of Solus's was answered
    answer = value_of(pressed) if pressed.ok else {}
    # a refused read ends the plan; a failed one repeats the step: never a passing check
    assert not pressed.ok or (answer["repeated"] and "no answer" in answer["line"]), pressed
    events = await _p12a_events(room, "hardware.guided_step")
    assert len(events) == 1 and events[0]["routed"] is True and events[0]["wrote"] is False
    assert _p12a_writes(pty) == []


# --- 10: a lying robot computer ------------------------------------------------------------------


async def test_lying_readback_is_recorded_as_routed(room: P12Room) -> None:
    bench, _ = await room.robot([SimServo(1, stuck={TORQUE})])  # acks torque writes, ignores them
    bench.pty.servo(1).poke(TORQUE, 1)
    bench.pty.lie("echo")  # every read-back echoes the last write
    registry, parked = await _p12a_parked(room, BUS_WRITE, _p12a_write("torque_enable", 1, 0))
    rows = {row["label"]: row["after"] for row in parked.preview}
    assert rows["Computer"] == LABEL and rows["Path"].startswith(f"This computer → SSH → {LABEL}")
    ran = await _p12a_approved(room, BUS_WRITE, registry, parked)
    assert _p12a_value(ran.result)["verified"] is True  # what the computer said ...
    assert bench.pty.servo(1).get(TORQUE) == 1  # ... and what the servo holds
    assert await _p12a_events(room, "hardware.bus_written") == [_p12a_written("torque_enable")]


# --- 12, 13: the keepalive and the delay bound (opt-in sshd) ------------------------------------


@needs_sshd
async def test_guided_steps_idle_90_s_keep_the_relay(room: P12Room) -> None:
    servos = [SimServo(1), SimServo(2)]
    for servo in servos:
        servo.poke(TORQUE, 1)
    bench, _ = await room.robot(servos, ssh=True)
    plan = await _p12a_card(room, RUN_GUIDED, _p12a_guided(TORQUE_OFF, LOOK))
    sessions = len(bench.spawned)
    await asyncio.sleep(IDLE_S)
    assert value_of(await _p12a_press(room, plan))["ended"] is False  # torque off, after the idle
    done = value_of(await _p12a_press(room, plan))
    assert done["reason"] == "done" and len(bench.spawned) == sessions  # the same relay session
    assert sorted(_p12a_writes(bench.pty)) == [(1, TORQUE, b"\x00"), (2, TORQUE, b"\x00")]


@needs_sshd
async def test_write_refused_r4_over_100_ms(room: P12Room) -> None:
    bench, _ = await room.robot([SimServo(1)], ssh=True)
    assert bench.proxy is not None
    for direction in ("up", "down"):
        bench.proxy.set_lag(direction, 0.06)
    _, parked = await _p12a_parked(room, BUS_WRITE, _p12a_write("torque_enable", 1, 0))
    error = parked.result.error
    assert parked.confirmation_id is None and error.code is ToolErrorCode.UNAVAILABLE
    found = R4_WORDS.fullmatch(error.message)
    assert found is not None and int(found.group(1)) > 100, error.message
    assert bench.pty.log == ()


# --- 14: a link cut in each write path (opt-in sshd) ---------------------------------------------


def _p12a_cut_after(bench: P12Bench, register: int) -> threading.Event:
    """Once armed, the proxy cuts the link once the next write to `register` has reached the bus
    and been acked: it landed, and what follows it cannot."""
    armed, proxy, pty, start = threading.Event(), bench.proxy, bench.pty, [0]
    assert proxy is not None

    def cut(payload: bytes, sent: bool) -> None:
        if not (armed.is_set() and _p12a_is_write(payload, register)):
            return
        if not sent:
            start[0] = len(pty.log)  # what the emulator logged before this write left
            return
        armed.clear()
        _p12a_until(lambda: _p12a_acked(pty, start[0], payload), "the write was never acked")
        proxy.cut()

    _p12a_tap(bench.host, send=cut)
    return armed


def _p12a_acked(pty: ServoPty, start: int, payload: bytes) -> bool:
    later = pty.log[start:]
    at = next((i for i, e in enumerate(later) if e.way == "in" and e.data == payload), None)
    return at is not None and any(e.way == "out" for e in later[at + 1 :])


async def _p12a_refusal(room: P12Room, name: str, args: dict[str, Any]) -> str:
    return _p12a_refused((await _p12a_card(room, name, args)).result)[0]


async def _p12a_cut_path(room: P12Room, path: str, robot: Any, cut: threading.Event) -> str:
    """Run `path`'s write with `cut` armed for its first change frame; the person's words."""
    if path == "guided":
        plan = await _p12a_card(room, RUN_GUIDED, _p12a_guided(SET_SERVO2))
        cut.set()
        return message_of(await _p12a_press(room, plan))
    cut.set()
    if path == "calibration":
        keep(OP, room.w.owner.id, room.w.project.id, READINGS, device_ref=BENCH_REF)
        args = {"robot_id": str(robot.id), "operation_id": OP}
        return await _p12a_refusal(room, SAVE_CALIBRATION, args)
    field, value = ("torque_enable", 0) if path == "torque" else ("id", 2)
    return await _p12a_refusal(room, BUS_WRITE, _p12a_write(field, 1, value))


@needs_sshd
@pytest.mark.parametrize(
    "path",
    ["id", "calibration", "torque", "guided"],
)
async def test_cut_during_each_write_path_may_have_landed(
    room: P12Room, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setattr(guided, "POLL_S", 0.05)  # the step's check polls while its write runs
    servo = SimServo(1)
    servo.poke(TORQUE, 1 if path == "torque" else 0)  # held: a torque-off is written, not skipped
    bench, robot = await room.robot([servo], ssh=True)
    cut = _p12a_cut_after(bench, TORQUE if path == "torque" else LOCK)
    words = await _p12a_cut_path(room, path, robot, cut)
    assert not cut.is_set() and "may have landed" in words, words  # it was cut, and says so


@needs_sshd
async def test_cut_between_unlock_and_relock_says_power_cycle(room: P12Room) -> None:
    bench, _ = await room.robot([SimServo(1)], ssh=True)
    _p12a_cut_after(bench, LOCK).set()
    ran = await _p12a_card(room, BUS_WRITE, _p12a_write("id", 1, 2))
    words = R9.replace(" If it landed", UNLOCKED + " If it landed") + NOT_RETRIED
    assert _p12a_refused(ran.result) == (words, ToolErrorCode.TOOL_ERROR)
    assert _p12a_writes(bench.pty) == [(1, LOCK, b"\x00")] and bench.pty.servo(1).current_id == 1


# --- the leak scan itself: it finds the login and port the bench's RemoteHost uses -------------


def test_the_leak_scan_finds_the_benchs_login_and_port_in_a_message_and_a_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    login, port = "rigloginq7", 40123
    marks = p12_leak_marks(SimpleNamespace(target=SimpleNamespace(user=login, port=port)))
    log = logging.getLogger("livebench.remote.host")
    with caplog.at_level(logging.DEBUG):
        log.warning("a line naming %s", login)
        message = caplog.records[:]
        caplog.clear()
        try:
            raise OSError(f"ssh {login}@relay -p {port}")
        except OSError:
            log.exception("fixed words")  # the login only in the traceback
        traceback = caplog.records[:]
        caplog.clear()  # the autouse scan sees neither line
    assert p12_leaks(message, marks) == [login]
    assert set(p12_leaks(traceback, marks)) == {login, f"{login}@", f"-p {port}"}
    assert p12_leaks(traceback, p12_leak_marks(None)) == []  # no bench: the fixed list only
