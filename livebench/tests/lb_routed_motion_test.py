"""SOLUSDEV-330 P12-11 (spec 1.7, 1.11): motion on a servo bus behind a robot computer.

The REAL relay runs from the test build over the stand-in ssh (`relay_test_build.RelayRig`); the
bus is the emulator on a pty (`servo_pty.ServoPty`); the session is a relayed listening session
(`remote_bus.open_relayed`) whose driver registers its motion ops. `RoutedLocal` hands those ops
only to the session's own member (`port_for(owner=host.owner)`), admits a routine on the measured
exchange times (the fit), refuses before any permit when the robot computer is slow (R4b) or the
bus is not quiet (R6), and runs the 10 Hz loop here with `late_checks`. The fit's arithmetic and
`RoutedRun`'s words are also checked on fakes. Nothing opens a real device or reaches any host but
this machine.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final, cast
from uuid import UUID

import pytest
import relay_test_build as rtb  # by module: `rtb.test_agent` must not be collected as a test
from livebench.hardware import motion as motion_seam
from livebench.hardware.bus_ops import BusRefused
from livebench.hardware.channel import Frame
from livebench.hardware.detection import enumerate_devices
from livebench.hardware.motion import PrepareWire
from livebench.hardware.motion_plan import PlannedRoutine, plan_motion_routine
from livebench.hardware.motion_runner import NO_HOLD_NOTE, RoutineOutcome, RoutineRunner
from livebench.plugins.feetech.feetech_codec import FeetechCodec
from livebench.plugins.feetech.feetech_driver import FeetechStsDriver
from livebench.remote.errors import RemoteHostError
from livebench.stream import remote_bus, remote_bus_gate, routed_motion
from livebench.stream.remote_bus_gate import GatedListen
from livebench.stream.routed_bus import RoutedLocal
from servo_bus_sim import SimServo
from solus_api.agent.interfaces import TelemetryWindow
from solus_api.hardware.config import HardwareConfig, TransportBinding, TransportKind

from livebench import local

_PROJECT: Final = UUID("5b2e7c1a-3d4f-4a6b-8c9d-0e1f2a3b4c5d")
_USER: Final = UUID("9c1d2e3f-4a5b-4c6d-8e7f-a0b1c2d3e4f5")
_OTHER: Final = UUID("1f2e3d4c-5b6a-4978-8a9b-c0d1e2f3a4b5")
_PARTS: Final = tuple(UUID(int=0x5100 + i) for i in range(1, 7))
_FEETECH: Final = "feetech-sts"
_BAUD: Final = 1_000_000
_RANGE_MIN, _RANGE_MAX = 1024, 3071
_WAIT_S: Final = 10.0
_WRITE: Final = 0x03
_R6: Final = "Another program is talking on this bus on the robot computer: stop it there first."
_R6_ROUTINE: Final = _R6 + " Nothing moved."
_R4B: Final = (
    "The robot computer answers too slowly for a routine right now (slowest 120 ms of 8 tries; "
    "at most 100 ms). Nothing moved."
)
_R14: Final = (
    "The link to the robot computer stalled, so no hold was written: the arm keeps its last goal "
    "with torque on. If the robot computer does not answer, cut the servo power."
)
_R19: Final = (
    "Solus is still measuring the link to the robot computer: try again in a few seconds. "
    "Nothing moved."
)
_LEAKS: Final = ("127.0.0.1", "robot@", "/dev/", "ttyUSB", "/pts/", "/tmp/")
_FOREIGN: Final = FeetechCodec.frame(9, 0x02, bytes([56, 2]))  # a read of an absent id


@pytest.fixture(autouse=True)
def _rmt_fresh(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """No permit and no gated session at the start; no record names a host or a path."""
    monkeypatch.setattr(remote_bus_gate, "_RBG_PERMITS", {})
    monkeypatch.setattr(remote_bus_gate, "_RBG_GATED", {})
    caplog.set_level(logging.DEBUG)
    yield
    for record in caplog.records:
        text = record.getMessage()
        assert not any(word in text for word in _LEAKS), text


@pytest.fixture(name="rig")
def _rmt_rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[rtb.RelayRig]:
    with rtb.RelayRig(tmp_path, monkeypatch, [SimServo(i) for i in range(1, 7)]) as made:
        yield made


def _rmt_config(binding: str, **params: Any) -> HardwareConfig:
    calibration = {"mode": "degrees", "values": {"range_min": _RANGE_MIN, "range_max": _RANGE_MAX}}
    return HardwareConfig.model_validate(
        {
            "robot_entity_id": str(UUID(int=3)),
            "identity": {"kind": "usb_serial", "binding": binding},
            "protocol": {"driver_id": _FEETECH, "params": {"baud": _BAUD, **params}},
            "bus_map": [
                {
                    "protocol": _FEETECH,
                    "address": str(i),
                    "part_entity_id": str(part),
                    "model": "STS3215",
                }
                for i, part in enumerate(_PARTS, start=1)
            ],
            "parts": {str(part): {"calibration": calibration} for part in _PARTS},
            "provenance": {
                key: {"by": "user"} for key in ("identity", "protocol", "bus_map", "parts")
            },
        }
    )


@dataclass
class _RmtLive:
    """One relayed session on the rig, and the routed facade over the rig's host."""

    rig: rtb.RelayRig
    config: HardwareConfig
    connection: Any
    ref: str
    routed: RoutedLocal = field(init=False)

    def __post_init__(self) -> None:
        self.routed = RoutedLocal(local, self.rig.host)

    def gate(self) -> remote_bus_gate.GatedListen:
        channel = remote_bus_gate.gated(rtb.RIG_BRAIN, self.ref)
        assert channel is not None
        return channel

    def reads(self) -> int:
        return len(remote_bus_gate.relayed_stats(rtb.RIG_BRAIN, self.ref)["reads_ms"])

    def writes(self) -> list[bytes]:
        return [f for f in self.rig.pty.frames("in") if f[4] == _WRITE]

    def plan(
        self, by: float = 3.0, speed: float = 10.0, ticks: dict[int, int] | None = None
    ) -> dict[str, Any]:
        ticks = ticks or self.routed.live_ticks(self.ref, project_id=_PROJECT, user_id=_USER)
        assert ticks is not None
        pairs = FeetechStsDriver().tick_pairs(self.config)
        joints = []
        for part in _PARTS:
            servo_id, zero, per = pairs[str(part)]
            joints.append(
                {
                    "part_id": str(part),
                    "label": f"joint {servo_id}",
                    "servo_id": servo_id,
                    "unit": "deg",
                    "span_lo": (_RANGE_MIN - zero) / per,
                    "span_hi": (_RANGE_MAX - zero) / per,
                    "start": (ticks[servo_id] - zero) / per,
                    "zero_tick": zero,
                    "ticks_per_unit": per,
                }
            )
        request = {"routine": "jog", "joint": str(_PARTS[0]), "by": by, "speed": speed}
        out = local.plan_routine(request, joints)
        assert "refusal" not in out, out
        plan: dict[str, Any] = out["plan"]
        return plan

    async def start(self, plan: dict[str, Any]) -> Any:
        return await asyncio.to_thread(
            self.routed.start_routine, self.ref, plan, project_id=_PROJECT, user_id=_USER
        )

    async def refused(self, plan: dict[str, Any]) -> BusRefused:
        with pytest.raises(BusRefused) as raised:
            await self.start(plan)
        return raised.value


