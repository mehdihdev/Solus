"""SOLUSDEV-330 P12-13: motion acceptance on the emulator through the relay (step 4.8, proof
items 1, 2, 3, 9, 10, 11 and 13; items 4, 5 and 6 need a real link and live in
`lb_p12_motion_acceptance_ssh_test.py`, opt-in).

The relay is the product's own `relay.py` from the test build, over the stand-in ssh
(`relay_test_build.RelayRig`); the bus is `servo_pty.ServoPty` on a pty; the laptop half is the
product's: a relayed listening session (`remote_bus.open_relayed`) whose driver registers its
motion ops, and `RoutedLocal.start_routine` over it. Each test asserts what the emulator's log
shows (every frame that reached the bus is one the plugin allows; nothing after the stop; every
goal inside the stored calibrated range: the FULL span, D4 (a)) and what the person reads (the
exact sentences). Nothing opens a real device or reaches any host but this machine.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final
from uuid import UUID

import pytest
import relay_test_build as rtb  # by module: `rtb.test_agent` must not be collected as a test
from livebench.hardware import motion as motion_seam
from livebench.hardware.bus_ops import BusRefused
from livebench.hardware.detection import enumerate_devices
from livebench.hardware.motion_runner import RoutineOutcome
from livebench.plugins.feetech.feetech_codec import (
    FeetechCodec,
    is_listen_request,
    is_motion_write,
)
from livebench.plugins.feetech.feetech_driver import FeetechStsDriver
from livebench.stream import remote_bus, remote_bus_gate, routed_motion
from livebench.stream.routed_bus import RoutedLocal
from servo_bus_sim import SimServo
from servo_pty import LoggedFrame, ServoPty
from solus_api.agent.interfaces import TelemetryWindow
from solus_api.hardware.config import HardwareConfig

from livebench import local

_MAT_PROJECT: Final = UUID("6c3f8d2b-4e5a-4b7c-9d0e-1f2a3b4c5d6e")
_MAT_USER: Final = UUID("0d2e3f4a-5b6c-4d7e-8f90-a1b2c3d4e5f6")
_MAT_PARTS: Final = tuple(UUID(int=0x5300 + i) for i in range(1, 7))
_MAT_MIN, _MAT_MAX = 1024, 3071  # the stored calibrated range of every joint
_MAT_WAIT_S: Final = 10.0
_MAT_ONE: Final = frozenset({1})  # every routine here moves joint 1
_PING, _READ, _WRITE = 0x01, 0x02, 0x03
_ID_REG, _TORQUE, _GOAL, _PRESENT = 5, 40, 42, 56
_MAT_PREPARE: Final = (42, 48, 41, 46, 40)  # Goal := present, limit, acceleration, speed, torque
_MAT_SECOND: Final = "EMU0P1213"  # a second adapter on the same robot computer
_MAT_FOREIGN: Final = FeetechCodec.frame(9, _READ, bytes([_PRESENT, 2]))  # another master's read
_MAT_LEAKS: Final = ("127.0.0.1", "robot@", "/dev/", "ttyUSB", "/pts/", "/tmp/")
# The words the person reads (section 1.14), verbatim.
_R6: Final = "Another program is talking on this bus on the robot computer: stop it there first."
_R13: Final = "Solus only listens to this device: its driver tried to send."
_R19: Final = (
    "Solus is still measuring the link to the robot computer: try again in a few seconds. "
    "Nothing moved."
)
_R5: Final = re.compile(
    r"The robot computer answers too slowly to move 1 joint at 10 Hz \((\d+) ms a bus exchange; "
    r"at most (\d+) ms for this routine\): move fewer joints or use a wired link\. Nothing moved\."
)


# --------------------------------------------------------------------------- the log


def _mat_in(pty: ServoPty, since: float = 0.0) -> list[LoggedFrame]:
    """Every request a master of Solus's put on the bus at or after `since` (emulator time)."""
    return [e for e in pty.log if e.way == "in" and e.at_s >= since]


def _mat_writes(pty: ServoPty, since: float = 0.0, address: int | None = None) -> list[bytes]:
    found = [e.data for e in _mat_in(pty, since) if e.data[4] == _WRITE]
    return [f for f in found if address is None or f[5] == address]


def _mat_goal(frame: bytes) -> int:
    return int.from_bytes(frame[6:8], "little")


