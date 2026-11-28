"""SOLUSDEV-330 P10 review r1: how `LinkRunner` starts a robot computer's link
(`livebench/robot_link/link_planning.py`; P10 spec 1.8, 1.10, 1.14, 1.16).

- A stored address that is a name is resolved numerically once, off the loop and bounded; a name
  that does not resolve leaves the link on SSH (the transport's suite), never a failed start.
- A relayed serial board adds no `link` entry: the computer's row facts survive the merge.
- One opener per person and robot computer: a second start while the first is opening is one
  fixed 409 before any ssh; the guard is released on every end of the first.
- What `_open_link` spawned it ends, by the process's own handle, when the start fails or is
  cancelled before the link owns the process.

The rig is `test_link_planning`'s: no ssh, no relay, no decoder child, loopback only.
"""

# ruff: noqa: F401, F811 — the rig's fixtures are imported into this namespace for pytest to find
from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
import threading
import uuid
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from hardware_host_rig import HcHosts, HcKey, hc_fake, hc_identity, hc_keys, hc_room
from livebench.stream.spawn import StreamerStartError
from robot_link_peer import PEER_SHA
from solus_api.core.errors import APIError
from solus_api.hardware import local_runtime as lr
from solus_api.hardware.ssh_host_facts import SshFacts
from solus_api.hardware.ssh_hosts import connect_brain, holding_robots
from solus_api.hardware.store import read_entity_config
from solus_api.livebench.bench_session_index import link_facts_of
from solus_api.livebench.robot_link import link_connection as lc
from solus_api.livebench.robot_link import link_events
from solus_api.livebench.robot_link import link_planning as lp
from solus_api.livebench.robot_link.link_connection import RobotLinkConnection
from solus_api.livebench.robot_link.link_types import LinkRowFacts
from solus_api.models import GraphEntity
from test_bench_router import TapConn
from test_link_planning import (
    TlpHosts,
    TlpLocal,
    TlpRobot,
    TlpStarted,
    TlpStreams,
    tlp_actor,
    tlp_behind,
    tlp_bound,
    tlp_card,
    tlp_document,
    tlp_hosts,
    tlp_local,
    tlp_peer,
    tlp_plan,
    tlp_robot,
    tlp_streams,
)
from test_ssh_hosts import World

pytestmark = pytest.mark.skipif(
    __import__("shutil").which("ssh-keygen") is None, reason="ssh-keygen missing"
)

WAIT_S = 5.0
SSH_REF = "ssh:" + "A" * 43


async def _xls_until(ready: Callable[[], bool]) -> None:
    async with asyncio.timeout(WAIT_S):
        while not ready():
            await asyncio.sleep(0.01)


async def _xls_open(runner: Any, plan: Any, ref: str, w: World) -> Any:
    return await runner.open_robot(tlp_document(plan, ref), project_id=w.project.id,
                                   user_id=w.owner.id)  # fmt: skip


async def _xls_runner(w: World, key: HcKey, hosts: TlpHosts, local: TlpLocal,
                      **card: Any) -> tuple[Any, Any, TlpRobot]:  # fmt: skip
    rover = await tlp_robot(w, key, hosts)
    await tlp_card(w, rover.brain, **card)
    plan = await tlp_plan(w, local, rover.robot)
    runner, _ = await lp.plan_links(local, w.db, tlp_actor(w), plan)
    return runner, plan, rover


# ------------------------------------------------------------------- A: a name, resolved once


async def test_a_numeric_address_passes_and_a_name_is_resolved_to_a_number() -> None:
    assert await lp._lp_udp("127.0.0.1", 5005) == [("127.0.0.1", 5005)]
    answers = await lp._lp_udp("localhost", 5005)
    assert answers and all(ipaddress.ip_address(h).is_loopback and p == 5005 for h, p in answers)


