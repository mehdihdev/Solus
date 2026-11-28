"""SOLUSDEV-330 P10-21 (test helper): the acceptance's robot computer (P10 spec 1.5, 1.17).

The REAL streamer, built by `livebench.stream.build` and installed by its own installer into a
scratch robot HOME, launched by the REAL `livebench.stream.spawn` through one of two runners:

- `RlsStandIn`: onboarding's `SshRunner` slice run here, with no ssh: the remote words (`/bin/sh
  -s` with the launch line; `/usr/bin/python3 -I -S -` with the installer) as a local process of
  its own session, in the scratch HOME, with `SSH_CONNECTION` naming the laptop as `laptop`.
- `RlsSshd` (opt-in `SOLUS_LIVE_SSHD=1`): the private sshd on 127.0.0.1 of
  `docs/qa/acceptance/P6-suites.md` Stage 3 (P12's `relay_sshd.RelaySshd`, rendered from this
  card's own template), reached with the real `SshRunner`.

Plus what the acceptance reads of the machine: the UDP ports in `/proc/net/udp{,6}` and the walk
of the robot's HOME. Argv only; every process this helper started is ended by its own handle;
nothing reaches a host but 127.0.0.1; nothing runs as root.
"""

# ruff: noqa: E402 — livebench/tests goes on the path before `relay_sshd` is imported
from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[3] / "livebench" / "tests"))

import asyncio
import contextlib
import functools
import json
import os
import signal
import socket
import string
import subprocess
import threading
import uuid
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Final

from livebench.deploy.ssh import HostTarget, SshRunner
from livebench.stream import spawn as stream_spawn
from livebench.stream.build import StreamerBuild, build_streamer
from relay_sshd import SSHD, RelaySshd
from robot_link_proxy import PROXY_BACK_HOST, Direction, ProxyFaults, RobotLinkProxy
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.resolver import DbEntityResolver
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.hardware.local_runtime import plan_session
from solus_api.hardware.ssh_host_facts import SshFacts
from solus_api.hardware.ssh_hosts import connect_brain, holding_robots
from solus_api.hardware.store import read_entity_config
from solus_api.livebench.bench_subject_types import BenchActor
from solus_api.livebench.robot_link import link_keys
from solus_api.livebench.robot_link import link_planning as lp
from solus_api.livebench.robot_link.link_types import INSTALL_STREAMER
from solus_api.livebench.sessions import SessionManager
from solus_api.models import (
    ConfirmationStatus,
    Domain,
    GraphEdge,
    GraphEntity,
    ToolConfirmation,
    utcnow,
)
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_link_planning import TlpLocal as RlsLocal
from test_ssh_hosts import HOST_ID as RLS_HOST_ID

from livebench import local as livebench_local

RLS_LAPTOP: Final = "127.0.0.2"  # the user-space proxy's back address (`PROXY_BACK_HOST`)
RLS_SSHD_LAPTOP: Final = "127.0.0.1"  # through real sshd: its own SSH_CONNECTION client
RLS_TEMPLATE: Final = Path(__file__).parent / "fixtures" / "robot_link" / "sshd_config.template"
RLS_SSHD_LIVE: Final = os.environ.get("SOLUS_LIVE_SSHD") == "1" and SSHD.is_file()
RLS_END_S: Final = 5.0
RLS_TEE_MAX: Final = 64 * 1024 * 1024
_RLS_PROC_UDP: Final = ("/proc/net/udp", "/proc/net/udp6")
_RLS_PROXY_BACK_HEX: Final = socket.inet_aton(PROXY_BACK_HOST)[::-1].hex().upper()  # 0200007F
_RLS_POLL_S: Final = 0.05


@functools.cache
def rls_build() -> StreamerBuild:
    """The streamer this API builds now (reproducible: one build a test run)."""
    return build_streamer()


def _rls_copy(source: Any, into: int, tee: bytearray) -> None:
    """The robot's stdout to the laptop's end, every byte also kept in `tee` (bounded)."""
    fd = source.fileno()
    try:
        while chunk := os.read(fd, 65536):
            tee += chunk[: max(0, RLS_TEE_MAX - len(tee))]
            view = memoryview(chunk)
            while view:
                view = view[os.write(into, view) :]
    except OSError:  # the laptop's end closed: nothing more is copied
        pass
    finally:
        os.close(into)