async def _rmt_until(done: Callable[[], object], what: str) -> None:
    end = time.monotonic() + _WAIT_S
    while not done():
        assert time.monotonic() < end, what
        await asyncio.sleep(0.02)


async def _rmt_open(rig: rtb.RelayRig, **params: Any) -> _RmtLive:
    found = enumerate_devices(list_devices=rig.host.list_devices)
    assert len(found) == 1 and found[0].identity is not None
    config = _rmt_config(found[0].identity.binding, **params)
    connection = await asyncio.to_thread(
        remote_bus.open_relayed, rig.host, config, project_id=_PROJECT, user_id=_USER
    )

    async def tap(packet: Any) -> None:
        return None

    connection.tap = tap
    await connection.subscribe(TelemetryWindow(duration_seconds=1.0))
    return _RmtLive(rig, config, connection, found[0].identity.device_ref)


@pytest.fixture(name="live")
async def _rmt_live(rig: rtb.RelayRig) -> AsyncIterator[_RmtLive]:
    made = await _rmt_open(rig)
    try:
        await _rmt_until(lambda: made.reads() >= remote_bus_gate.RING, "never measured 64 reads")
        yield made
    finally:
        await made.connection.aclose()


async def _rmt_end(run: Any) -> RoutineOutcome:
    await asyncio.to_thread(run.join, _WAIT_S)
    outcome: RoutineOutcome | None = run.outcome
    assert outcome is not None, "the routine never ended"
    return outcome


