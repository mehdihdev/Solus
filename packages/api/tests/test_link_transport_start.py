"""SOLUSDEV-330 P10 review r2 (K34): the transport's start meets an end, and a name's answers.

- A link that ends while its start waits on the stored name's lookup fails its start (`start`
  raises the end's word) with no transport task and no socket left behind, whichever end came:
  the streamer's exit, end of input, the robot's `bye`, a close (K34 a).
- The UDP target's answers (the laptop's own resolver's, one a family) are each said hello to, in
  order; the one the robot acks is kept and every other socket closed, so a name that answers
  with the family ssh did not connect over never leaves a working UDP silent (K34 c).

The robot is the P10-10 peer over pipes; every wait is bounded; no ssh, loopback only.
"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest
from robot_link_peer import PEER_NONCE, PEER_SHA, RobotLinkPeer, default_peer_script
from solus_api.livebench.robot_link.link_control import LinkControl, LinkEndedError
from solus_api.livebench.robot_link.link_transport import LinkTransport
from solus_api.livebench.robot_link.link_wire import CONTROL_CHANNEL, DatagramType, InnerHeader
from test_link_transport import (
    ASK,
    BUCKET_FILL_S,
    CHANNELS,
    FAST,
    GRACE_S,
    WAIT_S,
    _ltt_link,
    _ltt_until,
    _PeerProcess,
)

Answer = tuple[str, int]


class _TltsSockets:
    """`socket.socket` as the transport makes it: each socket made once `armed` is kept."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.armed, self.made = False, list[socket.socket]()
        spy = self

        class _Spy(socket.socket):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, **kwargs)
                if spy.armed:
                    spy.made.append(self)

        monkeypatch.setattr(socket, "socket", _Spy)

    def open(self) -> list[socket.socket]:
        return [s for s in self.made if s.fileno() != -1]


class _TltsLookup:
    """A stored name's lookup that blocks at its await until the test releases it."""

    def __init__(self, sockets: _TltsSockets) -> None:
        self.began, self.release, self._sockets = asyncio.Event(), asyncio.Event(), sockets

    async def __call__(self, port: int) -> list[Answer]:
        self.began.set()
        await self.release.wait()
        self._sockets.armed = True  # every socket made from here is the transport's
        return [("127.0.0.1", port)]


async def _tlts_exit(peer: RobotLinkPeer, _t: LinkTransport) -> None:
    await peer.send_error("crashed")  # the streamer says why and exits


async def _tlts_eof(peer: RobotLinkPeer, _t: LinkTransport) -> None:
    await peer.drop_channel()


async def _tlts_bye(peer: RobotLinkPeer, _t: LinkTransport) -> None:
    await asyncio.sleep(BUCKET_FILL_S)  # the link's bucket starts empty
    await peer._emit(DatagramType.BYE, InnerHeader(CONTROL_CHANNEL), b"", "ssh")


async def _tlts_close(_peer: RobotLinkPeer, transport: LinkTransport) -> None:
    await transport.aclose()


_TLTS_ENDS: dict[str, tuple[Callable[[RobotLinkPeer, LinkTransport], Awaitable[None]], str]] = {
    "exit": (_tlts_exit, "robot_error"),
    "eof": (_tlts_eof, "eof"),
    "bye": (_tlts_bye, "bye"),
    "close": (_tlts_close, "closed"),
}


@asynccontextmanager
async def _tlts_transport(
    target: Callable[[int], Awaitable[Any]],
) -> AsyncIterator[tuple[RobotLinkPeer, LinkTransport]]:
    async with RobotLinkPeer(default_peer_script(laptop_host="127.0.0.1")) as peer:
        reader, writer = await peer.laptop_streams()
        control = LinkControl(
            _PeerProcess(peer, reader, writer), nonce=PEER_NONCE, sha=PEER_SHA, grace_s=GRACE_S
        )
        transport = LinkTransport(control, udp_target=target, timers=FAST)
        try:
            yield peer, transport
        finally:
            for task in transport._tasks:  # what a start that outlived its end left (HEAD)
                task.cancel()
            await asyncio.gather(*transport._tasks, return_exceptions=True)
            await transport.aclose()


@pytest.mark.parametrize("end", list(_TLTS_ENDS))
async def test_a_link_that_ends_during_the_lookup_fails_its_start_and_leaves_nothing(
    end: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    trigger, word = _TLTS_ENDS[end]
    sockets = _TltsSockets(monkeypatch)
    lookup = _TltsLookup(sockets)
    async with _tlts_transport(lookup) as (peer, transport):
        start = asyncio.create_task(transport.start(ASK, CHANNELS))
        try:
            await asyncio.wait_for(lookup.began.wait(), WAIT_S)
            await trigger(peer, transport)
            assert await asyncio.wait_for(transport.wait_ended(), WAIT_S) == word
        finally:
            lookup.release.set()
        with pytest.raises(LinkEndedError) as raised:
            await asyncio.wait_for(start, WAIT_S)
        assert raised.value.reason == word
        assert [t for t in transport.tasks if not t.done()] == []
        assert sockets.open() == [] and transport.udp_closed
        assert not transport.udp_up and transport.udp_addresses is None


async def _tlts_until_closed(sockets: _TltsSockets, left: int) -> None:
    async with asyncio.timeout(WAIT_S):
        while len(sockets.open()) > left:
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("ipv6_first", [True, False], ids=["v6-first", "v4-first"])
async def test_each_familys_answer_is_greeted_and_the_one_that_acks_is_kept(
    ipv6_first: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The robot binds the address ssh connected over (127.0.0.1 here): the other family's
    answer (::1) never acks, and it no longer decides the carrier, whichever comes first."""
    sockets = _TltsSockets(monkeypatch)

    async def answers(port: int) -> list[Answer]:
        sockets.armed = True
        both = [("::1", port), ("127.0.0.1", port)]
        return both if ipv6_first else both[::-1]

    async with _ltt_link(monkeypatch, target=answers) as link:
        await _ltt_until(lambda: link.transport.udp_up)
        assert (link.transport.carrier, link.transport.fallback_reason) == ("udp", None)
        addresses = link.transport.udp_addresses
        assert addresses is not None and addresses[1] == ("127.0.0.1", link.peer.udp_port)
        await _tlts_until_closed(sockets, 1)  # the answer that never acked is closed
        kept = sockets.open()
        assert len(kept) == 1 and kept[0].getpeername()[:2] == addresses[1]
    assert sockets.open() == [] and link.transport.udp_closed


async def test_no_answer_acked_falls_back_udp_silent_and_closes_every_socket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sockets = _TltsSockets(monkeypatch)
    quiet = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)  # bound, never read: no ack ever
    quiet.bind(("127.0.0.1", 0))
    sockets.armed = True

    async def answers(_port: int) -> list[Answer]:
        return [("::1", quiet.getsockname()[1]), ("127.0.0.1", quiet.getsockname()[1])]

    try:
        async with _ltt_link(monkeypatch, target=answers) as link:
            await _ltt_until(lambda: link.transport.carrier == "ssh")
            assert link.transport.fallback_reason == "udp_silent"
        assert sockets.open() == [] and link.transport.udp_closed
    finally:
        quiet.close()