def _rls_drain(source: Any, kept: bytearray) -> None:
    """The robot's stderr read to its end, as the real runner does, its head kept (bounded): an
    undrained pipe fills at 64 KiB and blocks every later write of the robot."""
    try:
        while chunk := os.read(source.fileno(), 65536):
            kept += chunk[: max(0, RLS_TEE_MAX - len(kept))]
    except (OSError, ValueError):  # the pipe closed under the read
        pass


class RlsStandIn:
    """`StreamRunner` with no ssh: the remote words run here, in the robot's scratch HOME.
    `tee`: every byte each launch writes to its stdout (the SSH carrier) is also kept there."""

    def __init__(self, home: Path, laptop: str = RLS_LAPTOP, *, tee: bool = False) -> None:
        self.home, self.laptop = home, laptop
        self.spawned: list[subprocess.Popen[bytes]] = []
        self.tee: bytearray | None = bytearray() if tee else None
        self._copies: list[threading.Thread] = []
        self.stderr = bytearray()  # every launch's stderr, drained, its head kept

    def _teed(self, proc: subprocess.Popen[bytes], tee: bytearray) -> None:
        read, write = os.pipe()
        copy = threading.Thread(target=_rls_copy, args=(proc.stdout, write, tee), daemon=True)
        copy.start()
        self._copies.append(copy)
        proc.stdout = os.fdopen(read, "rb", buffering=0)

    def env(self) -> dict[str, str]:
        connection = f"{self.laptop} 50022 127.0.0.1 22"
        return {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "LC_ALL": "C",
                "SSH_CONNECTION": connection}  # fmt: skip

    def spawn(
        self, target: HostTarget, remote_words: Sequence[str], *, expected_fingerprint: str
    ) -> subprocess.Popen[bytes]:
        proc = subprocess.Popen(  # noqa: S603 - the launch's constant words, scratch HOME
            list(remote_words), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=self.env(), cwd=self.home, start_new_session=True,
        )  # fmt: skip
        self.spawned.append(proc)
        drain = threading.Thread(target=_rls_drain, args=(proc.stderr, self.stderr), daemon=True)
        drain.start()
        self._copies.append(drain)
        if self.tee is not None:
            self._teed(proc, self.tee)
        return proc

    def run(
        self, target: HostTarget, remote_words: Sequence[str], *, expected_fingerprint: str,
        stdin: bytes | None = None, timeout: float = 60.0,
    ) -> tuple[int, bytes]:  # fmt: skip
        done = subprocess.run(  # noqa: S603 - the installer's constant words, scratch HOME
            list(remote_words), input=stdin or b"", capture_output=True, env=self.env(),
            cwd=self.home, timeout=timeout, start_new_session=True, check=False,
        )  # fmt: skip
        return done.returncode, done.stdout

    def close(self) -> None:
        """Every launch this runner made: its own group killed if still running, then reaped."""
        for proc in self.spawned:
            rls_end(proc)
        for copy in self._copies:
            copy.join(RLS_END_S)


def rls_end(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is None:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(RLS_END_S)
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        if pipe is not None:
            with contextlib.suppress(OSError):
                pipe.close()


class RlsStreams:
    """`local.robot_streams()` over the REAL build and spawn, launched through `runner`; every
    other name is the real facade's. `started` holds each launched `StreamerProcess`."""

    def __init__(self, runner: Any) -> None:
        self._real, self.runner = livebench_local.robot_streams(), runner
        self.started: list[stream_spawn.StreamerProcess] = []

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._real, name)

    def build_streamer(self) -> StreamerBuild:
        return rls_build()

    def spawn_streamer(
        self, target: Mapping[str, Any], fingerprint: str, sha: str, mode: str = "link"
    ) -> stream_spawn.StreamerProcess:
        started = stream_spawn.spawn_streamer(target, fingerprint, sha, mode, runner=self.runner)
        self.started.append(started)
        return started

    def install(self, target: Mapping[str, Any], fingerprint: str) -> dict[str, Any]:
        return stream_spawn.install_streamer(
            target, fingerprint, runner=self.runner, built=rls_build()
        )

    def pids(self, mode: str | None = None) -> list[int]:
        return [s.proc.pid for s in self.started if mode is None or s.mode == mode]


