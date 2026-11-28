"""The user-space UDP proxy of the robot link's tests (P10-10; spec 1.8, 1.17; 10.4, 10.8).

No root, no tc, no iptables: two sockets on loopback that forward both ways, drop a seeded
share, swap pairs, delay, duplicate, block 100 %, rewrite the laptop's source port (a NAT),
and record every forwarded datagram per direction, in order. Every proxy and socket a test
makes is closed by that test.
"""

from __future__ import annotations

import asyncio
import socket
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from robot_link_peer import VECTOR_DERIVATION, RobotLinkPeer, default_peer_script
from robot_link_proxy import PROXY_BACK_HOST, ProxyFaults, RobotLinkProxy
from solus_api.livebench.robot_link.link_keys import LinkDirection, ReplayWindow, derive_link_keys
from solus_api.livebench.robot_link.link_types import RECV_BUFFER, LinkOpen
from solus_api.livebench.robot_link.link_wire import (
    CONTROL_CHANNEL,
    DatagramSender,
    DatagramType,
    InnerHeader,
    RecordKind,
    open_datagram,
    pack_hello,
    pack_record,
    read_record,
)

WAIT_S = 5.0
LINK_ID = bytes.fromhex(VECTOR_DERIVATION["link_id"])


def _rxt_udp(connect_to: tuple[str, int] | None = None) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    if connect_to is None:
        sock.bind(("127.0.0.1", 0))
    else:
        sock.connect(connect_to)
    return sock


async def _rxt_recv(sock: socket.socket) -> tuple[bytes, Any]:
    loop = asyncio.get_running_loop()
    return await asyncio.wait_for(loop.sock_recvfrom(sock, RECV_BUFFER), WAIT_S)


def _rxt_drain(sock: socket.socket) -> list[bytes]:
    """Every datagram already in the socket's queue (the proxy's sends are synchronous)."""
    got = []
    while True:
        try:
            got.append(sock.recv(RECV_BUFFER))
        except BlockingIOError:
            return got


@asynccontextmanager
async def _rxt_sockets(
    **proxy_args: Any,
) -> AsyncIterator[tuple[RobotLinkProxy, socket.socket, socket.socket]]:
    """A robot socket, a proxy in front of it and a laptop socket connected to the proxy."""
    robot = _rxt_udp()
    try:
        async with RobotLinkProxy(robot.getsockname(), **{"seed": 1, **proxy_args}) as proxy:
            laptop = _rxt_udp(("127.0.0.1", proxy.front_port))
            try:
                yield proxy, laptop, robot
            finally:
                laptop.close()
    finally:
        robot.close()


async def _rxt_pair(
    proxy: RobotLinkProxy, laptop: socket.socket, robot: socket.socket
) -> tuple[str, int]:
    """One datagram each way, unfaulted; the address the robot sees the laptop at."""
    laptop.send(b"hi")
    _data, seen_at = await _rxt_recv(robot)
    robot.sendto(b"yo", seen_at)
    assert (await _rxt_recv(laptop))[0] == b"yo"
    return (str(seen_at[0]), int(seen_at[1]))


async def _rxt_dropped(seed: int) -> set[int]:
    async with _rxt_sockets(seed=seed, faults=ProxyFaults(drop_pct=30.0)) as (proxy, laptop, robot):
        for i in range(100):
            laptop.send(i.to_bytes(2, "big"))
        await proxy.wait_seen("l2r", 100, WAIT_S)
        got = {int.from_bytes(d, "big") for d in _rxt_drain(robot)}
    return set(range(100)) - got


# --- forwarding and the capture --------------------------------------------------------------
async def test_it_forwards_both_ways_keeping_the_laptops_port_and_captures_in_order() -> None:
    async with _rxt_sockets() as (proxy, laptop, robot):
        seen_at = await _rxt_pair(proxy, laptop, robot)
        laptop.send(b"second")
        assert (await _rxt_recv(robot))[0] == b"second"
        port = laptop.getsockname()[1]
    assert seen_at == (PROXY_BACK_HOST, port)
    assert proxy.captured("l2r") == [b"hi", b"second"] and proxy.captured("r2l") == [b"yo"]
    assert [c.direction for c in proxy.capture] == ["l2r", "r2l", "l2r"]
    assert [c.at for c in proxy.capture] == sorted(c.at for c in proxy.capture)