def _xls_dual_stack(monkeypatch: pytest.MonkeyPatch) -> None:
    """`localhost` answering ::1 first, as macOS and Fedora do, then 127.0.0.1 (the peer's)."""
    loop = asyncio.get_running_loop()
    real = loop.getaddrinfo

    async def answers(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        if host != "localhost" or kwargs.get("type") != socket.SOCK_DGRAM:  # the DB's is TCP
            return await real(host, port, *args, **kwargs)
        v6, v4, dgram = socket.AF_INET6, socket.AF_INET, socket.SOCK_DGRAM
        return [
            (v6, dgram, 17, "", ("::1", port, 0, 0)), (v6, dgram, 17, "", ("::2", port, 0, 0)),
            (v4, dgram, 17, "", ("127.0.0.1", port)), (v4, dgram, 17, "", ("127.0.0.2", port)),
        ]  # fmt: skip

    monkeypatch.setattr(loop, "getaddrinfo", answers)


async def test_a_name_gives_each_familys_first_answer_in_the_resolvers_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """K34 c: never one family by accident: ssh may have connected over either."""
    _xls_dual_stack(monkeypatch)
    assert await lp._lp_udp("localhost", 5005) == [("::1", 5005), ("127.0.0.1", 5005)]


async def test_a_name_that_does_not_resolve_raises_oserror() -> None:
    with pytest.raises(OSError):
        await lp._lp_udp("no-such-host.invalid", 5005)


async def test_a_resolver_that_hangs_is_cut_at_the_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def hanging(*_args: Any, **_kw: Any) -> Any:
        release.wait(WAIT_S)
        raise socket.gaierror(socket.EAI_AGAIN, "late")

    monkeypatch.setattr(lp, "LINK_RESOLVE_S", 0.05)
    monkeypatch.setattr(socket, "getaddrinfo", hanging)
    try:
        async with asyncio.timeout(WAIT_S):
            with pytest.raises(OSError):
                await lp._lp_udp("rover.local", 5005)
    finally:
        release.set()


@pytest.mark.parametrize("dual_stack", [False, True], ids=["v4", "v6-answered-first"])
async def test_a_computer_stored_as_localhost_streams_over_udp(
    dual_stack: bool, hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts,
    tlp_local: TlpLocal, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The streamer binds the address ssh connected over (127.0.0.1): a resolver that answers
    ::1 first (K34 c) still streams over UDP, never `udp_silent`."""
    brain = await connect_brain(
        hc_room.db, hc_room.project.id, hc_room.owner.id, local=TlpLocal(TlpHosts(), TlpStreams()),
        target_spec={"name": "Rover"}, key_type=hc_keys["a"][0], key=hc_keys["a"][1],
        ssh=SshFacts(host="rover.local", address="localhost", user="rover_ops", port=2222),
    )  # fmt: skip
    await hc_room.db.commit()
    tlp_hosts.pins[str(brain)] = (hc_keys["a"][0], hc_keys["a"][1])
    robot = (await holding_robots(hc_room.db, hc_room.project.id, hc_room.owner.id, brain))[0].id
    _, current = await read_entity_config(hc_room.db, hc_room.project.id, robot)
    assert current is not None
    ref = next(i.device_ref for i in current.identity if i.binding and i.binding.kind == "ssh")
    assert ref is not None
    await tlp_card(hc_room, brain, carrier="udp")
    plan = await tlp_plan(hc_room, tlp_local, robot)
    if dual_stack:
        _xls_dual_stack(monkeypatch)
    async with tlp_peer(monkeypatch):
        runner, _ = await lp.plan_links(tlp_local, hc_room.db, tlp_actor(hc_room), plan)
        conn = await _xls_open(runner, plan, ref, hc_room)
        try:
            await _xls_until(lambda: conn.transport.udp_up)
            addresses = conn.transport.udp_addresses
            assert addresses is not None and addresses[1][0] == "127.0.0.1"
            assert conn.transport.fallback_reason is None and conn.transport.carrier == "udp"
        finally:
            await conn.aclose()


# --------------------------------------------------------- C: a relayed board beside its computer


async def test_a_relayed_board_leaves_the_computers_row_facts_in_the_merged_table(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
) -> None:  # fmt: skip
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts, tlp_behind("usb_serial", "RELAY1"))
    await tlp_card(hc_room, rover.brain)
    plan = await tlp_plan(hc_room, tlp_local, rover.robot)
    runner, _ = await lp.plan_links(tlp_local, hc_room.db, tlp_actor(hc_room), plan)
    relayed = await _xls_open(runner, plan, "usb:RELAY1", hc_room)
    link = TapConn()
    row = LinkRowFacts(carrier="udp", late=3, fallback_reason="udp_silent")
    link.device_facts = {"link": {SSH_REF: row}}
    try:
        read = link_facts_of(lr.BrainsConnection([link, relayed]))
        assert read == {SSH_REF: row}
    finally:
        await relayed.aclose()


# ------------------------------------------------------------- E: one opener a robot computer


class _XlsBlocking(TlpStreams):
    """A launch that waits for the test, then fails or answers as `TlpStreams` does."""

    def __init__(self) -> None:
        super().__init__()
        self.release = threading.Event()

    def spawn_streamer(self, target: dict[str, Any], fp: str, sha: str, mode: str = "link") -> Any:
        self.calls.append(("launching",))
        if not self.release.wait(WAIT_S):
            raise AssertionError("the test never released the launch")
        return super().spawn_streamer(target, fp, sha, mode)


@pytest.fixture
def xls_blocking() -> _XlsBlocking:
    return _XlsBlocking()


def _xls_spawns(streams: TlpStreams) -> int:
    return streams.names().count("launching")


async def test_a_second_start_while_the_first_opens_is_409_before_any_ssh_or_token(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, xls_blocking: _XlsBlocking,
) -> None:  # fmt: skip
    local = TlpLocal(tlp_hosts, xls_blocking)
    xls_blocking.spawn_error = StreamerStartError("timeout")
    runner, plan, rover = await _xls_runner(hc_room, hc_keys["a"], tlp_hosts, local)
    first = asyncio.create_task(_xls_open(runner, plan, rover.ref, hc_room))
    try:
        await _xls_until(lambda: _xls_spawns(xls_blocking) == 1)
        with pytest.raises(APIError) as second:
            await _xls_open(runner, plan, rover.ref, hc_room)
        assert (second.value.status_code, second.value.message) == (409, lp.LINK_OPENING)
        assert _xls_spawns(xls_blocking) == 1
        assert len(lp.LINK_STARTS._seen[hc_room.owner.id]) == 1  # the refusal took no token
    finally:
        xls_blocking.release.set()
        with pytest.raises(APIError) as failed:
            await asyncio.wait_for(first, WAIT_S)
    assert failed.value.message == lp.LINK_START_FAILED
    with pytest.raises(APIError) as again:  # the failure released the guard: a new start spawns
        await _xls_open(runner, plan, rover.ref, hc_room)
    assert again.value.message == lp.LINK_START_FAILED and _xls_spawns(xls_blocking) == 2


async def test_a_cancelled_first_start_releases_the_guard(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, xls_blocking: _XlsBlocking,
) -> None:  # fmt: skip
    local = TlpLocal(tlp_hosts, xls_blocking)
    runner, plan, rover = await _xls_runner(hc_room, hc_keys["a"], tlp_hosts, local)
    first = asyncio.create_task(_xls_open(runner, plan, rover.ref, hc_room))
    await _xls_until(lambda: _xls_spawns(xls_blocking) == 1)
    first.cancel()
    xls_blocking.release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(first, WAIT_S)
    await _xls_until(lambda: "end" in xls_blocking.names())
    xls_blocking.spawn_error = StreamerStartError("timeout")
    with pytest.raises(APIError) as next_start:
        await _xls_open(runner, plan, rover.ref, hc_room)
    assert next_start.value.message == lp.LINK_START_FAILED and _xls_spawns(xls_blocking) == 2


async def test_another_person_on_the_same_computer_is_not_refused_by_the_guard(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, xls_blocking: _XlsBlocking,
) -> None:  # fmt: skip
    local = TlpLocal(tlp_hosts, xls_blocking)
    xls_blocking.spawn_error = StreamerStartError("timeout")
    runner, plan, rover = await _xls_runner(hc_room, hc_keys["a"], tlp_hosts, local)
    other = lp.LinkRunner(local, actor=tlp_actor(hc_room, hc_room.mate), plan=plan,
                          gates=runner._gates, bind=hc_room.db.bind)  # fmt: skip
    first = asyncio.create_task(_xls_open(runner, plan, rover.ref, hc_room))
    try:
        await _xls_until(lambda: _xls_spawns(xls_blocking) == 1)
        theirs = asyncio.create_task(_xls_open(other, plan, rover.ref, hc_room))
        await _xls_until(lambda: _xls_spawns(xls_blocking) == 2)
    finally:
        xls_blocking.release.set()
    for task in (first, theirs):
        with pytest.raises(APIError) as failed:
            await asyncio.wait_for(task, WAIT_S)
        assert failed.value.message == lp.LINK_START_FAILED


# ------------------------------------------------------------ G: what was spawned is ended


async def _xls_broken_process(_started: Any) -> Any:
    raise RuntimeError("the pipes could not be attached")


async def test_a_failure_before_the_link_owns_the_process_ends_it(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_streams: TlpStreams, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setattr(lp, "LINK_SEAMS", lp.LinkSeams(process=_xls_broken_process))
    runner, plan, rover = await _xls_runner(hc_room, hc_keys["a"], tlp_hosts, tlp_local)
    with pytest.raises(APIError) as refused:
        await _xls_open(runner, plan, rover.ref, hc_room)
    assert (refused.value.status_code, refused.value.message) == (503, lp.LINK_START_FAILED)
    assert tlp_streams.names().count("end") == 1
    assert tlp_streams.names()[-3:] == ["spawn", "end", "exit_error"]


async def test_a_link_that_cannot_be_built_ends_its_process(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_streams: TlpStreams, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    def unbuildable(*_args: Any, **_kw: Any) -> Any:
        raise ValueError("no decoder")

    async with tlp_peer(monkeypatch):
        monkeypatch.setattr(lc, "RobotLinkConnection", unbuildable)
        runner, plan, rover = await _xls_runner(hc_room, hc_keys["a"], tlp_hosts, tlp_local)
        with pytest.raises(APIError) as refused:
            await _xls_open(runner, plan, rover.ref, hc_room)
    assert refused.value.message == lp.LINK_START_FAILED
    assert tlp_streams.names().count("end") == 1


async def test_a_computer_whose_link_did_not_start_leaves_its_topics_to_the_others(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_streams: TlpStreams, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """W4: a topic is `taken` only while its computer streams it: a failed start frees it."""

    class _NoStart:
        def __init__(self, *_args: Any, **_kw: Any) -> None:
            return None

        async def start(self) -> None:
            raise RuntimeError("the hello never came")

    async with tlp_peer(monkeypatch):
        monkeypatch.setattr(lc, "RobotLinkConnection", _NoStart)
        runner, plan, rover = await _xls_runner(hc_room, hc_keys["a"], tlp_hosts, tlp_local)
        runner._topics.by[rover.ref] = frozenset({"/joint_states"})
        runner._topics.by["ssh:" + "B" * 43] = frozenset({"/imu"})
        with pytest.raises(APIError):
            await _xls_open(runner, plan, rover.ref, hc_room)
    assert runner._topics.by == {"ssh:" + "B" * 43: frozenset({"/imu"})}


async def test_a_start_cancelled_while_its_pipes_attach_ends_the_process(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_streams: TlpStreams, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    attaching, never = asyncio.Event(), asyncio.Event()

    async def blocked(_started: Any) -> Any:
        attaching.set()
        await never.wait()

    monkeypatch.setattr(lp, "LINK_SEAMS", lp.LinkSeams(process=blocked))
    runner, plan, rover = await _xls_runner(hc_room, hc_keys["a"], tlp_hosts, tlp_local)
    task = asyncio.create_task(_xls_open(runner, plan, rover.ref, hc_room))
    await asyncio.wait_for(attaching.wait(), WAIT_S)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, WAIT_S)
    assert tlp_streams.names().count("end") == 1


class _XlsPiped(TlpStarted):
    """A launched streamer whose pipes are real (two `os.pipe`s, files as `Popen` holds them):
    `end` closes the files as P10-07's `StreamerProcess.end` does, from the caller's thread."""

    def __init__(self, streams: TlpStreams) -> None:
        super().__init__(streams)
        out_r, self._out_w = os.pipe()
        self._in_r, in_w = os.pipe()
        self.fds = (out_r, in_w)  # the laptop's ends: what the loop may register
        self.proc = SimpleNamespace(stdout=os.fdopen(out_r, "rb"), stdin=os.fdopen(in_w, "wb"))

    def end(self, grace: float = 0.0) -> None:
        super().end(grace)
        for file in (self.proc.stdin, self.proc.stdout):
            file.close()

    def close_robot_ends(self) -> None:
        for fd in (self._out_w, self._in_r):
            os.close(fd)


class _XlsPipedStreams(TlpStreams):
    def __init__(self) -> None:
        super().__init__()
        self.started: list[_XlsPiped] = []

    def spawn_streamer(self, target: dict[str, Any], fp: str, sha: str, mode: str = "link") -> Any:
        super().spawn_streamer(target, fp, sha, mode)
        self.started.append(_XlsPiped(self))
        return self.started[-1]


def _xls_registered(fds: tuple[int, ...]) -> list[int]:
    """The fds the loop's selector still holds a key for (a closed file's key makes the next
    socket on its number deaf)."""
    selector: Any = asyncio.get_running_loop()._selector  # type: ignore[attr-defined]
    return [fd for fd in fds if fd in selector.get_map()]


async def _xls_hears_on_reused_fd(stale: int) -> bool:
    """A UDP socket made on the freed number `stale` (when the kernel hands it out) hears one
    datagram through the loop; True when no socket took the number (nothing to show)."""
    made = [socket.socket(socket.AF_INET, socket.SOCK_DGRAM) for _ in range(4)]
    mine = next((s for s in made if s.fileno() == stale), None)
    for other in (s for s in made if s is not mine):
        other.close()
    if mine is None:
        return True
    mine.bind(("127.0.0.1", 0))
    heard: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
    transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
        lambda: _XlsHear(heard), sock=mine
    )
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            sender.sendto(b"x", mine.getsockname())
        async with asyncio.timeout(1.0):
            return await heard == b"x"
    except TimeoutError:
        return False
    finally:
        transport.close()


class _XlsHear(asyncio.DatagramProtocol):
    def __init__(self, heard: asyncio.Future[bytes]) -> None:
        self._heard = heard

    def datagram_received(self, data: bytes, addr: Any) -> None:
        if not self._heard.done():
            self._heard.set_result(data)


async def test_a_cancel_while_the_write_pipe_attaches_leaves_nothing_on_the_loop(
    tlp_streams: TlpStreams, monkeypatch: pytest.MonkeyPatch
) -> None:
    """K34 b: the read pipe attached, the write pipe's attach cancelled: the read transport is
    closed through asyncio before the files are, so no key outlives its file."""
    started, loop = _XlsPiped(tlp_streams), asyncio.get_running_loop()
    attaching, never = asyncio.Event(), asyncio.Event()

    async def blocked(*_args: Any, **_kw: Any) -> Any:
        attaching.set()
        await never.wait()

    monkeypatch.setattr(loop, "connect_write_pipe", blocked)
    task = asyncio.create_task(lp.streamer_link_process(started))
    try:
        await asyncio.wait_for(attaching.wait(), WAIT_S)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, WAIT_S)
        await lp._lp_end(started)
        assert _xls_registered(started.fds) == []
        assert await _xls_hears_on_reused_fd(started.fds[0])
    finally:
        started.close_robot_ends()


async def test_a_link_not_built_after_its_pipes_attached_closes_them_through_the_loop(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """K34 b: the real attach ran, then the link could not be built: the pipe transports are
    closed through asyncio, then the process is ended (its files closed) as before."""

    def unbuildable(*_args: Any, **_kw: Any) -> Any:
        raise ValueError("no decoder")

    streams = _XlsPipedStreams()
    monkeypatch.setattr(lc, "RobotLinkConnection", unbuildable)
    runner, plan, rover = await _xls_runner(hc_room, hc_keys["a"], tlp_hosts,
                                            TlpLocal(tlp_hosts, streams))  # fmt: skip
    try:
        with pytest.raises(APIError) as refused:
            await _xls_open(runner, plan, rover.ref, hc_room)
        assert refused.value.message == lp.LINK_START_FAILED
        started = streams.started[0]
        assert streams.names().count("end") == 1
        assert _xls_registered(started.fds) == []
        assert await _xls_hears_on_reused_fd(started.fds[0])
    finally:
        for made in streams.started:
            made.close_robot_ends()


async def test_a_start_cancelled_during_the_launch_ends_the_late_process(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, xls_blocking: _XlsBlocking,
) -> None:  # fmt: skip
    local = TlpLocal(tlp_hosts, xls_blocking)
    runner, plan, rover = await _xls_runner(hc_room, hc_keys["a"], tlp_hosts, local)
    task = asyncio.create_task(_xls_open(runner, plan, rover.ref, hc_room))
    await _xls_until(lambda: _xls_spawns(xls_blocking) == 1)
    task.cancel()
    xls_blocking.release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, WAIT_S)
    await _xls_until(lambda: "end" in xls_blocking.names())
    assert xls_blocking.names().count("end") == 1


# ------------------------------------------ X2's events: a session's link writes them for its owner


@pytest.mark.parametrize("in_session", [True, False], ids=["session", "bare"])
async def test_a_link_writes_its_events_only_inside_a_session_and_for_its_owner(
    in_session: bool, hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts,
    tlp_local: TlpLocal, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The link's data events (`link_events.LinkEventSink`) are written only for a link a bench
    session opened (`session_for`), for the session's owner, team and project, with its id; an
    open outside a session writes none."""
    written: list[tuple[str, uuid.UUID, Any, Any, Any]] = []

    def recorded(_db: Any, *, user: Any, event_type: str, team_id: Any = None,
                 project_id: Any = None, payload: Any = None) -> None:  # fmt: skip
        session_id = (payload or {}).get("session_id")
        written.append((event_type, user.id, team_id, project_id, session_id))

    monkeypatch.setattr(link_events, "emit_event", recorded)
    runner, plan, rover = await _xls_runner(hc_room, hc_keys["a"], tlp_hosts, tlp_local)
    session = lp.session_for(runner) if in_session else None
    async with tlp_peer(monkeypatch):
        conn = await _xls_open(runner, plan, rover.ref, hc_room)
        await conn.aclose()
    sink = conn._setup.events
    if not in_session:
        assert (sink, written) == (None, [])
        return
    assert isinstance(sink, link_events.LinkEventSink)
    await asyncio.wait_for(sink.drain(), WAIT_S)
    ended = [w for w in written if w[0] == "bench.robot_link_ended"]
    w = hc_room
    assert ended == [("bench.robot_link_ended", w.owner.id, w.project.team_id, w.project.id,
                      str(session))]  # fmt: skip