def _mat_allowed(frame: bytes, ids: frozenset[int]) -> bool:
    """The plugin's own checks: a listen frame, or a routine's write for these ids."""
    return is_listen_request(frame) or is_motion_write(frame, ids)


def _mat_frame(servo_id: int, address: int, data: bytes) -> bytes:
    return FeetechCodec.frame(servo_id, _WRITE, bytes([address]) + data)


def _mat_config(binding: str, **params: Any) -> HardwareConfig:
    calibration = {"mode": "degrees", "values": {"range_min": _MAT_MIN, "range_max": _MAT_MAX}}
    bus = [
        {"protocol": "feetech-sts", "address": str(i), "part_entity_id": str(p), "model": "STS3215"}
        for i, p in enumerate(_MAT_PARTS, start=1)
    ]
    return HardwareConfig.model_validate(
        {
            "robot_entity_id": str(UUID(int=3)),
            "identity": {"kind": "usb_serial", "binding": binding},
            "protocol": {"driver_id": "feetech-sts", "params": {"baud": 1_000_000, **params}},
            "bus_map": bus,
            "parts": {str(p): {"calibration": calibration} for p in _MAT_PARTS},
            "provenance": {k: {"by": "user"} for k in ("identity", "protocol", "bus_map", "parts")},
        }
    )


# --------------------------------------------------------------------------- the session


@dataclass
class _MatLive:
    """One relayed session on an emulated bus, and the routed facade over its robot computer."""

    pty: ServoPty
    host: Any  # the rig's `RemoteHost`
    config: HardwareConfig
    connection: Any
    ref: str
    routed: RoutedLocal = field(init=False)

    def __post_init__(self) -> None:
        self.routed = RoutedLocal(local, self.host)

    @property
    def brain(self) -> str:
        return str(self.host.target.brain_id)

    def gate(self) -> remote_bus_gate.GatedListen:
        channel = remote_bus_gate.gated(self.brain, self.ref)
        assert channel is not None, "the session is not open"
        return channel

    def ops(self) -> Any:
        ports = motion_seam.MOTION_PORTS
        return ports.port_for(self.ref, _MAT_PROJECT, _MAT_USER, owner=self.host.owner)

    def stats(self) -> remote_bus_gate.RelayedStats:
        return remote_bus_gate.relayed_stats(self.brain, self.ref)

    def reads(self) -> int:
        return len(self.stats()["reads_ms"])

    def ended_with(self, gate: remote_bus_gate.GatedListen) -> str | None:
        return gate.ended_with  # read through a call: each read is the gate's state then

    def fresh(self) -> dict[int, int] | None:
        """Every joint's position from a sweep under GAP_S old, or None (none yet, or stale)."""
        try:
            return self.routed.live_ticks(self.ref, project_id=_MAT_PROJECT, user_id=_MAT_USER)
        except BusRefused:  # the driver has not registered its port yet
            return None

    def swept(self) -> bool:
        """Has a sweep registered the motion port and read every joint, recently?"""
        return self.fresh() is not None

    def permit(self) -> Any:
        return remote_bus_gate._RBG_PERMITS.get((self.brain, self.ref))

    def plan(self, ticks: dict[int, int], by: float = 3.0, speed: float = 10.0) -> Any:
        """A jog of joint 1 from `ticks` (see `_mat_ticks`), planned from the stored rows as
        the API plans it."""
        pairs = FeetechStsDriver().tick_pairs(self.config)
        joints = []
        for part in _MAT_PARTS:
            sid, zero, per = pairs[str(part)]
            span = {"span_lo": (_MAT_MIN - zero) / per, "span_hi": (_MAT_MAX - zero) / per}
            joints.append(
                {"part_id": str(part), "label": f"joint {sid}", "servo_id": sid, "unit": "deg",
                 "start": (ticks[sid] - zero) / per, "zero_tick": zero, "ticks_per_unit": per,
                 **span}
            )  # fmt: skip
        request = {"routine": "jog", "joint": str(_MAT_PARTS[0]), "by": by, "speed": speed}
        out = local.plan_routine(request, joints)
        assert "refusal" not in out, out
        return out["plan"]

    async def start(self, plan: Any) -> Any:
        return await asyncio.to_thread(
            self.routed.start_routine, self.ref, plan, project_id=_MAT_PROJECT, user_id=_MAT_USER
        )

    async def refused(self, plan: Any) -> BusRefused:
        with pytest.raises(BusRefused) as raised:
            await self.start(plan)
        return raised.value


