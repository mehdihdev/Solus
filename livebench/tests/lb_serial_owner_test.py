"""SOLUSDEV-326 serial owner: one holder per serial device in the API process.

Busy used to look like silence, and every open reset the board. A second claim is now a typed
`DeviceBusyError` naming the holder only to the member it works for, in its own project (generic
to a teammate, across projects, and for a claim with no project or no member); an interrogation
listens on its own member's session port through a listen-only copy that never steals the
session's bytes; and every port the owner opens has HUPCL cleared, so closing it no longer drops
DTR and the next open does not restart an auto-reset board.
Ports here are pyserial `loop://` or fakes — never a device.
"""

from __future__ import annotations

import errno
import os
import termios
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
import serial
from livebench.hardware.serial_owner import (
    LISTEN_BUFFER_BYTES,
    Claimant,
    HeldPort,
    PortListener,
    SerialOwner,
    _plugged_seconds,
    claiming,
    current_claimant,
)
from solus_api.livebench.sessions import DeviceBusyError

REF = "usb:5B42134331"
SESSION = Claimant("session", "project-a", "alice")
INTERROGATION = Claimant("interrogation", "project-a", "alice")
UPLOAD = Claimant("upload", "project-a", "alice")


def _loop(timeout: float = 0.05) -> serial.Serial:
    return serial.serial_for_url("loop://", 115200, timeout=timeout)


def _never() -> serial.Serial:
    raise AssertionError("the port must not be opened again")


def _busy(call: Callable[[], object]) -> DeviceBusyError:
    with pytest.raises(DeviceBusyError) as raised:
        call()
    return raised.value


def test_one_holder_per_device_and_a_second_claim_names_the_holder() -> None:
    owner = SerialOwner()
    held = owner.hold(REF, SESSION, _loop)
    assert isinstance(held, HeldPort)

    again = _busy(lambda: owner.hold(REF, SESSION, _never))
    assert (again.device_ref, again.holder) == (REF, "session")
    assert "busy" in str(again) and REF in str(again)
    assert _busy(lambda: owner.claim(REF, UPLOAD, _never)).holder == "session"
    other = owner.hold("usb:OTHER", SESSION, _loop)  # another device is its own holder

    held.close()
    owner.hold(REF, SESSION, _loop).close()  # released on close: the next claim opens
    other.close()


def test_a_holder_of_another_project_is_only_ever_busy() -> None:
    owner = SerialOwner()
    held = owner.hold(REF, SESSION, _loop)
    elsewhere = Claimant("session", "project-b", "alice")  # the same member, another project
    assert _busy(lambda: owner.hold(REF, elsewhere, _never)).holder is None
    stranger = Claimant("interrogation", "project-b", "alice")
    assert _busy(lambda: owner.claim(REF, stranger, _never)).holder is None
    unscoped = Claimant("interrogation")
    assert _busy(lambda: owner.claim(REF, unscoped, _never)).holder is None
    held.close()


def test_a_teammates_holder_is_only_ever_busy_and_never_listened_to() -> None:
    """Two members of one project are strangers to the owner: a teammate's session may be on
    hardware kept out of the graph and hidden from this member (docs/api/hardware.md §1a), so it
    is never named to them and they never listen to it. A claim with a project but no member is
    nobody's, like one with no project."""
    owner = SerialOwner()
    held = owner.hold(REF, SESSION, _loop)  # alice's session
    busy = _busy(lambda: owner.hold(REF, Claimant("session", "project-a", "bob"), _never))
    assert busy.holder is None and str(busy) == f"{REF} is busy: something else has it open."
    bob_listens = Claimant("interrogation", "project-a", "bob")
    assert _busy(lambda: owner.claim(REF, bob_listens, _never)).holder is None  # no listener
    memberless = Claimant("interrogation", "project-a")
    assert _busy(lambda: owner.claim(REF, memberless, _never)).holder is None
    held.close()
    with owner.holding(REF, Claimant("upload", "project-a", "bob")):  # nor the other way round
        assert _busy(lambda: owner.hold(REF, SESSION, _never)).holder is None
    with owner.holding(REF, Claimant("upload", "project-a")):
        assert _busy(lambda: owner.hold(REF, SESSION, _never)).holder is None


