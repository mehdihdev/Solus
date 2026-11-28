"""The routed facade's steps (SOLUSDEV-330 P12, review round 2, ruling K10(d) and (e)).

(d) Steps are serialized per `RoutedHandle`: a guided status poll on one thread cannot open its
read step inside a press's change step on another (which turned the stray guard off for the
press's change frames, and let the poll's collision verdict wipe the bytes the press counted).

(e) A write the driver itself would refuse as a collision (two motors at its ID) reads the
driver's words behind a robot computer too, not R6: the probe the change step's guard stopped
is asked again as a read step. A real stray from another program still reads R6. The relay
cases run the real relay code over the stand-in ssh (`relay_test_build.RelayRig`).
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final, cast
from uuid import UUID

import pytest
import relay_test_build as rtb  # by module: `rtb.test_agent` must not be collected as a test
from livebench.hardware.bus_checks import _COLLIDED
from livebench.hardware.bus_ops import BusRefused, CalibrationValues
from livebench.hardware.channel import Frame
from livebench.hardware.detection import enumerate_devices
from livebench.stream.routed_bus import GuardedChannel, RoutedHandle, RoutedLocal
from servo_bus_sim import SimServo
from solus_api.hardware.config import TransportKind

from livebench import local

_LRS_WAIT_S: Final = 3.0
_LRS_R6: Final = (
    "Another program is talking on this bus on the robot computer: stop it there first."
)
_LRS_SHARED: Final = "Several motors answer at this ID."
_LRS_FOREIGN: Final = b"\xff\xff\x09\x04\x02\x38\x02\xb6"  # a read of an absent id: no answer
_LRS_CALIBRATION: Final = CalibrationValues(
    homing_offset=0, range_min=100, range_max=4000, full_turn=4096
)


def _lrs_until(done: Callable[[], object], what: str) -> None:
    end = time.monotonic() + _LRS_WAIT_S
    while not done():
        assert time.monotonic() < end, what
        time.sleep(0.005)


# --------------------------------------------------------------------------- (d) one step at a time


class _LrsHost:
    """A host whose input resets threw away `owed` bytes; it writes down who folded them."""

    def __init__(self) -> None:
        self.owed, self.callers = 0, list[str]()

    def discarded(self, _path: str) -> int:
        self.callers.append(threading.current_thread().name)
        owed, self.owed = self.owed, 0
        return owed

    def settle(self) -> None:
        return None

    def mono_clock(self) -> dict[str, float]:
        return {"slowest_ms": 1.0}


class _LrsInner:
    kind = TransportKind.USB_SERIAL
    identity = SimpleNamespace(last_seen_path="lrs1")

    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def recv(self, _max: int = 4096) -> Frame | None:
        return None

    def send(self, frame: Frame) -> None:
        self.sent.append(frame.payload)

    def flush_input(self) -> None:
        return None

    def close(self) -> None:
        return None


class _LrsLogged(GuardedChannel):
    """The guard, writing down each step's open and close with its thread's name."""

    def __init__(self, inner: Any, host: Any) -> None:
        super().__init__(inner, host)
        self.log: list[str] = []

    @contextlib.contextmanager
    def step(self, kind: Any) -> Iterator[int]:
        who = threading.current_thread().name
        self.log.append(f"open {who}")
        try:
            with super().step(kind) as before:
                yield before
        finally:
            self.log.append(f"close {who}")


class _LrsHeld:
    """`bus_hold`'s shape (one lock around each call). Its write sends a read, waits for the
    test, then its change frame; its check finds two motors at ID 2 and one elsewhere."""

    device_ref = "usb:LRS1"

    def __init__(self, channel: GuardedChannel) -> None:
        self._channel, self._lock = channel, threading.Lock()
        self.first_sent, self.go = threading.Event(), threading.Event()

    def write(self, _servo_id: int | None, _field: str, _value: int) -> object:
        with self._lock:
            self._channel.send(Frame(b"read"))
            self.first_sent.set()
            assert self.go.wait(_LRS_WAIT_S), "the test never let the write go on"
            try:
                self._channel.send(Frame(b"CHANGE"))
            except OSError:  # the plugins' answer to a refused send before any change frame
                raise BusRefused("not_here", "The adapter stopped answering.") from None
            return {"ok": True}

    def check(self, _name: str, params: dict[str, object]) -> object:
        with self._lock:
            shared = params.get("ids") == [2]
            return {"ok": not shared, "line": _COLLIDED if shared else "One motor answers."}

    def close(self) -> None:
        return None


class _LrsSeenLock:
    """The handle's step lock, writing down each thread that asks for it."""

    def __init__(self, inner: Any, seen: list[str]) -> None:
        self._inner, self._seen = inner, seen

    def __enter__(self) -> object:
        self._seen.append(threading.current_thread().name)
        return self._inner.__enter__()

    def __exit__(self, *exc: object) -> object:
        return self._inner.__exit__(*exc)