async def test_a_nat_rewrites_the_laptops_source_port() -> None:
    async with _rxt_sockets(rewrite_port=True) as (proxy, laptop, robot):
        seen_at = await _rxt_pair(proxy, laptop, robot)
        port = laptop.getsockname()[1]
    assert seen_at[0] == PROXY_BACK_HOST and seen_at[1] != port


async def test_a_second_sender_to_the_front_is_not_forwarded() -> None:
    async with _rxt_sockets() as (proxy, laptop, robot):
        await _rxt_pair(proxy, laptop, robot)
        stranger = _rxt_udp(("127.0.0.1", proxy.front_port))
        try:
            stranger.send(b"spoof")
            await proxy.wait_stat("strangers", 1, WAIT_S)
        finally:
            stranger.close()
        assert _rxt_drain(robot) == []


# --- faults ------------------------------------------------------------------------------------
async def test_drops_follow_the_seed_and_replay_exactly() -> None:
    first, again, other = await _rxt_dropped(7), await _rxt_dropped(7), await _rxt_dropped(8)
    assert first == again and first != other
    assert 10 < len(first) < 60


async def test_swap_exchanges_each_pair_and_releases_a_lone_datagram() -> None:
    async with _rxt_sockets(faults=ProxyFaults(swap=True)) as (proxy, laptop, robot):
        for data in (b"a", b"b", b"c", b"d", b"e"):
            laptop.send(data)
        got = [(await _rxt_recv(robot))[0] for _ in range(5)]
    assert got == [b"b", b"a", b"d", b"c", b"e"]


async def test_delay_holds_each_datagram_past_its_time() -> None:
    async with _rxt_sockets(faults=ProxyFaults(delay_ms=60.0)) as (proxy, laptop, robot):
        started = time.monotonic()
        laptop.send(b"late")
        data, _at = await _rxt_recv(robot)
        waited = time.monotonic() - started
    assert data == b"late" and waited >= 0.055


async def test_duplicate_sends_each_datagram_twice() -> None:
    async with _rxt_sockets(faults=ProxyFaults(duplicate=True)) as (proxy, laptop, robot):
        laptop.send(b"twice")
        got = [(await _rxt_recv(robot))[0] for _ in range(2)]
    assert got == [b"twice", b"twice"] and proxy.captured("l2r") == got


async def test_block_stops_udp_both_ways_and_unblocking_restores_it() -> None:
    async with _rxt_sockets() as (proxy, laptop, robot):
        seen_at = await _rxt_pair(proxy, laptop, robot)
        proxy.set_faults(ProxyFaults(block=True))
        laptop.send(b"x")
        robot.sendto(b"y", seen_at)
        await proxy.wait_seen("l2r", 2, WAIT_S)
        await proxy.wait_seen("r2l", 2, WAIT_S)
        assert _rxt_drain(robot) == [] and _rxt_drain(laptop) == []
        assert proxy.stats("l2r").blocked == 1 and proxy.stats("r2l").blocked == 1
        proxy.set_faults(ProxyFaults())
        await _rxt_pair(proxy, laptop, robot)
    assert proxy.captured("l2r") == [b"hi", b"hi"]


async def test_faults_apply_only_to_the_directions_named() -> None:
    faults = ProxyFaults(drop_pct=100.0, directions=frozenset({"r2l"}))
    async with _rxt_sockets(faults=faults) as (proxy, laptop, robot):
        laptop.send(b"up")
        data, seen_at = await _rxt_recv(robot)
        robot.sendto(b"down", seen_at)
        await proxy.wait_seen("r2l", 1, WAIT_S)
        assert data == b"up" and _rxt_drain(laptop) == []
    assert proxy.stats("r2l").dropped == 1


# --- its own bounds ----------------------------------------------------------------------------
async def test_held_datagrams_are_bounded() -> None:
    faults = ProxyFaults(delay_ms=150.0)
    async with _rxt_sockets(faults=faults, pending_max=2) as (proxy, laptop, robot):
        for i in range(5):
            laptop.send(bytes([i]))
        await proxy.wait_seen("l2r", 5, WAIT_S)
        got = [(await _rxt_recv(robot))[0] for _ in range(2)]
    assert got == [b"\x00", b"\x01"] and proxy.stats("l2r").overflow == 3