def test_an_interrogation_listens_on_its_own_members_session_port() -> None:
    owner = SerialOwner()
    held = owner.hold(REF, SESSION, _loop)
    listener = owner.claim(REF, INTERROGATION, _never, timeout_s=0.05)
    assert isinstance(listener, PortListener)

    held.write(b"1.0,2.0\n")
    assert held.read(64) == b"1.0,2.0\n"  # the session still reads every byte
    assert listener.read(64) == b"1.0,2.0\n"  # and the listener hears a copy
    held.write(b'{"a": 1}\n')
    assert held.readline() == b'{"a": 1}\n'  # a line reader's bytes are copied too
    assert listener.read(64) == b'{"a": 1}\n'

    with pytest.raises(PermissionError):
        listener.write(b"\xff\xff\x01")  # a listener never writes onto the session's bus
    listener.baudrate = 9600
    assert listener.baudrate == held.baudrate == 115200  # nor re-rates its port

    held.write(b"stale\n")
    held.read(64)
    listener.reset_input_buffer()  # clears the listener's copy only
    assert listener.read(64) == b""

    listener.close()
    assert _busy(lambda: owner.hold(REF, SESSION, _never)).holder == "session"
    held.write(b"after\n")
    assert held.read(64) == b"after\n"
    held.close()


def test_only_a_session_is_listened_to() -> None:
    owner = SerialOwner()
    probing = owner.hold(REF, INTERROGATION, _loop)
    assert _busy(lambda: owner.claim(REF, INTERROGATION, _never)).holder == "interrogation"
    probing.close()
    with owner.holding(REF, UPLOAD):
        assert _busy(lambda: owner.claim(REF, INTERROGATION, _never)).holder == "upload"


def test_a_listener_hears_the_end_when_the_session_closes() -> None:
    owner = SerialOwner()
    held = owner.hold(REF, SESSION, _loop)
    listener = owner.claim(REF, INTERROGATION, _never, timeout_s=5.0)
    held.close()
    started = time.monotonic()
    assert listener.read(64) == b""
    assert time.monotonic() - started < 1.0  # an ended listener never waits out its timeout


class _ChunkPort:
    """A raw port that returns a fixed chunk on every read."""

    baudrate = 115200

    def __init__(self, chunk: bytes) -> None:
        self.chunk = chunk

    def read(self, size: int = 1, /) -> bytes:
        return self.chunk

    def readline(self, size: int | None = -1, /) -> bytes:
        return self.chunk

    def write(self, data: bytes, /) -> int | None:
        return len(data)

    def reset_input_buffer(self) -> None: ...

    def close(self) -> None: ...


def test_a_listeners_copy_is_bounded_and_keeps_the_newest_bytes() -> None:
    owner = SerialOwner()
    held = owner.hold(REF, SESSION, lambda: _ChunkPort(b"a" * 40_000 + b"z"))
    listener = owner.claim(REF, INTERROGATION, _never, timeout_s=0.05)
    held.read(1)
    held.read(1)
    copy = listener.read(10**6)
    assert len(copy) == LISTEN_BUFFER_BYTES and copy.endswith(b"z")
    held.close()


@pytest.mark.parametrize(
    "error",
    [
        serial.SerialException(errno.EAGAIN, "Could not exclusively lock port"),
        OSError(errno.EBUSY, "Device or resource busy"),
    ],
)
def test_another_program_holding_the_port_is_busy_and_releases_the_claim(
    error: OSError,
) -> None:
    owner = SerialOwner()

    def taken() -> serial.Serial:
        raise error

    busy = _busy(lambda: owner.hold(REF, SESSION, taken))
    assert busy.holder is None and busy.__cause__ is error
    owner.hold(REF, SESSION, _loop).close()  # the failed open held nothing


