"""SOLUSDEV-330 P12-10: listening to a servo bus behind a robot computer (spec 1.10).

A listening session sends only its driver's listen frames (`listen_frames`) and, while a routine's
permit for exactly those motor ids lasts, the driver's motion writes (`motion_frames`); every other
frame is refused before it reaches the relay, and the first such frame ends the device with P10's
sentence (R13). A byte nobody asked for ends it with the R6 session sentence. The REAL relay runs
from the test build over the stand-in ssh (`relay_test_build.RelayRig`); the bus is the emulator
on a pty (`servo_pty.ServoPty`). The ring and timer cases use a fake inner channel and host.
Nothing opens a real device or reaches any host but this machine.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import math
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Final
from uuid import UUID

import pytest
import relay_test_build as rtb  # by module: `rtb.test_agent` must not be collected as a test
from livebench.hardware.channel import Channel, Frame
from livebench.hardware.detection import enumerate_devices
from livebench.hardware.motion import MOTION_PORTS, MotionPorts
from livebench.hardware.registries import default_registries
from livebench.hardware.serial_owner import Claimant, claiming
from livebench.plugins.dynamixel.dynamixel_codec import dxl_frame
from livebench.plugins.feetech import feetech_driver
from livebench.plugins.feetech.feetech_codec import FeetechCodec
from livebench.plugins.feetech.feetech_definitions import CONTROL_TABLE_BY_PROTOCOL
from livebench.stream import remote_bus, remote_bus_gate
from livebench.stream.remote_bus_gate import GatedListen, GateHeldBackError, RelayedGate
from servo_bus_sim import SimServo
from solus_api.agent.interfaces import TelemetryWindow
from solus_api.graph.packet import TelemetryPacket
from solus_api.hardware.config import HardwareConfig, TransportBinding, TransportKind

_PROJECT: Final = UUID("3a1f6c2e-8b4d-4e7a-9c15-2d6e8f0a1b42")
_USER: Final = UUID("7e2b9d4c-1f3a-4b6e-8d27-5c9a0e1f2b63")
_OTHER: Final = UUID("c4d8e2f1-6a5b-4c3d-9e8f-1a2b3c4d5e6f")
_FEETECH: Final = "feetech-sts"
_BAUD: Final = 1_000_000
_R13: Final = "Solus only listens to this device: its driver tried to send."
_R6: Final = "Another program is talking on this bus on the robot computer: stop it there first."
_WAIT_S: Final = 5.0
_SETTLE_S: Final = 0.2
_LEAKS: Final = ("127.0.0.1", "robot@", "/dev/", "ttyUSB", "/pts/", "/tmp/")

_CODEC: Final = FeetechCodec()
_TABLE: Final = CONTROL_TABLE_BY_PROTOCOL[0]


def _gt_w(servo_id: int, name: str, value: int) -> bytes:
    return _CODEC.write(servo_id, _TABLE[name], value)


_READ_1: Final = _CODEC.read_position(1)
_GOAL_1: Final = _gt_w(1, "Goal_Position", 2047)
_MOTION_FIVE: Final = (
    _gt_w(1, "Goal_Position", 2047),
    _gt_w(1, "Torque_Limit", 500),
    _gt_w(1, "Acceleration", 20),
    _gt_w(1, "Goal_Speed", 300),
    _gt_w(1, "Torque_Enable", 1),
)
_FOREIGN: Final = FeetechCodec.frame(9, 0x02, bytes([56, 2]))  # a read of an absent id: no answer
_SYNC_WRITE: Final = FeetechCodec.frame(254, 0x83, bytes([42, 2, 1, 0xFF, 0x07]))
_ACTION: Final = FeetechCodec.frame(1, 0x05)
_BROADCAST: Final = FeetechCodec.frame(254, 0x03, bytes([42, 0xFF, 0x07]))
_LONG: Final = _READ_1 + bytes(257 - len(_READ_1))


@pytest.fixture(autouse=True)
def _gt_fresh(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """Every test starts with no permit and no gated session, and no record names a host."""
    monkeypatch.setattr(remote_bus_gate, "_RBG_PERMITS", {})
    monkeypatch.setattr(remote_bus_gate, "_RBG_GATED", {})
    caplog.set_level(logging.DEBUG)
    yield
    for record in caplog.records:
        text = record.getMessage()
        assert not any(word in text for word in _LEAKS), text


@pytest.fixture(name="rig")
def _gt_rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[rtb.RelayRig]:
    with rtb.RelayRig(tmp_path, monkeypatch, [SimServo(i) for i in range(1, 7)]) as made:
        yield made


def _gt_until(done: Callable[[], object], what: str, wait_s: float = _WAIT_S) -> None:
    end = time.monotonic() + wait_s
    while not done():
        assert time.monotonic() < end, what
        time.sleep(0.01)


async def _gt_until_async(done: Callable[[], object], what: str) -> None:
    end = time.monotonic() + _WAIT_S
    while not done():
        assert time.monotonic() < end, what
        await asyncio.sleep(0.02)


def _gt_binding(rig: rtb.RelayRig) -> TransportBinding:
    found = enumerate_devices(list_devices=rig.host.list_devices)
    assert len(found) == 1 and found[0].identity is not None
    return found[0].identity


def _gt_ref(rig: rtb.RelayRig) -> str:
    return _gt_binding(rig).device_ref


def _gt_config(binding: str, driver_id: str = _FEETECH, **params: Any) -> HardwareConfig:
    ids = range(1, 7) if driver_id == _FEETECH else ()
    return HardwareConfig.model_validate(
        {
            "robot_entity_id": str(UUID(int=3)),
            "identity": {"kind": "usb_serial", "binding": binding},
            "protocol": {"driver_id": driver_id, "params": {"baud": _BAUD, **params}},
            "bus_map": [{"protocol": driver_id, "address": str(i)} for i in ids],
            "provenance": {
                "identity": {"by": "detected"},
                "protocol": {"by": "user"},
                "bus_map": {"by": "user"},
            },
        }
    )


def _gt_gated(rig: rtb.RelayRig, refused: threading.Event) -> GatedListen:
    """A gated channel over the rig's adapter, opened as a session (no driver running)."""
    binding = _gt_binding(rig)
    gate = RelayedGate(
        rig.host,
        rig.host.registries.drivers,
        _gt_config(binding.binding),
        on_refused=refused.set,
    )
    with claiming(Claimant.of("session", _PROJECT, _USER)):
        inner = rig.host.registries.transports.open(binding, {"baud": _BAUD, "timeout_s": 0.05})
    return gate.wrap(inner)


