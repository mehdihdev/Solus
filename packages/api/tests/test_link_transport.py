"""The laptop's datagram transport of a robot link: socket, carriers, hello and echo (P10-09; 1.8).

The laptop's UDP socket is connected, never bound by hand; it says hello every 250 ms, each
hello sealing the socket's own local port, until an authenticated ack; it never answers a
datagram. No ack in time, or UDP gone mid-stream while the robot says it sends, moves the link
to the SSH carrier with its reason word; on SSH it probes UDP and comes back after an ack and a
clean spell, with nothing released twice (one replay window for both carriers). "SSH only" and
a robot with no cipher never open UDP. Every end path closes the socket, closes the process's
stdin, kills its group and forgets the keys. The robot is the P10-10 peer; the network between
is the P10-10 user-space proxy on loopback.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest
from robot_link_peer import PEER_NONCE, PEER_SHA, RobotLinkPeer, default_peer_script
from robot_link_proxy import PROXY_BACK_HOST, ProxyFaults, RobotLinkProxy
from solus_api.core.logging import _ConsoleFormatter
from solus_api.livebench.bench_session_index import link_facts_of
from solus_api.livebench.robot_link import link_control, link_keys, link_receive, link_transport
from solus_api.livebench.robot_link.link_control import LinkAsk, LinkControl
from solus_api.livebench.robot_link.link_keys import LinkDirection, LinkKeys, ReplayWindow
from solus_api.livebench.robot_link.link_receive import ReceiveChannel, ReleasedUnit
from solus_api.livebench.robot_link.link_transport import LinkTimers, LinkTransport
from solus_api.livebench.robot_link.link_types import (
    ACK_WAIT_S,
    ECHO_EVERY_S,
    HELLO_EVERY_MS,
    UDP_CLEAN_S,
    UDP_PROBE_S,
    UDP_SILENT_S,
    LinkRowFacts,
    WantTopic,
)
from solus_api.livebench.robot_link.link_wire import (
    CONTROL_CHANNEL,
    DatagramType,
    InnerHeader,
    open_datagram,
    unpack_hello,
)

WAIT_S = 5.0
GRACE_S = 0.2
JOINTS = WantTopic(
    c=0, topic="/arm/joints", type="demo_msgs/msg/Joints", kind="numbers", rate_hz=50
)
ASK = LinkAsk(want=(JOINTS,))
CHANNELS = {0: ReceiveChannel("ros", 200)}
BUCKET_FILL_S = 0.05  # P10-08's link bucket starts EMPTY: a datagram in its first ms is refused
FAST = LinkTimers(ack_wait_s=1.0, udp_silent_s=0.6, probe_s=0.5, clean_s=0.3, echo_every_s=0.2)


class _PeerProcess:
    """The peer's pipes as the ssh process: `wait` ends when the peer ended; kills are counted."""

    def __init__(
        self, peer: RobotLinkPeer, stdout: asyncio.StreamReader, stdin: asyncio.StreamWriter
    ) -> None:
        self.peer = peer
        self.stdout = stdout
        self.stdin = stdin
        self.kills: list[float] = []

    async def wait(self) -> object:
        return await self.peer.wait_ended(WAIT_S * 4)

    def kill_group(self) -> None:
        self.kills.append(time.monotonic())


@dataclass
class _Ltt:
    peer: RobotLinkPeer
    transport: LinkTransport
    process: _PeerProcess
    proxies: list[RobotLinkProxy]
    units: list[ReleasedUnit] = field(default_factory=list)
    keys: list[LinkKeys] = field(default_factory=list)

    @property
    def proxy(self) -> RobotLinkProxy:
        return self.proxies[0]

    def seqs(self, channel: int = 0) -> list[int]:
        return [u.seq for u in self.units if u.channel == channel]


def _ltt_spy_keys(monkeypatch: pytest.MonkeyPatch, kept: list[LinkKeys]) -> None:
    real = link_keys.derive_link_keys

    def spy(key: bytes | bytearray, link_id: bytes, salt: bytes | bytearray) -> LinkKeys:
        keys: LinkKeys = real(key, link_id, salt)
        if isinstance(key, bytearray):  # the laptop's call (the peer derives from bytes)
            kept.append(keys)
        return keys

    monkeypatch.setattr(link_keys, "derive_link_keys", spy)


def _ltt_target(
    proxy: dict[str, Any] | None, proxies: list[RobotLinkProxy]
) -> Callable[[int], Awaitable[tuple[str, int]]]:
    async def target(port: int) -> tuple[str, int]:
        if proxy is None:
            return ("127.0.0.1", port)
        made = RobotLinkProxy(("127.0.0.1", port), seed=7, **proxy)
        proxies.append(made)
        await made.start()
        return ("127.0.0.1", made.front_port)

    return target