def _rmt_permit(ref: str) -> remote_bus_gate._RbgPermit | None:
    return remote_bus_gate._RBG_PERMITS.get((rtb.RIG_BRAIN, ref))


# --------------------------------------------------------------------------- 1: the who-rule


async def test_the_sessions_motion_port_and_its_sweep_are_its_members_alone(
    live: _RmtLive,
) -> None:
    owner, ports = live.rig.host.owner, motion_seam.MOTION_PORTS
    assert ports.port_for(live.ref, _PROJECT, _USER, owner=owner) is not None
    for project, user in ((_PROJECT, _OTHER), (_OTHER, _USER)):
        with pytest.raises(BusRefused):
            ports.port_for(live.ref, project, user, owner=owner)
        with pytest.raises(BusRefused):
            live.routed.live_ticks(live.ref, project_id=project, user_id=user)
    with pytest.raises(BusRefused):
        ports.port_for(live.ref, _PROJECT, _USER)  # this machine's owner holds nothing there
    ticks = live.routed.live_ticks(live.ref, project_id=_PROJECT, user_id=_USER)
    assert ticks == {i: live.rig.pty.servo(i).position for i in range(1, 7)}


# --------------------------------------------------------------------------- 2: the fit


def _rmt_stats(
    monkeypatch: pytest.MonkeyPatch, reads: list[float], writes: list[float], others: float = 0.0
) -> None:
    stats = {"reads_ms": tuple(reads), "writes_ms": tuple(writes), "others_ms": others}
    monkeypatch.setattr(remote_bus_gate, "relayed_stats", lambda brain, ref: stats)


def _rmt_fit(joints: int, motors: int) -> dict[str, float]:
    return routed_motion.routed_fit("b-one", "usb:FIT1", joints, motors)


def test_the_fit_refuses_r19_under_64_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    _rmt_stats(monkeypatch, [1.0] * 63, [])
    with pytest.raises(BusRefused) as raised:
        _rmt_fit(1, 6)
    assert (raised.value.reason, str(raised.value)) == ("precondition", _R19)


def test_a_session_that_never_wrote_is_admitted_on_its_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads = [float(i % 8 + 1) for i in range(64)]  # 1..8 ms; r95 = sorted[60] = 8
    _rmt_stats(monkeypatch, reads, [])
    # 1 x (8 + 8) + 1.2 x 6 x 8 = 73.6
    fit = _rmt_fit(1, 6)
    assert fit == {"typical_ms": 4.5, "slowest_ms": 8.0, "measured": 64, "fit_ms": 74}
    assert isinstance(fit["measured"], int) and isinstance(fit["fit_ms"], int)


def test_a_full_write_ring_and_the_other_sessions_count(monkeypatch: pytest.MonkeyPatch) -> None:
    _rmt_stats(monkeypatch, [2.0] * 64, [5.0] * 64, others=10.0)
    # 2 x (5 + 2) + 1.2 x 6 x 2 + 10 = 38.4
    assert _rmt_fit(2, 6)["fit_ms"] == 38
    _rmt_stats(monkeypatch, [2.0] * 64, [50.0] * 63)  # 63 writes: w95 = r95
    assert _rmt_fit(2, 6)["fit_ms"] == 22  # 2 x 4 + 14.4
    _rmt_stats(monkeypatch, [10.0] * 64, [20.8] * 64)  # writes timed with their settle
    assert _rmt_fit(1, 1)["fit_ms"] == 43  # prepare 36 x 10 + 5 x 20.8 = 464 <= 500
    _rmt_stats(monkeypatch, [12.0] * 64, [25.0] * 64)  # 432 + 125 = 557: 557 / 46 = 12.1, shown 13
    with pytest.raises(BusRefused, match=r"\(13 ms a bus exchange; at most 10 ms "):
        _rmt_fit(1, 1)


