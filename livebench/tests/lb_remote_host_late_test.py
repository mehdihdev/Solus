"""SOLUSDEV-330 P12-04 (C2, C2b): the host's side of the relay deadline, `mono_clock()`, the
`ebusy` refusal and the discarded-byte count.

The REAL relay runs over the stand-in ssh of `lb_remote_host_test.py` (its `Env`, `pty` and
`quick_deadlines` are imported, never edited); a recording relay subclass also logs every request
it received, whole, so a test can read what the host sent. Nothing connects anywhere.
"""

# ruff: noqa: F401, F811 — the base file's fixtures are imported into this namespace for pytest

import errno
import fcntl
import json
import logging
import os
import select
import sys
import termios
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final, cast

import pytest
from lb_remote_host_test import WRAPPER, Env, binding, host_mod, pty, quick_deadlines
from livebench.hardware.serial_owner import Claimant, claiming
from livebench.remote.host import LATE_S, RemoteHost, RemotePort
from livebench.stream import routed_bus
from livebench.stream.routed_bus import RoutedHandle
from solus_api.livebench.device_busy import _ANOTHER_PROGRAM, SerialPurpose
from solus_api.livebench.sessions import DeviceBusyError

from livebench import remote

_RHL_OPS_LINE = '            fh.write(req["op"] + "\\n")\n'
_RHL_REQS = (
    '        with open(state + "/reqs.log", "a") as fh:\n'
    '            fh.write(json.dumps(req) + "\\n")\n'
)
assert _RHL_OPS_LINE in WRAPPER, "the stand-in relay's op log moved"
_RHL_WRAPPER = WRAPPER.replace(_RHL_OPS_LINE, _RHL_OPS_LINE + _RHL_REQS)
_RHL_LATE_NS = int(LATE_S * 1e9)
_RHL_SUSPEND_NS = 10_000_000_000  # the laptop slept 10 s: its offset is that far in the past


class _RhlEnv(Env):
    """`Env` whose relay also logs each request it received, whole."""

    def __init__(self, tmp: Path, slave_path: str) -> None:
        super().__init__(tmp, slave_path)
        (self.bin / "ssh").write_text(_RHL_WRAPPER.format(python=sys.executable))

    def requests(self, op: str) -> list[dict[str, Any]]:
        log = self.state / "reqs.log"
        lines = log.read_text().splitlines() if log.exists() else []
        return [req for req in map(json.loads, lines) if req["op"] == op]


@pytest.fixture(name="renv")
def _rhl_env(tmp_path: Path, pty: tuple[int, int, str]) -> Iterator[_RhlEnv]:
    made = _RhlEnv(tmp_path, pty[2])
    yield made
    for host in made.made:
        host.close()


def _rhl_open(env: Env, made: RemoteHost, purpose: SerialPurpose | None) -> RemotePort:
    """A port opened as `purpose` (None: no claim at all, which is a session's)."""
    if purpose is None:
        return env.open_port(made)
    with claiming(Claimant.of(purpose, None, None)):
        return env.open_port(made)


def _rhl_landed(master: int, want: int, wait: float = 2.0) -> bytes:
    """What reached the robot's side of the pty: up to `want` bytes within `wait` seconds."""
    got, end = b"", time.monotonic() + wait
    while len(got) < want and (left := end - time.monotonic()) > 0:
        if select.select([master], [], [], left)[0]:
            got += os.read(master, want - len(got))
    return got


def _rhl_arrived(slave: int) -> None:
    """The robot sent bytes and they sit in the port's input queue (nothing is read here)."""
    assert select.select([slave], [], [], 2.0)[0], "the bytes never reached the port"


# --------------------------------------------------------------------------- (a), (g): until