def _gt_ask(channel: Channel, frame: bytes) -> Frame | None:
    channel.send(Frame(payload=frame))
    end = time.monotonic() + 1.0
    while time.monotonic() < end:
        got = channel.recv()
        if got is not None:
            return got
    return None


def _gt_refused(channel: Channel, frame: bytes, code: int = errno.EPERM) -> OSError:
    with pytest.raises(OSError) as raised:
        channel.send(Frame(payload=frame))
    assert raised.value.errno == code
    return raised.value


def _gt_sent(rig: rtb.RelayRig) -> list[bytes]:
    return rig.pty.frames("in")


async def _gt_session(rig: rtb.RelayRig, refused: threading.Event, **params: Any) -> Any:
    config = _gt_config(_gt_binding(rig).binding, **params)
    connection = await asyncio.to_thread(
        remote_bus.open_relayed,
        rig.host,
        config,
        project_id=_PROJECT,
        user_id=_USER,
        on_refused=refused.set,
    )
    seen: list[TelemetryPacket] = []

    async def tap(packet: TelemetryPacket) -> None:
        seen.append(packet)

    connection.tap = tap
    connection.seen = seen  # type: ignore[attr-defined]  # the test reads what the tap saw
    await connection.subscribe(TelemetryWindow(duration_seconds=1.0))
    return connection


# --------------------------------------------------------------------------- 1, 5a: a session


