"""SOLUSDEV-330 P12-06: the routed facade (`livebench.stream.routed_bus`) and its guarded channel.

The REAL relay runs from the test build over the stand-in ssh (`relay_test_build.RelayRig`), in
process, no sshd; the bus is `servo_pty.ServoPty`'s emulator behind the relay; the driver is the
real Feetech plugin. A test-side tap (`TransportRegistry.wrap` on the host's own registry, a public
seam) acts right after the first change frame. Nothing opens a real device or connects anywhere.
"""

from __future__ import annotations

import errno
import fcntl
import json
import logging
import os
import termios
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final, cast
from uuid import UUID

import pytest
import relay_test_build as rtb  # by module: `rtb.test_agent` must not be collected as a test
from livebench.deploy.ssh import SshRunner
from livebench.hardware import bus_hold
from livebench.hardware.bus_ops import BusRefused, BusUncertain
from livebench.hardware.channel import Channel, Frame, Opener
from livebench.hardware.detection import enumerate_devices
from livebench.hardware.serial_owner import SERIAL_OWNER, Claimant, claiming
from livebench.plugins.feetech import feetech_bus_ops
from livebench.remote.host import RemoteHost, RemoteHostError
from livebench.stream import routed_bus
from livebench.stream.routed_bus import (
    QUIET_S,
    SEND_MAX,
    GuardedChannel,
    RoutedHandle,
    RoutedLocal,
)
from servo_bus_sim import SimServo
from solus_api.core.logging import _ConsoleFormatter
from solus_api.hardware.config import TransportBinding, TransportKind
from solus_api.livebench.sessions import DeviceBusyError

from livebench import local

_LRB_DRIVER: Final = "feetech-sts"
_LRB_BAUD: Final = 1_000_000
_LRB_PROJECT: Final = UUID("0b7e5c1a-3f2d-4e6a-8c91-5a4d2e7f1b30")
_LRB_USER: Final = UUID("9c2d4f6e-1a3b-4c5d-8e7f-6a5b4c3d2e10")
_LRB_ABSENT: Final = "usb:LRBGONE0"
_LRB_GONE: Final = "The adapter is no longer connected."
_LRB_STOPPED: Final = "The adapter stopped answering."
_LRB_R6: Final = (
    "Another program is talking on this bus on the robot computer: stop it there first."
)
_LRB_R6B: Final = (
    "Another program started talking on this bus on the robot computer during the write: "
    "it may have landed."
)
_LRB_R7: Final = "That device is in use by another program on the robot computer."
_LRB_R9: Final = "The adapter stopped answering during the write: it may have landed."
_LRB_UNLOCKED: Final = " The motor's memory may be left unlocked; power-cycle it."
_LRB_LANDED: Final = " If it landed, it reached the robot computer within 0.5 s of being sent."
_LRB_WRITE: Final = 0x03
_LRB_LOCK, _LRB_ID, _LRB_TORQUE = 55, 5, 40
_LRB_WAIT_S: Final = 3.0
_LRB_SETTLE_S: Final = 0.1
_LRB_LEAKS: Final = ("127.0.0.1", "robot@", "/dev/", "ttyUSB", "/pts/", "/tmp/")


def _lrb_frame(body: bytes) -> bytes:
    """A protocol-0 frame: header, `body` (id, length, instruction, params), checksum."""
    return b"\xff\xff" + body + bytes([~sum(body) & 0xFF])


_LRB_PING_1: Final = _lrb_frame(bytes([1, 2, 0x01]))
_LRB_FOREIGN: Final = _lrb_frame(bytes([9, 4, 0x02, 56, 2]))  # a read of an absent id: no answer


@pytest.fixture(name="rig")
def _lrb_rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[rtb.RelayRig]:
    with rtb.RelayRig(tmp_path, monkeypatch) as made:
        yield made