async def _mat_until(done: Callable[[], object], what: str, seconds: float = _MAT_WAIT_S) -> None:
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, what
        await asyncio.sleep(0.01)


async def _mat_ticks(live: _MatLive, seconds: float = _MAT_WAIT_S) -> dict[int, int]:
    """The positions of a fresh sweep, waited for: a scheduler stall past GAP_S on a loaded
    box leaves the last sweep stale for a moment, and the next sweep makes it fresh again."""
    end = time.monotonic() + seconds
    while (ticks := live.fresh()) is None:
        assert time.monotonic() < end, "no fresh sweep"
        await asyncio.sleep(0.01)
    return ticks


async def _mat_sweeps(live: _MatLive, count: int) -> None:
    """Wait until `count` more reads of joint 1's position reached the bus (time passes)."""

    def seen() -> int:
        return sum(1 for e in _mat_in(live.pty) if e.data[2] == 1 and e.data[4:6] == b"\x02\x38")

    before = seen()
    await _mat_until(lambda: seen() >= before + count, "the sweep stopped")


async def _mat_end(run: Any, seconds: float = _MAT_WAIT_S) -> RoutineOutcome:
    await asyncio.to_thread(run.join, seconds)
    outcome: RoutineOutcome | None = run.outcome
    assert outcome is not None, "the routine never ended"
    return outcome


async def _mat_open(host: Any, pty: ServoPty, ref: str | None = None, **params: Any) -> _MatLive:
    """A relayed session on the adapter `ref` (the only one when None), its reads measured."""
    found = await asyncio.to_thread(enumerate_devices, list_devices=host.list_devices)
    chosen = [d.identity for d in found if d.identity and ref in (None, d.identity.device_ref)]
    assert len(chosen) == 1 and chosen[0] is not None, "the adapter is not listed"
    config = _mat_config(chosen[0].binding, **params)
    connection = await asyncio.to_thread(
        remote_bus.open_relayed, host, config, project_id=_MAT_PROJECT, user_id=_MAT_USER
    )

    async def tap(packet: Any) -> None:
        return None

    connection.tap = tap
    await connection.subscribe(TelemetryWindow(duration_seconds=1.0))
    return _MatLive(pty, host, config, connection, chosen[0].device_ref)


async def _mat_measured(live: _MatLive) -> _MatLive:
    await _mat_until(lambda: live.reads() >= remote_bus_gate.RING, "never measured 64 reads")
    await _mat_until(live.swept, "no fresh sweep")
    return live


def _mat_send(live: _MatLive, frame: bytes) -> bool:
    """One frame through the session's own bus, under its lock as a driver call: True when the
    gate let it out (the reply is not awaited past the bus timeout)."""
    ops = live.ops()
    with ops._lock:
        try:
            ops._bus.exchange(frame[2], frame, 6)
        except OSError:
            return False
    return True