async def test_a_servo_session_streams_only_reads_and_pings_at_most_10_hz(
    rig: rtb.RelayRig,
) -> None:
    refused = threading.Event()
    connection = await _gt_session(rig, refused, poll_hz=30.0)
    try:
        started = rig.pty.now()
        await asyncio.sleep(10.0)
        ended = rig.pty.now()
        stats = remote_bus_gate.relayed_stats(rtb.RIG_BRAIN, _gt_ref(rig))
    finally:
        await connection.aclose()
    sent = _gt_sent(rig)
    assert sent and {frame[4] for frame in sent} <= {0x01, 0x02}
    sweeps = [e.at_s for e in rig.pty.log if e.way == "in" and e.data == _READ_1]
    in_window = [at for at in sweeps if started <= at <= ended]
    assert 50 <= len(in_window) <= 10 * (ended - started) + 2
    assert connection.seen and not refused.is_set()
    assert len(stats["reads_ms"]) == remote_bus_gate.RING == 64
    assert stats["writes_ms"] == () and all(ms > 0 for ms in stats["reads_ms"])


def test_the_poll_rate_is_capped_at_10_hz_when_the_driver_has_one() -> None:
    drivers = default_registries().drivers

    def capped(driver_id: str, **params: Any) -> Any:
        gate = RelayedGate(_GtHost(), drivers, _gt_config("CAP1", driver_id, **params))
        return gate.config.protocol.params.get("poll_hz") if gate.config.protocol else None

    assert remote_bus_gate.RELAYED_POLL_HZ == 10.0
    assert capped(_FEETECH, poll_hz=30.0) == 10.0
    assert capped(_FEETECH) == 10.0  # the model's default (30) capped
    assert capped(_FEETECH, poll_hz=4.0) == 4.0
    assert capped("dynamixel-2") == 10.0
    original = _gt_config("CAP1", _FEETECH, poll_hz=30.0)
    assert original.protocol is not None and original.protocol.params["poll_hz"] == 30.0


_GT_MISSING: Final = object()


@pytest.mark.parametrize(
    "given",
    ["200", "1e2", "4", "abc", -1, 0, math.nan, math.inf, True, None, _GT_MISSING]
    + [int("9" * 400), 10**309, -(10**309)],  # past a float's range: never an OverflowError
)
def test_a_poll_rate_that_is_not_a_finite_positive_number_reads_as_the_cap(given: Any) -> None:
    """K10(c): the 10 Hz cap fails closed: a string, a missing value or anything that is not a
    finite positive number within a float's range is read as the cap, never as unlimited (the
    driver coerces "200"), and never raises."""
    drivers = default_registries().drivers
    params = {} if given is _GT_MISSING else {"poll_hz": given}
    protocol = RelayedGate(_GtHost(), drivers, _gt_config("CAP1", **params)).config.protocol
    assert protocol is not None and protocol.params["poll_hz"] == 10.0
    assert drivers.validate_params(protocol).poll_hz == 10.0  # type: ignore[attr-defined]


# --------------------------------------------------------------------------- 2: the refusals


@pytest.mark.parametrize(
    ("frame", "permit"),
    [
        pytest.param(_GOAL_1, False, id="write_without_permit"),
        pytest.param(_gt_w(1, "Lock", 0), True, id="non_motion_register"),
        pytest.param(_gt_w(2, "Goal_Position", 2047), True, id="another_id"),
        pytest.param(_SYNC_WRITE, True, id="sync_write"),
        pytest.param(_ACTION, True, id="action"),
        pytest.param(_BROADCAST, True, id="broadcast"),
        pytest.param(_LONG, True, id="send_of_257_bytes"),
    ],
)
def test_a_refused_frame_never_reaches_the_bus_and_ends_the_device(
    rig: rtb.RelayRig, frame: bytes, permit: bool
) -> None:
    refused = threading.Event()
    channel = _gt_gated(rig, refused)
    try:
        if permit:
            remote_bus_gate.grant_motion(rtb.RIG_BRAIN, _gt_ref(rig), frozenset({1}), 30.0)
        error = _gt_refused(channel, frame)
        assert error.strerror == _R13
        assert refused.is_set() and channel.ended_with == _R13 and channel.refused_send
        _gt_refused(channel, _READ_1)  # an ended device sends nothing more
        time.sleep(_SETTLE_S)
        assert _gt_sent(rig) == []
    finally:
        channel.close()
    assert rig.host.owner.holder(_gt_ref(rig)) is None