def test_a_busy_port_with_a_known_path_names_the_program_holding_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    def fake_lookup(path: str) -> str:
        seen.append(path)
        return "CoolTerm"

    monkeypatch.setattr("livebench.hardware.serial_owner.holding_program", fake_lookup)

    def taken() -> serial.Serial:
        raise OSError(errno.EBUSY, "busy")

    named = _busy(lambda: SerialOwner().hold(REF, SESSION, taken, path="/dev/ttyFAKE"))
    assert seen == ["/dev/ttyFAKE"] and named.program == "CoolTerm"
    assert _busy(lambda: SerialOwner().hold(REF, SESSION, taken)).program is None


def test_an_open_that_fails_otherwise_propagates_and_releases_the_claim() -> None:
    owner = SerialOwner()

    def absent() -> serial.Serial:
        raise serial.SerialException(errno.ENOENT, "could not open port")

    with pytest.raises(serial.SerialException):
        owner.hold(REF, SESSION, absent)
    owner.hold(REF, SESSION, _loop).close()


def test_an_upload_holds_the_device_with_no_port_of_ours() -> None:
    owner = SerialOwner()
    with owner.holding(REF, UPLOAD):
        assert _busy(lambda: owner.hold(REF, SESSION, _never)).holder == "upload"
    owner.hold(REF, SESSION, _loop).close()
    held = owner.hold(REF, SESSION, _loop)
    with pytest.raises(DeviceBusyError) as refused, owner.holding(REF, UPLOAD):
        pass
    assert refused.value.holder == "session"
    held.close()


def test_unscoped_claimants_never_name_each_other() -> None:
    """A claim with no project (a propose, today) works for nobody's project: it is never told
    what holds the device, and what it holds is never named, not even to another unscoped claim."""
    owner = SerialOwner()
    with owner.holding(REF, Claimant("upload")):
        assert _busy(lambda: owner.claim(REF, Claimant("interrogation"), _never)).holder is None
        assert _busy(lambda: owner.hold(REF, SESSION, _never)).holder is None
    probing = owner.hold(REF, Claimant("interrogation"), _loop)
    assert _busy(lambda: owner.claim(REF, Claimant("interrogation"), _never)).holder is None
    with pytest.raises(DeviceBusyError) as refused, owner.holding(REF, Claimant("upload")):
        pass
    assert refused.value.holder is None
    probing.close()


class _TtyPort(_ChunkPort):
    """A raw port over a pseudo-terminal's fd: real termios, no device."""

    def __init__(self, fd: int) -> None:
        super().__init__(b"")
        self.fd = fd

    def fileno(self) -> int:
        return self.fd


def test_every_port_the_owner_opens_has_hupcl_cleared() -> None:
    master, slave = os.openpty()
    try:
        attrs = termios.tcgetattr(slave)
        attrs[2] |= termios.HUPCL
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        held = SerialOwner().hold(REF, SESSION, lambda: _TtyPort(slave))
        assert not termios.tcgetattr(slave)[2] & termios.HUPCL  # closing keeps DTR asserted
        held.close()
    finally:
        os.close(master)
        os.close(slave)


def test_a_claim_lasts_for_its_block_and_stays_on_its_thread() -> None:
    """The claimant rides a context variable, never the open parameters a config could carry."""
    seen: list[Claimant] = []
    with claiming(INTERROGATION):
        assert current_claimant() == INTERROGATION
        other = threading.Thread(target=lambda: seen.append(current_claimant()))
        other.start()
        other.join()
    assert current_claimant() == Claimant() and seen == [Claimant()]


