"""SOLUSDEV-326 P5-T9 serial owner: what a pause must never do.

- A paused session's port has exactly one closer. A pause closing it and the session closing it
  (a driver whose write failed with EBUSY, or a stop) must never both be inside the raw port's
  close: pyserial's close is not thread-safe, and a second `os.close` of the same number can
  close a descriptor another thread has just opened.
- After a pause nothing vouches for DTR until the owner reopens the port itself: the fork's
  tool used the port in between and may have left DTR low, so the next open may restart the
  board and is carded.
Ports here are fakes over pseudo-terminals — never a device.
"""

from __future__ import annotations

import errno
import os
import threading
import time
from collections.abc import Callable, Iterator

import pytest
from livebench.hardware.serial_owner import Claimant, RawPort, SerialOwner

REF = "usb:5B42134331"
SESSION = Claimant("session", "project-a", "alice")
UPLOAD = Claimant("upload", "project-a", "alice")
CHIP_READ = Claimant("chip_read", "project-a", "alice")


class _SlowClosePort:
    """A raw port, over a pty fd when given one, whose close is slow: the window in which
    `os.close` has dropped the GIL and another closer runs."""

    baudrate = 115200

    def __init__(self, fd: int | None = None, close_s: float = 0.0) -> None:
        self.calls = self.inside = self.peak = 0
        self.entered = threading.Event()
        self._guard = threading.Lock()
        self._close_s = close_s
        if fd is not None:
            self.fileno = lambda: fd

    def read(self, size: int = 1, /) -> bytes:
        return b"x"

    def readline(self, size: int | None = -1, /) -> bytes:
        return b"x"

    def write(self, data: bytes, /) -> int | None:
        return len(data)

    def reset_input_buffer(self) -> None: ...

    def close(self) -> None:
        with self._guard:
            self.calls += 1
            self.inside += 1
            self.peak = max(self.peak, self.inside)
        self.entered.set()
        time.sleep(self._close_s)
        with self._guard:
            self.inside -= 1


@pytest.mark.parametrize("first", ["pause", "close"])
def test_a_pause_racing_the_sessions_close_closes_the_port_exactly_once(first: str) -> None:
    raw = _SlowClosePort(close_s=0.2)
    owner = SerialOwner()
    held = owner.hold(REF, SESSION, lambda: raw)
    resumes: list[Callable[[], None]] = []

    def pause() -> None:
        resumes.append(owner.pause(REF, UPLOAD))

    early, late = (pause, held.close) if first == "pause" else (held.close, pause)
    racing = threading.Thread(target=early)
    racing.start()
    assert raw.entered.wait(2)  # the first closer is inside the raw close
    late()
    racing.join(2)
    for resume in resumes:
        resume()

    assert (raw.calls, raw.peak) == (1, 1)
    owner.hold(REF, SESSION, _SlowClosePort).close()  # and the device is free again


def test_a_paused_port_keeps_its_rate_and_its_path() -> None:
    raw = _SlowClosePort()
    raw.port = "/dev/pts/none"  # type: ignore[attr-defined]
    owner = SerialOwner()
    held = owner.hold(REF, SESSION, lambda: raw)
    resume = owner.pause(REF, UPLOAD)
    assert (held.baudrate, held.port) == (115200, "/dev/pts/none")
    resume()
    held.close()


@pytest.fixture
def pty_node() -> Iterator[tuple[int, str]]:
    master, slave = os.openpty()
    try:
        yield slave, os.ttyname(slave)
    finally:
        os.close(master)
        os.close(slave)


def _hour_old_owner() -> SerialOwner:
    """An owner whose every board was plugged in an hour ago: running, never just powered up."""
    return SerialOwner(plugged_s=lambda path: 3600.0)


@pytest.mark.parametrize("pauser", [UPLOAD, CHIP_READ])
def test_a_pause_of_a_free_device_leaves_nothing_vouching_for_dtr(
    pty_node: tuple[int, str], pauser: Claimant
) -> None:
    slave, path = pty_node
    owner = _hour_old_owner()
    owner.hold(REF, SESSION, lambda: _SlowClosePort(slave)).close()
    assert owner.opening_restarts(REF, path) is False
    owner.pause(REF, pauser)()  # the fork's tool opened the port and may have left DTR low
    assert owner.opening_restarts(REF, path) is True


def test_a_presence_upload_leaves_nothing_vouching_for_dtr(pty_node: tuple[int, str]) -> None:
    slave, path = pty_node
    owner = _hour_old_owner()
    owner.hold(REF, SESSION, lambda: _SlowClosePort(slave)).close()
    with owner.holding(REF, UPLOAD):
        pass
    assert owner.opening_restarts(REF, path) is True


def test_a_session_closed_while_paused_leaves_nothing_vouching_for_dtr(
    pty_node: tuple[int, str],
) -> None:
    slave, path = pty_node
    owner = _hour_old_owner()
    held = owner.hold(REF, SESSION, lambda: _SlowClosePort(slave))
    resume = owner.pause(REF, UPLOAD)
    held.close()
    resume()
    assert owner.opening_restarts(REF, path) is True


def test_a_reopen_that_fails_leaves_nothing_vouching_for_dtr(pty_node: tuple[int, str]) -> None:
    slave, path = pty_node
    opened: list[RawPort] = []

    def once() -> RawPort:
        if opened:
            raise OSError(errno.ENOENT, "could not open port")
        opened.append(_SlowClosePort(slave))
        return opened[0]

    owner = _hour_old_owner()
    held = owner.hold(REF, SESSION, once)
    owner.pause(REF, UPLOAD)()
    held.close()
    assert owner.opening_restarts(REF, path) is True


def test_a_session_the_owner_reopened_itself_still_vouches_for_dtr(
    pty_node: tuple[int, str],
) -> None:
    slave, path = pty_node
    owner = _hour_old_owner()
    held = owner.hold(REF, SESSION, lambda: _SlowClosePort(slave))
    owner.pause(REF, UPLOAD)()
    held.close()
    assert owner.opening_restarts(REF, path) is False