# --------------------------------------------------------------------------- 3: the permit


def test_a_permit_passes_the_five_motion_writes_until_revoked_and_an_old_revoke_is_inert(
    rig: rtb.RelayRig,
) -> None:
    refused, ref = threading.Event(), _gt_ref(rig)
    channel = _gt_gated(rig, refused)
    try:
        first = remote_bus_gate.grant_motion(rtb.RIG_BRAIN, ref, frozenset({1}), 30.0)
        assert [_gt_ask(channel, frame) is not None for frame in _MOTION_FIVE] == [True] * 5
        second = remote_bus_gate.grant_motion(rtb.RIG_BRAIN, ref, frozenset({1}), 30.0)
        remote_bus_gate.revoke_motion(first)  # an old token: inert
        assert _gt_ask(channel, _GOAL_1) is not None
        remote_bus_gate.revoke_motion(second)
        _gt_refused(channel, _GOAL_1)  # a late goal after Stop: refused, the session goes on
        assert not refused.is_set() and channel.ended_with is None
        assert _gt_ask(channel, _READ_1) is not None
    finally:
        channel.close()
    writes = [f for f in _gt_sent(rig) if f[4] == 0x03]
    assert writes == [*_MOTION_FIVE, _GOAL_1]


def test_a_permit_ends_at_its_expiry_and_the_session_goes_on(rig: rtb.RelayRig) -> None:
    refused, ref = threading.Event(), _gt_ref(rig)
    channel = _gt_gated(rig, refused)
    try:
        remote_bus_gate.grant_motion(rtb.RIG_BRAIN, ref, frozenset({1}), 0.3)
        assert _gt_ask(channel, _GOAL_1) is not None
        time.sleep(0.4)
        _gt_refused(channel, _GOAL_1)
        assert not refused.is_set() and _gt_ask(channel, _READ_1) is not None
    finally:
        channel.close()
    assert [f for f in _gt_sent(rig) if f[4] == 0x03] == [_GOAL_1]


def test_a_bad_grant_is_refused_and_an_unknown_revoke_is_inert() -> None:
    with pytest.raises(ValueError):
        remote_bus_gate.grant_motion("b", "usb:X", frozenset(), 5.0)
    with pytest.raises(ValueError):
        remote_bus_gate.grant_motion("b", "usb:X", frozenset({1}), 0.0)
    with pytest.raises(ValueError):
        remote_bus_gate.grant_motion("b", "usb:X", frozenset({1}), float("inf"))
    remote_bus_gate.revoke_motion(12345)


# --------------------------------------------------------------------------- 4: another master


async def test_a_byte_before_open_keeps_the_device_shut_with_the_session_sentence(
    rig: rtb.RelayRig,
) -> None:
    rig.pty.foreign(rig.pty.now(), _FOREIGN, every_s=0.05)
    with pytest.raises(remote_bus.RemoteBusRefusedError) as raised:
        await _gt_session(rig, threading.Event())
    assert raised.value.words == _R6 == remote_bus.SERVO_BUS_REFUSAL
    assert _gt_sent(rig) == [] and rig.host.owner.holder(_gt_ref(rig)) is None
    source = Path(remote_bus.__file__).read_text(encoding="utf-8")
    assert "answers only when asked" not in source