@pytest.mark.parametrize(
    ("purpose", "late"),
    [
        (None, True),
        ("session", True),
        ("bus_operation", True),
        ("interrogation", False),
        ("upload", False),
        ("chip_read", False),
    ],
)
def test_a_session_and_a_bus_operation_stamp_until_on_every_write_and_no_one_else_does(
    renv: _RhlEnv, pty: tuple[int, int, str], purpose: SerialPurpose | None, late: bool
) -> None:
    made = renv.host()
    port = _rhl_open(renv, made, purpose)
    assert port.late_s == (LATE_S if late else None)
    sent = time.monotonic_ns()
    port.write(b"ab")
    port.write(b"cd")
    assert port.read(1) == b""  # the blocking call reads both acks
    writes = renv.requests("write")
    assert len(writes) == 2
    if late:  # the robot's clock is this laptop's here: until is about now + LATE_S
        assert all(type(w["until"]) is int for w in writes)
        assert all(abs(w["until"] - sent - _RHL_LATE_NS) < 250_000_000 for w in writes)
    else:
        assert all("until" not in w for w in writes)
    assert _rhl_landed(pty[0], 4) == b"abcd"


# --------------------------------------------------------------------------- (b): a suspend


def test_after_a_suspend_every_write_is_dropped_until_mono_clock(
    renv: _RhlEnv, pty: tuple[int, int, str]
) -> None:
    made = renv.host()
    port = renv.open_port(made)
    made._mono_offset_ns -= _RHL_SUSPEND_NS
    port.write(b"x1")
    port.write(b"x2")
    with pytest.raises(OSError) as caught:
        port.read(1)
    assert caught.value.errno == errno.EIO  # a late drop reads as a dead link
    assert _rhl_landed(pty[0], 1, 0.3) == b""
    made.mono_clock()
    port.write(b"ok")
    assert port.read(1) == b""
    assert _rhl_landed(pty[0], 2) == b"ok"


# --------------------------------------------------------------------------- (c): mono_clock


def test_the_hello_sets_the_offset_and_mono_clock_keeps_a_lower_bound(renv: _RhlEnv) -> None:
    made = renv.host()
    made.handshake()
    assert abs(made._mono_offset_ns) < 2_000_000_000  # one machine: the hello's own delay
    made._mono_offset_ns = 10**12  # anything: mono_clock replaces it
    clock = made.mono_clock()
    assert set(clock) == {"slowest_ms", "best_ms"}
    assert 0 <= clock["best_ms"] <= clock["slowest_ms"]
    # one machine, one clock: the truth is 0, and the kept offset may only err early (below it)
    assert -(clock["best_ms"] * 1e6 + 50_000) <= made._mono_offset_ns <= 0
    assert renv.ops().count("ping") == 8


# (laptop start, robot clock, laptop end) of 8 scripted pings, in ms: the quickest (2 ms) and
# the slowest (50 ms) are not the one whose robot - end is the largest (ping 3: -1 ms)
_RHL_PINGS: Final = (
    (0, 8, 10),
    (100, 100.5, 102),  # the quickest: its midpoint offset is -0.5 ms, robot - end -1.5 ms
    (200, 210, 250),  # the slowest
    (300, 304, 305),  # the largest robot - end: -1 ms
    (400, 405, 408),
    (500, 505, 508),
    (600, 605, 608),
    (700, 705, 708),
)


