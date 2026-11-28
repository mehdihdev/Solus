"""SOLUSDEV-330 P12-09 (test helper): P12-07/08's database scene over a REAL routed bus.

`room.robot(servos, ssh=...)` starts `servo_pty.ServoPty` behind the REAL relay: over the stand-in
ssh (`relay_test_build.RelayRig`) or, opt-in (`SOLUS_LIVE_SSHD=1`), over the private sshd on
127.0.0.1 through `tcp_fault_proxy.TcpFaultProxy`; then the owner's robot, the computer they
connected and, behind it, the bench's adapter with one part per motor ID. The laptop (P12-08's
`_ThrwLocal`) hands that bench's `RemoteHost` out of `hosts().host()`, so `bus_route.local_for`
builds the real `RoutedLocal` over it. Every relay session a bench's hosts spawn is recorded by pid
and is gone at teardown; the sshd fixture ends its own by pid and leaves the real `~/.ssh` and
`~/.solus` unchanged. Nothing opens a real device or reaches a host but 127.0.0.1. Import it once
`<repo>/livebench/tests` is on `sys.path`.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import pytest
import relay_test_build as rtb  # by module: `rtb.test_agent` must not be collected as a test
from livebench.deploy.ssh import HostTarget
from livebench.remote.host import RemoteHost
from relay_sshd import SSHD, RelaySshd
from servo_bus_sim import SimServo
from servo_pty import ServoPty
from solus_api.hardware.guided import OPERATIONS
from solus_api.hardware.ssh_hosts import device_ref
from sqlalchemy.ext.asyncio import AsyncEngine
from tcp_fault_proxy import TcpFaultProxy
from test_bus_route import MINE, _tbr_computer, _tbr_robot, _TbrHosts, _TbrLocal
from test_hardware_routed_writes import _thrw_bus, _ThrwLocal
from test_ssh_hosts import World

SSHD_LIVE: Final = os.environ.get("SOLUS_LIVE_SSHD") == "1" and SSHD.is_file()
needs_sshd: Final = pytest.mark.skipif(
    not SSHD_LIVE, reason="opt-in: SOLUS_LIVE_SSHD=1 and /usr/sbin/sshd"
)
BENCH_REF: Final = "usb:EMU0P1202"  # the fake tree's adapter (relay_test_build's USB facts)
LABEL: Final = f"{MINE[0]}@{MINE[2]}"
_SSH_BRAIN: Final = "5d0c3a1e-7b2f-4c4e-9a61-2f8e0b7d1c91"
_LEAKS: Final = (*MINE, LABEL, "127.0.0.1", "/dev/", "ttyUSB", "/pts/", "/tmp/")
_P12_SOLUS_WORDS: Final = frozenset({"robot"})  # a login that is also a word of Solus's own
Start = Callable[[list[SimServo], bool], "P12Bench"]


def _p12_started_at(pid: int) -> str | None:
    """The process's start time from /proc; None once it is gone (or a zombie)."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    fields = text[text.rindex(")") + 2 :].split()
    return None if fields[0] == "Z" else fields[19]


@dataclass
class P12Bench:
    """The emulator behind the real relay; `proxy` and `sshd` only over the private sshd,
    `bin_dir` and `laptop_home` only over the stand-in."""

    pty: ServoPty
    host: RemoteHost
    monkeypatch: pytest.MonkeyPatch
    stack: ExitStack
    proxy: TcpFaultProxy | None = None
    sshd: RelaySshd | None = None
    bin_dir: Path | None = None
    laptop_home: Path | None = None
    spawned: list[tuple[int, str | None]] = field(default_factory=list)

    def watch(self, host: RemoteHost) -> None:
        """Record every relay session `host` spawns (pid, start time); end it with the bench."""
        runner: Any = host._runner  # noqa: SLF001 - the test records the pids it starts
        spawn = runner.spawn

        def recorded(*args: Any, **kwargs: Any) -> Any:
            process = spawn(*args, **kwargs)
            self.spawned.append((process.pid, _p12_started_at(process.pid)))
            return process

        self.monkeypatch.setattr(runner, "spawn", recorded)
        self.stack.callback(host.close)

    def alive(self) -> list[int]:
        return [pid for pid, at in self.spawned if at is not None and _p12_started_at(pid) == at]


def _p12_over_standin(
    tmp: Path, monkeypatch: pytest.MonkeyPatch, servos: list[SimServo], stack: ExitStack
) -> P12Bench:
    rig = rtb.RelayRig(tmp / "standin", monkeypatch, servos)
    stack.callback(rig.close)
    bin_dir = tmp / "standin" / "laptop-bin"
    bench = P12Bench(rig.pty, rig.host, monkeypatch, stack, bin_dir=bin_dir)
    bench.laptop_home = rig.laptop_home
    bench.watch(rig.host)
    return bench


def _p12_sshd_ended(sshd: RelaySshd) -> None:
    sshd.close()
    assert not sshd.alive() and sshd.real_home_unchanged()