async def test_a_foreign_master_mid_session_ends_the_device_with_the_session_sentence(
    rig: rtb.RelayRig,
) -> None:
    refused = threading.Event()
    connection = await _gt_session(rig, refused)
    try:
        await _gt_until_async(lambda: len(_gt_sent(rig)) >= 12, "no sweep")
        channel = remote_bus_gate.gated(rtb.RIG_BRAIN, _gt_ref(rig))
        assert channel is not None
        rig.pty.foreign(rig.pty.now(), _FOREIGN, every_s=0.05)
        await _gt_until_async(refused.is_set, "the stray never ended the device")
        assert channel.ended_with == _R6 and channel.strayed()
        after_end = len(_gt_sent(rig))
        await asyncio.sleep(_SETTLE_S)
        assert len(_gt_sent(rig)) == after_end  # nothing is sent after the end
    finally:
        await connection.aclose()
    first = min(e.at_s for e in rig.pty.log if e.way == "foreign")
    assert len([e for e in rig.pty.log if e.way == "in" and e.at_s > first]) <= 3


# --------------------------------------------------------------------------- 5: the rings


def test_64_writes_fill_the_write_ring_after_a_permits_run(rig: rtb.RelayRig) -> None:
    refused, ref = threading.Event(), _gt_ref(rig)
    channel = _gt_gated(rig, refused)
    try:
        remote_bus_gate.grant_motion(rtb.RIG_BRAIN, ref, frozenset({1}), 60.0)
        for _ in range(70):
            assert _gt_ask(channel, _GOAL_1) is not None
        channel.flush_input()
        stats = remote_bus_gate.relayed_stats(rtb.RIG_BRAIN, ref)
    finally:
        channel.close()
    assert len(stats["writes_ms"]) == 64 and stats["reads_ms"] == ()
    assert channel.exchanges() == 70


@dataclass
class _GtTarget:
    brain_id: str = "b-one"


@dataclass
class _GtHost:
    target: _GtTarget = field(default_factory=_GtTarget)
    strays: list[int] = field(default_factory=list)
    pings: list[float] = field(default_factory=list)
    fail: bool = False

    def mono_clock(self) -> dict[str, float]:
        self.pings.append(time.monotonic())
        if self.fail:
            raise OSError("gone")
        return {"slowest_ms": 1.0, "best_ms": 1.0}

    def discarded(self, path: str) -> int:
        return self.strays.pop(0) if self.strays else 0


class _GtInner:
    """A channel that answers each send after `reply_s`, and is silent otherwise."""

    kind = TransportKind.USB_SERIAL

    def __init__(self, binding: str, reply_s: float = 0.0) -> None:
        self.identity = TransportBinding(kind=TransportKind.USB_SERIAL, binding=binding)
        self.reply_s, self.owed, self.closed = reply_s, 0, False
        self.sent: list[bytes] = []

    def send(self, frame: Frame) -> None:
        self.sent.append(frame.payload)
        self.owed += 1

    def recv(self, max_bytes: int = 4096) -> Frame | None:
        if not self.owed:
            time.sleep(0.005)
            return None
        time.sleep(self.reply_s)
        self.owed -= 1
        return Frame(payload=b"ok")

    def flush_input(self) -> None: ...

    def close(self) -> None:
        self.closed = True


def _gt_fake(host: _GtHost, binding: str, reply_s: float = 0.0) -> GatedListen:
    return GatedListen(_GtInner(binding, reply_s), host, listen=lambda frame: frame == b"r")


def test_relayed_stats_count_the_other_sessions_busy_time_on_the_same_computer() -> None:
    host, elsewhere = _GtHost(), _GtHost(_GtTarget("b-two"))
    mine, theirs = _gt_fake(host, "GATEA"), _gt_fake(host, "GATEB", 0.03)
    far = _gt_fake(elsewhere, "GATEC", 0.03)
    try:
        for channel in (theirs, theirs, far):
            channel.send(Frame(payload=b"r"))
            assert channel.recv() is not None
            channel.flush_input()
        mine_stats = remote_bus_gate.relayed_stats("b-one", "usb:GATEA")
        their_stats = remote_bus_gate.relayed_stats("b-one", "usb:GATEB")
    finally:
        for channel in (mine, theirs, far):
            channel.close()
    assert mine_stats["reads_ms"] == () and their_stats["others_ms"] == 0.0
    assert len(their_stats["reads_ms"]) == 2 and min(their_stats["reads_ms"]) >= 25.0
    assert 5.0 <= mine_stats["others_ms"] <= 10.0  # 2 x 0.03 s in the last 1 s, x 100
    assert remote_bus_gate.relayed_stats("b-one", "usb:GONE")["reads_ms"] == ()