@pytest.mark.parametrize(
    ("joints", "others", "words"),
    [
        pytest.param(
            2,
            0.0,
            "The robot computer answers too slowly to move 2 joints at 10 Hz (10 ms a bus "
            "exchange; at most 5 ms for this routine): move fewer joints or use a wired link. "
            "Nothing moved.",  # min(floor(80 / 11.2) = 7, prepare's floor(500 / (23 x 2 x 2)) = 5)
            id="two_joints",
        ),
        pytest.param(
            1,
            40.0,
            "The robot computer answers too slowly to move 1 joint at 10 Hz (10 ms a bus "
            "exchange; at most 4 ms for this routine): move fewer joints or use a wired link. "
            "Nothing moved.",
            id="one_joint_beside_another_session",
        ),
    ],
)
def test_the_fit_refuses_r5_with_its_numbers(
    monkeypatch: pytest.MonkeyPatch, joints: int, others: float, words: str
) -> None:
    _rmt_stats(monkeypatch, [10.0] * 64, [], others=others)
    with pytest.raises(BusRefused) as raised:
        _rmt_fit(joints, 6)  # 2 joints: 40 + 72 > 80; 1 joint: 20 + 72 + 40 > 80
    assert (raised.value.reason, str(raised.value)) == ("precondition", words)


async def test_the_fit_admits_a_live_session_that_never_wrote(live: _RmtLive) -> None:
    fit = live.routed.fit(live.ref, 1, 6)
    assert fit["measured"] == 64 and 0 <= fit["typical_ms"] <= fit["slowest_ms"]
    assert fit["fit_ms"] <= routed_motion.FIT_MAX_MS
    assert remote_bus_gate.relayed_stats(rtb.RIG_BRAIN, live.ref)["writes_ms"] == ()


async def test_an_injected_exchange_time_refuses_r5_before_any_permit(
    live: _RmtLive, monkeypatch: pytest.MonkeyPatch
) -> None:
    _rmt_stats(monkeypatch, [30.0] * 64, [])
    refusal = await live.refused(live.plan())
    assert refusal.reason == "precondition" and "30 ms a bus exchange" in str(refusal)
    assert _rmt_permit(live.ref) is None and live.writes() == []


# --------------------------------------------------------------------------- 3: the refusals


