"""SOLUSDEV-330 P12-13, opt-in (`SOLUS_LIVE_SSHD=1`): motion acceptance over a REAL link (step
4.8, proof items 4, 5 and 6).

The robot computer is this machine through P12-03's PRIVATE sshd on 127.0.0.1 (throwaway keys, a
scratch laptop HOME and robot HOME, its own ssh-agent), reached through `TcpFaultProxy`, which
stalls, delays, blackholes or cuts the link. The relay is the product's `relay.py` from the test
build; the bus is `servo_pty.ServoPty`; the session and the routine are the product's own (the
helpers of `lb_p12_motion_acceptance_test.py`). Every ssh client, relay, sshd, proxy, emulator and
child process a test starts is ended by that test, by its own pid. Nothing opens a real device or
reaches any host but 127.0.0.1; the person's real `~/.ssh` and `~/.solus` stay unchanged.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, cast

import lb_p12_motion_acceptance_test as mat  # the session helpers (underscore names only)
import pytest
import relay_test_build as rtb  # by module: `rtb.test_agent` must not be collected as a test
from livebench.deploy.ssh import HostTarget
from livebench.remote.host import RemoteHost
from livebench.stream import remote_bus_gate, routed_motion
from relay_sshd import SSHD, RelaySshd
from servo_bus_sim import SimServo
from servo_pty import ServoPty
from solus_api.hardware.routines import JOIN_S
from tcp_fault_proxy import TcpFaultProxy

_MAS_LIVE: Final = os.environ.get("SOLUS_LIVE_SSHD") == "1" and SSHD.is_file()
pytestmark = pytest.mark.skipif(
    not _MAS_LIVE, reason="opt-in: SOLUS_LIVE_SSHD=1 and /usr/sbin/sshd"
)
_MAS_BRAIN: Final = "5d0c3a1e-7b2f-4c4e-9a61-2f8e0b7d1c92"
_MAS_GONE_S: Final = 10.0  # a process told to end (or whose input ended) is gone within this
_MAS_IDLE_S: Final = 60.0 + 5.0  # the relay's idle exit, and its slack
_MAS_WATCH_S: Final = 30.0  # a lagged prepare's longest wait (a watcher's horizon)
_MAS_GOAL, _MAS_SPEED, _MAS_TORQUE = 42, 46, 40
_R14: Final = (
    "The link to the robot computer stalled, so no hold was written: the arm keeps its last goal "
    "with torque on. If the robot computer does not answer, cut the servo power."
)
_R20: Final = (  # K7
    "joint 1 moved while Solus prepared it, so Solus wrote nothing more to it. Nothing moved."
)
_MAS_CHILD: Final = (
    "import sys; sys.path[:0] = [sys.argv[1]]; "
    "import lb_p12_motion_acceptance_ssh_test as m; m._mas_child(sys.argv[2])"
)


def _mas_children(parent: int) -> list[tuple[int, str]]:
    """The running children of `parent`, each with its start time."""
    found = []
    for entry in Path("/proc").iterdir():
        try:
            text = (entry / "stat").read_text() if entry.name.isdigit() else ""
        except OSError:
            continue
        fields = text[text.rindex(")") + 2 :].split() if text else []
        if fields and int(fields[1]) == parent and fields[0] != "Z":
            found.append((int(entry.name), fields[19]))
    return found


@dataclass
class _MasBench:
    """The private sshd, the fault proxy in front of it and the emulator behind the relay."""

    sshd: RelaySshd
    proxy: TcpFaultProxy
    pty: ServoPty
    tree: dict[str, Path]
    monkeypatch: pytest.MonkeyPatch
    watched: list[list[tuple[int, str | None]]] = field(default_factory=list)
    hosts: list[RemoteHost] = field(default_factory=list)

    def host(self) -> RemoteHost:
        """A `RemoteHost` through the proxy; every ssh client it spawns is recorded by pid."""
        target = HostTarget(_MAS_BRAIN, "127.0.0.1", self.sshd.user, self.proxy.port)
        made = RemoteHost(target, self.sshd.fingerprint, home=self.sshd.laptop_home)
        self.watched.append(mat._mat_watch(self.monkeypatch, made))
        self.hosts.append(made)
        made.install_agent()
        return made

    def alive(self) -> list[int]:
        """The ssh clients the hosts spawned that still run (by pid and start time)."""
        return [pid for spawned in self.watched for pid in mat._mat_alive(spawned)]

    def relays(self) -> list[tuple[int, str | None]]:
        """The relay processes under the private sshd (its own descendants), by pid."""
        found = []
        for pid in self.sshd.alive():
            try:
                argv = Path(f"/proc/{pid}/cmdline").read_bytes()
            except OSError:
                continue
            if b".pyz" in argv:
                found.append((pid, mat._mat_started(pid)))
        return found

    def close_hosts(self) -> None:
        for host in self.hosts:
            host.close()


def _mas_no_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    """P12-03's proxy leaves Nagle on: the laptop's pipelined small requests then wait for a 40 ms
    delayed ACK (an exchange measured 42 ms through it, 0.6 ms straight to the sshd, 1.3 ms
    through it with TCP_NODELAY). Its upstream socket gets TCP_NODELAY here (this test only)."""
    real = socket.create_connection

    def connect(*args: Any, **kwargs: Any) -> socket.socket:
        made = real(*args, **kwargs)
        made.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return made

    monkeypatch.setattr(socket, "create_connection", connect)


def _mas_sshd_ended(sshd: RelaySshd) -> None:
    sshd.close()
    assert not sshd.alive() and sshd.real_home_unchanged()


@pytest.fixture(autouse=True)
def _mas_fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(remote_bus_gate, "_RBG_PERMITS", {})
    monkeypatch.setattr(remote_bus_gate, "_RBG_GATED", {})


@pytest.fixture(name="bench")
def _mas_bench(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> Iterator[_MasBench]:
    caplog.set_level(logging.DEBUG)
    made: list[_MasBench] = []
    with ExitStack() as stack:  # ends everything, in reverse, even when the test failed
        sshd = RelaySshd.start(tmp_path)
        stack.callback(_mas_sshd_ended, sshd)
        monkeypatch.setenv("SSH_AUTH_SOCK", str(sshd.auth_sock))  # the private agent alone
        pty = stack.enter_context(ServoPty([SimServo(i) for i in range(1, 7)]))
        tree = rtb.fake_usb_tree(tmp_path / "robot-tree", pty.slave_path)
        rtb.use_test_build(monkeypatch, rtb.test_agent(tree["sys"], tree["dev"], tree["proc"]))
        sshd.pin(_MAS_BRAIN)
        _mas_no_delay(monkeypatch)
        proxy = stack.enter_context(TcpFaultProxy(sshd.port))
        listener: socket.socket = proxy._listener  # an accepted socket inherits TCP_NODELAY
        listener.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        made.append(_MasBench(sshd, proxy, pty, tree, monkeypatch))
        stack.callback(made[0].close_hosts)
        yield made[0]
    assert made[0].watched and made[0].alive() == []  # every ssh client spawned is gone
    marks = (*mat._MAT_LEAKS, sshd.user, f"port={proxy.port}", f"-p {proxy.port}")
    for record in caplog.records:
        assert not any(mark in record.getMessage() for mark in marks), record.getMessage()


async def _mas_live(bench: _MasBench, **params: Any) -> mat._MatLive:
    host = await asyncio.to_thread(bench.host)
    return await mat._mat_measured(await mat._mat_open(host, bench.pty, **params))


@pytest.fixture(name="live")
async def _mas_session(bench: _MasBench) -> AsyncIterator[mat._MatLive]:
    made = await _mas_live(bench)
    try:
        yield made
    finally:
        await made.connection.aclose()


def _mas_goal_hook(monkeypatch: pytest.MonkeyPatch, nth: int, fault: Any) -> list[float]:
    """Run `fault()` as the routine's `nth` goal call begins; returns when it ran."""
    calls, real, ran = itertools.count(1), routed_motion._RmOps.goal, list[float]()

    def goal(self: Any, servo_id: int, ticks: int) -> bool:
        if next(calls) == nth:
            ran.append(fault())
        return real(self, servo_id, ticks)

    monkeypatch.setattr(routed_motion._RmOps, "goal", goal)
    return ran