def test_pause_sends_blocks_sends_that_long_and_counts_exchanges() -> None:
    channel = _gt_fake(_GtHost(), "GATEA")
    try:
        channel.send(Frame(payload=b"r"))
        assert channel.recv() is not None
        count = channel.pause_sends(0.25)
        started = time.monotonic()
        channel.send(Frame(payload=b"r"))
        waited = time.monotonic() - started
        assert channel.recv() is not None
        channel.flush_input()
    finally:
        channel.close()
    assert count == 1 and channel.exchanges() == 2 and waited >= 0.24


def test_strayed_is_sticky_and_a_stray_ends_the_device_before_the_next_send() -> None:
    host, refused = _GtHost(strays=[3]), threading.Event()
    inner = _GtInner("GATEA")
    channel = GatedListen(inner, host, listen=lambda frame: True, on_end=refused.set)
    try:
        assert remote_bus_gate.strayed("b-one", "usb:GATEA") is True
        assert channel.strayed() is True and channel.strayed() is True  # sticky: nothing new
        error = _gt_refused(channel, b"r", errno.EPROTO)
        assert error.strerror == _R6 and channel.ended_with == _R6 and refused.is_set()
    finally:
        channel.close()
    assert inner.sent == [] and inner.closed
    assert remote_bus_gate.strayed("b-one", "usb:GATEA") is False  # closed: no session


@dataclass
class _GtStrayAtSettle(_GtHost):
    """A host whose settle folds in a reset's thrown-away byte the gate's admit had not seen."""

    def settle(self) -> None:
        self.strays.append(1)


def test_a_stray_the_guard_catches_at_a_change_step_ends_the_gate_with_r6() -> None:
    """K10(a): a routine's change step is open (its goal waits for the source lock) and the
    sweep's next listen frame passes the admit; the guard's settle then finds a byte thrown
    away. The send is refused and the gate ends with R6, its `on_end` once."""
    host, inner, ended = _GtStrayAtSettle(), _GtInner("GATES"), list[int]()
    channel = GatedListen(inner, host, listen=lambda f: f == b"r", on_end=lambda: ended.append(1))
    try:
        with channel.guard.step("change"):
            _gt_refused(channel, b"r", errno.EPROTO)
        assert channel.ended_with == _R6 and ended == [1]
        assert _gt_refused(channel, b"r").strerror == _R6  # nothing more leaves
    finally:
        channel.close()
    assert inner.sent == [] and ended == [1]


def test_a_byte_during_the_quiet_probe_refuses_the_open_and_closes_the_inner() -> None:
    inner = _GtInner("GATEA")
    inner.owed = 1  # a byte is waiting
    with pytest.raises(OSError) as raised:
        GatedListen(inner, _GtHost(), listen=lambda frame: True)
    assert raised.value.errno == errno.EPROTO and inner.closed
    assert remote_bus_gate.gated("b-one", "usb:GATEA") is None


# --------------------------------------------------------------------------- 6: the offset timer


def test_the_offset_timer_pings_every_period_and_stops_at_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(remote_bus_gate, "OFFSET_EVERY_S", 0.2)
    host = _GtHost()
    channel = _gt_fake(host, "GATEA")
    try:
        time.sleep(1.0)
    finally:
        channel.close()
    assert len(host.pings) >= 4
    after = len(host.pings)
    time.sleep(0.5)
    assert len(host.pings) == after