class RlsSshd(RelaySshd):
    """P12's private sshd, its config rendered from this card's template. sshd sets
    `SSH_CONNECTION` itself, so the streamer's laptop is 127.0.0.1 (`RLS_SSHD_LAPTOP`)."""

    def _prepare(self) -> None:
        super()._prepare()
        config = self._sshd_dir / "sshd_config"
        made = string.Template(RLS_TEMPLATE.read_text()).substitute(
            port=self.port, user=self.user, host_key=self._sshd_dir / "host_ed25519",
            pid_file=self._sshd_dir / "sshd.pid", robot_home=self.robot_home,
            authorized_keys=self._sshd_dir / "authorized_keys",
        )  # fmt: skip
        config.write_text(made)

    def runner(self) -> SshRunner:
        return SshRunner(home=self.laptop_home)


def rls_udp_ports() -> frozenset[int]:
    """Every local UDP port of this machine's network namespace (`/proc/net/udp{,6}`) but the
    proxy's own back sockets on 127.0.0.2 (open until the test closes the proxy): the kernel
    may hand one the very port number the laptop's socket on 127.0.0.1 had."""
    ports: set[int] = set()
    for name in _RLS_PROC_UDP:
        with contextlib.suppress(OSError):
            for line in Path(name).read_text().splitlines()[1:]:
                host, port = line.split()[1].rsplit(":", 1)
                if host != _RLS_PROXY_BACK_HEX:
                    ports.add(int(port, 16))
    return frozenset(ports)


async def rls_ports_gone(ports: Iterable[int], within: float) -> frozenset[int]:
    """Waits at most `within` for every port of `ports` to leave `/proc/net/udp`; what stayed."""
    wanted = frozenset(ports)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + within
    while wanted & rls_udp_ports() and loop.time() < deadline:
        await asyncio.sleep(_RLS_POLL_S)
    return wanted & rls_udp_ports()


def _rls_inodes(port: int) -> frozenset[str]:
    found: set[str] = set()
    for name in _RLS_PROC_UDP:
        with contextlib.suppress(OSError):
            for line in Path(name).read_text().splitlines()[1:]:
                cells = line.split()
                if int(cells[1].rsplit(":", 1)[1], 16) == port:
                    found.add(f"socket:[{cells[9]}]")
                    found.add(f"{name} local={cells[1]} remote={cells[2]} uid={cells[7]}")
    return frozenset(found)


def rls_udp_holders(port: int) -> list[str]:
    """Which of this user's processes hold the UDP socket on `port` ("pid name"), to say who
    kept a port open in a failure message."""
    inodes, held = _rls_inodes(port), []
    for fd_dir in Path("/proc").glob("[0-9]*/fd"):
        with contextlib.suppress(OSError):
            if any(os.readlink(fd) in inodes for fd in fd_dir.iterdir()):
                name = (fd_dir.parent / "comm").read_text().strip()
                held.append(f"{fd_dir.parent.name} {name}")
    return held + sorted(inodes)  # with the socket's addresses and owner uid


def rls_walk(home: Path) -> list[str]:
    """Every entry under the robot's HOME, relative, directories with a trailing `/`."""
    found: list[str] = []
    for folder, dirs, files in os.walk(home, followlinks=False):
        base = Path(folder).relative_to(home)
        found += [f"{base / name}/" for name in dirs] + [str(base / name) for name in files]
    return sorted(p.removeprefix("./") for p in found)


def rls_kill(pid: int) -> None:
    """SIGKILL a launch this test started: its whole group when it leads one (the stand-in's
    own session), else the process alone (the ssh client)."""
    if os.getpgid(pid) == pid:
        os.killpg(pid, signal.SIGKILL)
    else:
        os.kill(pid, signal.SIGKILL)