def test_mono_clock_keeps_the_largest_robot_minus_end_and_reports_slowest_and_best(
    renv: _RhlEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = renv.host()  # never spawned: the pings and the clock are scripted
    ends = iter(int(t * 1e6) for start, _robot, end in _RHL_PINGS for t in (start, end))
    robots = iter({"mono_ns": int(robot * 1e6)} for _start, robot, _end in _RHL_PINGS)
    monkeypatch.setattr(made, "_ping", lambda: next(robots))
    clock_ns = SimpleNamespace(**{**vars(time), "monotonic_ns": lambda: next(ends)})
    monkeypatch.setattr(host_mod, "time", clock_ns)
    clock = made.mono_clock()
    assert made._mono_offset_ns == -1_000_000  # ping 3's robot - end
    assert made._mono_offset_ns not in (-500_000, -1_500_000, -2_000_000, -3_000_000, -40_000_000)
    assert clock == {"slowest_ms": 50.0, "best_ms": 2.0}


_RHL_OUTBOUND_S: Final = 0.65  # the laptop-to-robot leg: a write reaches the relay this late


def test_after_mono_clock_on_a_slow_outbound_leg_a_late_write_is_dropped(
    renv: _RhlEnv, pty: tuple[int, int, str]
) -> None:
    renv.cfg({"mode": "slow", "on": ["ping", "write"], "delay": _RHL_OUTBOUND_S})
    made = renv.host()
    port = renv.open_port(made)
    made.mono_clock()
    port.write(b"LATE")
    with pytest.raises(OSError) as caught:
        port.read(1)
    assert caught.value.errno == errno.EIO  # dropped as `late`
    assert _rhl_landed(pty[0], 1, 0.5) == b""


class _RhlHeld:
    """The least a `RoutedHandle` holds: a device ref and a close."""

    device_ref = "usb:RHL0"

    def close(self) -> None:
        return None


def test_the_keepalive_relearning_on_a_slow_outbound_leg_still_drops_a_late_write(
    renv: _RhlEnv, pty: tuple[int, int, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    renv.cfg({"mode": "slow", "on": ["ping", "write"], "delay": _RHL_OUTBOUND_S})
    made = renv.host()
    port = renv.open_port(made)
    learned: list[dict[str, float]] = []
    relearn = made.mono_clock

    def once() -> dict[str, float]:  # the first keepalive round pings; later ones do not
        if not learned:
            learned.append(relearn())
        return learned[0]

    monkeypatch.setattr(made, "mono_clock", once)
    monkeypatch.setattr(routed_bus, "KEEPALIVE_S", 0.05)
    handle = RoutedHandle(cast("Any", _RhlHeld()), made, cast("Any", None))
    try:
        end = time.monotonic() + 15.0
        while not learned:
            assert time.monotonic() < end, "the keepalive never re-learned the offset"
            time.sleep(0.01)
    finally:
        handle.close()
    port.write(b"LATE")
    with pytest.raises(OSError) as caught:
        port.read(1)
    assert caught.value.errno == errno.EIO
    assert _rhl_landed(pty[0], 1, 0.5) == b""


@pytest.mark.parametrize("mono", ["7", -1, 1.5, True, None, 1 << 63])
def test_a_ping_whose_mono_ns_is_not_an_int_in_range_is_a_protocol_desync(
    renv: _RhlEnv, mono: Any
) -> None:
    reply = {"time_ns": time.time_ns(), "mono_ns": mono}
    renv.cfg({"mode": "reply", "on": ["ping"], "reply": reply})
    made = renv.host()
    made.handshake()
    with pytest.raises(remote.HostError) as caught:
        made.mono_clock()
    assert caught.value.outcome == "protocol"
    assert made._proc is None  # the relay was killed


# --------------------------------------------------------------------------- (d): ebusy


def test_an_exclusive_holder_is_ebusy_and_another_programs_busy_error(
    renv: _RhlEnv, pty: tuple[int, int, str]
) -> None:
    if os.geteuid() == 0:
        pytest.skip("root opens a TIOCEXCL tty anyway")
    other = os.open(pty[2], os.O_RDWR | os.O_NOCTTY)
    try:
        fcntl.ioctl(other, termios.TIOCEXCL)
        made = renv.host()
        with pytest.raises(OSError) as raw:
            renv.open_port(made)
        assert raw.value.errno == errno.EBUSY
        with pytest.raises(DeviceBusyError) as busy:
            made.registries.transports.open(binding(), {"baud": 115200})
        assert busy.value.holder is None and str(busy.value) == _ANOTHER_PROGRAM
    finally:
        fcntl.ioctl(other, termios.TIOCNXCL)
        os.close(other)


def test_a_flock_holder_is_still_busy(renv: _RhlEnv, pty: tuple[int, int, str]) -> None:
    other = os.open(pty[2], os.O_RDWR | os.O_NOCTTY)
    try:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(OSError) as raw:
            renv.open_port(renv.host())
        assert raw.value.errno == errno.EBUSY
    finally:
        os.close(other)


# --------------------------------------------------------------------------- (e), (f): discarded


def test_an_input_reset_counts_what_it_discarded_and_the_ask_clears_it(
    renv: _RhlEnv, pty: tuple[int, int, str]
) -> None:
    made = renv.host()
    port = renv.open_port(made)
    assert made.discarded(renv.tty) == 0 and made.discarded("/dev/ttyUSB9") == 0
    os.write(pty[0], b"abc")
    _rhl_arrived(pty[1])
    port.reset_input_buffer()
    port.baudrate = 115200  # a blocking call reads the reset's reply
    assert made.discarded(renv.tty) == 3
    assert made.discarded(renv.tty) == 0
    reads = renv.requests("read")
    assert reads and all(set(r) == {"id", "op", "h", "n", "t"} for r in reads)  # no `counted`


def test_a_new_open_of_the_path_starts_at_zero(renv: _RhlEnv, pty: tuple[int, int, str]) -> None:
    made = renv.host()
    port = renv.open_port(made)
    os.write(pty[0], b"xy")
    _rhl_arrived(pty[1])
    port.reset_input_buffer()
    port.baudrate = 115200  # 2 bytes counted, never asked for
    made.close()  # the next relay session numbers its handles from 1 again
    renv.open_port(made)
    assert made.discarded(renv.tty) == 0


def _rhl_second_adapter(renv: _RhlEnv, slave_path: str) -> str:
    """A second listed adapter (ttyUSB1, serial C3D4) on the same robot computer: its node."""
    sysr, dev = renv.tree["sys"], renv.tree["dev"]
    usbdev = sysr / "devices/pci0/usb1/1-2"
    iface = usbdev / "1-2:1.0"
    (iface / "ttyUSB1").mkdir(parents=True)
    (usbdev / "power").mkdir()
    (usbdev / "power/connected_duration").write_text("1234\n")
    facts = {"idVendor": "0403", "idProduct": "6001", "serial": "C3D4"}
    for key, val in {**facts, "manufacturer": "FTDI", "product": "FT232R USB UART"}.items():
        (usbdev / key).write_text(val + "\n")
    (sysr / "class/tty/ttyUSB1").mkdir(parents=True)
    (sysr / "class/tty/ttyUSB1/device").symlink_to(iface / "ttyUSB1")
    (dev / "ttyUSB1").symlink_to(slave_path)
    return str(dev / "ttyUSB1")


def test_a_second_adapters_count_is_never_anothers_across_relays(
    renv: _RhlEnv, pty: tuple[int, int, str]
) -> None:
    master, slave = os.openpty()
    try:
        other = _rhl_second_adapter(renv, os.ttyname(slave))
        made = renv.host()
        made._open(other, 115200, timeout=0.2)  # A: handle 1 of the first relay
        made.close()  # A's relay ends; the next one numbers its handles from 1 again
        port = renv.open_port(made)  # B: handle 1 of the second relay
        os.write(pty[0], b"abc")
        _rhl_arrived(pty[1])
        port.reset_input_buffer()
        port.baudrate = 115200  # a blocking call reads the reset's reply
        assert made.discarded(other) == 0  # A's dead port never takes B's bytes
        assert made.discarded(renv.tty) == 3
    finally:
        os.close(master)
        os.close(slave)


def test_a_malformed_counted_reset_reply_is_a_protocol_desync(renv: _RhlEnv) -> None:
    renv.cfg({"mode": "reply", "on": ["read"], "reply": {"data": "!!not base64!!"}})
    made = renv.host()
    port = renv.open_port(made)
    port.reset_input_buffer()
    with pytest.raises(OSError) as caught:
        port.baudrate = 9600
    assert caught.value.errno == errno.EIO
    assert made._proc is None  # the relay was killed


# --------------------------------------------------------------------------- (h): the logs


def test_no_log_record_of_a_run_names_the_host_the_user_or_a_path(
    renv: _RhlEnv, pty: tuple[int, int, str], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    bad = {"mode": "reply", "on": ["ping"], "reply": {"time_ns": time.time_ns(), "mono_ns": -1}}
    renv.cfg({}, bad)
    made = renv.host()
    port = renv.open_port(made)
    made._mono_offset_ns -= _RHL_SUSPEND_NS
    port.write(b"x")
    with pytest.raises(OSError):
        port.read(1)
    made.mono_clock()
    os.write(pty[0], b"z")
    _rhl_arrived(pty[1])
    port.reset_input_buffer()
    port.baudrate = 115200
    assert made.discarded(renv.tty) == 1
    made.close()
    with pytest.raises(remote.HostError):
        made.mono_clock()  # the second session's ping is malformed: a desync, logged
    assert caplog.records
    words = ("robot.example.org", "alice", str(tmp_path), renv.tty, "ttyUSB", "/dev/")
    for record in caplog.records:
        assert not any(word in record.getMessage() for word in words), record.getMessage()