# --------------------------------------------------------------------------- proof 4


async def test_stall_without_stop_ends_slow_link_no_hold(
    bench: _MasBench, live: mat._MatLive, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From the fourth goal the robot computer's answers come 0.8 s late: that goal lands, the
    tick is late (slow_link) and, the goal call having stalled, no hold is written."""

    def stall() -> float:
        bench.proxy.set_lag("down", 0.8)
        return bench.pty.now()

    began, at = bench.pty.now(), _mas_goal_hook(monkeypatch, 4, stall)
    try:
        outcome = await mat._mat_end(
            await live.start(live.plan(await mat._mat_ticks(live), by=4.0, speed=2.0)), 20.0
        )
    finally:
        bench.proxy.set_lag("down", 0.0)
    assert (outcome.reason, outcome.held_verified, outcome.hold_note) == ("slow_link", None, _R14)
    await mat._mat_sweeps(live, 3)
    assert len(at) == 1 and len(mat._mat_writes(bench.pty, at[0])) == 1  # that goal; no hold
    assert all(mat._mat_allowed(e.data, mat._MAT_ONE) for e in mat._mat_in(bench.pty, began))


def _mas_registry_stop(run: Any, pty: ServoPty) -> tuple[float, float]:
    """As `routines.py` ends a routine: stop, join for JOIN_S, file it, then revoke (P12-12)."""
    stop_at = pty.now()
    run.stop("stopped")
    run.join(JOIN_S)
    filed_at = pty.now()
    run.revoke()
    return stop_at, filed_at


async def test_stall_with_stop_drops_the_late_goal(
    bench: _MasBench,
    live: mat._MatLive,
    monkeypatch: pytest.MonkeyPatch,
    record_property: Any,
) -> None:
    """A 6 s stall catches the fourth goal; Stop; the registry files at 2 s and revokes. The goal
    in flight reaches the relay 6 s late and is dropped (or, not yet sent, is refused after the
    revoke): no frame reaches the bus after the stall began, and no hold is written."""
    began, ready = bench.pty.now(), threading.Event()

    def stall() -> float:
        bench.proxy.stall(6.0)
        ready.set()
        return bench.pty.now()

    at = _mas_goal_hook(monkeypatch, 4, stall)
    run = await live.start(live.plan(await mat._mat_ticks(live), by=6.0, speed=2.0))
    assert await asyncio.to_thread(ready.wait, mat._MAT_WAIT_S), "the fourth goal never came"
    stop_at, filed_at = await asyncio.to_thread(_mas_registry_stop, run, bench.pty)
    outcome = await mat._mat_end(run, 20.0)
    await mat._mat_until(lambda: bench.pty.now() > at[0] + 6.5, "the stall never ended")
    await mat._mat_sweeps(live, 3)
    writes = [e for e in mat._mat_in(bench.pty, began) if e.data[4] == 0x03]
    assert writes
    record_property("stop_to_last_frame_s", round(writes[-1].at_s - stop_at, 3))  # emulator time
    record_property("stall_to_stop_s", round(stop_at - at[0], 3))
    assert [e for e in writes if e.at_s >= at[0]] == []  # nothing reached the bus after the stall
    assert writes[-1].at_s < stop_at  # so the last frame on the bus preceded Stop
    assert filed_at - stop_at <= JOIN_S + 0.5 and live.permit().ended
    assert outcome.held_verified is None and outcome.hold_note == _R14


# --------------------------------------------------------------------------- proof 5


async def test_prepare_moved_by_hand_leaves_torque_off(
    bench: _MasBench, live: mat._MatLive, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The link stalls through prepare (each answer 0.2 s late; prepare takes seconds) and joint 1
    is turned by hand once prepare's goal reached the bus (after its first read): prepare writes
    nothing more to it; torque stays off (R20)."""
    real, began = routed_motion._RmOps.prepare, bench.pty.now()

    def prepare(self: Any, *args: Any) -> Any:
        bench.proxy.set_lag("down", 0.2)
        try:
            return real(self, *args)
        finally:
            bench.proxy.set_lag("down", 0.0)

    monkeypatch.setattr(routed_motion._RmOps, "prepare", prepare)

    def turn() -> None:  # 300 ticks, at once
        bench.pty.move_by_hand(1, 300, bench.pty.now())

    hand = _MasOnWrite(bench.pty, began, _MAS_GOAL, turn)
    try:
        outcome = await mat._mat_end(
            await live.start(live.plan(await mat._mat_ticks(live), by=3.0)), _MAS_WATCH_S
        )
    finally:
        await asyncio.to_thread(hand.stop)
    assert hand.fired and (outcome.reason, outcome.hold_note) == ("prepare_failed", _R20)
    assert outcome.held_verified is None and outcome.torque_verified is False
    assert mat._mat_writes(bench.pty, began, _MAS_TORQUE) == []
    assert bench.pty.servo(1).get(_MAS_TORQUE) == 0 and bench.pty.servo(1).position == 2347
    assert all(mat._mat_allowed(e.data, mat._MAT_ONE) for e in mat._mat_in(bench.pty, began))


class _MasOnWrite:
    """A thread: once a write to `address` reached the bus after `since`, run `action` once.
    `stop()` ends and joins it."""

    def __init__(
        self, pty: ServoPty, since: float, address: int, action: Callable[[], object]
    ) -> None:
        self.fired, self._done = False, threading.Event()
        self._watch = threading.Thread(
            target=self._run, args=(pty, since, address, action), name="p12-13-on-write"
        )
        self._watch.start()

    def _run(self, pty: ServoPty, since: float, address: int, action: Callable[[], object]) -> None:
        end = time.monotonic() + _MAS_WATCH_S
        while not self._done.is_set() and time.monotonic() < end:
            if mat._mat_writes(pty, since, address):
                action()
                self.fired = True
                return
            time.sleep(0.001)

    def stop(self) -> None:
        self._done.set()
        self._watch.join(mat._MAT_WAIT_S)
        assert not self._watch.is_alive()


async def test_late_torque_on_is_dropped(bench: _MasBench, live: mat._MatLive) -> None:
    """Once prepare's Goal_Speed write reached the bus, every byte up takes 0.9 s: the torque-on
    reaches the relay later than 0.5 s after it was sent, the relay drops it, torque stays off
    and the routine ends prepare_failed."""
    ticks = await mat._mat_ticks(live)
    began, plan = bench.pty.now(), live.plan(ticks, by=3.0)
    lag = _MasOnWrite(bench.pty, began, _MAS_SPEED, lambda: bench.proxy.set_lag("up", 0.9))
    bench.pty.reply_delay_s = 0.02  # each exchange takes 20 ms: the watcher's window
    try:
        outcome = await mat._mat_end(await live.start(plan), 20.0)
    finally:
        await asyncio.to_thread(lag.stop)
        bench.proxy.set_lag("up", 0.0)
        bench.pty.reply_delay_s = 0.0
    assert lag.fired and mat._mat_writes(bench.pty, began, _MAS_SPEED)
    assert outcome.reason == "prepare_failed" and outcome.held_verified is None
    assert mat._mat_writes(bench.pty, began, _MAS_TORQUE) == []
    assert bench.pty.servo(1).get(_MAS_TORQUE) == 0


# --------------------------------------------------------------------------- proof 6


async def _mas_wait_gone(processes: list[tuple[int, str | None]], seconds: float) -> float:
    """Wait until every one of `processes` is gone; the seconds it took."""
    began = time.monotonic()
    await mat._mat_until(lambda: not mat._mat_alive(processes), "a process outlived it", seconds)
    return time.monotonic() - began


async def _mas_moving(bench: _MasBench) -> tuple[mat._MatLive, Any, list[tuple[int, str | None]]]:
    """A session, a slow routine moving joint 1, and the relay that carries it."""
    before = bench.relays()
    live = await _mas_live(bench)
    began = bench.pty.now()
    run = await live.start(live.plan(await mat._mat_ticks(live), by=4.0, speed=1.0))  # a 4 s move
    await mat._mat_until(lambda: len(mat._mat_writes(bench.pty, began, _MAS_GOAL)) >= 3, "still")
    relays = [r for r in bench.relays() if r not in before]
    assert len(relays) == 1, relays
    return live, run, relays


async def _mas_cut(bench: _MasBench) -> None:
    live, run, relays = await _mas_moving(bench)
    cut_at = bench.pty.now()
    bench.proxy.cut()
    try:
        outcome = await mat._mat_end(run, 20.0)
        await _mas_wait_gone(relays, _MAS_GONE_S)  # the relay exits at the end of its input
    finally:
        await live.connection.aclose()
    assert outcome.held_verified is not True
    assert len(mat._mat_writes(bench.pty, cut_at)) <= 1  # at most the frame already in flight


def _mas_child(raw: str) -> None:
    """The laptop half in a child process (killed by the test): a session and a slow routine."""
    spec = json.loads(raw)
    tree = {name: Path(path) for name, path in spec["tree"].items()}
    patch = pytest.MonkeyPatch()  # this child's own import of the host module
    rtb.use_test_build(patch, rtb.test_agent(tree["sys"], tree["dev"], tree["proc"]))
    target = HostTarget(_MAS_BRAIN, "127.0.0.1", spec["user"], spec["port"])
    host = RemoteHost(target, spec["fingerprint"], home=Path(spec["home"]))
    asyncio.run(_mas_child_moves(host))


async def _mas_child_moves(host: RemoteHost) -> None:
    no_pty = cast("ServoPty", None)  # the emulator lives in the test's own process
    live = await mat._mat_measured(await mat._mat_open(host, no_pty))
    await live.start(live.plan(await mat._mat_ticks(live), by=4.0, speed=1.0))
    sys.stdout.write("moving\n")
    sys.stdout.flush()
    await asyncio.sleep(120.0)  # until the test kills this process


def _mas_spawn_child(bench: _MasBench, tmp: Path) -> subprocess.Popen[bytes]:
    spec = {
        "tree": {name: str(path) for name, path in bench.tree.items()},
        "user": bench.sshd.user,
        "port": bench.proxy.port,
        "fingerprint": bench.sshd.fingerprint,
        "home": str(bench.sshd.laptop_home),
    }
    argv = [sys.executable, "-I", "-c", _MAS_CHILD, str(Path(__file__).parent), json.dumps(spec)]
    with (tmp / "child.log").open("wb") as said:
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=said)