async def test_the_capture_is_bounded() -> None:
    async with _rxt_sockets(capture_max_bytes=10) as (proxy, laptop, robot):
        for data in (b"aaaaaa", b"bbbbbb", b"cccccc"):
            laptop.send(data)
        await proxy.wait_seen("l2r", 3, WAIT_S)
        assert len(_rxt_drain(robot)) == 3
    assert proxy.captured("l2r") == [b"aaaaaa"] and proxy.capture_dropped == 2


async def test_the_run_limit_stops_a_forgotten_proxy() -> None:
    async with _rxt_sockets(run_limit_s=0.05) as (proxy, laptop, robot):
        await proxy.wait_expired(WAIT_S)
        laptop.send(b"after")
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.get_running_loop().sock_recv(robot, 16), 0.2)


async def test_aclose_closes_both_sockets_and_is_idempotent() -> None:
    async with _rxt_sockets() as (proxy, laptop, robot):
        await _rxt_pair(proxy, laptop, robot)
    await proxy.aclose()
    assert proxy.closed


# --- with the peer -----------------------------------------------------------------------------
async def _rxt_hello_through(rewrite_port: bool) -> tuple[RobotLinkPeer, bytes | None]:
    """Open a peer's link, send one hello through a proxy; the ack, or None if none came."""
    salt = VECTOR_DERIVATION["laptop_salt"]
    keys = derive_link_keys(
        bytes.fromhex(VECTOR_DERIVATION["session_key"]), LINK_ID, bytes.fromhex(salt)
    )
    async with RobotLinkPeer(default_peer_script(laptop_host=PROXY_BACK_HOST)) as peer:
        reader, writer = await peer.laptop_streams()
        while not (await asyncio.wait_for(reader.readline(), WAIT_S)).startswith(b"SOLUS-STREAM/1"):
            pass
        line = LinkOpen(link_id=LINK_ID.hex(), laptop_salt=salt, carrier="udp")
        writer.write(pack_record(RecordKind.JSON, line.model_dump_json().encode()))
        await asyncio.wait_for(read_record(reader), WAIT_S)
        target = ("127.0.0.1", peer.udp_port or 0)
        async with RobotLinkProxy(target, seed=3, rewrite_port=rewrite_port) as proxy:
            laptop = _rxt_udp(("127.0.0.1", proxy.front_port))
            try:
                sender = DatagramSender(LinkDirection.L2R, LINK_ID, keys)
                payload = pack_hello(time.monotonic_ns(), laptop.getsockname()[1])
                laptop.send(
                    sender.datagram(DatagramType.HELLO, InnerHeader(CONTROL_CHANNEL), payload)
                )
                await peer.wait_stat("received_datagrams", 1, WAIT_S)
                await proxy.wait_seen("l2r", 1, WAIT_S)
                acks = _rxt_drain(laptop) if rewrite_port else [(await _rxt_recv(laptop))[0]]
            finally:
                laptop.close()
    return peer, acks[0] if acks else None


async def test_the_peer_acks_a_hello_through_the_proxy() -> None:
    peer, ack = await _rxt_hello_through(rewrite_port=False)
    assert ack is not None and peer.stats.acks == 1
    keys = derive_link_keys(
        bytes.fromhex(VECTOR_DERIVATION["session_key"]), LINK_ID,
        bytes.fromhex(VECTOR_DERIVATION["laptop_salt"]),
    )  # fmt: skip
    opened = open_datagram(keys, LinkDirection.R2L, LINK_ID, ReplayWindow(), ack)
    assert opened.outer.type is DatagramType.ACK


async def test_through_a_nat_the_peer_sees_another_port_and_never_acks() -> None:
    peer, ack = await _rxt_hello_through(rewrite_port=True)
    assert ack is None and peer.stats.acks == 0 and peer.stats.drops_port == 1


def test_no_product_module_imports_the_proxy() -> None:
    root = Path(__file__).resolve().parents[3]
    trees = [root / "packages" / "api" / "src", root / "livebench" / "src"]
    found = [
        p for t in trees for p in t.rglob("*.py") if "robot_link_proxy" in p.read_text("utf-8")
    ]
    assert found == []