def test_a_poll_waits_for_a_press_and_never_turns_its_stray_guard_off() -> None:
    host, inner = _LrsHost(), _LrsInner()
    channel = _LrsLogged(inner, host)
    held = _LrsHeld(channel)
    handle = RoutedHandle(cast("Any", held), cast("Any", host), channel)
    seen: list[str] = []
    inner_lock = getattr(handle, "_step_lock", threading.RLock())
    cast("Any", handle)._step_lock = _LrsSeenLock(inner_lock, seen)
    caught: dict[str, object] = {}

    def run(name: str, call: Callable[[], object]) -> None:
        try:
            caught[name] = call()
        except BusRefused as refused:
            caught[name] = refused

    press = threading.Thread(target=run, args=("a", lambda: handle.write(1, "id", 3)), name="a")
    poll = threading.Thread(
        target=run,
        args=("b", lambda: handle.check("exactly_one_responder", {"ids": [2]})),
        name="b",
    )
    press.start()
    try:
        assert held.first_sent.wait(_LRS_WAIT_S), "the press never sent its first frame"
        poll.start()
        _lrs_until(lambda: "b" in host.callers or "b" in seen, "the poll never asked for a step")
        host.owed = 3  # a reset threw away another program's bytes before the change frame
    finally:
        held.go.set()
        press.join(_LRS_WAIT_S)
        if poll.is_alive() or poll.ident is not None:
            poll.join(_LRS_WAIT_S)
        handle.close()
    assert not press.is_alive() and not poll.is_alive()
    refused = caught["a"]
    assert isinstance(refused, BusRefused) and (refused.reason, refused.words) == (
        "precondition",
        _LRS_R6,
    )
    assert b"CHANGE" not in inner.sent  # the change frame never left
    assert channel.stray == 3  # the poll's collision verdict did not wipe the press's bytes
    last_a = max(i for i, line in enumerate(channel.log) if line.endswith(" a"))
    assert channel.log.index("open b") > last_a  # the poll's step opened after the press's


# --------------------------------------------------------------------------- (e) a shared ID


@pytest.fixture(name="lrs_rig")
def _lrs_rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., rtb.RelayRig]:
    def make(*servos: SimServo) -> rtb.RelayRig:
        return rtb.RelayRig(tmp_path, monkeypatch, list(servos))

    return make


def _lrs_open(rig: rtb.RelayRig) -> RoutedHandle:
    ref = next(d.device_ref for d in enumerate_devices(list_devices=rig.host.list_devices))
    assert ref is not None
    return RoutedLocal(local, rig.host).open_bus(
        ref, "feetech-sts", {"baud": 1_000_000}, project_id=UUID(int=7), user_id=UUID(int=8)
    )


def _lrs_writes(rig: rtb.RelayRig) -> list[bytes]:
    return [f for f in rig.pty.frames("in") if f[4] == 0x03]


_LRS_CHANGES: Final[dict[str, Callable[[RoutedHandle], object]]] = {
    "torque_off": lambda handle: handle.write(1, "torque_enable", 0),
    "apply_calibration": lambda handle: handle.apply_calibration(1, _LRS_CALIBRATION),
}


@pytest.mark.parametrize("change", list(_LRS_CHANGES))
def test_a_write_to_an_id_two_motors_share_reads_the_drivers_words_never_r6(
    lrs_rig: Callable[..., rtb.RelayRig], change: str
) -> None:
    with lrs_rig(SimServo(1), SimServo(1)) as rig:
        handle = _lrs_open(rig)
        try:
            with pytest.raises(BusRefused) as refused:
                _LRS_CHANGES[change](handle)
            assert handle.channel.stray == 0 and not handle.strayed()
        finally:
            handle.close()
        assert (refused.value.reason, refused.value.words) == ("collision", _LRS_SHARED)
        assert "Another program" not in refused.value.words
        assert _lrs_writes(rig) == []  # nothing was written


def test_a_real_stray_before_a_write_on_one_motor_still_reads_r6(
    lrs_rig: Callable[..., rtb.RelayRig],
) -> None:
    with lrs_rig(SimServo(1)) as rig:
        handle = _lrs_open(rig)
        try:
            rig.pty.foreign(rig.pty.now(), _LRS_FOREIGN)
            with pytest.raises(BusRefused) as refused:
                handle.write(1, "torque_enable", 0)
        finally:
            handle.close()
        assert (refused.value.reason, refused.value.words) == ("precondition", _LRS_R6)
        assert _lrs_writes(rig) == []