@pytest.fixture(autouse=True)
def _lrb_no_leaks(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """Item 11: no record of any test here names the host, the user, a path or the label."""
    caplog.set_level(logging.DEBUG)
    yield
    for record in caplog.records:
        _lrb_clean(record.getMessage())


def _lrb_clean(text: str) -> None:
    assert not any(word in text for word in _LRB_LEAKS), text


def _lrb_binding(host: RemoteHost) -> TransportBinding:
    found = enumerate_devices(list_devices=host.list_devices)
    assert len(found) == 1 and found[0].identity is not None
    return found[0].identity


def _lrb_ref(rig: rtb.RelayRig) -> str:
    return next(
        d.device_ref for d in enumerate_devices(list_devices=rig.host.list_devices) if d.device_ref
    )


def _lrb_facade(rig: rtb.RelayRig) -> RoutedLocal:
    return RoutedLocal(local, rig.host)


def _lrb_open(rig: rtb.RelayRig, ref: str | None = None) -> RoutedHandle:
    return _lrb_facade(rig).open_bus(
        ref or _lrb_ref(rig),
        _LRB_DRIVER,
        {"baud": _LRB_BAUD},
        project_id=_LRB_PROJECT,
        user_id=_LRB_USER,
    )


def _lrb_until(done: Callable[[], object], what: str) -> None:
    end = time.monotonic() + _LRB_WAIT_S
    while not done():
        assert time.monotonic() < end, what
        time.sleep(0.005)


def _lrb_kill(rig: rtb.RelayRig) -> None:
    """End the relay and take its file away: the next relay session cannot start."""
    rig.host.close()
    (rig.robot_home / ".solus" / "agent" / f"{rig.build.sha256}.pyz").unlink()


def _lrb_refused(call: Callable[[], object]) -> BusRefused:
    with pytest.raises(BusRefused) as refused:
        call()
    _lrb_clean(str(refused.value))
    return refused.value


def _lrb_busy(rig: rtb.RelayRig) -> BusRefused:
    refused = _lrb_refused(lambda: _lrb_open(rig))
    assert (refused.reason, refused.words) == ("busy", _LRB_R7)
    return refused


class _LrbTap:
    """A channel that runs `after` once, right after the first write-instruction frame it sent."""

    def __init__(self, inner: Channel, after: Callable[[], None]) -> None:
        self.inner, self.kind, self.identity = inner, inner.kind, inner.identity
        self._after: Callable[[], None] | None = after

    def send(self, frame: Frame) -> None:
        self.inner.send(frame)
        if self._after is not None and frame.payload[4:5] == bytes([_LRB_WRITE]):
            after, self._after = self._after, None
            after()

    def recv(self, max_bytes: int = 4096) -> Frame | None:
        return self.inner.recv(max_bytes)

    def flush_input(self) -> None:
        self.inner.flush_input()

    def close(self) -> None:
        self.inner.close()


def _lrb_tap(rig: rtb.RelayRig, after: Callable[[], None]) -> Callable[[], None]:
    """Every channel the host opens runs `after` after its first change frame; returns the undo."""
    return rig.host.registries.transports.wrap(
        TransportKind.USB_SERIAL,
        lambda previous: lambda binding, params: _LrbTap(previous(binding, params), after),
    )


def _lrb_on_open(rig: rtb.RelayRig, action: Callable[[], None]) -> Callable[[], None]:
    """Every port the host opens runs `action` once it is open (the relay flushed its input at
    the open, so a byte put on the bus here is waiting for the probe); returns the undo."""

    def make(previous: Opener) -> Opener:
        def opened(binding: TransportBinding, params: Mapping[str, Any]) -> Channel:
            channel = previous(binding, params)
            action()
            return channel

        return opened

    return rig.host.registries.transports.wrap(TransportKind.USB_SERIAL, make)


def _lrb_write_frames(rig: rtb.RelayRig) -> list[tuple[int, int, bytes]]:
    """(id, address, data) of every write request that reached the bus."""
    return [(f[2], f[5], f[6:-1]) for f in rig.pty.frames("in") if f[4] == _LRB_WRITE]


# --------------------------------------------------------------------------- 1: the happy path


def test_an_id_write_through_the_facade_lands_on_the_emulator_and_reads_back(
    rig: rtb.RelayRig,
) -> None:
    ref = _lrb_ref(rig)
    assert _lrb_facade(rig).bus_rules is local.bus_rules  # every other name is the laptop's
    handle = _lrb_open(rig)
    try:
        assert handle.routed is True and handle.device_ref == ref
        assert rig.pty.log == ()  # the open only listened
        held = rig.host.owner.holder(ref)
        assert held is not None and held[0].purpose == "bus_operation"
        assert SERIAL_OWNER.holder(ref) is None
        wire = handle.write(1, "id", 3)
        assert wire["verified"] and wire["after"] == 3 and not wire["skipped"]
        assert rig.pty.servo(3).current_id == 3
        assert _lrb_write_frames(rig) == [
            (1, _LRB_LOCK, b"\x00"),
            (1, _LRB_ID, b"\x03"),
            (3, _LRB_LOCK, b"\x01"),
        ]
        assert rig.pty.frames("foreign") == []
        assert {f[2] for f in rig.pty.frames("in")} <= {1, 3}
    finally:
        handle.close()
    handle.close()  # idempotent
    assert rig.host.owner.holder(ref) is None and SERIAL_OWNER.holder(ref) is None


# --------------------------------------------------------------------------- 2: the quiet probe


def test_a_byte_waiting_at_open_is_refused_and_a_quiet_bus_opens_after_the_probe(
    rig: rtb.RelayRig, caplog: pytest.LogCaptureFixture
) -> None:
    ref = _lrb_ref(rig)
    undo = _lrb_on_open(rig, lambda: rig.pty.foreign(rig.pty.now(), _LRB_FOREIGN))
    try:
        refused = _lrb_refused(lambda: _lrb_open(rig))
    finally:
        undo()
    assert (refused.reason, refused.words) == ("precondition", _LRB_R6)
    sink = _ConsoleFormatter()  # the line carries its reason through the app's one sink
    said = [json.loads(sink.format(r))["message"] for r in caplog.records]
    assert "routed bus open refused: reason=precondition" in said
    assert rig.host.owner.holder(ref) is None
    started = time.monotonic()
    handle = _lrb_open(rig)  # the relay closed the port: it opens again
    try:
        assert time.monotonic() - started >= QUIET_S
        assert rig.pty.frames("in") == []
    finally:
        handle.close()


# --------------------------------------------------------------------------- 3: busy


def test_a_second_relay_session_holding_the_port_is_another_program(
    rig: rtb.RelayRig, tmp_path: Path
) -> None:
    runner = SshRunner(home=rig.laptop_home, bin_dir=tmp_path / "laptop-bin")
    other = RemoteHost(rig.host.target, rig.host.fingerprint, runner=runner)
    try:
        with claiming(Claimant.of("bus_operation", None, None)):
            held = other.registries.transports.open(_lrb_binding(other), {"baud": _LRB_BAUD})
        try:
            _lrb_busy(rig)
        finally:
            held.close()
    finally:
        other.close()
    assert rig.host.owner.holder(_lrb_ref(rig)) is None


def test_an_exclusive_holder_on_the_robot_is_another_program(rig: rtb.RelayRig) -> None:
    if os.geteuid() == 0:
        pytest.skip("root opens a TIOCEXCL tty anyway")
    other = os.open(rig.pty.slave_path, os.O_RDWR | os.O_NOCTTY)
    try:
        fcntl.ioctl(other, termios.TIOCEXCL)
        _lrb_busy(rig)
    finally:
        fcntl.ioctl(other, termios.TIOCNXCL)
        os.close(other)


def test_the_persons_own_session_on_the_hosts_owner_is_onboardings_busy(
    rig: rtb.RelayRig,
) -> None:
    with claiming(Claimant.of("session", _LRB_PROJECT, _LRB_USER)):
        session = rig.host.registries.transports.open(_lrb_binding(rig.host), {"baud": _LRB_BAUD})
    try:
        with pytest.raises(DeviceBusyError) as busy:
            _lrb_open(rig)
        assert busy.value.holder == "session"
    finally:
        session.close()


# --------------------------------------------------------------------------- 4: not here


def test_an_adapter_the_relay_does_not_list_is_no_longer_connected(rig: rtb.RelayRig) -> None:
    ref = _lrb_ref(rig)
    refused = _lrb_refused(lambda: _lrb_open(rig, _LRB_ABSENT))
    assert (refused.reason, refused.words) == ("not_here", _LRB_GONE)
    assert rig.pty.log == () and rig.host.owner.holder(ref) is None


def test_a_relay_lost_before_the_listing_answers_its_own_sentence(rig: rtb.RelayRig) -> None:
    ref = _lrb_ref(rig)
    _lrb_kill(rig)
    refused = _lrb_refused(lambda: _lrb_open(rig, ref))
    with pytest.raises(RemoteHostError) as raw:
        rig.host.list_devices()
    assert (refused.reason, refused.words) == ("not_here", str(raw.value))


def test_a_relay_lost_between_the_listing_and_the_open_answers_its_own_sentence(
    rig: rtb.RelayRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref, listed = _lrb_ref(rig), rig.host.list_devices

    def then_lost() -> list[local.LocalDevice]:
        found = listed()
        _lrb_kill(rig)
        return found

    monkeypatch.setattr(rig.host, "list_devices", then_lost)
    refused = _lrb_refused(lambda: _lrb_open(rig, ref))
    with pytest.raises(RemoteHostError) as raw:
        listed()
    assert (refused.reason, refused.words) == ("not_here", str(raw.value))
    assert rig.host.owner.holder(ref) is None


# --------------------------------------------------------------------------- 5, 6: during a write


def test_a_foreign_master_starting_during_a_write_may_have_landed_as_a_stray(
    rig: rtb.RelayRig,
) -> None:
    def stray() -> None:  # after the unlock is acked: its reply is read clean, the rest is stray
        answered = len(rig.pty.frames("out"))
        _lrb_until(lambda: len(rig.pty.frames("out")) > answered, "the unlock was never acked")
        rig.pty.foreign(rig.pty.now(), _LRB_FOREIGN)

    undo = _lrb_tap(rig, stray)
    handle = _lrb_open(rig)
    try:
        with pytest.raises(BusUncertain) as uncertain:
            handle.write(1, "id", 3)
    finally:
        handle.close()
        undo()
    assert uncertain.value.words == _LRB_R6B + _LRB_UNLOCKED  # Lock 0 landed: say so (E)
    assert uncertain.value.may_have_changed[0] == "stray"
    assert {"id", "lock"} <= set(uncertain.value.may_have_changed)
    _lrb_clean(str(uncertain.value))


def test_the_facades_unlocked_sentence_is_the_plugins() -> None:
    assert routed_bus._RB2_LEFT_UNLOCKED == feetech_bus_ops._LEFT_UNLOCKED == _LRB_UNLOCKED


class _LrbBeforeChange:
    """A channel that puts another master's frame on the bus at the input reset that follows
    the read of `address`: the reset just before the change frame throws it away."""

    def __init__(self, inner: Channel, rig: rtb.RelayRig, address: int) -> None:
        self.inner, self.kind, self.identity = inner, inner.kind, inner.identity
        self._rig, self._address, self._armed = rig, address, False

    def send(self, frame: Frame) -> None:
        self._armed |= frame.payload[4:6] == bytes([0x02, self._address])
        self.inner.send(frame)

    def recv(self, max_bytes: int = 4096) -> Frame | None:
        return self.inner.recv(max_bytes)

    def flush_input(self) -> None:
        if self._armed:
            self._armed = False
            self._rig.pty.foreign(self._rig.pty.now(), _LRB_FOREIGN)  # written before it returns
        self.inner.flush_input()

    def close(self) -> None:
        self.inner.close()


def test_a_byte_thrown_away_just_before_a_change_frame_stops_that_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    servo = SimServo(1)
    servo.poke(_LRB_TORQUE, 1)
    with rtb.RelayRig(tmp_path, monkeypatch, [servo]) as rig:
        undo = rig.host.registries.transports.wrap(
            TransportKind.USB_SERIAL,
            lambda previous: lambda b, p: _LrbBeforeChange(previous(b, p), rig, _LRB_TORQUE),
        )
        handle = _lrb_open(rig)
        try:
            with pytest.raises(BusUncertain) as uncertain:
                handle.write(1, "torque_enable", 0)
        finally:
            handle.close()
            undo()
        time.sleep(_LRB_SETTLE_S)
        assert rig.pty.frames("foreign") == [_LRB_FOREIGN]
        assert _lrb_write_frames(rig) == []  # the torque-off frame never reached the bus
        assert uncertain.value.words == _LRB_R6B  # a RAM field: no unlocked sentence (E)
        assert uncertain.value.may_have_changed == ("stray", "torque_enable")


def test_an_unlock_never_read_back_is_may_have_landed_never_nothing_was_written(
    rig: rtb.RelayRig,
) -> None:
    undo = _lrb_tap(rig, lambda: rig.pty.silent_ids.add(1))  # the Lock read-back is lost
    handle = _lrb_open(rig)
    try:
        with pytest.raises(BusUncertain) as uncertain:
            handle.write(1, "id", 3)
    finally:
        handle.close()
        undo()
    assert uncertain.value.words == _LRB_R9 + _LRB_UNLOCKED + _LRB_LANDED
    assert "lock" in uncertain.value.may_have_changed
    assert _lrb_write_frames(rig) == [(1, _LRB_LOCK, b"\x00")]


def test_a_relay_killed_after_the_unlock_may_have_landed_within_the_deadline(
    rig: rtb.RelayRig,
) -> None:
    undo = _lrb_tap(rig, rig.host.close)
    handle = _lrb_open(rig)
    try:
        with pytest.raises(BusUncertain) as uncertain:
            handle.write(1, "id", 3)
    finally:
        handle.close()
        undo()
    assert uncertain.value.words == _LRB_R9 + _LRB_UNLOCKED + _LRB_LANDED
    assert uncertain.value.words.endswith("power-cycle it." + _LRB_LANDED)
    assert "stray" not in uncertain.value.may_have_changed
    assert _lrb_write_frames(rig)[:1] == [(1, _LRB_LOCK, b"\x00")] or not _lrb_write_frames(rig)


# --------------------------------------------------------------------------- 7: read-only steps


@pytest.mark.parametrize("step", ["check", "record"])
def test_a_dead_link_in_a_read_only_step_stopped_answering(rig: rtb.RelayRig, step: str) -> None:
    handle = _lrb_open(rig)
    try:
        rig.host.close()
        refused = _lrb_refused(
            (lambda: handle.check("exactly_one_responder", {"ids": [1, 2, 3]}))
            if step == "check"
            else (lambda: handle.record("middle", [1]))
        )
    finally:
        handle.close()
    assert (refused.reason, refused.words) == ("not_here", _LRB_STOPPED)


def test_a_stray_byte_during_a_check_is_another_program_never_may_have_landed(
    rig: rtb.RelayRig,
) -> None:
    handle = _lrb_open(rig)
    try:
        rig.pty.foreign(rig.pty.now(), _LRB_FOREIGN)
        refused = _lrb_refused(lambda: handle.check("exactly_one_responder", {"ids": [1, 2, 3]}))
    finally:
        handle.close()
    assert (refused.reason, refused.words) == ("precondition", _LRB_R6)
    assert "may have landed" not in refused.words


def test_two_motors_at_one_id_get_the_drivers_collision_words_twice_never_r6(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with rtb.RelayRig(tmp_path, monkeypatch, [SimServo(1), SimServo(1)]) as rig:
        handle = _lrb_open(rig)
        try:
            for _ in range(2):  # the second answer is the same: the handle is not made sticky
                wire = handle.check("exactly_one_responder", {"ids": [1, 2, 3]})
                assert not wire["ok"]
                assert "more than one motor is answering" in wire["line"]
            assert handle.channel.stray == 0 and not handle.strayed()
        finally:
            handle.close()
        assert _lrb_write_frames(rig) == []


class _LrbCountingHost:
    """A host whose input resets threw away `owed` bytes; it settles at once."""

    def __init__(self) -> None:
        self.owed = 0

    def discarded(self, _path: str) -> int:
        owed, self.owed = self.owed, 0
        return owed

    def settle(self) -> None:
        return None


class _LrbQuietInner:
    kind = TransportKind.USB_SERIAL
    identity = SimpleNamespace(last_seen_path="lrb1")

    def recv(self, _max: int = 4096) -> Frame | None:
        return None

    def send(self, _frame: Frame) -> None:
        return None

    def flush_input(self) -> None:
        return None

    def close(self) -> None:
        return None


class _LrbCollidingOps:
    """A held bus whose write finds several motors at the id, its probes' bytes thrown away."""

    device_ref = "usb:LRB1"

    def __init__(self, host: _LrbCountingHost, reason: str) -> None:
        self._host, self._reason = host, reason

    def write(self, _servo_id: int | None, _field: str, _value: int) -> object:
        self._host.owed += 7  # the second motor's reply, thrown away by the next input reset
        raise BusRefused(cast("Any", self._reason), "Several motors answer at this ID.")

    def check(self, _name: str, _params: dict[str, object]) -> object:  # K10(e)'s probe: one
        return {"ok": True, "line": "One motor answers."}

    def close(self) -> None:
        return None


@pytest.mark.parametrize(("reason", "words"), [("collision", None), ("precondition", _LRB_R6)])
def test_a_write_the_driver_refuses_as_a_collision_keeps_its_words_and_no_stray(
    reason: str, words: str | None
) -> None:
    host = _LrbCountingHost()
    channel = GuardedChannel(cast("Any", _LrbQuietInner()), cast("Any", host))
    handle = RoutedHandle(cast("Any", _LrbCollidingOps(host, reason)), cast("Any", host), channel)
    try:
        refused = _lrb_refused(lambda: handle.write(1, "id", 3))
    finally:
        handle.close()
    if words is None:  # the driver's own verdict: its sentence, and the handle is not sticky
        assert (refused.reason, refused.words) == ("collision", "Several motors answer at this ID.")
        assert channel.stray == 0
    else:  # any other refusal with bytes thrown away is still another program (R6)
        assert (refused.reason, refused.words) == ("precondition", words)
        assert channel.stray == 7


# --------------------------------------------------------------------------- 8: the guard


def test_the_guard_refuses_a_send_after_a_discard_and_one_over_256_bytes(
    rig: rtb.RelayRig,
) -> None:
    params = {"baud": _LRB_BAUD, "timeout_s": 0.05}
    with claiming(Claimant.of("bus_operation", _LRB_PROJECT, _LRB_USER)):
        inner = rig.host.registries.transports.open(_lrb_binding(rig.host), params)
    guard = GuardedChannel(inner, rig.host)
    try:
        assert (guard.kind, guard.identity, guard.path) == (inner.kind, inner.identity, rig.tty)
        assert SEND_MAX == 256
        with pytest.raises(OSError) as long:
            guard.send(Frame(_LRB_PING_1 + bytes(SEND_MAX + 1 - len(_LRB_PING_1))))
        assert long.value.errno == errno.EMSGSIZE
        guard.send(Frame(_LRB_PING_1 + bytes(SEND_MAX - len(_LRB_PING_1))))  # 256 passes
        _lrb_until(lambda: rig.pty.frames("out"), "the ping was never answered")
        time.sleep(_LRB_SETTLE_S)  # the reply reaches the port's input queue
        guard.flush_input()  # the reset throws the reply away
        assert guard.recv() is None  # a blocking call reads the reset's reply
        with pytest.raises(OSError) as stray:
            guard.send(Frame(_LRB_PING_1))
        assert stray.value.errno == errno.EPROTO and guard.stray == len(_LRB_PING_1)
        assert guard.recv() is None
        time.sleep(_LRB_SETTLE_S)
        assert rig.pty.frames("in") == [_LRB_PING_1]  # neither refused send reached the bus
    finally:
        guard.close()
    guard.close()  # once
    assert rig.host.owner.holder(_lrb_ref(rig)) is None


class _LrbOrderHost(_LrbCountingHost):
    """A host that writes down each settle in a shared order of events."""

    def __init__(self, order: list[str]) -> None:
        super().__init__()
        self.order = order

    def settle(self) -> None:
        self.order.append("settle")


class _LrbOrderInner(_LrbQuietInner):
    def __init__(self, order: list[str]) -> None:
        self.order = order

    def send(self, frame: Frame) -> None:
        self.order.append("send")


@pytest.mark.parametrize("passes", [True, False])
def test_the_last_check_runs_after_the_settle_and_a_raise_there_sends_nothing(
    passes: bool,
) -> None:
    """P12-13 (M1): a gate's last check runs after every wait of a change frame, just before the
    bytes leave; a frame it refuses never reaches the relay."""
    order: list[str] = []

    def last_check() -> None:
        order.append("check")
        if not passes:
            raise OSError(errno.EPERM, "held back")

    guard = GuardedChannel(cast("Any", _LrbOrderInner(order)), cast("Any", _LrbOrderHost(order)))
    try:
        with guard.step("change"):
            if passes:
                guard.send(Frame(_LRB_PING_1), last_check=last_check)
            else:
                with pytest.raises(OSError) as held:
                    guard.send(Frame(_LRB_PING_1), last_check=last_check)
                assert held.value.errno == errno.EPERM
        guard.send(Frame(_LRB_PING_1))  # no check given: as before
    finally:
        guard.close()
    assert order == ["settle", "check", *(["send"] if passes else []), "send"]


# --------------------------------------------------------------------------- 9: the delay


_LRB_SLOW_PING_S: Final = 0.16  # one ping of eight; the others take about a millisecond


def test_relay_delay_is_the_slowest_ping_and_refuses_an_absent_adapter(
    rig: rtb.RelayRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    facade, ref = _lrb_facade(rig), _lrb_ref(rig)
    pings, ping = [0], rig.host._ping

    def third_is_slow() -> dict[str, Any]:
        pings[0] += 1
        if pings[0] == 3:
            time.sleep(_LRB_SLOW_PING_S)  # inside the timed round trip
        return ping()

    monkeypatch.setattr(rig.host, "_ping", third_is_slow)
    delay = facade.relay_delay(ref)
    assert set(delay) == {"slowest_ms"} and type(delay["slowest_ms"]) is int
    assert delay["slowest_ms"] >= _LRB_SLOW_PING_S * 1000  # the slow one, not the best or 0
    monkeypatch.setattr(rig.host, "_ping", ping)
    refused = _lrb_refused(lambda: facade.relay_delay(_LRB_ABSENT))
    assert (refused.reason, refused.words) == ("not_here", _LRB_GONE)
    _lrb_kill(rig)
    with pytest.raises(RemoteHostError):
        facade.relay_delay(ref)


# --------------------------------------------------------------------------- 10: the keepalive


def test_a_held_handle_keeps_the_offset_fresh_and_stops_at_close(
    rig: rtb.RelayRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(routed_bus, "KEEPALIVE_S", 0.2)
    calls: list[float] = []
    clock = rig.host.mono_clock

    def counted() -> dict[str, float]:
        calls.append(time.monotonic())
        return clock()

    monkeypatch.setattr(rig.host, "mono_clock", counted)
    handle = _lrb_open(rig)
    try:
        time.sleep(1.0)
    finally:
        handle.close()
    assert len(calls) >= 4
    after = len(calls)
    time.sleep(0.5)
    assert len(calls) == after


def test_a_failing_keepalive_ping_ends_the_thread_with_one_fixed_record(
    rig: rtb.RelayRig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(routed_bus, "KEEPALIVE_S", 0.1)
    calls: list[float] = []

    def failing() -> dict[str, float]:
        calls.append(time.monotonic())
        raise RemoteHostError("timeout")

    def mine() -> list[logging.LogRecord]:
        return [r for r in caplog.records if r.name == routed_bus.__name__]

    monkeypatch.setattr(rig.host, "mono_clock", failing)
    handle = _lrb_open(rig)
    try:
        _lrb_until(mine, "the keepalive never logged")
        time.sleep(0.5)
        assert len(calls) == 1 and len(mine()) == 1
        assert mine()[0].getMessage() == "routed bus keepalive ended: a clock ping failed"
    finally:
        handle.close()


# --------------------------------------------------------------------------- 12: bus_hold


def test_the_not_here_sentence_is_the_new_one_and_a_local_unplug_says_it() -> None:
    assert bus_hold._NOT_HERE == _LRB_GONE
    refused = _lrb_refused(
        lambda: bus_hold.open_bus(
            _LRB_ABSENT,
            _LRB_DRIVER,
            {},
            project_id=_LRB_PROJECT,
            user_id=_LRB_USER,
            list_devices=list,
        )
    )
    assert (refused.reason, refused.words) == ("not_here", _LRB_GONE)