async def _mas_dead_laptop(bench: _MasBench, tmp: Path) -> None:
    before = bench.relays()
    child = _mas_spawn_child(bench, tmp)
    clients: list[tuple[int, str | None]] = []
    try:
        assert child.stdout is not None
        ready: tuple[list[Any], list[Any], list[Any]] = await asyncio.to_thread(
            select.select, [child.stdout], [], [], 60.0
        )
        assert ready[0] and child.stdout.readline() == b"moving\n", "the child never moved"
        began = bench.pty.now()
        await mat._mat_until(lambda: len(mat._mat_writes(bench.pty, began)) >= 3, "still")
        clients = [(pid, at) for pid, at in _mas_children(child.pid)]
        relays = [r for r in bench.relays() if r not in before]
        killed_at = bench.pty.now()
        child.send_signal(signal.SIGKILL)
        await asyncio.to_thread(child.wait, _MAS_GONE_S)
        await _mas_wait_gone(clients, _MAS_GONE_S)  # its ssh client: its input ended
        await _mas_wait_gone(relays, _MAS_GONE_S)  # the relay: at the end of its input
    finally:
        _mas_end(child, clients)
    assert len(relays) == 1 and clients
    assert len(mat._mat_writes(bench.pty, killed_at)) <= 1  # nothing sent at close