@pytest.fixture(autouse=True)
def _mat_fresh(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """No permit and no gated session at the start; no record names a host or a path."""
    monkeypatch.setattr(remote_bus_gate, "_RBG_PERMITS", {})
    monkeypatch.setattr(remote_bus_gate, "_RBG_GATED", {})
    caplog.set_level(logging.DEBUG)
    yield
    for record in caplog.records:
        assert not any(word in record.getMessage() for word in _MAT_LEAKS), record.getMessage()


def _mat_started(pid: int) -> str | None:
    """The process's start time from /proc; None once it is gone (or a zombie)."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    fields = text[text.rindex(")") + 2 :].split()
    return None if fields[0] == "Z" else fields[19]


def _mat_alive(processes: list[tuple[int, str | None]]) -> list[int]:
    """Those of `processes` still running: the same pid AND the same start time."""
    return [pid for pid, at in processes if at is not None and _mat_started(pid) == at]


def _mat_watch(monkeypatch: pytest.MonkeyPatch, host: Any) -> list[tuple[int, str | None]]:
    """Record the relay session `host` runs now and every one it spawns after (its ssh process:
    pid and start time)."""
    running = [host._proc] if host._proc is not None else []  # started before the watch
    spawned = [(p.pid, _mat_started(p.pid)) for p in running]
    runner: Any = host._runner
    spawn = runner.spawn

    def recorded(*args: Any, **kwargs: Any) -> Any:
        process = spawn(*args, **kwargs)
        spawned.append((process.pid, _mat_started(process.pid)))
        return process

    monkeypatch.setattr(runner, "spawn", recorded)
    return spawned


@pytest.fixture(name="rig")
def _mat_rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[rtb.RelayRig]:
    with rtb.RelayRig(tmp_path, monkeypatch, [SimServo(i) for i in range(1, 7)]) as made:
        spawned = _mat_watch(monkeypatch, made.host)
        yield made
    assert spawned and _mat_alive(spawned) == []  # every relay session it started is gone


@pytest.fixture(name="live")
async def _mat_live(rig: rtb.RelayRig) -> AsyncIterator[_MatLive]:
    made = await _mat_open(rig.host, rig.pty)
    try:
        yield await _mat_measured(made)
    finally:
        await made.connection.aclose()


# --------------------------------------------------------------------------- proof 1


async def test_routine_prepare_goals_hold(live: _MatLive) -> None:
    began, before = live.pty.now(), live.pty.servo(1).position
    outcome = await _mat_end(await live.start(live.plan(await _mat_ticks(live), by=3.0)))
    assert (outcome.reason, outcome.torque_verified, outcome.held_verified) == ("done", True, True)
    assert outcome.hold_note is None
    sent = _mat_in(live.pty, began)
    assert sent and all(_mat_allowed(e.data, _MAT_ONE) for e in sent)
    writes = _mat_writes(live.pty, began)
    assert [w[5] for w in writes[:5]] == list(_MAT_PREPARE) and writes[4][6] == 1  # torque on
    goals = [_mat_goal(w) for w in writes if w[5] == _GOAL]
    assert len(goals) >= 4 and all(_MAT_MIN <= g <= _MAT_MAX for g in goals)
    servo = live.pty.servo(1)
    assert abs(servo.position - before) >= 20  # 3 degrees is 34 ticks
    assert servo.get(_GOAL, 2) == goals[-1] and servo.get(_TORQUE) == 1  # the hold, torque on
    await _mat_sweeps(live, 3)
    assert len(_mat_writes(live.pty, began)) == len(writes)  # nothing after the hold


# --------------------------------------------------------------------------- proof 2


async def test_listening_sends_only_reads(live: _MatLive) -> None:
    await _mat_sweeps(live, 3)
    sent = _mat_in(live.pty)
    assert len(sent) >= remote_bus_gate.RING
    assert all(e.data[4] in (_PING, _READ) and is_listen_request(e.data) for e in sent)
    assert remote_bus_gate.relayed_stats(live.brain, live.ref)["writes_ms"] == ()
    assert live.permit() is None and live.gate().ended_with is None


@pytest.mark.parametrize(
    "refused",
    [
        pytest.param(_mat_frame(1, _TORQUE, b"\x00"), id="torque_off"),
        pytest.param(_mat_frame(2, _GOAL, (2047).to_bytes(2, "little")), id="unpermitted_id"),
        pytest.param(_mat_frame(254, _GOAL, (2047).to_bytes(2, "little")), id="broadcast"),
        pytest.param(_mat_frame(1, _ID_REG, b"\x07"), id="eeprom_id"),
        pytest.param(_mat_frame(1, _GOAL, bytes([0xFF, 0x07, 0, 0])), id="two_registers"),
    ],
)
async def test_refused_frames_never_reach_the_bus(live: _MatLive, refused: bytes) -> None:
    gate, began = live.gate(), live.pty.now()
    here = _mat_frame(1, _GOAL, live.pty.servo(1).get(_GOAL, 2).to_bytes(2, "little"))
    token = remote_bus_gate.grant_motion(live.brain, live.ref, _MAT_ONE, 30.0)
    assert _mat_send(live, here)  # the control: a permitted goal (its own) reaches the bus
    remote_bus_gate.revoke_motion(token)
    assert not _mat_send(live, here) and live.ended_with(gate) is None  # late: not ended
    remote_bus_gate.grant_motion(live.brain, live.ref, _MAT_ONE, 30.0)
    assert not _mat_send(live, refused)
    assert live.ended_with(gate) == _R13  # a frame the plugin forbids ends the device
    sent = [e.data for e in _mat_in(live.pty, began)]
    assert refused not in sent and sent.count(here) == 1
    assert all(_mat_allowed(f, _MAT_ONE) for f in sent)


async def test_permit_ends_three_ways(live: _MatLive) -> None:
    """Revoked, ended with its runner, expired: after each, no motion frame leaves."""
    began = live.pty.now()

    def own_goal() -> bytes:
        return _mat_frame(1, _GOAL, live.pty.servo(1).get(_GOAL, 2).to_bytes(2, "little"))

    run = await live.start(live.plan(await _mat_ticks(live), by=3.0, speed=3.0))  # a 1 s move
    await _mat_until(lambda: len(_mat_writes(live.pty, began)) >= 8, "never moved")
    run.revoke()
    landed = len(_mat_writes(live.pty, began))
    outcome = await _mat_end(run)
    assert outcome.reason == "uncertain" and outcome.held_verified is False  # the hold refused too
    assert len(_mat_writes(live.pty, began)) <= landed + 1  # at most the frame in flight
    assert not _mat_send(live, own_goal())  # 1: revoked
    landed = len(_mat_writes(live.pty, began))
    outcome = await _mat_end(await live.start(live.plan(await _mat_ticks(live), by=1.0)))
    assert outcome.reason == "done"
    await _mat_until(lambda: live.permit() is not None and live.permit().ended, "not revoked")
    assert not _mat_send(live, own_goal())  # 2: the runner ended
    landed = len(_mat_writes(live.pty, began))
    remote_bus_gate.grant_motion(live.brain, live.ref, _MAT_ONE, 0.5)
    assert _mat_send(live, own_goal())  # the control, while it lasts
    await _mat_until(lambda: time.monotonic() > live.permit().until, "never expired")
    assert not _mat_send(live, own_goal())  # 3: expired
    assert len(_mat_writes(live.pty, began)) == landed + 1
    assert all(_mat_allowed(e.data, _MAT_ONE) for e in _mat_in(live.pty, began))


# --------------------------------------------------------------------------- proof 3


async def test_one_frame_in_flight(live: _MatLive) -> None:
    """Sweeps and a routine share the bus: every request is answered before the next leaves."""
    live.pty.reply_delay_s = 0.004  # a second request in flight would show before the reply
    began = live.pty.now()
    outcome = await _mat_end(await live.start(live.plan(await _mat_ticks(live), by=3.0)))
    live.pty.reply_delay_s = 0.0
    assert outcome.reason == "done"
    entries = [e for e in live.pty.log if e.at_s >= began and e.way != "foreign"]
    asked = [i for i, e in enumerate(entries[:-1]) if e.way == "in"]
    assert len(asked) > 40 and any(entries[i].data[4] == _WRITE for i in asked)
    for i in asked:
        reply = entries[i + 1]
        assert (reply.way, reply.data[2]) == ("out", entries[i].data[2]), entries[i].data.hex()


# --------------------------------------------------------------------------- proof 9


async def test_foreign_master_at_admission(live: _MatLive, monkeypatch: pytest.MonkeyPatch) -> None:
    plan, channel, began = live.plan(await _mat_ticks(live)), live.gate(), live.pty.now()
    real = channel.pause_sends

    def pause_and_talk(seconds: float) -> int:
        count = real(seconds)
        live.pty.foreign(live.pty.now(), _MAT_FOREIGN)  # another master, inside the quiet pause
        return count

    monkeypatch.setattr(channel, "pause_sends", pause_and_talk)
    refusal = await live.refused(plan)
    assert (refusal.reason, str(refusal)) == ("precondition", _R6 + " Nothing moved.")
    assert live.permit() is None and _mat_writes(live.pty, began) == []
    assert any(e.way == "foreign" for e in live.pty.log)


async def test_foreign_master_mid_routine(live: _MatLive) -> None:
    began = live.pty.now()
    run = await live.start(live.plan(await _mat_ticks(live), by=3.0, speed=3.0))
    await _mat_until(lambda: len(_mat_writes(live.pty, began)) >= 8, "never moved")
    talks = live.pty.now()
    live.pty.foreign(talks, _MAT_FOREIGN, every_s=0.05)
    outcome = await _mat_end(run)
    # the refused goal (uncertain), or the session the stray ended first: no hold either way
    assert outcome.reason in ("uncertain", "session_ended") and outcome.hold_note == _R6
    assert outcome.held_verified is not True
    assert len(_mat_writes(live.pty, talks)) <= 1  # at most the frame already in flight
    await _mat_until(lambda: live.permit().ended, "not revoked")


# --------------------------------------------------------------------------- proof 10


@pytest.mark.parametrize("mode", ["offset", "frozen"])
async def test_lying_computer_cannot_widen_goals(rig: rtb.RelayRig, mode: str) -> None:
    """The robot computer's readings lie (D3 (ii) approved, D4 (a) the FULL stored span): every
    goal on the bus stays inside the stored range; a reading pushed outside it gets no prepare
    write and no hold goal."""
    rig.pty.servo(1).set_position(2900)  # near the top of the range (3071), inside the margin
    live = await _mat_measured(await _mat_open(rig.host, rig.pty))
    try:
        if mode == "offset":  # the start reads 3100: outside, so prepare writes nothing
            honest = await _mat_ticks(live)
            rig.pty.lie("offset", 200)
            await _mat_sweeps(live, 2)
            outcome = await _mat_end(await live.start(live.plan(honest, by=2.0)))
            assert outcome.reason == "prepare_failed" and _mat_writes(rig.pty) == []
            rig.pty.lie(None)
            await _mat_sweeps(live, 2)
        run = await live.start(live.plan(await _mat_ticks(live), by=4.0, speed=2.0))
        await _mat_until(lambda: len(_mat_writes(rig.pty, address=_GOAL)) >= 4, "never moved")
        lied = rig.pty.now()
        rig.pty.lie(mode, 200)
        await _mat_sweeps(live, 2)
        run.stop()
        outcome = await _mat_end(run)
    finally:
        await live.connection.aclose()
    goals = [_mat_goal(f) for f in _mat_writes(rig.pty, address=_GOAL)]
    assert goals and all(_MAT_MIN <= g <= _MAT_MAX for g in goals), goals
    after = [_mat_goal(f) for f in _mat_writes(rig.pty, lied, _GOAL)]
    if mode == "offset":  # the hold read 3100 and more, outside the range: no hold goal
        assert outcome.held_verified is False and after
    else:  # the hold writes the frozen reading: a position the arm reported, inside the range
        assert outcome.held_verified is True and after[-1] <= _MAT_MAX


# --------------------------------------------------------------------------- proof 11


async def test_hold_with_stale_sweep_writes_nothing_for_that_joint(
    rig: rtb.RelayRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hold's fresh read of joint 1 fails after 0.6 s (the bus timeout here): the sweep is
    then older than 0.5 s, so nothing is written to that joint."""
    live = await _mat_measured(await _mat_open(rig.host, rig.pty, timeout_s=0.6))
    real, marks = routed_motion._RmOps.hold, list[float]()

    def hold(self: Any, ids: Any) -> Any:
        stamp, end = self.present()[0], time.monotonic() + 1.0
        while self.present()[0] == stamp and time.monotonic() < end:  # a sweep just ended
            time.sleep(0.002)
        rig.pty.silent_ids = {1}
        marks.append(rig.pty.now())
        return real(self, ids)

    monkeypatch.setattr(routed_motion._RmOps, "hold", hold)
    try:
        run = await live.start(live.plan(await _mat_ticks(live), by=3.0, speed=3.0))
        await _mat_until(lambda: len(_mat_writes(rig.pty, address=_GOAL)) >= 4, "never moved")
        run.stop()
        outcome = await _mat_end(run)
    finally:
        rig.pty.silent_ids = set()
        await live.connection.aclose()
    assert outcome.reason == "stopped" and outcome.held_verified is False
    assert outcome.hold_note is None  # the stale sweep was not used either
    assert len(marks) == 1 and _mat_writes(rig.pty, marks[0]) == []


# --------------------------------------------------------------------------- proof 13


async def test_routine_admitted_on_reads_alone(live: _MatLive) -> None:
    assert remote_bus_gate.relayed_stats(live.brain, live.ref)["writes_ms"] == ()
    fit = live.routed.fit(live.ref, 1, 6)
    assert fit["measured"] == 64 and 0 <= fit["typical_ms"] <= fit["slowest_ms"]
    assert fit["fit_ms"] <= routed_motion.FIT_MAX_MS
    outcome = await _mat_end(await live.start(live.plan(await _mat_ticks(live), by=2.0)))
    assert outcome.reason == "done" and outcome.held_verified is True


async def test_routine_refused_r19_then_r5(rig: rtb.RelayRig) -> None:
    live = await _mat_open(rig.host, rig.pty)
    try:
        await _mat_until(live.swept, "no sweep")
        plan = live.plan(await _mat_ticks(live))
        assert live.reads() < remote_bus_gate.RING
        refusal = await live.refused(plan)
        assert (refusal.reason, str(refusal)) == ("precondition", _R19)
        await _mat_measured(live)
        rig.pty.reply_delay_s = 0.012  # every exchange now takes 12 ms and more

        def slow() -> bool:
            reads = remote_bus_gate.relayed_stats(live.brain, live.ref)["reads_ms"]
            return len(reads) == remote_bus_gate.RING and min(reads) >= 12.0

        await _mat_until(slow, "the ring never filled with slow reads")
        refusal = await live.refused(live.plan(await _mat_ticks(live)))
    finally:
        rig.pty.reply_delay_s = 0.0
        await live.connection.aclose()
    words = _R5.fullmatch(str(refusal))
    assert refusal.reason == "precondition" and words is not None, str(refusal)
    assert int(words[1]) >= 12 and int(words[2]) == 8  # floor(80 / (2 + 1.2 x 6))
    assert live.permit() is None and _mat_writes(rig.pty) == []


def _mat_second_port(tree: dict[str, Path], slave_path: str) -> None:
    """A second USB adapter, ttyUSB8, on the same fake robot computer."""
    usbdev = tree["sys"] / "devices" / "pci0" / "usb1" / "1-2"
    iface = usbdev / "1-2:1.0"
    (iface / "ttyUSB8").mkdir(parents=True)
    (usbdev / "power").mkdir()
    (usbdev / "power" / "connected_duration").write_text("60000\n")
    facts = {"idVendor": "1a86", "idProduct": "7523", "serial": _MAT_SECOND,
             "manufacturer": "Emulated", "product": "Servo bus emulator"}  # fmt: skip
    for key, value in facts.items():
        (usbdev / key).write_text(value + "\n")
    tty = tree["sys"] / "class" / "tty" / "ttyUSB8"
    tty.mkdir(parents=True)
    (tty / "device").symlink_to(iface / "ttyUSB8")
    (tree["dev"] / "ttyUSB8").symlink_to(slave_path)


async def test_two_buses_on_one_computer_count_together(rig: rtb.RelayRig) -> None:
    """A busy second bus on the same robot computer counts in the first one's fit."""
    with ServoPty([SimServo(i) for i in range(1, 7)]) as other_pty:
        _mat_second_port(rig.tree, other_pty.slave_path)
        live = await _mat_measured(await _mat_open(rig.host, rig.pty, "usb:EMU0P1202"))
        try:
            assert live.routed.fit(live.ref, 1, 6)["fit_ms"] <= routed_motion.FIT_MAX_MS  # alone
            other_pty.reply_delay_s = 0.025  # the other bus is busy all the time
            other = await _mat_open(rig.host, other_pty, f"usb:{_MAT_SECOND}")
            try:
                await _mat_until(lambda: live.stats()["others_ms"] >= 85.0, "never counted")
                refusal = await live.refused(live.plan(await _mat_ticks(live)))
                assert remote_bus_gate.relayed_stats(live.brain, other.ref)["others_ms"] > 0.0
            finally:
                await other.connection.aclose()
            # its own ring held reads that waited behind the other bus's on the one relay
            await _mat_until(lambda: live.stats()["others_ms"] == 0.0, "the closed bus counts")
            await _mat_until(lambda: max(live.stats()["reads_ms"]) < 10.0, "still slow", 20.0)
            outcome = await _mat_end(await live.start(live.plan(await _mat_ticks(live), by=2.0)))
        finally:
            await live.connection.aclose()
    words = _R5.fullmatch(str(refusal))
    assert refusal.reason == "precondition" and words is not None and words[2] == "0", str(refusal)
    assert outcome.reason == "done" and _mat_writes(other_pty) == []