@asynccontextmanager
async def _ltt_link(
    monkeypatch: pytest.MonkeyPatch,
    *,
    proxy: dict[str, Any] | None = None,
    ssh_only: bool = False,
    channels: dict[int, ReceiveChannel] | None = None,
    timers: LinkTimers = FAST,
    target: link_transport.UdpTarget | None = None,
    **changes: Any,
) -> AsyncIterator[_Ltt]:
    kept: list[LinkKeys] = []
    _ltt_spy_keys(monkeypatch, kept)
    host = PROXY_BACK_HOST if proxy is not None else "127.0.0.1"
    proxies: list[RobotLinkProxy] = []
    async with RobotLinkPeer(default_peer_script(laptop_host=host, **changes)) as peer:
        reader, writer = await peer.laptop_streams()
        process = _PeerProcess(peer, reader, writer)
        control = LinkControl(process, nonce=PEER_NONCE, sha=PEER_SHA, grace_s=GRACE_S)
        units: list[ReleasedUnit] = []
        transport = LinkTransport(
            control, udp_target=target or _ltt_target(proxy, proxies), ssh_only=ssh_only,
            timers=timers,
            on_units=units.extend,
        )  # fmt: skip
        try:
            await transport.start(ASK, channels or CHANNELS)
            await asyncio.sleep(BUCKET_FILL_S)
            yield _Ltt(peer, transport, process, proxies, units, kept)
        finally:
            await transport.aclose()
            for made in proxies:
                await made.aclose()


async def _ltt_until(ready: Callable[[], bool], timeout: float = WAIT_S) -> None:
    async with asyncio.timeout(timeout):
        while not ready():
            await asyncio.sleep(0.01)


def _ltt_open_l2r(link: _Ltt, data: bytes) -> tuple[DatagramType, bytes]:
    line = next(line for line in link.peer.received if line.op == "open")
    assert line.op == "open"
    got = open_datagram(
        link.keys[0], LinkDirection.L2R, bytes.fromhex(line.link_id), ReplayWindow(), data
    )
    return got.outer.type, got.payload


def _ltt_types(link: _Ltt) -> list[int]:
    return [data[3] for data in link.proxy.captured("l2r")]


# --- the socket ----------------------------------------------------------------------------
async def test_the_laptops_socket_is_connected_and_never_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made: list[socket.socket] = []
    binds: list[int] = []

    class _SpySocket(socket.socket):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            made.append(self)

        def bind(self, address: Any) -> None:
            binds.append(id(self))
            super().bind(address)

    monkeypatch.setattr(socket, "socket", _SpySocket)
    async with _ltt_link(monkeypatch) as link:
        await _ltt_until(lambda: link.transport.udp_up)
        addresses = link.transport.udp_addresses
        assert addresses is not None
        local, remote = addresses
        mine = [s for s in made if s.fileno() != -1 and s.getsockname() == local]
        assert len(mine) == 1 and id(mine[0]) not in binds
        assert local[0] == "127.0.0.1" and local[1] != 0
        assert remote == ("127.0.0.1", link.peer.udp_port)
        assert mine[0].getpeername() == remote


async def test_hello_every_250_ms_until_the_ack_each_sealing_the_sockets_own_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blocked = ProxyFaults(block=True, directions=frozenset({"l2r"}))
    async with _ltt_link(monkeypatch, proxy={"faults": blocked}, timers=LinkTimers()) as link:
        await link.proxy.wait_seen("l2r", 1, WAIT_S)
        first = time.monotonic()
        await link.proxy.wait_seen("l2r", 5, WAIT_S)
        assert time.monotonic() - first >= 0.85  # four spells of 250 ms
        assert link.transport.carrier == "udp" and not link.transport.udp_up
        link.proxy.set_faults(ProxyFaults())
        await _ltt_until(lambda: link.transport.udp_up)
        hellos = _ltt_types(link).count(DatagramType.HELLO)
        await asyncio.sleep(0.6)
        assert _ltt_types(link).count(DatagramType.HELLO) == hellos
        addresses = link.transport.udp_addresses
        assert addresses is not None
        for data in link.proxy.captured("l2r"):
            dtype, payload = _ltt_open_l2r(link, data)
            if dtype is DatagramType.HELLO:
                assert unpack_hello(payload).laptop_port == addresses[0][1]