def rls_pid_gone(pid: int) -> bool:
    """The pid is gone or a zombie (its parent has not reaped it yet)."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return True
    return text[text.rindex(")") + 2 :].split()[0] == "Z"


# ---------------------------------------------------------------- the bench: the laptop's side

CANARY_DEVICE: Final = "solus_canary_device"
CANARY_REF: Final = "/solus/lib/" + CANARY_DEVICE
CANARY_VALUE: Final = 1234.5678
RLS_DOMAIN: Final = 231  # no publisher of ours there (the robot's reader sees only itself)
RLS_WAIT_S: Final = 15.0


class RlsProxy(RobotLinkProxy):
    """The P10-10 proxy, keeping what it blocked (a hello to replay), and able to put a datagram
    on the laptop's path as the robot's address would (an on-path forger)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.blocked_seen: list[tuple[Direction, bytes]] = []

    def _route(self, direction: Direction, data: bytes) -> None:
        if self.faults.block and direction in self.faults.directions:
            self.blocked_seen.append((direction, data))
        super()._route(direction, data)

    def inject_r2l(self, data: bytes) -> None:
        assert self._front is not None and self._client is not None
        self._front.sendto(data, self._client)


async def rls_until(ready: Callable[[], object], timeout: float = RLS_WAIT_S) -> None:
    async with asyncio.timeout(timeout):
        while not ready():
            await asyncio.sleep(0.02)


def rls_free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def rls_line(value: float) -> bytes:
    return json.dumps({"device_id": CANARY_DEVICE, "values": {"v": value}}).encode()


@dataclass
class RlsLogin:
    """How the laptop reaches the robot computer: its login, port and host key."""

    user: str = "rover_ops"
    port: int = 2222
    key: tuple[str, str] = ("", "")


@dataclass
class RlsBench:
    """One robot computer, its part, its install card and a session manager over the real
    resolver; `open` plans and starts a robot session as the bench service does."""

    w: Any
    robot: uuid.UUID
    brain: uuid.UUID
    ref: str
    part: uuid.UUID
    runner: Any
    streams: RlsStreams
    local: Any
    manager: SessionManager
    plumbing: TelemetryPlumbing
    login: RlsLogin
    lib_port: int
    home: Path  # the robot computer's HOME (the stand-in's scratch HOME, or the sshd's)
    proxies: list[RlsProxy] = field(default_factory=list)
    keys: list[bytes] = field(default_factory=list)
    faults: ProxyFaults = ProxyFaults()
    conns: list[Any] = field(default_factory=list)
    laptop: str = RLS_LAPTOP  # the proxy's back address: the laptop the streamer accepts

    @property
    def target(self) -> dict[str, Any]:
        return {"brain_id": str(self.brain), "host": "127.0.0.1", "user": self.login.user,
                "port": self.login.port}  # fmt: skip

    async def card(self, carrier: str = "udp") -> None:
        """An approved install card as P10-17 stores it, for the streamer this API builds."""
        build, w = rls_build(), self.w
        shown = {
            "brain_id": str(self.brain), "computer": f"{self.login.user}@127.0.0.1",
            "user": self.login.user, "sha256": build.sha256, "bytes": len(build.pyz),
            "carrier": carrier, "ros_workspace": None, "telemetry_port": self.lib_port,
            "cipher": "chacha20poly1305", "encoders": {"h264": None, "vp8": False, "jpeg": False},
            "distros": ["jazzy"], "python": "3.12.3",
        }  # fmt: skip
        w.db.add(ToolConfirmation(
            project_id=w.project.id, team_id=w.project.team_id, user_id=w.owner.id,
            tool=INSTALL_STREAMER, summary="Set up Live Bench streaming",
            status=ConfirmationStatus.APPROVED, created_at=utcnow(),
            args={"host_id": str(self.brain), "carrier": carrier, "shown": shown},
            expires_at=utcnow() + timedelta(hours=1),
        ))  # fmt: skip
        await w.db.commit()

    async def open(self) -> tuple[Any, Any]:
        """Plan (pure), then start a real session whose connection is the robot's link."""
        subject = await self.w.db.get(GraphEntity, self.robot)
        plan = await plan_session(self.local, self.w.db, self.w.project.id, subject, computers=True)
        actor = BenchActor(project_id=self.w.project.id, team_id=self.w.project.team_id,
                           user=self.w.owner, via="bench")  # fmt: skip
        runner, _ = await lp.plan_links(self.local, self.w.db, actor, plan)
        brain = next(b for b in plan.config.per_brain() if b.identity and
                     b.identity.device_ref == self.ref)  # fmt: skip
        document, held = brain.model_dump(mode="json"), list[Any]()

        async def open_conn() -> Any:
            held.append(await runner.open_robot(document, project_id=self.w.project.id,
                                                user_id=self.w.owner.id))  # fmt: skip
            self.conns.append(held[0])
            return held[0]

        record = await self.manager.start(
            self.w.project.id, mode="real", provider="robot", label="robot computer",
            open_conn=open_conn, owner_user_id=self.w.owner.id, device_refs=[self.ref],
            session_id=lp.session_for(runner),
        )  # fmt: skip
        return record, held[0]

    def out(self, record: Any) -> Any:
        return self.manager.get(self.w.project.id, record.id)

    def ingested(self, record: Any) -> int:
        return int(self.out(record).counts["ingested"])

    def row(self, record: Any) -> dict[str, Any]:
        links = self.out(record).links
        rows = [r for r in links if r["device_ref"] == self.ref]
        assert len(rows) == 1, (self.ref, links)
        return dict(rows[0])

    async def values(self) -> list[float]:
        view = await self.plumbing.get_recent_values(self.w.project.id, self.part)
        return [point.value for signal in view.signals for point in signal.points]

    async def pump(self, count: int, hz: float = 50.0, start: float | None = None) -> int:
        """`count` library lines at `hz` to the streamer's port: values `start + i`, else the
        canary every time."""
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as lib:
            for i in range(count):
                value = CANARY_VALUE if start is None else start + i
                lib.sendto(rls_line(value), ("127.0.0.1", self.lib_port))
                await asyncio.sleep(1.0 / hz)
        return count

    def set_faults(self, faults: ProxyFaults) -> None:
        self.faults = faults
        for proxy in self.proxies:
            proxy.set_faults(faults)

    async def streaming(self, count: int = 120) -> tuple[Any, Any]:
        """A session open over UDP with about `count` canary lines ingested on the part."""
        record, conn = await self.open()
        await rls_until(lambda: conn.transport.udp_up)
        await self.pump(count)
        await rls_until(lambda: self.ingested(record) >= count * 0.9)
        return record, conn