def test_concurrent_claims_admit_exactly_one_holder() -> None:
    owner = SerialOwner()
    start = threading.Barrier(8)
    won: list[HeldPort] = []
    refused: list[DeviceBusyError] = []

    def slow() -> serial.Serial:
        time.sleep(0.05)
        return _loop()

    def claim() -> None:
        start.wait()
        try:
            won.append(owner.hold(REF, SESSION, slow))
        except DeviceBusyError as exc:
            refused.append(exc)

    threads = [threading.Thread(target=claim) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(won) == 1 and len(refused) == 7
    won[0].close()


# ------------------------------------------------- would opening restart a running board?
# An inspection is free unless its open would restart a running auto-reset board (SOLUSDEV-326
# P2-T4): the owner's own port and a held device open nothing; a node the owner already opened
# keeps DTR asserted; a USB device connected moments ago is a board that just powered up.


def _pty() -> tuple[int, int, str]:
    master, slave = os.openpty()
    return master, slave, os.ttyname(slave)


def _plugged(seconds: float | None) -> Callable[[str], float | None]:
    """The node's USB device connected `seconds` ago (None: not USB, or unreadable)."""
    return lambda path: seconds


def test_a_board_connected_long_ago_restarts_even_when_its_node_just_changed() -> None:
    """A chmod (udev) makes the node's change time new; the USB connect time is not fooled."""
    master, slave, path = _pty()  # the pty's node is under a second old
    try:
        assert SerialOwner(plugged_s=_plugged(3600)).opening_restarts(REF, path) is True
    finally:
        os.close(master)
        os.close(slave)


def test_opening_a_board_just_plugged_in_restarts_nothing_running() -> None:
    master, slave, path = _pty()
    try:
        assert SerialOwner(plugged_s=_plugged(5)).opening_restarts(REF, path) is False
    finally:
        os.close(master)
        os.close(slave)


def test_a_node_whose_connect_time_is_unknown_may_restart() -> None:
    """Not a USB device, or sysfs unreadable: nothing says it just powered up, so it is carded."""
    master, slave, path = _pty()
    try:
        assert SerialOwner(plugged_s=_plugged(None)).opening_restarts(REF, path) is True
        assert SerialOwner().opening_restarts(REF, path) is True  # a pty has no USB device
    finally:
        os.close(master)
        os.close(slave)


@pytest.mark.parametrize("age", [5, 3600, None])
def test_a_node_the_owner_opened_keeps_dtr_and_reopens_without_a_restart(
    age: float | None,
) -> None:
    master, slave, path = _pty()
    try:
        owner = SerialOwner(plugged_s=_plugged(age))
        owner.hold(REF, SESSION, lambda: _TtyPort(slave)).close()
        assert owner.opening_restarts(REF, path) is False
    finally:
        os.close(master)
        os.close(slave)


def test_a_replugged_board_is_a_new_node_and_restarts_again() -> None:
    first_master, first_slave, first = _pty()
    master, slave, path = _pty()  # the same device ref, now behind another node
    try:
        owner = SerialOwner(plugged_s=_plugged(3600))
        owner.hold(REF, SESSION, lambda: _TtyPort(first_slave)).close()
        assert owner.opening_restarts(REF, path) is True
        assert owner.opening_restarts(REF, first) is False
    finally:
        for fd in (first_master, first_slave, master, slave):
            os.close(fd)


def test_a_held_device_is_never_opened_again_so_nothing_restarts() -> None:
    """Its own member's session is listened to; anyone else's holder makes the claim busy."""
    master, slave, path = _pty()
    try:
        owner = SerialOwner(plugged_s=_plugged(3600))
        with owner.holding(REF, UPLOAD):
            assert owner.opening_restarts(REF, path) is False
        held = owner.hold(REF, SESSION, _loop)  # a loop:// port records no node
        assert owner.opening_restarts(REF, path) is False
        held.close()
        assert owner.opening_restarts(REF, path) is True
    finally:
        os.close(master)
        os.close(slave)


def test_a_device_whose_node_is_gone_opens_nothing() -> None:
    assert SerialOwner().opening_restarts(REF, "/nonexistent/solus-test-node") is False


# ------------------------------------------------------- when did the USB device connect?
# Read from a fake sysfs under tmp_path, shaped like the real one: the tty's `device` link points
# at its port under the USB interface (5-1.2.3:1.0), and the USB device above it (5-1.2.3) holds
# power/connected_duration in milliseconds. Nothing here reads the machine's /sys or any device.

_USB_DEVICE = "devices/usb5/5-1/5-1.2/5-1.2.3"


def _sysfs(root: Path, *, holder: str = _USB_DEVICE, value: bytes | None = b"5000\n") -> Path:
    """A fake /sys/class/tty with ttyUSB0 on `_USB_DEVICE`'s interface; `holder` has `value`."""
    port = root / _USB_DEVICE / "5-1.2.3:1.0" / "ttyUSB0"
    port.mkdir(parents=True)
    tty = root / "class" / "tty" / "ttyUSB0"
    tty.mkdir(parents=True)
    (tty / "device").symlink_to(port)
    if value is not None:
        (root / holder / "power").mkdir(parents=True, exist_ok=True)
        (root / holder / "power" / "connected_duration").write_bytes(value)
    return root / "class" / "tty"


def test_the_connect_time_is_read_from_the_usb_device_above_the_ttys_interface(
    tmp_path: Path,
) -> None:
    assert _plugged_seconds("/dev/ttyUSB0", _sysfs(tmp_path)) == 5.0


def test_a_by_id_link_resolves_to_its_tty(tmp_path: Path) -> None:
    node = tmp_path / "dev" / "ttyUSB0"
    link = tmp_path / "dev" / "serial" / "by-id" / "usb-1a86_USB_Serial-if00-port0"
    link.parent.mkdir(parents=True)
    node.touch()  # a plain file standing in for the node: only its name is used
    link.symlink_to(node)
    assert _plugged_seconds(str(link), _sysfs(tmp_path, value=b"54000\n")) == 54.0


def test_the_walk_up_from_the_tty_stops_after_four_parents(tmp_path: Path) -> None:
    """ttyUSB0 → 5-1.2.3:1.0 → 5-1.2.3 → 5-1.2 → 5-1 is as far as it looks; usb5 is a fifth."""
    assert _plugged_seconds("/dev/ttyUSB0", _sysfs(tmp_path / "a", holder="devices/usb5/5-1")) == 5
    assert _plugged_seconds("/dev/ttyUSB0", _sysfs(tmp_path / "b", holder="devices/usb5")) is None


@pytest.mark.parametrize(
    "value",
    [None, b"", b"soon\n", b"-5000\n", b"1.5\n", b"9" * 33, b"\xff\xfe\n"],
    ids=["missing", "empty", "words", "negative", "fraction", "oversized", "not-text"],
)
def test_a_connect_time_that_cannot_be_read_is_unknown(tmp_path: Path, value: bytes | None) -> None:
    assert _plugged_seconds("/dev/ttyUSB0", _sysfs(tmp_path, value=value)) is None


def test_a_connect_time_that_is_not_a_regular_file_is_never_read(tmp_path: Path) -> None:
    sys_tty = _sysfs(tmp_path, value=None)
    power = tmp_path / _USB_DEVICE / "power"
    power.mkdir()
    (tmp_path / "elsewhere").write_bytes(b"1000\n")
    (power / "connected_duration").symlink_to(tmp_path / "elsewhere")
    assert _plugged_seconds("/dev/ttyUSB0", sys_tty) is None


def test_a_node_that_is_not_a_usb_tty_has_no_connect_time(tmp_path: Path) -> None:
    assert _plugged_seconds("/dev/ttyS0", _sysfs(tmp_path)) is None  # no such tty in sysfs
    assert _plugged_seconds("/nonexistent/solus-test-node", _sysfs(tmp_path / "b")) is None


# ------------------------------------------------- a failed hold leaves nothing held


class _BrokenPort(_ChunkPort):
    """A port that opens and then cannot be set up: its fileno is not a descriptor."""

    closed = False

    def fileno(self) -> str:
        return "not a descriptor"

    def close(self) -> None:
        self.closed = True


def test_a_hold_that_fails_after_its_port_opened_closes_it_and_frees_the_device() -> None:
    master, slave, path = _pty()
    try:
        owner, broken = SerialOwner(plugged_s=_plugged(3600)), _BrokenPort(b"")
        with pytest.raises(TypeError):
            owner.hold(REF, SESSION, lambda: broken)
        assert broken.closed
        assert owner.opening_restarts(REF, path) is True  # not held, and no node recorded quiet

        owner.hold(REF, SESSION, _loop).close()  # the device is free: no stale holder
    finally:
        os.close(master)
        os.close(slave)


def test_a_failed_holds_port_that_will_not_close_still_frees_the_device() -> None:
    class Stuck(_BrokenPort):
        def close(self) -> None:
            raise OSError(errno.EIO, "gone")

    owner = SerialOwner()
    with pytest.raises(TypeError):  # the first error, never the close's
        owner.hold(REF, SESSION, lambda: Stuck(b""))
    owner.hold(REF, SESSION, _loop).close()


# ------------------------------------------------- a pause for an upload or a chip read
# The fork's own tool opens the port (P5-T9). A member's own session is paused in place: its port
# is closed under an I/O lock, its reads go quiet, and resume reopens it with no reconnect.

CHIP_READ = Claimant("chip_read", "project-a", "alice")


class _Opener:
    """Opens a fresh fake port per call (`fds`: over these pty fds, in order) and keeps each."""

    def __init__(self, *fds: int) -> None:
        self.fds = fds
        self.ports: list[_ClosablePort] = []

    def __call__(self) -> _ClosablePort:
        fd = self.fds[len(self.ports)] if self.fds else None
        self.ports.append(_ClosablePort(fd))
        return self.ports[-1]


class _ClosablePort(_ChunkPort):
    def __init__(self, fd: int | None = None) -> None:
        super().__init__(b"x")
        self.closed = False
        if fd is not None:
            self.fileno = lambda: fd

    def close(self) -> None:
        self.closed = True


def test_pausing_a_free_device_reserves_it_until_resumed() -> None:
    owner = SerialOwner()
    resume = owner.pause(REF, CHIP_READ)
    assert _busy(lambda: owner.hold(REF, SESSION, _never)).holder == "chip_read"
    assert _busy(lambda: owner.claim(REF, INTERROGATION, _never)).holder == "chip_read"
    bob = Claimant("session", "project-a", "bob")
    assert _busy(lambda: owner.hold(REF, bob, _never)).holder is None
    resume()
    held = owner.hold(REF, SESSION, _loop)
    resume()  # a second resume is a no-op: it never releases the next holder
    assert _busy(lambda: owner.hold(REF, SESSION, _never)).holder == "session"
    held.close()


def test_a_members_own_session_is_paused_in_place_and_resumed_without_a_reconnect() -> None:
    first = _pty()
    try:
        # The reopen lands on the node the session held: any other node is refused (below).
        owner, opener = SerialOwner(plugged_s=_plugged(3600)), _Opener(first[1], first[1])
        held = owner.hold(REF, SESSION, opener)
        assert held.read(8) == b"x"

        resume = owner.pause(REF, UPLOAD)
        assert opener.ports[0].closed
        started = time.monotonic()
        assert held.read(8) == b"" and held.readline() == b""
        assert 0.15 < time.monotonic() - started < 0.4  # each waits 0.1 s: a reader never spins
        with pytest.raises(OSError) as refused:
            held.write(b"\xff")
        assert refused.value.errno == errno.EBUSY
        held.reset_input_buffer()  # nothing to clear, and never an error
        # A paused port refuses every claimant, its own member's listener included.
        assert _busy(lambda: owner.claim(REF, INTERROGATION, _never)).holder == "upload"
        assert _busy(lambda: owner.pause(REF, CHIP_READ)).holder == "upload"
        assert (
            _busy(lambda: owner.pause(REF, Claimant("upload", "project-a", "bob"))).holder is None
        )

        attrs = termios.tcgetattr(first[1])
        attrs[2] |= termios.HUPCL
        termios.tcsetattr(first[1], termios.TCSANOW, attrs)
        os.fchmod(first[1], 0o600)  # renews the change time: the same node all the same
        resume()
        assert len(opener.ports) == 2 and held.paused_by is None
        assert not termios.tcgetattr(first[1])[2] & termios.HUPCL
        assert held.read(8) == b"x" and held.write(b"ok") == 2  # bytes flow again
        assert isinstance(owner.claim(REF, INTERROGATION, _never), PortListener)
        resume()
        assert len(opener.ports) == 2  # twice is a no-op
        held.close()
        assert owner.opening_restarts(REF, first[2]) is False  # the reopened node is the quiet one
    finally:
        os.close(first[0])
        os.close(first[1])


class _PathPort(_ClosablePort):
    """A fake port over a pty fd that names the path it was opened at, as pyserial's does."""

    def __init__(self, fd: int, port: str) -> None:
        super().__init__(fd)
        self.port = port


def _assert_dead_and_unvouched(owner: SerialOwner, held: HeldPort, other_path: str) -> None:
    """The session's port is a dead one, nothing vouches for DTR at `other_path`, and the
    session's close frees the device for a fresh hold (its reconnect re-resolves the binding)."""
    with pytest.raises(OSError) as gone:
        held.read(1)
    assert gone.value.errno == errno.ENODEV
    held.close()
    assert owner.opening_restarts(REF, other_path) is True  # no quiet node: the open is carded
    owner.hold(REF, SESSION, _loop).close()


def test_a_resume_never_opens_a_path_that_now_leads_to_another_board(tmp_path: Path) -> None:
    """A bridge with no serial number is opened at a by-id alias udev points at whichever
    identical adapter was plugged in last: after a pause the alias may lead to another board."""
    board_a, board_b = _pty(), _pty()
    alias = tmp_path / "usb-bridge-if00-port0"
    alias.symlink_to(board_a[2])
    opened: list[str] = []

    def open_alias() -> _PathPort:
        opened.append(os.path.realpath(alias))
        return _PathPort(board_a[1] if opened[-1] == board_a[2] else board_b[1], str(alias))

    try:
        owner = SerialOwner(plugged_s=_plugged(3600))
        held = owner.hold(REF, SESSION, open_alias)
        resume = owner.pause(REF, UPLOAD)
        alias.unlink()
        alias.symlink_to(board_b[2])  # the other adapter was plugged in during the pause
        resume()
        assert opened == [board_a[2]]  # board B is never opened: its DTR is never raised
        _assert_dead_and_unvouched(owner, held, board_b[2])
    finally:
        for master, slave, _path in (board_a, board_b):
            os.close(master)
            os.close(slave)


def test_a_resume_never_opens_a_path_that_is_gone(tmp_path: Path) -> None:
    board = _pty()
    alias = tmp_path / "usb-bridge-if00-port0"
    alias.symlink_to(board[2])
    ports: list[_PathPort] = []

    def open_alias() -> _PathPort:
        ports.append(_PathPort(board[1], str(alias)))
        return ports[-1]

    try:
        owner = SerialOwner(plugged_s=_plugged(3600))
        held = owner.hold(REF, SESSION, open_alias)
        resume = owner.pause(REF, UPLOAD)
        alias.unlink()
        resume()
        assert len(ports) == 1
        _assert_dead_and_unvouched(owner, held, board[2])
    finally:
        os.close(board[0])
        os.close(board[1])


def test_a_reopen_that_lands_on_another_node_is_closed_and_left_dead() -> None:
    """The path is repointed between the check and the open: the node HUPCL was cleared on is
    compared again, the stranger's port is closed and nothing of it is recorded."""
    board_a, board_b = _pty(), _pty()
    try:
        owner, opener = SerialOwner(plugged_s=_plugged(3600)), _Opener(board_a[1], board_b[1])
        held = owner.hold(REF, SESSION, opener)
        owner.pause(REF, UPLOAD)()
        assert len(opener.ports) == 2 and opener.ports[1].closed
        _assert_dead_and_unvouched(owner, held, board_b[2])
    finally:
        for master, slave, _path in (board_a, board_b):
            os.close(master)
            os.close(slave)


def test_a_pause_waits_for_a_read_in_flight_before_it_closes_the_port() -> None:
    order: list[str] = []
    entered, release = threading.Event(), threading.Event()

    class Blocking(_ClosablePort):
        def read(self, size: int = 1, /) -> bytes:
            entered.set()
            release.wait(5)
            order.append("read returned")
            return b"x"

        def close(self) -> None:
            order.append("closed")

    owner = SerialOwner()
    held = owner.hold(REF, SESSION, Blocking)
    reader = threading.Thread(target=lambda: held.read(1))
    reader.start()
    assert entered.wait(5)
    pauser = threading.Thread(target=lambda: owner.pause(REF, UPLOAD))
    pauser.start()
    pauser.join(0.1)
    assert pauser.is_alive() and order == []  # the close never overlaps the read
    release.set()
    reader.join(5)
    pauser.join(5)
    assert order == ["read returned", "closed"]


def test_only_a_members_own_unpaused_session_is_paused() -> None:
    owner, opener = SerialOwner(), _Opener()
    held = owner.hold(REF, SESSION, opener)
    assert _busy(lambda: owner.pause(REF, Claimant("upload", "project-a", "bob"))).holder is None
    assert _busy(lambda: owner.pause(REF, Claimant("upload", "project-b", "alice"))).holder is None
    assert _busy(lambda: owner.pause(REF, Claimant("upload"))).holder is None
    assert not opener.ports[0].closed and held.read(1) == b"x"  # a refused pause touches nothing
    held.close()

    probing = owner.hold(REF, INTERROGATION, _loop)
    assert _busy(lambda: owner.pause(REF, UPLOAD)).holder == "interrogation"
    probing.close()
    with owner.holding(REF, UPLOAD):
        assert _busy(lambda: owner.pause(REF, CHIP_READ)).holder == "upload"


def test_a_pause_ends_the_sessions_listeners() -> None:
    owner = SerialOwner()
    held = owner.hold(REF, SESSION, _Opener())
    listener = owner.claim(REF, INTERROGATION, _never, timeout_s=5.0)
    resume = owner.pause(REF, CHIP_READ)
    started = time.monotonic()
    assert listener.read(64) == b""
    assert time.monotonic() - started < 1.0
    resume()
    held.close()


def test_a_reopen_that_fails_leaves_a_dead_port_the_session_closes_and_reconnects() -> None:
    opens: list[int] = []

    def once() -> _ClosablePort:
        opens.append(1)
        if len(opens) > 1:
            raise OSError(errno.ENOENT, "could not open port")
        return _ClosablePort()

    owner = SerialOwner()
    held = owner.hold(REF, SESSION, once)
    owner.pause(REF, UPLOAD)()  # resume never raises: the wrapper calls it in a finally
    for call in (lambda: held.read(1), held.readline, lambda: held.write(b"x")):
        with pytest.raises(OSError) as gone:
            call()
        assert gone.value.errno == errno.ENODEV
    assert _busy(lambda: owner.hold(REF, SESSION, _never)).holder == "session"  # until it closes
    held.close()
    owner.hold(REF, SESSION, _loop).close()


def test_a_session_that_closes_while_paused_leaves_the_device_reserved_for_the_pause() -> None:
    """A stopped (or write-failed) session must not free the port under the fork's tool."""
    owner, opener = SerialOwner(), _Opener()
    held = owner.hold(REF, SESSION, opener)
    resume = owner.pause(REF, UPLOAD)
    held.close()
    assert _busy(lambda: owner.hold(REF, SESSION, _never)).holder == "upload"
    resume()
    assert len(opener.ports) == 1  # a closed session's port is never reopened
    owner.hold(REF, SESSION, _loop).close()


def test_a_device_whose_chip_is_being_read_says_so() -> None:
    assert str(DeviceBusyError(REF, "chip_read")) == f"{REF} is busy: its chip is being read."