def _p12_over_sshd(
    tmp: Path, monkeypatch: pytest.MonkeyPatch, servos: list[SimServo], stack: ExitStack
) -> P12Bench:
    sshd = RelaySshd.start(tmp)
    stack.callback(_p12_sshd_ended, sshd)
    monkeypatch.setenv("SSH_AUTH_SOCK", str(sshd.auth_sock))  # the private agent, nothing else
    pty = ServoPty(servos)
    stack.callback(pty.close)
    tree = rtb.fake_usb_tree(tmp / "robot-tree", pty.slave_path)
    rtb.use_test_build(monkeypatch, rtb.test_agent(tree["sys"], tree["dev"], tree["proc"]))
    sshd.pin(_SSH_BRAIN)
    proxy = stack.enter_context(TcpFaultProxy(sshd.port))
    target = HostTarget(_SSH_BRAIN, "127.0.0.1", sshd.user, proxy.port)
    host = RemoteHost(target, sshd.fingerprint, home=sshd.laptop_home)
    bench = P12Bench(pty, host, monkeypatch, stack, proxy=proxy, sshd=sshd)
    bench.watch(host)
    host.install_agent()
    return bench


class P12Hosts(_TbrHosts):
    """P12-07's pin file and host cache; `host()` hands out the bench's real `RemoteHost`."""

    def __init__(self) -> None:
        super().__init__()
        self.remote: RemoteHost | None = None

    def host(self, target: dict[str, Any], fingerprint: str, *, home: Any = None) -> Any:
        self.calls.append((dict(target), fingerprint))
        assert self.remote is not None, "start a bench first"
        return self.remote


@dataclass
class P12Room:
    engine: AsyncEngine
    w: World
    keys: dict[str, Any]
    hosts: P12Hosts
    laptop: Any
    start: Start

    async def robot(
        self, servos: list[SimServo], *, ssh: bool = False, ids: tuple[int, ...] = (1, 2)
    ) -> tuple[P12Bench, Any]:
        """The bench, then the owner's robot, their computer and the adapter behind it."""
        bench = await asyncio.to_thread(self.start, servos, ssh)
        robot = await _tbr_robot(self.w, self.w.owner)
        await _tbr_computer(self.w, robot, self.keys["a"], self.hosts)
        await _thrw_bus(self.w, robot, device_ref(self.keys["a"][1]), ref=BENCH_REF, ids=ids)
        return bench, robot


def p12_leak_marks(host: Any) -> tuple[str, ...]:
    """What no log line may hold: the fixed list, plus the login and port the bench's real
    `RemoteHost` uses (None: no bench). The stand-in's login `robot` is one of Solus's own words,
    so only its login forms are searched for it (relay_test_build is another lane's to rename)."""
    if host is None:
        return _LEAKS
    user, port = host.target.user, host.target.port
    forms = (f"{user}@", f"user={user}", f"login={user}", f"port={port}", f"-p {port}")
    return (*_LEAKS, *forms, *(() if user in _P12_SOLUS_WORDS else (user,)))


def _p12_text(record: logging.LogRecord) -> str:
    """A record's message and, when it carries one, its traceback as a handler would print it."""
    trace = logging.Formatter().formatException(record.exc_info) if record.exc_info else ""
    return f"{record.getMessage()}\n{record.exc_text or ''}\n{trace}"


def p12_leaks(records: list[logging.LogRecord], marks: tuple[str, ...]) -> list[str]:
    """The marks a Solus or livebench log record holds, in message or traceback."""
    names = ("solus", "livebench")
    text = "\n".join(_p12_text(r) for r in records if r.name.startswith(names))
    return [mark for mark in marks if mark in text]


@pytest.fixture(autouse=True)
def p12_no_leaks(caplog: pytest.LogCaptureFixture, hosts: P12Hosts) -> Iterator[None]:
    """No Solus log line names the computer's login, label or address, a path or a port."""
    caplog.set_level(logging.DEBUG)
    yield
    assert p12_leaks(caplog.records, p12_leak_marks(hosts.remote)) == []


@pytest.fixture(name="hosts")
def p12_hosts() -> P12Hosts:
    return P12Hosts()


@pytest.fixture(name="laptop")
def p12_laptop(hosts: P12Hosts, lap: _TbrLocal) -> _ThrwLocal:
    return _ThrwLocal(hosts)  # `lap` cleared the switch and the authorized sources first


@pytest.fixture(name="bench")
async def p12_bench(
    engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hosts: P12Hosts
) -> AsyncIterator[Start]:
    stack, made = ExitStack(), list[P12Bench]()

    def start(servos: list[SimServo], ssh: bool) -> P12Bench:
        assert not made, "one bench per test"
        over = _p12_over_sshd if ssh else _p12_over_standin
        made.append(over(tmp_path, monkeypatch, servos, stack))
        hosts.remote = made[0].host
        return made[0]

    try:
        yield start
    finally:
        await OPERATIONS.end_all("test over")  # a guided plan's open bus closes first
        OPERATIONS._timer = None  # noqa: SLF001
        OPERATIONS._readings.clear()  # noqa: SLF001
        await asyncio.to_thread(stack.close)
    assert [pid for bench in made for pid in bench.alive()] == []


@pytest.fixture(name="room")
def p12_room(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: P12Hosts,
    laptop: _ThrwLocal,
    bench: Start,
) -> P12Room:
    return P12Room(engine, hc_room, hc_keys, hosts, laptop, bench)