async def rls_robot(w: Any, login: RlsLogin, hosts: Any) -> tuple[uuid.UUID, uuid.UUID, str]:
    """A robot whose computer the owner connected and pinned: (robot, brain, ref)."""
    key_type, key = login.key
    facts = SshFacts(host="rover.local", address="127.0.0.1", user=login.user, port=login.port)
    brain = await connect_brain(w.db, w.project.id, w.owner.id, local=RlsBareLocal(hosts),
                                target_spec={"name": "Rover"}, key_type=key_type, key=key,
                                ssh=facts)  # fmt: skip
    await w.db.commit()
    hosts.pins[str(brain)] = (key_type, key)
    robot = (await holding_robots(w.db, w.project.id, w.owner.id, brain))[0].id
    _, current = await read_entity_config(w.db, w.project.id, robot)
    assert current is not None
    ref = next(i.device_ref for i in current.identity if i.binding and i.binding.kind == "ssh")
    assert ref is not None
    return robot, brain, ref


class RlsBareLocal:
    """The machine `connect_brain` checks (its id), onboarding's hosts; nothing else."""

    def __init__(self, hosts: Any) -> None:
        self.host_id, self._hosts = RLS_HOST_ID, hosts

    def hosts(self) -> Any:
        return self._hosts


async def rls_part(w: Any, robot: uuid.UUID) -> uuid.UUID:
    """The part the library's device id names (`external_ref`), held by the robot; the
    project's ROS domain set to one with no publisher."""
    part = GraphEntity(project_id=w.project.id, domain=Domain.PROJECT, kind="part",
                       origin="manual", name="Canary sensor", external_ref=CANARY_REF)  # fmt: skip
    w.db.add(part)
    await w.db.flush()
    w.db.add(GraphEdge(project_id=w.project.id, src_id=robot, dst_id=part.id,
                       relation_type="contains", domain_pair="project<->project",
                       origin="manual"))  # fmt: skip
    w.project.settings = {**(w.project.settings or {}), "ros_domain_id": RLS_DOMAIN}
    await w.db.commit()
    return part.id