async def test_through_a_nat_that_rewrites_the_port_the_link_falls_back_udp_silent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _ltt_link(monkeypatch, proxy={"rewrite_port": True}) as link:
        await _ltt_until(lambda: link.transport.carrier == "ssh")
        assert link.transport.fallback_reason == "udp_silent"
        await _ltt_until(lambda: link.peer.carrier == "ssh")
        assert link.peer.stats.acks == 0 and link.peer.stats.drops_port >= 1
        await link.peer.stream_script()
        await _ltt_until(lambda: bool(link.units))
        assert link.units[0].carrier == "ssh"


async def test_no_ack_within_the_wait_moves_the_link_to_ssh_udp_silent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blocked = ProxyFaults(block=True, directions=frozenset({"l2r"}))
    async with _ltt_link(monkeypatch, proxy={"faults": blocked}) as link:
        began = time.monotonic()
        assert link.transport.carrier == "udp"
        await _ltt_until(lambda: link.transport.carrier == "ssh")
        assert time.monotonic() - began <= FAST.ack_wait_s + 1.0
        assert link.transport.fallback_reason == "udp_silent"
        await _ltt_until(lambda: link.peer.carrier == "ssh")


async def test_the_laptop_never_sends_in_answer_to_a_datagram(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _ltt_link(monkeypatch, proxy={}) as link:
        await _ltt_until(lambda: link.transport.udp_up)
        before = len(link.proxy.captured("l2r"))
        await link.peer.forge(30)
        await link.peer.flood(30)
        await link.peer.send_oversize()
        await asyncio.sleep(0.5)
        counts = link.transport.receive_counters
        assert counts is not None and counts.rejected >= 61
        assert len(link.proxy.captured("l2r")) - before <= 5  # the echo timer's, no more
        assert set(_ltt_types(link)) <= {DatagramType.HELLO, DatagramType.ECHO}


# --- the carriers ------------------------------------------------------------------------------
async def _ltt_cut_udp(link: _Ltt) -> float:
    """UDP up and carrying, then blocked both ways while the robot keeps sending and saying so."""
    await _ltt_until(lambda: link.transport.udp_up)
    await link.peer.stream_script()
    await _ltt_until(lambda: bool(link.units))
    link.proxy.set_faults(ProxyFaults(block=True))
    began = time.monotonic()
    numbers = link.peer.script.units["numbers"]
    async with asyncio.timeout(WAIT_S):
        while link.transport.carrier == "udp":
            await link.peer.send_unit(0, numbers)
            await link.peer.send_counters()
            await asyncio.sleep(0.1)
    return time.monotonic() - began


async def test_udp_cut_mid_stream_moves_the_link_to_ssh_udp_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _ltt_link(monkeypatch, proxy={}) as link:
        took = await _ltt_cut_udp(link)
        assert took <= 3.0 and link.transport.fallback_reason == "udp_stopped"
        await _ltt_until(lambda: link.peer.carrier == "ssh")
        sent = len(link.seqs())
        await link.peer.send_unit(0, link.peer.script.units["numbers"])
        await _ltt_until(lambda: len(link.seqs()) > sent)
        assert link.units[-1].carrier == "ssh"


async def test_on_ssh_it_probes_and_returns_to_udp_releasing_nothing_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _ltt_link(monkeypatch, proxy={}) as link:
        await _ltt_cut_udp(link)
        numbers = link.peer.script.units["numbers"]
        await _ltt_until(lambda: link.peer.carrier == "ssh")
        for _ in range(3):
            await link.peer.send_unit(0, numbers)
        link.proxy.set_faults(ProxyFaults())
        await _ltt_until(lambda: link.transport.carrier == "udp" and link.peer.carrier == "udp")
        assert link.transport.fallback_reason is None
        sent = len(link.seqs())
        for _ in range(3):
            await link.peer.send_unit(0, numbers)
        await _ltt_until(lambda: len(link.seqs()) == sent + 3)
        counts = link.transport.receive_counters
        assert counts is not None
        await link.peer.replay(12)  # the last twelve again, on UDP: ssh-carried ones among them
        await asyncio.sleep(0.3)
        seqs = link.seqs()
        assert len(seqs) == sent + 3 and len(seqs) == len(set(seqs)) and seqs == sorted(seqs)
        assert {u.carrier for u in link.units} == {"udp", "ssh"}
        after = link.transport.receive_counters
        assert after is not None and after.rejected > counts.rejected  # refused by the window


async def test_the_default_timers_are_the_bounds_of_1_2() -> None:
    timers = LinkTimers()
    assert timers.hello_every_s == HELLO_EVERY_MS / 1000 and timers.ack_wait_s == ACK_WAIT_S
    assert (timers.udp_silent_s, timers.probe_s) == (UDP_SILENT_S, UDP_PROBE_S)
    assert (timers.clean_s, timers.echo_every_s) == (UDP_CLEAN_S, ECHO_EVERY_S)
    assert timers.tick_s <= 0.05


async def test_ssh_only_never_opens_udp(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _ltt_link(monkeypatch, ssh_only=True) as link:
        line = await link.peer.wait_line("open", WAIT_S)
        assert line.op == "open" and line.carrier == "ssh"
        assert link.peer.udp_port is None and link.transport.udp_addresses is None
        facts = link.transport.row_facts()
        assert (facts.carrier, facts.fallback_reason) == ("ssh", "ssh_only")
        await link.peer.stream_script()
        await _ltt_until(lambda: bool(link.units))
        await asyncio.sleep(FAST.ack_wait_s + FAST.probe_s)
        assert link.transport.udp_addresses is None and link.transport.carrier == "ssh"


async def test_a_robot_without_a_cipher_runs_on_ssh_with_plain_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _ltt_link(monkeypatch, cipher="none") as link:
        line = await link.peer.wait_line("open", WAIT_S)
        assert line.op == "open" and line.carrier == "ssh"
        assert link.transport.fallback_reason == "no_cipher" and not link.keys
        assert link.transport.udp_addresses is None
        await link.peer.stream_script()
        await _ltt_until(lambda: bool(link.units))
        assert link.units[0].carrier == "ssh"


# --- every end path ------------------------------------------------------------------------
async def _ltt_bye(link: _Ltt) -> None:
    await link.peer._emit(DatagramType.BYE, InnerHeader(CONTROL_CHANNEL), b"")


async def _ltt_peer_exit(link: _Ltt) -> None:
    await link.peer.aclose()


async def _ltt_eof(link: _Ltt) -> None:
    await link.peer.drop_channel()


async def _ltt_aclose(link: _Ltt) -> None:
    await link.transport.aclose()


async def _ltt_over_budget(link: _Ltt) -> None:
    async with asyncio.timeout(WAIT_S):
        while link.transport.ended is None:
            await link.peer.burst(0, 5)
            await asyncio.sleep(0.05)


async def _ltt_heartbeat(link: _Ltt) -> None:
    return None  # the robot sends no counters; the patched loss time ends it


_LTT_PATHS: dict[str, tuple[Callable[[_Ltt], Awaitable[None]], str]] = {
    "bye": (_ltt_bye, "bye"),
    "peer_exit": (_ltt_peer_exit, "eof"),
    "eof": (_ltt_eof, "eof"),
    "aclose": (_ltt_aclose, "closed"),
    "over_budget": (_ltt_over_budget, "over_budget"),
    "heartbeat": (_ltt_heartbeat, "heartbeat"),
}


@pytest.mark.parametrize("path", sorted(_LTT_PATHS))
async def test_every_end_path_closes_udp_stdin_the_group_and_forgets_the_keys(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    trigger, word = _LTT_PATHS[path]
    channels = {0: ReceiveChannel("ros", 1)} if path == "over_budget" else CHANNELS
    async with _ltt_link(monkeypatch, channels=channels) as link:
        await _ltt_until(lambda: link.transport.udp_up)
        monkeypatch.setattr(link_receive, "EXCESS_END_S", 0.2)
        monkeypatch.setattr(link_control, "HEARTBEAT_LOST_S", 0.3)
        await trigger(link)
        assert await asyncio.wait_for(link.transport.wait_ended(), WAIT_S) == word
        await link.transport.aclose()
        assert link.transport.udp_closed and link.process.stdin.is_closing()
        assert len(link.process.kills) == 1
        assert [repr(keys) for keys in link.keys] == ["LinkKeys(forgotten=True)"]
        assert all(task.done() for task in link.transport.tasks)


# --- the log lines carry their context in their message, never a host or an address ------------


def _ltt_said(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The transport's own lines, as the app's one console sink writes them."""
    sink = _ConsoleFormatter()
    lines = [r for r in caplog.records if r.name == link_transport.__name__]
    return [str(json.loads(sink.format(r))["message"]) for r in lines]


async def test_the_fallback_line_names_its_reason_never_an_address_through_the_sink(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=link_transport.__name__)
    blocked = ProxyFaults(block=True, directions=frozenset({"l2r"}))
    async with _ltt_link(monkeypatch, proxy={"faults": blocked}) as link:
        await _ltt_until(lambda: link.transport.carrier == "ssh")
    assert "robot_link.carrier_ssh: reason=udp_silent" in _ltt_said(caplog)
    assert not any("127.0.0.1" in m or PROXY_BACK_HOST in m for m in _ltt_said(caplog))


async def test_a_units_sink_that_raises_is_named_by_its_error_type_through_the_sink(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=link_transport.__name__)

    def broken_sink(_: list[ReleasedUnit]) -> None:
        raise RuntimeError("a sink's secret-text")

    said = "robot_link.units_sink_failed: error=RuntimeError"
    async with _ltt_link(monkeypatch) as link:
        monkeypatch.setattr(link.transport, "_on_units", broken_sink)
        await link.peer.stream_script()
        await _ltt_until(lambda: said in _ltt_said(caplog))
    assert "secret-text" not in caplog.text


async def test_a_timer_defect_is_named_by_its_error_type_through_the_sink(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=link_transport.__name__)

    def broken_tick(_: float) -> None:
        raise RuntimeError("a timer's secret-text")

    async with _ltt_link(monkeypatch) as link:
        monkeypatch.setattr(link.transport, "_tick", broken_tick)
        assert await asyncio.wait_for(link.transport.wait_ended(), WAIT_S) == "protocol"
    assert "robot_link.timer_defect: error=RuntimeError" in _ltt_said(caplog)
    assert "secret-text" not in caplog.text


# --- a stored address that is a name (P10 review r1 A) ---------------------------------------


async def _ltt_named(port: int) -> tuple[str, int]:
    return ("no-such-host.invalid", port)  # a name reaching the transport: it resolves nothing


async def _ltt_unresolved(port: int) -> tuple[str, int]:
    raise socket.gaierror(socket.EAI_NONAME, "unresolved")  # the planner's resolver said no


async def _ltt_stays_on_ssh(link: _Ltt) -> None:
    assert (link.transport.carrier, link.transport.fallback_reason) == ("ssh", "udp_silent")
    assert link.transport.udp_addresses is None and link.transport.udp_closed
    await _ltt_until(lambda: link.peer.carrier == "ssh")
    await link.peer.stream_script()
    await _ltt_until(lambda: bool(link.units))
    assert link.units[0].carrier == "ssh"


@pytest.mark.parametrize("target", [_ltt_named, _ltt_unresolved], ids=["name", "unresolved"])
async def test_an_address_not_numeric_or_not_resolved_starts_on_ssh_udp_silent(
    monkeypatch: pytest.MonkeyPatch, target: Callable[[int], Awaitable[tuple[str, int]]]
) -> None:
    async with _ltt_link(monkeypatch, target=target) as link:
        await _ltt_stays_on_ssh(link)


async def test_a_socket_that_cannot_connect_is_closed_and_the_link_starts_on_ssh(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=link_transport.__name__)
    made: list[socket.socket] = []

    class _Unreachable(socket.socket):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            made.append(self)

        def connect(self, address: Any) -> None:
            raise OSError(101, "Network is unreachable")

    monkeypatch.setattr(socket, "socket", _Unreachable)
    async with _ltt_link(monkeypatch) as link:
        await _ltt_stays_on_ssh(link)
    assert made and all(s.fileno() == -1 for s in made)
    assert "robot_link.udp_unopened: error=OSError" in _ltt_said(caplog)
    assert not any("127.0.0.1" in m for m in _ltt_said(caplog))


# --- a link row's `error` is a sentence (P10 review r1 B) -------------------------------------


@pytest.mark.parametrize(
    ("word", "said"),
    [
        ("eof", "The link to the robot computer was lost."),
        ("heartbeat", "The link to the robot computer was lost."),
        ("over_budget", "The robot computer sent more than agreed."),
        ("robot_error", "The robot computer's streamer stopped."),
        ("closed", None),
        ("bye", None),
        (None, None),
    ],
)
def test_a_link_rows_error_is_its_sentence_never_the_end_word(
    word: str | None, said: str | None
) -> None:
    control = SimpleNamespace(ended=word)
    transport = LinkTransport(control, udp_target=_ltt_named)  # type: ignore[arg-type]
    assert transport.row_facts().error == said


def test_a_decoder_word_put_on_a_row_reaches_the_session_as_its_sentence() -> None:
    ref = "ssh:" + "A" * 43
    facts = LinkRowFacts(carrier="udp").model_copy(update={"error": "decoder_unconfined"})
    read = link_facts_of(SimpleNamespace(device_facts={"link": {ref: facts}}))
    assert read[ref].error == "The decoder for this computer's topics could not be confined."