def _mas_end(child: subprocess.Popen[bytes], clients: list[tuple[int, str | None]]) -> None:
    """End what the child started (by pid and start time) and the child itself, if still there."""
    for pid in mat._mat_alive(clients):
        os.kill(pid, signal.SIGKILL)
    if child.poll() is None:
        child.kill()
    child.wait(_MAS_GONE_S)
    if child.stdout is not None:
        child.stdout.close()


async def _mas_blackhole(bench: _MasBench) -> float:
    live, run, relays = await _mas_moving(bench)
    hole_at = bench.pty.now()
    bench.proxy.blackhole()
    try:
        outcome = await mat._mat_end(run, 30.0)
        took = await _mas_wait_gone(relays, _MAS_IDLE_S)  # the relay's idle exit
    finally:
        await live.connection.aclose()
    assert outcome.held_verified is not True
    assert len(mat._mat_writes(bench.pty, hole_at)) <= 1  # at most the frame already through
    return took


async def test_blackhole_cut_and_dead_laptop(
    bench: _MasBench, tmp_path: Path, record_property: Any
) -> None:
    """The link cut, the laptop killed (SIGKILL), the link blackholed: each time the relay
    exits by itself (at the end of its input; after 60 s idle) and sends nothing at close."""
    await _mas_cut(bench)
    await _mas_dead_laptop(bench, tmp_path)
    took = await _mas_blackhole(bench)  # last: a blackholed proxy forwards nothing again
    record_property("blackhole_relay_exit_s", round(took, 1))
    assert took <= _MAS_IDLE_S
