"""SOLUSDEV-330 P10-21: the P10 server acceptance against the REAL streamer (P10 spec P10-21).

The robot computer is the REAL streamer (`livebench.stream.build`), installed by its own
installer into a scratch robot HOME and launched by the REAL `livebench.stream.spawn` through the
no-ssh stand-in of `robot_link_sshd` (`/bin/sh -s` and the launch line as a local process with
`SSH_CONNECTION` set: `python3 -I -S -B <pyz> <nonce> link`, its stdio the link's process). The
laptop is the REAL `LinkRunner` (`plan_links`: the gates and the card read; `open_robot`: the
start token, the launch, `RobotLinkConnection`) over the test database, in a REAL
`SessionManager` over the real resolver; the robot's recording is pulled by the REAL
`RobotPulls` and pull client through the REAL pull-mode launch. The user-space proxy
(`robot_link_proxy`, its back on 127.0.0.2) sits between the two UDP ends. The numbers come from
a product source that needs no ROS: telemetry-library lines sent to the streamer's 127.0.0.1
port. No test seam is added to the streamer; no root, iptables, tc or namespace; nothing reaches
a host but 127.0.0.1; nothing restarts, flashes or moves hardware; no model is called.

Steps 1 and 3 to 10 of the card (step 2, the capture test, is `test_robot_link_capture.py`; the
private sshd, `test_robot_link_sshd.py`). The filing of a pulled segment into the run (P6's
converter, the merge) is a recording double here: the segments it receives are the robot's own
MCAP bytes, digest-checked by the pull client; the merge is P10-19's suite.
"""

# ruff: noqa: F401, F811 — the rigs' fixtures are imported into this namespace for pytest to find
from __future__ import annotations

import asyncio
import base64
import errno
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import pytest
from hardware_host_rig import HcKey, hc_identity, hc_keys, hc_room
from livebench.hardware.bus_ops import BusRefused
from livebench.hardware.channel import Frame
from livebench.hardware.motion import MOTION_PORTS
from livebench.stream.remote_bus import FrameFeed, LinkCanChannel, ListenOnlyChannel
from robot_link_proxy import ProxyFaults
from robot_link_sshd import (
    RLS_LAPTOP,
    RlsBench,
    RlsLogin,
    RlsReach,
    RlsStandIn,
    rls_bench_of,
    rls_build,
    rls_end,
    rls_kill,
    rls_pid_gone,
    rls_ports_gone,
    rls_udp_holders,
    rls_until,
    rls_walk,
)
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.hardware import ssh_hosts
from solus_api.hardware.config import TransportBinding, TransportKind
from solus_api.livebench.robot_link import link_recording as lr
from solus_api.livebench.robot_link import pull_routes
from solus_api.livebench.robot_link.link_types import (
    ACK_WAIT_S,
    HEARTBEAT_LOST_S,
    UDP_CLEAN_S,
    UDP_PROBE_S,
)
from solus_api.livebench.runs.recording_types import RobotPullOut
from solus_api.models import DataEvent, utcnow
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_bus_route import R12, _TbrHosts, tbr_hosts, tbr_lap
from test_hardware_bus_gate import _inspected_by, local
from test_hardware_bus_write import WriteLocal, _bw_args, _bw_card, wl
from test_hardware_run_routine_routed import (
    _thrr_park,
    _thrr_refused,
    _thrr_routed,
    _ThrrBench,
    _ThrrLocal,
    _ThrrRig,
    thrr_bench,
    thrr_laptop,
    thrr_rig,
)
from test_link_planning import TlpHosts, tlp_bound, tlp_hosts
from test_ssh_hosts import World

pytestmark = pytest.mark.skipif(
    __import__("shutil").which("ssh-keygen") is None or not Path("/usr/bin/python3").is_file(),
    reason="ssh-keygen or /usr/bin/python3 missing",
)

WAIT_S: Final = 20.0
PORTS_S: Final = 3.0  # every end path: both UDP ports gone within this
TOLERANCE_S: Final = 1.0  # a timer's bound plus the loop's and the processes' scheduling
CHILD: Final = Path(__file__).resolve().parents[1] / "robot_link_laptop_child.py"
MCAP_MAGIC: Final = b"\x89MCAP0\r\n"
RECORD_S: Final = 10.0