def rls_spy_keys(monkeypatch: Any, kept: list[bytes]) -> None:
    """Every session key the laptop derives from, and each key derived, kept as bytes."""
    real = link_keys.derive_link_keys

    def spy(key: bytes | bytearray, link_id: bytes, salt: bytes | bytearray) -> Any:
        derived = real(key, link_id, salt)
        kept.append(bytes(key))
        found = (getattr(derived, n, None) for n in dir(derived) if not n.startswith("_"))
        kept.extend(bytes(v) for v in found if isinstance(v, bytes | bytearray) and len(v) >= 16)
        return derived

    monkeypatch.setattr(link_keys, "derive_link_keys", spy)


def rls_via_proxy(monkeypatch: Any, bench_of: Callable[[], RlsBench]) -> None:
    """The stored address resolved as the product does, after a proxy was put in front of the
    robot's UDP port (the laptop says hello to the proxy; its back is 127.0.0.2). Through real
    sshd the robot's laptop is `SSH_CONNECTION`'s client, 127.0.0.1, where the laptop's own port
    is taken and a rewritten port is a NAT the robot refuses (6.B24): no proxy there, the laptop
    reaches the robot directly."""
    real = lp._lp_udp

    async def via_proxy(host: str, port: int) -> Any:
        bench = bench_of()
        if bench.laptop != PROXY_BACK_HOST:
            return await real("127.0.0.1", port)
        proxy = RlsProxy(("127.0.0.1", port), seed=21, faults=bench.faults, back_host=bench.laptop)
        await proxy.start()
        bench.proxies.append(proxy)
        return await real("127.0.0.1", proxy.front_port)

    monkeypatch.setattr(lp, "_lp_udp", via_proxy)


@dataclass(frozen=True)
class RlsReach:
    """How the bench reaches the robot computer: the runner, the robot's HOME, the host key's
    fingerprint the installer is checked against, and what pins that key under a new brain."""

    runner: Any
    home: Path
    fingerprint: str = "SHA256:x"  # the stand-in checks nothing
    pin: Callable[[str], None] | None = None
    laptop: str = RLS_LAPTOP


@contextlib.asynccontextmanager
async def rls_bench_of(
    w: Any, hosts: Any, reach: RlsReach, engine: Any, monkeypatch: Any, login: RlsLogin
) -> AsyncIterator[RlsBench]:
    """The bench over `reach.runner` (the stand-in, or real ssh to the private sshd): the robot,
    its part, the streamer installed by its own installer, an approved card; ended whole."""
    holder: list[RlsBench] = []
    rls_via_proxy(monkeypatch, lambda: holder[0])
    runner, streams = reach.runner, RlsStreams(reach.runner)
    robot, brain, ref = await rls_robot(w, login, hosts)
    if reach.pin is not None:
        reach.pin(str(brain))
    part = await rls_part(w, robot)
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DbEntityResolver(
        async_sessionmaker(engine, expire_on_commit=False)))  # fmt: skip
    local = RlsLocal(hosts, streams)  # type: ignore[arg-type]  # the real facade, not its double
    holder.append(
        RlsBench(
            w,
            robot,
            brain,
            ref,
            part,
            runner,
            streams,
            local,
            SessionManager(plumbing),
            plumbing,
            login,
            rls_free_udp_port(),
            reach.home,
            laptop=reach.laptop,
        )
    )
    rls_spy_keys(monkeypatch, holder[0].keys)
    try:
        installed = await asyncio.to_thread(streams.install, holder[0].target, reach.fingerprint)
        assert installed["sha256"] == rls_build().sha256
        await holder[0].card("udp")
        yield holder[0]
    finally:
        await rls_end_bench(holder[0])


async def rls_end_bench(bench: RlsBench) -> None:
    await bench.manager.aclose_all()
    for conn in bench.conns:
        await conn.aclose()
    for proxy in bench.proxies:
        await proxy.aclose()
    if hasattr(bench.runner, "close"):
        await asyncio.to_thread(bench.runner.close)
    for started in bench.streams.started:
        await asyncio.to_thread(rls_end, started.proc)