def test_a_failing_offset_ping_ends_the_timer_with_one_fixed_record(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(remote_bus_gate, "OFFSET_EVERY_S", 0.1)
    host = _GtHost(fail=True)

    def mine() -> list[logging.LogRecord]:
        return [r for r in caplog.records if r.name == remote_bus_gate.__name__]

    channel = _gt_fake(host, "GATEA")
    try:
        _gt_until(mine, "the timer never logged")
        time.sleep(0.4)
    finally:
        channel.close()
    assert len(host.pings) == 1 and len(mine()) == 1
    assert mine()[0].getMessage() == "relayed session offset timer ended: a clock ping failed"


@dataclass
class _GtStalledPing(_GtHost):
    """A host whose clock ping stalls until the test releases it, then fails (a stalled robot)."""

    entered: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)

    def mono_clock(self) -> dict[str, float]:
        self.entered.set()
        self.release.wait(_WAIT_S)
        self.done.set()
        raise OSError("gone")


def test_close_never_waits_for_a_clock_ping_stalled_on_the_robot_computer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """K10(b): the offset timer's ping is stuck on a stalled computer; the close returns while
    it is still in flight (no long join), and the timer ends once the ping fails."""
    monkeypatch.setattr(remote_bus_gate, "OFFSET_EVERY_S", 0.01)
    host, inner = _GtStalledPing(), _GtInner("GATEC")
    channel = GatedListen(inner, host, listen=lambda frame: True)
    try:
        assert host.entered.wait(_WAIT_S), "the timer never pinged"
        channel.close()
        assert not host.done.is_set() and inner.closed  # closed while the ping is stuck
        assert remote_bus_gate.gated("b-one", "usb:GATEC") is None
    finally:
        host.release.set()
    channel._timer.join(_WAIT_S)
    assert not channel._timer.is_alive()


# --------------------------------------------------------------------------- 7: other drivers


def test_a_dynamixel_session_sends_only_its_reads_even_under_a_permit() -> None:
    host, refused = _GtHost(), threading.Event()
    gate = RelayedGate(
        host,
        default_registries().drivers,
        _gt_config("DXL1", "dynamixel-2"),
        on_refused=refused.set,
    )
    inner = _GtInner("DXL1")
    channel = gate.wrap(inner)
    read = dxl_frame(1, 0x02, bytes([132, 0, 4, 0]))
    write = dxl_frame(1, 0x03, bytes([116, 0, 0, 8, 0, 0]))
    try:
        remote_bus_gate.grant_motion("b-one", "usb:DXL1", frozenset({1}), 30.0)
        channel.send(Frame(payload=read))
        _gt_refused(channel, write)
    finally:
        channel.close()
    assert inner.sent == [read] and refused.is_set() and channel.ended_with == _R13


def test_a_new_session_drops_a_permit_left_from_the_last_one() -> None:
    remote_bus_gate.grant_motion("b-one", "usb:GATEA", frozenset({1}), 30.0)
    channel = GatedListen(
        _GtInner("GATEA"), _GtHost(), listen=lambda frame: False, motion=lambda frame, ids: True
    )
    try:
        _gt_refused(channel, b"w")
    finally:
        channel.close()
    assert channel.ended_with == _R13


# --------------------------------------------------------------------------- 7b: the wait (M1)


@dataclass
class _GtSlowSettle(_GtHost):
    """A host whose settle (a change frame's wait) blocks until the test releases it."""

    entered: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)

    def settle(self) -> None:
        self.entered.set()
        assert self.release.wait(_WAIT_S), "the test never released the settle"


def _gt_wait_out(
    channel: GatedListen, host: _GtSlowSettle, during: Callable[[], None]
) -> OSError | None:
    """A routine's goal waits in its settle; `during` runs then; the settle returns."""
    caught: list[OSError | None] = []

    def goal() -> None:
        with channel.guard.step("change"):
            try:
                channel.send(Frame(payload=b"w"))
                caught.append(None)
            except OSError as error:
                caught.append(error)

    sender = threading.Thread(target=goal, name="gt-goal")
    sender.start()
    try:
        assert host.entered.wait(_WAIT_S), "the goal never reached its settle"
        during()
    finally:
        host.release.set()
        sender.join(_WAIT_S)
    assert not sender.is_alive() and len(caught) == 1
    return caught[0]