@pytest.fixture
async def rla_bench(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tmp_path: Path,
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[RlsBench]:  # fmt: skip
    home = tmp_path / "robot_home"
    home.mkdir(mode=0o700)
    login = RlsLogin(key=hc_keys["a"][:2])
    reach = RlsReach(RlsStandIn(home, tee=True), home)
    async with rls_bench_of(hc_room, tlp_hosts, reach, engine, monkeypatch, login) as bench:
        yield bench


def _rla_home(bench: RlsBench) -> Path:
    return bench.home


# ---------------------------------------------------------------- 1: numbers over UDP, resolved


async def test_step1_library_numbers_over_udp_land_on_their_part_and_the_row_reads_udp(
    rla_bench: RlsBench,
) -> None:
    record, conn = await rla_bench.open()
    await rls_until(lambda: conn.transport.udp_up)
    sending = asyncio.create_task(rla_bench.pump(400, start=1.0))
    try:
        await rls_until(lambda: rla_bench.ingested(record) >= 100)
        await rls_until(lambda: (rla_bench.row(record)["clock"] or {}).get("state") == "aligned")
        row = rla_bench.row(record)
    finally:
        sending.cancel()
        await asyncio.wait({sending})
    out = rla_bench.out(record)
    assert out.counts["unresolved"] == 0 and out.part_ids == [rla_bench.part]
    assert (row["carrier"], row["fallback_reason"], row["rejected"]) == ("udp", None, 0)
    assert row["rate_hz"] and row["rate_hz"] > 10 and row["dropped"] == 0
    assert row["lost_pct"] in (0, 0.0) and row["resolved"] is True
    assert row["clock"]["stamped_by"] == "device"
    values = await rla_bench.values()
    assert values and len(values) == len(set(values)) and min(values) >= 1.0
    if rla_bench.laptop == RLS_LAPTOP:  # the in-process bench: its packets crossed the proxy
        assert rla_bench.proxies and rla_bench.proxies[0].stats("r2l").forwarded > 0


# ------------------------------------------------- 3: wrong key, replay, forgery, strangers


def _rla_scratch(host: str = "127.0.0.1") -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((host, 0))
    sock.setblocking(False)
    return sock


def _rla_heard(sock: socket.socket) -> int:
    got = 0
    try:
        while True:
            got += len(sock.recv(4096))
    except BlockingIOError:
        return got


async def test_step3_forged_replayed_and_wrong_key_datagrams_are_rejected_and_land_nothing(
    rla_bench: RlsBench,
) -> None:
    record, conn = await rla_bench.streaming(60)
    proxy = rla_bench.proxies[0]
    real = proxy.captured("r2l")[-1]
    before, ingested = rla_bench.row(record)["rejected"], rla_bench.ingested(record)
    forged = real[:-1] + bytes([real[-1] ^ 0x01])  # its tag fails
    wrong_key = real[:20] + os.urandom(len(real) - 20)  # sealed under no key the laptop holds
    for data in (real, real, forged, wrong_key, os.urandom(len(real))):
        proxy.inject_r2l(data)
    await rls_until(lambda: rla_bench.row(record)["rejected"] >= before + 4)
    await asyncio.sleep(0.3)
    assert rla_bench.ingested(record) == ingested
    robot, laptop = proxy.target, conn.transport.udp_addresses[0]
    strangers = [_rla_scratch(), _rla_scratch(RLS_LAPTOP)]
    try:
        for sock in strangers:
            for data in (os.urandom(64), real, proxy.captured("l2r")[-1]):
                sock.sendto(data, robot)
                sock.sendto(data, laptop)
        await asyncio.sleep(1.0)
        assert [_rla_heard(sock) for sock in strangers] == [0, 0]
    finally:
        for sock in strangers:
            sock.close()
    assert conn.transport.carrier == "udp" and conn.transport.fallback_reason is None


async def test_step3_a_hello_replayed_from_another_port_before_the_real_one_gets_no_ack(
    rla_bench: RlsBench,
) -> None:
    rla_bench.set_faults(ProxyFaults(block=True, directions=frozenset({"l2r"})))
    opening = asyncio.create_task(rla_bench.open())
    stranger = _rla_scratch(RLS_LAPTOP)
    try:
        await rls_until(lambda: rla_bench.proxies and rla_bench.proxies[0].blocked_seen, WAIT_S)
        proxy = rla_bench.proxies[0]
        stranger.sendto(proxy.blocked_seen[0][1], proxy.target)
        await asyncio.sleep(0.5)
        assert _rla_heard(stranger) == 0
        rla_bench.set_faults(ProxyFaults())
        record, conn = await asyncio.wait_for(opening, WAIT_S)
        await rls_until(lambda: conn.transport.udp_up, ACK_WAIT_S)
        await rla_bench.pump(40)
        await rls_until(lambda: rla_bench.ingested(record) >= 30)
        assert _rla_heard(stranger) == 0 and conn.transport.fallback_reason is None
    finally:
        stranger.close()
        if not opening.done():
            opening.cancel()
        await asyncio.wait({opening})


# ------------------------------------------------------------- 4: UDP blocked, back, SSH only


async def test_step4_udp_blocked_moves_to_ssh_then_back_to_udp_with_no_duplicate(
    rla_bench: RlsBench,
) -> None:
    rla_bench.set_faults(ProxyFaults(block=True))
    record, conn = await rla_bench.open()
    await rls_until(lambda: conn.transport.carrier == "ssh", ACK_WAIT_S + TOLERANCE_S)
    sending = asyncio.create_task(rla_bench.pump(1200, start=1.0))
    try:
        await rls_until(lambda: rla_bench.ingested(record) >= 50)  # a row forms at its first packet
        assert rla_bench.row(record)["fallback_reason"] == "udp_silent"  # "UDP did not arrive"
        rla_bench.set_faults(ProxyFaults())
        back = UDP_PROBE_S + UDP_CLEAN_S + TOLERANCE_S
        await rls_until(lambda: conn.transport.carrier == "udp" and conn.transport.udp_up, back)
        row = rla_bench.row(record)
        await asyncio.sleep(1.0)
    finally:
        sending.cancel()
        await asyncio.wait({sending})
    assert row["carrier"] == "udp" and row["fallback_reason"] is None
    values = await rla_bench.values()
    assert len(values) == len(set(values)), "a line was ingested twice across the carriers"


def _rla_udp_ports_of(pid: int) -> set[int]:
    """The UDP ports a process holds: its socket inodes matched in `/proc/net/udp{,6}`."""
    held = set()
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            link = os.readlink(fd)
        except OSError:
            continue
        if link.startswith("socket:["):
            held.add(link[8:-1])
    ports = set()
    for name in ("/proc/net/udp", "/proc/net/udp6"):
        for line in Path(name).read_text().splitlines()[1:]:
            if (parts := line.split())[9] in held:
                ports.add(int(parts[1].rsplit(":", 1)[1], 16))
    return ports


async def test_step4_the_cards_ssh_only_never_opens_a_link_udp_socket(
    rla_bench: RlsBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    await rla_bench.card("ssh_only")
    made: list[int] = []
    real_socket = socket.socket

    class _Spy(socket.socket):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            made.append(int(self.type))

    monkeypatch.setattr(socket, "socket", _Spy)
    record, conn = await rla_bench.open()
    monkeypatch.setattr(socket, "socket", real_socket)
    await rla_bench.pump(60)
    await rls_until(lambda: rla_bench.ingested(record) >= 50)
    assert conn.transport.carrier == "ssh" and conn.transport.udp_addresses is None
    assert rla_bench.row(record)["fallback_reason"] == "ssh_only"
    assert int(socket.SOCK_DGRAM) not in made and rla_bench.proxies == []
    streamer = rla_bench.streams.pids("link")[-1]
    assert _rla_udp_ports_of(streamer) == {rla_bench.lib_port}  # the library's port alone


# --------------------------------------------- 5 and 6: the robot's recording, pull, leftovers


class RlaCaptures:
    """What `RobotPulls` reads of the app's run captures: the run recording the session."""

    def __init__(self, spool: Path, manager: Any) -> None:
        self.spool_dir, self.active, self.bench_sessions = spool, dict[Any, Any](), manager
        self.now: tuple[uuid.UUID, Any] | None = None

    def recording_of(self, session_id: uuid.UUID) -> tuple[uuid.UUID, Any] | None:
        return self.now

    def start(self, run_id: uuid.UUID, user_id: uuid.UUID) -> None:
        """A run of `user_id` recording the session: the recorder as the link's poller reads it
        (the devices the robot keeps are skipped on the laptop, then kept or lost)."""
        recorder = SimpleNamespace(
            user_id=user_id, skip_devices=lambda *a: None, kept_skipped=lambda *a: None,
            lose_skipped=lambda *a: 0,
        )  # fmt: skip
        self.now, self.active = (run_id, recorder), {**self.active, run_id: recorder}

    def stop(self) -> None:
        run_id = self.now[0] if self.now is not None else None
        self.now, self.active = None, {k: v for k, v in self.active.items() if k != run_id}

    def video_sink(self, session_id: uuid.UUID, row: Any) -> None:
        return None


class RlaFiling:
    """The filing seam: each pulled segment's first bytes and the states written; `hold_first`
    holds the first segment's filing until the test releases it."""

    def __init__(self, hold_first: bool = False) -> None:
        self.states, self.heads = list[str](), list[bytes]()
        self.last: RobotPullOut | None = None
        self.filing, self.hold = asyncio.Event(), asyncio.Event()
        self.hold_first = hold_first

    async def write_state(self, target: Any, robot: RobotPullOut, *, changed: bool) -> None:
        self.states.append(robot.state)
        self.last = robot

    async def file(self, target: Any, pulled: Any, confirm: Any, robot_at: Any) -> Any:
        self.heads.append(Path(pulled.path).read_bytes()[:8])
        if self.hold_first and not self.filing.is_set():
            self.filing.set()
            await asyncio.wait_for(self.hold.wait(), WAIT_S)
        await confirm()
        return robot_at(0, 0)

    def forget(self, run_id: uuid.UUID) -> None:
        return None


def _rla_pulls(bench: RlsBench, engine: AsyncEngine, tmp: Path, filing: RlaFiling) -> Any:
    captures = RlaCaptures(tmp / "spool", bench.manager)
    captures.spool_dir.mkdir()
    maker = async_sessionmaker(engine, expire_on_commit=False)
    return lr.RobotPulls(maker, bench.local, captures, object(), conversions=None,
                         ttl_seconds=3600, filing=filing)  # fmt: skip


def _rla_copy(bench: RlsBench) -> RobotPullOut:
    return RobotPullOut(brain_id=bench.brain, state="left", bytes_done=0, bytes_total=0,
                        segments_done=0, segments_total=0, stopped_reason=None, filled_ms=0,
                        filled_gaps=0, updated_at=utcnow())  # fmt: skip


async def test_step5_a_recorded_run_is_pulled_interrupted_resumed_and_written_up_after_it(
    rla_bench: RlsBench, engine: AsyncEngine, tmp_path: Path, tlp_bound: SimpleNamespace
) -> None:
    filing = RlaFiling(hold_first=True)
    pulls = tlp_bound.robot_pulls = _rla_pulls(rla_bench, engine, tmp_path, filing)
    written: list[tuple[uuid.UUID, uuid.UUID]] = []
    try:
        record, _conn = await rla_bench.streaming(40)
        run_id, folder = uuid.uuid4(), _rla_home(rla_bench) / ".solus" / "recordings"
        pulls.captures.start(run_id, rla_bench.w.owner.id)
        await rls_until(lambda: (folder / str(run_id)).is_dir())
        await rla_bench.pump(int(RECORD_S * 50))
        pulls.captures.stop()
        pulls.after_pull(lambda p, r: written.append((p, r)))(rla_bench.w.project.id, run_id)
        await asyncio.wait_for(filing.filing.wait(), WAIT_S)
        assert written == []  # the write-up waits for the pull
        rls_kill(rla_bench.streams.pids("pull")[-1])  # the pull's process
        filing.hold.set()
        await asyncio.wait_for(pulls.idle(), WAIT_S)
        assert filing.states[-1] != "done" and (folder / str(run_id)).is_dir()
        assert written == [(rla_bench.w.project.id, run_id)]  # once, after the pull ended
        assert filing.last is not None
        resumed = await pulls.pull_now(project_id=rla_bench.w.project.id, run_id=run_id,
                                       user_id=rla_bench.w.owner.id, robot=filing.last)  # fmt: skip
        assert resumed.word == "started"
        await asyncio.wait_for(pulls.idle(), WAIT_S)
        assert filing.states[-1] == "done" and len(written) == 1
        assert filing.heads and all(head == MCAP_MAGIC for head in filing.heads)
        await rls_until(lambda: not (folder / str(run_id)).exists(), WAIT_S)
    finally:
        await pulls.aclose()


async def _rla_crashed_run(bench: RlsBench) -> uuid.UUID:
    """A session recording on the robot whose streamer is SIGKILLed: its run is left there."""
    record, conn = await bench.streaming(40)
    run_id = uuid.uuid4()
    answer = await conn.send_record(run_id)
    assert answer.ok and answer.run == run_id
    await bench.pump(100)
    os.kill(bench.streams.pids("link")[-1], signal.SIGKILL)
    await asyncio.wait_for(conn.wait_ended(), WAIT_S)
    await bench.manager.stop(bench.w.project.id, record.id)
    return run_id


async def test_step6_a_crash_leaves_the_run_listed_at_the_next_start_and_r2_and_r4_work(
    rla_bench: RlsBench, engine: AsyncEngine, tmp_path: Path, tlp_bound: SimpleNamespace
) -> None:
    filing = RlaFiling()
    pulls = _rla_pulls(rla_bench, engine, tmp_path, filing)
    folder, w = _rla_home(rla_bench) / ".solus" / "recordings", rla_bench.w
    try:
        pulled, deleted = await _rla_crashed_run(rla_bench), await _rla_crashed_run(rla_bench)
        tlp_bound.robot_pulls = pulls
        _record, conn = await rla_bench.open()
        left = {item.run for item in conn.transport.control.hello.leftovers}
        assert {pulled, deleted} <= left and (folder / str(pulled)).is_dir()
        started = await pulls.pull_now(
            project_id=w.project.id, run_id=pulled, user_id=w.owner.id, robot=_rla_copy(rla_bench)
        )  # R2
        assert started.word == "started"
        await asyncio.wait_for(pulls.idle(), WAIT_S)
        # The crash cut the run inside its first segment, which "a crash loses" (spec 1.12): the
        # pull ends done with nothing to file, and the robot keeps the folder ("never
        # auto-delete") until R4 removes it.
        assert filing.states[-1] == "done" and filing.heads == []
        assert rls_walk(folder / str(pulled)) == [".lock", "000000.open", "meta.json"]
        gated = await ssh_hosts.target(
            w.db, w.project.id, w.owner.id, rla_bench.local, rla_bench.brain
        )  # R4's gate, then its call
        for run_id in (pulled, deleted):
            removed = await pull_routes._pr_rec_delete(pulls, rla_bench.local, gated, run_id)
            # one unfinished segment each: an `.open` file is counted like a closed one
            assert removed == 1 and not (folder / str(run_id)).exists()
    finally:
        await pulls.aclose()


# --------------------------------------------------- 7: no write reaches a bus behind a computer


class _RlaPort:
    """A relayed serial port that counts every byte a driver would write to it."""

    kind = TransportKind.USB_SERIAL
    identity = TransportBinding(kind=TransportKind.USB_SERIAL, binding="ttyUSB0")
    written = bytearray()

    def send(self, frame: Frame) -> None:
        self.written += frame.payload

    def recv(self, max_bytes: int = 4096) -> Frame | None:
        return None

    def flush_input(self) -> None:
        return None

    def close(self) -> None:
        return None


def test_step7_a_listening_session_sends_no_byte_and_can_behind_a_computer_sends_no_frame() -> None:
    port, refused = _RlaPort(), list[bool]()
    port.written = bytearray()
    polled = ListenOnlyChannel(port, None, on_refused=lambda: refused.append(True))
    with pytest.raises(OSError) as said:
        polled.send(Frame(b"\xff\xff\x01\x02\x01\xfb"))  # a polling driver's read request
    assert said.value.errno == errno.EPERM and port.written == b"" and refused == [True]
    binding = TransportBinding(kind=TransportKind.USB_CAN, binding="can0")
    can, feed = LinkCanChannel(binding, FrameFeed()), FrameFeed()
    with pytest.raises(OSError) as said:
        can.send(Frame(b"\x01\x02", address="0x123"))
    assert said.value.errno == errno.EPERM and feed.get(0.01) is None
    with pytest.raises(BusRefused):
        MOTION_PORTS.port_for("ssh:" + "B" * 43, uuid.uuid4(), uuid.uuid4())


async def test_step7_bus_write_and_run_routine_refuse_an_adapter_behind_a_robot_computer(
    engine: AsyncEngine, hc_room: World, hc_keys: dict[str, Any], hosts: _TbrHosts,
    laptop: _ThrrLocal, rig: _ThrrRig, bench: _ThrrBench, wl: WriteLocal,
) -> None:  # fmt: skip
    """The owner's robot with a servo adapter behind the computer they connected and a live
    session holding it: with the second switch off (this branch's default) both tools refuse
    with their existing R12 sentence, open no bus, reach no relay and start no run."""
    scene = await _thrr_routed(hc_room, hc_keys, hosts, bench)
    _inspected_by(hc_room)
    wl.refs = []  # nothing plugged into this computer: the adapter is only behind the computer
    with pytest.raises(ToolException) as said:
        await _bw_card(engine, hc_room, wl).stored_args(_bw_args())
    assert (str(said.value), said.value.code) == (R12, ToolErrorCode.UNAVAILABLE)
    _, parked = await _thrr_park(engine, scene, laptop, bench)
    assert _thrr_refused(parked) == (R12, ToolErrorCode.UNAVAILABLE)
    assert wl.opens == [] and rig.calls == [] and scene.runs == [] and hosts.calls == []


# ---------------------------------------------------------- 8: the ports close on every end path


async def _rla_end(bench: RlsBench, record: Any, conn: Any, path: str) -> None:
    pid = bench.streams.pids("link")[-1]
    if path == "stop":
        await bench.manager.stop(bench.w.project.id, record.id)
    elif path == "crash":
        os.kill(pid, signal.SIGKILL)  # the streamer alone
    elif path == "app_exit":
        await bench.manager.aclose_all()
    else:  # "ssh_drop": the launched process's whole group killed, as ssh dropping
        os.killpg(pid, signal.SIGKILL)


@pytest.mark.parametrize("path", ["stop", "crash", "app_exit", "ssh_drop"])
async def test_step8_both_udp_ports_close_within_3_s_on_every_end_path(
    rla_bench: RlsBench, path: str
) -> None:
    record, conn = await rla_bench.streaming(30)
    named = {conn.transport.udp_addresses[0][1]: "laptop", rla_bench.proxies[0].target[1]: "robot"}
    await _rla_end(rla_bench, record, conn, path)
    stayed = {named[p]: rls_udp_holders(p) for p in await rls_ports_gone(named, PORTS_S)}
    assert stayed == {}, (stayed, os.getpid(), conn.transport.udp_closed)
    await asyncio.wait_for(conn.wait_ended(), WAIT_S)


async def _rla_child(home: Path, port: int) -> tuple[asyncio.subprocess.Process, dict[str, int]]:
    child = await asyncio.create_subprocess_exec(
        sys.executable, str(CHILD), str(home), str(port), stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, cwd=CHILD.parent, start_new_session=True,
    )  # fmt: skip
    assert child.stdout is not None
    line = await asyncio.wait_for(child.stdout.readline(), WAIT_S)
    return child, json.loads(line)


async def _rla_reap(child: asyncio.subprocess.Process, streamer: int) -> None:
    if child.returncode is None:
        child.kill()
        await asyncio.wait_for(child.wait(), WAIT_S)
    if not rls_pid_gone(streamer):  # never left behind, whatever failed above
        os.killpg(streamer, signal.SIGKILL)


@pytest.mark.parametrize("how", ["killed", "heartbeat_stopped"])
async def test_step8_when_the_api_process_dies_the_streamer_exits_and_its_port_closes(
    tmp_path: Path, how: str
) -> None:
    """The laptop half in a child process: SIGKILLed (its pipes close: end of input), or
    SIGSTOPped (nothing closes; the heartbeat stops: the streamer's own backstop)."""
    home = tmp_path / "robot_home"
    home.mkdir(mode=0o700)
    streams = __import__("robot_link_sshd").RlsStreams(RlsStandIn(home, laptop="127.0.0.1"))
    target = {"brain_id": str(uuid.uuid4()), "host": "127.0.0.1", "user": "robot", "port": 22}
    await asyncio.to_thread(streams.install, target, "SHA256:x")
    child, said = await _rla_child(home, __import__("robot_link_sshd").rls_free_udp_port())
    try:
        os.kill(child.pid, signal.SIGKILL if how == "killed" else signal.SIGSTOP)
        bound = (PORTS_S if how == "killed" else 0.0) + HEARTBEAT_LOST_S + PORTS_S
        assert await rls_ports_gone({said["robot_port"]}, bound) == frozenset()
        await rls_until(lambda: rls_pid_gone(said["streamer_pid"]), PORTS_S)
    finally:
        await _rla_reap(child, said["streamer_pid"])


# ------------------------------------------------ 9 and 10: the footprint, and the key never leaks


def _rla_allowed(sha: str, path: str) -> bool:
    fixed = {".solus/", ".solus/stream/", f".solus/stream/{sha}.pyz", ".solus/stream/run/",
             ".solus/recordings/"}  # fmt: skip
    return path in fixed


async def test_step9_the_robots_footprint_after_a_session_is_only_its_own_paths(
    rla_bench: RlsBench,
) -> None:
    record, _conn = await rla_bench.streaming(30)
    await rla_bench.manager.stop(rla_bench.w.project.id, record.id)
    await rls_until(lambda: all(rls_pid_gone(p) for p in rla_bench.streams.pids()))
    found = rls_walk(_rla_home(rla_bench))
    assert [p for p in found if not _rla_allowed(rls_build().sha256, p)] == [], found


def _rla_marks(keys: list[bytes]) -> list[str]:
    marks = []
    for key in keys:
        marks += [key.hex(), key.hex().upper(), base64.b64encode(key).decode().rstrip("=")]
        marks += [base64.urlsafe_b64encode(key).decode().rstrip("="), repr(key)[2:-1]]
    return marks


async def test_step10_the_session_key_never_leaks_into_logs_events_records_or_reprs(
    rla_bench: RlsBench, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    record, conn = await rla_bench.streaming(60)
    facts, out = json.dumps(conn.device_facts, default=str), rla_bench.out(record)
    reprs = " ".join(repr(o) for o in (conn, conn.transport, conn.transport.control))
    await rla_bench.manager.stop(rla_bench.w.project.id, record.id)
    rows = await rla_bench.w.db.scalars(select(DataEvent))
    events = json.dumps([(e.event_type, e.payload) for e in rows], default=str)
    logged = "\n".join(f"{r.getMessage()} {r.args!r} {r.exc_text or ''}" for r in caplog.records)
    texts = {"logs": logged, "events": events, "record": out.model_dump_json(), "facts": facts,
             "reprs": reprs}  # fmt: skip
    marks = _rla_marks(rla_bench.keys)
    assert rla_bench.keys and all(len(mark) >= 16 for mark in marks)
    assert {name: [m for m in marks if m in text] for name, text in texts.items()} == dict.fromkeys(
        texts, []
    )
    assert "bench.robot_link_ended" in events