async def test_a_slow_robot_computer_refuses_r4b_before_any_permit(
    live: _RmtLive, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = live.plan()
    slow = {"slowest_ms": 120.0, "best_ms": 90.0}
    monkeypatch.setattr(live.rig.host, "mono_clock", lambda: slow)
    refusal = await live.refused(plan)
    assert (refusal.reason, str(refusal)) == ("precondition", _R4B)
    assert _rmt_permit(live.ref) is None and live.writes() == []


async def test_a_failed_ping_refuses_with_the_relays_sentence_before_any_permit(
    live: _RmtLive, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, lost = live.plan(), RemoteHostError("auth_refused")

    def ping_fails() -> dict[str, float]:
        raise lost

    monkeypatch.setattr(live.rig.host, "mono_clock", ping_fails)
    refusal = await live.refused(plan)
    assert (refusal.reason, str(refusal)) == ("not_here", str(lost))
    assert _rmt_permit(live.ref) is None and live.writes() == []


async def test_a_foreign_byte_during_the_pause_refuses_r6_before_any_permit(
    live: _RmtLive, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, channel = live.plan(), live.gate()
    real = channel.pause_sends

    def pause_and_talk(seconds: float) -> int:
        count = real(seconds)
        live.rig.pty.foreign(live.rig.pty.now(), _FOREIGN)  # another master, mid-pause
        return count

    monkeypatch.setattr(channel, "pause_sends", pause_and_talk)
    refusal = await live.refused(plan)
    assert (refusal.reason, str(refusal)) == ("precondition", _R6_ROUTINE)
    assert _rmt_permit(live.ref) is None and live.writes() == []


class _RmtInFlight:
    """A gated channel paused while one exchange is in flight: that exchange's reply comes in
    first; the foreign byte is thrown away (seen) only by the reset of an exchange sent after."""

    def __init__(self, talks: bool) -> None:
        self.count, self.asked, self.stray, self.settled, self.talks = 5, 0, False, 0, talks

    def pause_sends(self, seconds: float) -> int:
        return self.count

    def exchanges(self) -> int:
        self.asked += 1
        self.count += 1  # the first: the reply to the exchange in flight at the pause
        self.stray = self.talks and self.asked >= 2  # sent after the pause: its reset discards
        return self.count


@pytest.mark.parametrize("talks", [True, False])
def test_the_quiet_check_counts_only_an_exchange_begun_after_the_pause(
    monkeypatch: pytest.MonkeyPatch, talks: bool
) -> None:
    """K10 (b): an exchange in flight when the pause began proves nothing about the pause."""
    channel = _RmtInFlight(talks)
    host = SimpleNamespace(settle=lambda: setattr(channel, "settled", channel.settled + 1))
    monkeypatch.setattr(remote_bus_gate, "gated", lambda brain, ref: channel)
    monkeypatch.setattr(remote_bus_gate, "strayed", lambda brain, ref: channel.stray)
    if talks:
        with pytest.raises(BusRefused) as raised:
            routed_motion._rm_quiet(cast("Any", host), "b-one", "usb:Q1")
        assert (raised.value.reason, str(raised.value)) == ("precondition", _R6_ROUTINE)
    else:
        quiet: object = routed_motion._rm_quiet(cast("Any", host), "b-one", "usb:Q1")
        assert quiet is channel
    assert (channel.asked, channel.settled) == (2, 1)


async def test_a_second_routine_on_the_same_bus_is_refused_without_a_pause(
    live: _RmtLive, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await live.start(live.plan(by=3.0, speed=3.0))
    try:
        paused: list[float] = []
        monkeypatch.setattr(live.gate(), "pause_sends", paused.append)
        refusal = await live.refused(live.plan())
        assert "already running" in str(refusal) and paused == []
    finally:
        run.stop()
        await _rmt_end(run)


# --------------------------------------------------------------------------- 4: a routine runs


class _RmtSpyRunner(RoutineRunner):
    built: list[dict[str, Any]] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        _RmtSpyRunner.built.append(kwargs)
        super().__init__(*args, **kwargs)


async def test_a_jog_prepares_moves_and_holds_on_the_emulator(
    live: _RmtLive, monkeypatch: pytest.MonkeyPatch
) -> None:
    _RmtSpyRunner.built = []
    monkeypatch.setattr(routed_motion, "RoutineRunner", _RmtSpyRunner)
    events: list[str] = []
    channel = live.gate()
    real_settle, real_send = live.rig.host.settle, channel._guard._inner.send

    def settle() -> None:
        events.append("settle")
        real_settle()

    def send(frame: Any) -> None:
        events.append("write" if frame.payload[4] == _WRITE else "read")
        real_send(frame)

    monkeypatch.setattr(live.rig.host, "settle", settle)
    monkeypatch.setattr(channel._guard._inner, "send", send)
    before = live.rig.pty.servo(1).position
    run = await live.start(live.plan(by=3.0))
    outcome = await _rmt_end(run)
    assert (outcome.reason, outcome.torque_verified, outcome.held_verified) == ("done", True, True)
    assert outcome.hold_note is None and _RmtSpyRunner.built == [{"late_checks": True}]
    goals = [f for f in live.writes() if f[5] == 42]  # Goal_Position: prepare, the loop, the hold
    assert len(goals) >= 4 and abs(live.rig.pty.servo(1).position - before) >= 20  # 3 deg
    writes = [i for i, e in enumerate(events) if e == "write"]
    assert writes and all(events[i - 1] == "settle" for i in writes)  # K5 (d)
    assert events.count("read") > events.count("settle")  # the sweep's reads stay pipelined
    await _rmt_until(lambda: (p := _rmt_permit(live.ref)) is not None and p.ended, "not revoked")


async def test_revoke_ends_the_permit_and_no_goal_lands_after_it(live: _RmtLive) -> None:
    run = await live.start(live.plan(by=3.0, speed=3.0))  # a 1 s move
    await _rmt_until(lambda: len(live.writes()) >= 8, "never moved")
    run.revoke()
    run.revoke()  # idempotent
    permit = _rmt_permit(live.ref)
    assert permit is not None and permit.ended
    landed = len(live.writes())
    outcome = await _rmt_end(run)
    assert outcome.reason == "uncertain" and outcome.held_verified is False
    assert len(live.writes()) <= landed + 1  # at most the frame already in flight


async def test_the_permit_lasts_the_routine_plus_12_s_and_ends_at_its_expiry(
    live: _RmtLive, monkeypatch: pytest.MonkeyPatch
) -> None:
    granted: list[float] = []
    real = remote_bus_gate.grant_motion

    def grant(brain: str, ref: str, ids: frozenset[int], seconds: float) -> int:
        granted.append(seconds)
        return real(brain, ref, ids, seconds)

    monkeypatch.setattr(remote_bus_gate, "grant_motion", grant)
    plan = live.plan(by=3.0, speed=3.0)
    monkeypatch.setattr(routed_motion, "PERMIT_EXTRA_S", 0.3 - plan["duration_s"])
    run = await live.start(plan)  # the permit expires 0.3 s in, while the joint moves
    outcome = await _rmt_end(run)
    assert granted == [pytest.approx(0.3)] and outcome.reason == "uncertain"
    assert routed_motion.PERMIT_EXTRA_S != 12.0  # patched here; the product's value below
    monkeypatch.undo()
    assert routed_motion.PERMIT_EXTRA_S == 12.0


async def test_a_stray_byte_mid_routine_ends_it_with_the_session_sentence(live: _RmtLive) -> None:
    run = await live.start(live.plan(by=3.0, speed=3.0))
    await _rmt_until(lambda: len(live.writes()) >= 8, "never moved")
    live.rig.pty.foreign(live.rig.pty.now(), _FOREIGN, every_s=0.05)
    outcome = await _rmt_end(run)
    # the refused goal (uncertain), or the session the stray ended first (no hold either way)
    assert outcome.reason in ("uncertain", "session_ended") and outcome.hold_note == _R6
    assert outcome.held_verified is not True
    await _rmt_until(lambda: (p := _rmt_permit(live.ref)) is not None and p.ended, "not revoked")


async def test_a_protocol_1_sessions_routine_sends_no_write(rig: rtb.RelayRig) -> None:
    made = await _rmt_open(rig, protocol_version=1)
    try:
        await _rmt_until(lambda: made.reads() >= remote_bus_gate.RING, "never measured")
        plan = made.plan(ticks=dict.fromkeys(range(1, 7), 2047))  # its reads decode big-endian
        run = await made.start(plan)
        outcome = await _rmt_end(run)
    finally:
        await made.connection.aclose()
    assert outcome.reason == "prepare_failed" and made.writes() == []


# --------------------------------------------------------------------------- 5: RoutedRun


@dataclass
class _RmtRunner:
    outcome: RoutineOutcome | None
    released: threading.Event = field(default_factory=threading.Event)
    stopped: list[str] = field(default_factory=list)

    def join(self, timeout: float | None = None) -> None:
        self.released.wait(timeout)

    def stop(self, reason: str = "stopped") -> None:
        self.stopped.append(reason)

    def status(self) -> dict[str, Any]:
        return {"state": "moving"}


@dataclass
class _RmtChannel:
    stray: bool = False
    key: tuple[str, str] = ("b-one", "usb:RUN1")
    stops: list[str] = field(default_factory=list)

    def strayed(self) -> bool:
        return self.stray

    def note_stop(self) -> None:
        self.stops.append("stop")


def _rmt_run(note: str | None, stray: bool = False) -> tuple[Any, _RmtRunner, list[int]]:
    outcome = RoutineOutcome("uncertain", 1.0, True, None, note)
    runner, released = _RmtRunner(outcome), []
    token = remote_bus_gate.grant_motion("b-one", "usb:RUN1", frozenset({1}), 30.0)
    fake_runner, channel = cast("Any", runner), cast("Any", _RmtChannel(stray))
    run = routed_motion.RoutedRun(fake_runner, token, channel, lambda: released.append(1))
    return run, runner, released


@pytest.mark.parametrize(
    ("note", "stray", "words"),
    [
        pytest.param(NO_HOLD_NOTE, False, _R14, id="stall"),
        pytest.param(NO_HOLD_NOTE, True, _R6, id="stray_after_a_stall"),
        pytest.param(None, True, _R6, id="stray"),
        pytest.param("The hold used the latest sweep: the fresh read failed.", False, None, id="x"),
    ],
)
def test_the_outcome_words(note: str | None, stray: bool, words: str | None) -> None:
    run, runner, _ = _rmt_run(note, stray)
    runner.released.set()
    outcome = run.outcome
    assert outcome is not None and outcome.hold_note == (note if words is None else words)
    assert outcome.reason == "uncertain"


def test_the_run_delegates_and_revokes_when_the_runner_ends() -> None:
    run, runner, released = _rmt_run(None)
    permit = remote_bus_gate._RBG_PERMITS[("b-one", "usb:RUN1")]
    run.stop("tool_stop")
    assert runner.stopped == ["tool_stop"] and run.status() == {"state": "moving"}
    assert run._channel.stops == ["stop"]  # the gate heard the Stop (M1)
    assert not permit.ended and released == []
    runner.released.set()
    run.join(1.0)
    deadline = time.monotonic() + _WAIT_S
    while not (remote_bus_gate._RBG_PERMITS[("b-one", "usb:RUN1")].ended and released):
        assert time.monotonic() < deadline, "the ending never revoked the permit"
        time.sleep(0.01)
    assert released == [1]


def test_an_unfinished_run_has_no_outcome() -> None:
    run, runner, _ = _rmt_run(None)
    runner.outcome = None
    assert run.outcome is None
    runner.released.set()


# --------------------------------------------------------------------------- 6: the wait (M1)


class _RmtClock:
    """The runner's virtual time: a sleep or a settle advances it, nothing waits."""

    def __init__(self) -> None:
        self.t = 100.0

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


@dataclass
class _RmtWaitHost:
    """A robot computer whose one armed settle takes `wait_s` (virtual) and runs `during`."""

    clock: _RmtClock
    wait_s: float
    during: Callable[[], None]
    target: Any = field(default_factory=lambda: SimpleNamespace(brain_id="b-wait"))
    armed: bool = False

    def mono_clock(self) -> dict[str, float]:
        return {"slowest_ms": 1.0, "best_ms": 1.0}

    def discarded(self, _path: str) -> int:
        return 0

    def settle(self) -> None:
        if self.armed:
            self.armed = False
            self.clock.t += self.wait_s
            self.during()


class _RmtWaitInner:
    """A quiet inner channel that records what left (b"g" a goal, b"h" a hold)."""

    kind = TransportKind.USB_SERIAL

    def __init__(self) -> None:
        self.identity = TransportBinding(kind=TransportKind.USB_SERIAL, binding="RMTW")
        self.sent: list[bytes] = []

    def send(self, frame: Frame) -> None:
        self.sent.append(frame.payload)

    def recv(self, _max: int = 4096) -> Frame | None:
        return None

    def flush_input(self) -> None:
        return None

    def close(self) -> None:
        return None


class _RmtWaitOps:
    """One servo (id 1) whose goals and hold are frames through the gated channel; the
    `wait_on`th goal waits in its settle."""

    def __init__(self, channel: GatedListen, host: _RmtWaitHost, wait_on: int) -> None:
        self.channel, self.host, self.wait_on = channel, host, wait_on
        self.closed, self.goals, self.pos = False, 0, {1: 2048}

    def prepare(self, ids: Sequence[int], *_args: Any) -> PrepareWire:
        return {"joints": [cast("Any", {"id": i, "before": {}, "after": {}, "verified": True})
                           for i in ids]}  # fmt: skip

    def goal(self, servo_id: int, ticks: int) -> bool:
        self.goals += 1
        self.host.armed = self.goals == self.wait_on
        self.channel.send(Frame(payload=b"g"))
        self.pos[servo_id] = ticks
        return True

    def present(self) -> tuple[float, Mapping[int, int]]:
        return self.host.clock.t, dict(self.pos)

    def hold(self, ids: Sequence[int]) -> Mapping[int, bool]:
        for _ in ids:
            self.channel.send(Frame(payload=b"h"))
        return dict.fromkeys(ids, True)

    def close(self) -> None:
        self.closed = True


def _rmt_planned() -> PlannedRoutine:
    joint = {
        "part_id": "p1",
        "label": "joint 1",
        "servo_id": 1,
        "unit": "deg",
        "span_lo": -100.0,
        "span_hi": 100.0,
        "start": 0.0,
        "zero_tick": 2048.0,
        "ticks_per_unit": 10.0,
    }
    request = {  # 0 -> 2 deg in 1 s: ten ticks
        "routine": "joint_trajectory",
        "duration_s": 1.0,
        "waypoints": [{"t_s": 1.0, "positions": [{"joint": "p1", "position": 2.0}]}],
    }
    out = plan_motion_routine(request, [joint])
    assert isinstance(out, PlannedRoutine), out
    return out


_RMT_STALL_S: Final = 6.0  # P12-13's stall
_RMT_G, _RMT_H = b"g", b"h"


@pytest.mark.parametrize(
    ("wait_s", "during", "sent", "want"),
    [
        # the stall with Stop (P12-13 proof 4): the goal never leaves; slow_link, no hold
        (_RMT_STALL_S, "stop", [_RMT_G] * 2, ("slow_link", None, NO_HOLD_NOTE)),
        # the same with the registry's revoke while it waited
        (_RMT_STALL_S, "revoke", [_RMT_G] * 2, ("slow_link", None, NO_HOLD_NOTE)),
        # a Stop during a short wait: that goal never leaves; the Stop's own hold is written
        (0.0, "stop", [_RMT_G, _RMT_G, _RMT_H], ("stopped", True, None)),
        # a revoke during a short wait: that goal never leaves, the next is refused, no hold
        (0.0, "revoke", [_RMT_G] * 2, ("uncertain", False, None)),
        # a stall alone: admitted after its wait, the goal leaves (its relay deadline counts
        # from then); the routine then ends as a move that fell behind (P12-13 proof 4, 0.8 s)
        (_RMT_STALL_S, "nothing", [_RMT_G] * 3, ("slow_link", None, NO_HOLD_NOTE)),
    ],
)
def test_a_goal_waiting_in_its_settle_never_leaves_after_a_stop_or_a_revoke(
    wait_s: float,
    during: str,
    sent: list[bytes],
    want: tuple[str, bool | None, str | None],
) -> None:
    """P12-13 (M1), in process: the third goal waits `wait_s` in its settle while `during`
    happens (as `RoutedRun.stop` does: the gate hears the Stop, then the runner)."""
    clock, inner = _RmtClock(), _RmtWaitInner()
    host = _RmtWaitHost(clock, wait_s, lambda: None)
    channel = GatedListen(cast("Any", inner), host, listen=None, motion=lambda f, ids: True)
    token = remote_bus_gate.grant_motion("b-wait", "usb:RMTW", frozenset({1}), 30.0)
    ops = _RmtWaitOps(channel, host, wait_on=3)
    runner = RoutineRunner(
        cast("Any", routed_motion._RmOps(cast("Any", ops), channel.guard)),
        _rmt_planned(),
        clock,
        late_checks=True,
    )

    def stop() -> None:
        channel.note_stop()
        runner.stop("stopped")

    host.during = {
        "stop": stop,
        "revoke": lambda: remote_bus_gate.revoke_motion(token),
        "nothing": lambda: None,
    }[during]
    try:
        runner.run()
    finally:
        channel.close()
    outcome = runner.outcome
    assert outcome is not None and ops.goals >= 3
    assert inner.sent == sent
    assert (outcome.reason, outcome.held_verified, outcome.hold_note) == want


def test_a_settle_that_returns_in_time_writes_the_goal_as_before() -> None:
    clock, inner = _RmtClock(), _RmtWaitInner()
    host = _RmtWaitHost(clock, 0.0, lambda: None)
    channel = GatedListen(cast("Any", inner), host, listen=None, motion=lambda f, ids: True)
    remote_bus_gate.grant_motion("b-wait", "usb:RMTW", frozenset({1}), 30.0)
    ops = _RmtWaitOps(channel, host, wait_on=3)
    runner = RoutineRunner(
        cast("Any", routed_motion._RmOps(cast("Any", ops), channel.guard)),
        _rmt_planned(),
        clock,
        late_checks=True,
    )
    try:
        runner.run()
    finally:
        channel.close()
    outcome = runner.outcome
    assert outcome is not None and (outcome.reason, outcome.held_verified) == ("done", True)
    assert ops.goals >= 10 and inner.sent == [_RMT_G] * ops.goals + [_RMT_H]