def _gt_expire(channel: GatedListen, _token: int) -> None:
    permit = remote_bus_gate._RBG_PERMITS[channel.key]
    remote_bus_gate._RBG_PERMITS[channel.key] = replace(permit, until=time.monotonic())


def _gt_regrant(channel: GatedListen, _token: int) -> None:
    remote_bus_gate.grant_motion(*channel.key, frozenset({1}), 30.0)


def _gt_end_gate(channel: GatedListen, _token: int) -> None:
    _gt_refused(channel, b"x")  # another thread's forbidden frame ends the device (R13)


_GT_DURING: Final[dict[str, Callable[[GatedListen, int], None]]] = {
    "nothing": lambda channel, token: None,
    "stop": lambda channel, token: channel.note_stop(),
    "revoke": lambda channel, token: remote_bus_gate.revoke_motion(token),
    "expiry": _gt_expire,
    "a_new_permit": _gt_regrant,
    "the_gates_end": _gt_end_gate,
}


@pytest.mark.parametrize("what", list(_GT_DURING))
def test_a_motion_frame_waiting_when_its_permit_or_the_gate_ends_or_a_stop_comes_never_leaves(
    what: str,
) -> None:
    """P12-13 (M1): a goal admitted before its settle is checked again after it, just before it
    leaves; a Stop, the permit's end (revoked, expired, replaced) or the gate's end while it
    waited sends nothing. A settle that returns with none of them writes as before."""
    host, inner = _GtSlowSettle(), _GtInner("GATEW")
    channel = GatedListen(
        inner, host, listen=lambda frame: frame == b"r", motion=lambda frame, ids: frame == b"w"
    )
    try:
        token = remote_bus_gate.grant_motion("b-one", "usb:GATEW", frozenset({1}), 30.0)
        error = _gt_wait_out(channel, host, lambda: _GT_DURING[what](channel, token))
    finally:
        channel.close()
    if what == "nothing":
        assert error is None and inner.sent == [b"w"]
        return
    assert error is not None and error.errno == errno.EPERM and inner.sent == []
    # held back (a frame never sent), or the gate's own end (its words, as before)
    assert isinstance(error, GateHeldBackError) is (what != "the_gates_end")
    assert error.strerror == _R13


def test_a_frame_sent_after_a_stop_still_leaves() -> None:
    """The Stop holds back only the frame that waited through it: the hold sent after it goes."""
    host, inner = _GtSlowSettle(), _GtInner("GATEX")
    channel = GatedListen(inner, host, listen=lambda frame: False, motion=lambda f, ids: True)
    try:
        remote_bus_gate.grant_motion("b-one", "usb:GATEX", frozenset({1}), 30.0)
        held = _gt_wait_out(channel, host, channel.note_stop)
        with channel.guard.step("change"):
            channel.send(Frame(payload=b"h"))  # the settle is released: it returns at once
    finally:
        channel.close()
    assert isinstance(held, GateHeldBackError) and inner.sent == [b"h"]


# --------------------------------------------------------------------------- 8: the who-rule


async def test_the_motion_port_of_a_relayed_session_is_its_members_alone(
    rig: rtb.RelayRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    ports = MotionPorts(owner=rig.host.owner)
    monkeypatch.setattr(feetech_driver, "MOTION_PORTS", ports)
    connection = await _gt_session(rig, threading.Event())
    ref = _gt_ref(rig)
    try:
        await _gt_until_async(lambda: _gt_held(ports, ref, _PROJECT, _USER), "never registered")
        assert not _gt_held(MOTION_PORTS, ref, _PROJECT, _USER)  # this machine's owner
        assert not _gt_held(ports, ref, _PROJECT, _OTHER)
        assert not _gt_held(ports, ref, _OTHER, _USER)
    finally:
        await connection.aclose()


def _gt_held(ports: MotionPorts, ref: str, project: UUID, user: UUID) -> bool:
    try:
        ports.port_for(ref, project, user)
    except Exception:  # noqa: BLE001 - BusRefused: not this member's session
        return False
    return True
