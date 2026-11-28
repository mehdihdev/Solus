"""SOLUSDEV-330 P10 review: what a robot link's connection reports (P10 spec 1.15 and 1.8).

Against the P10-10 peer as `test_link_connection.py`: `bench.robot_link_opened` at the first
verified data (its carrier, its cipher, its channel count), `bench.robot_link_carrier` at each
carrier switch the transport asks, `bench.robot_link_ended` once on every end path with the
receiver's counts read before its keys were dropped, and the summary line every 10 s while the
link is up. `link_events` itself is `test_link_events.py`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import pytest
from robot_link_peer import PEER_NONCE, PEER_SHA, RobotLinkPeer, default_peer_script
from robot_link_proxy import PROXY_BACK_HOST, ProxyFaults, RobotLinkProxy
from solus_api.livebench.robot_link import link_connection, link_events
from solus_api.livebench.robot_link.link_connection import RobotLinkConnection, RobotLinkSetup
from solus_api.livebench.robot_link.link_control import LinkEndedError
from solus_api.livebench.robot_link.link_offer import OfferSettings
from solus_api.livebench.robot_link.link_transport import LinkTimers
from test_link_connection import (
    BRAIN,
    BRAIN_ID,
    C_JOINTS,
    WAIT_S,
    _Attachment,
    _Decoder,
    _PeerProcess,
    _Planner,
    _tlc_link,
)
from test_link_events import _TleBeats, _TleSink

_TLCR_FAST = LinkTimers(ack_wait_s=1.0, udp_silent_s=0.6, probe_s=0.5, clean_s=0.3,
                        echo_every_s=0.2)  # fmt: skip


def _tlcr_kinds(sink: _TleSink) -> list[str]:
    return [event for event, _ in sink.events]


async def test_the_first_verified_data_opens_one_event() -> None:
    sink = _TleSink()
    async with _tlc_link(events=sink) as w:
        await w.conn.start()
        assert _tlcr_kinds(sink) == []  # started, no data yet
        await w.send_until(C_JOINTS, b"raw", lambda: len(w.decoder.messages) >= 2)

        opened = [payload for event, payload in sink.events if event.endswith("_opened")]
        assert opened == [{
            "brain_id": str(BRAIN_ID), "carrier": "ssh", "cipher": "chacha20poly1305",
            "channels": len(w.conn._channels),
        }]  # fmt: skip
        assert len(w.conn._channels) == 5  # joints, scan, the camera, the library, CAN


@dataclass
class _TlcrUdp:
    peer: RobotLinkPeer
    conn: RobotLinkConnection
    made: list[_Attachment]
    proxies: list[RobotLinkProxy] = field(default_factory=list)


@asynccontextmanager
async def _tlcr_udp_link(
    target: Callable[[int], Awaitable[Any]] | None = None, *, events: Any = None,
    proxy: ProxyFaults | None = None,
) -> AsyncIterator[_TlcrUdp]:  # fmt: skip
    """The link over the peer with UDP allowed (`_tlc_link`'s is SSH only), through the P10-10
    proxy when `proxy` names its faults, else to `target` (the stored name's lookup)."""
    log: list[str] = []
    made: list[_Attachment] = []

    def attach(name: str) -> Callable[[RobotLinkConnection], _Attachment]:
        def make(conn: RobotLinkConnection) -> _Attachment:
            made.append(_Attachment(name, log, conn))
            return made[-1]

        return make

    setup = RobotLinkSetup(
        brain_id=BRAIN_ID, brain_ref=BRAIN, nonce=PEER_NONCE, sha=PEER_SHA, planner=_Planner(),
        settings=OfferSettings(telemetry_port=5005), decoder_factory=lambda d, _t: _Decoder(d, log),
        events=events, timers=_TLCR_FAST,
    )  # fmt: skip
    proxies: list[RobotLinkProxy] = []

    async def through(port: int) -> tuple[str, int]:
        proxies.append(RobotLinkProxy(("127.0.0.1", port), seed=7, faults=proxy))
        await proxies[-1].start()
        return ("127.0.0.1", proxies[-1].front_port)

    host = "127.0.0.1" if proxy is None else PROXY_BACK_HOST
    async with RobotLinkPeer(default_peer_script(laptop_host=host)) as peer:
        out, inp = await peer.laptop_streams()
        conn = RobotLinkConnection(
            _PeerProcess(peer, out, inp), setup, udp_target=target or through,
            recording_factory=attach("recording"), stills_factory=attach("stills"),
        )  # fmt: skip
        try:
            yield _TlcrUdp(peer, conn, made, proxies)
        finally:
            await conn.aclose()
            for made_proxy in proxies:
                await made_proxy.aclose()


async def _tlcr_until(ready: Callable[[], bool]) -> None:
    async with asyncio.timeout(WAIT_S):
        while not ready():
            await asyncio.sleep(0.01)


def _tlcr_carriers(sink: _TleSink) -> list[dict[str, Any]]:
    return [payload for event, payload in sink.events if event.endswith("_carrier")]


async def test_each_carrier_switch_the_transport_makes_is_one_event_with_its_reason() -> None:
    """K34 d: the transport's own switches, never a hand-made ask: no ack (`udp_silent`), the
    probe acked and clean (`udp_clean`), then UDP cut while the robot says it sends
    (`udp_stopped`)."""
    sink = _TleSink()
    blocked = ProxyFaults(block=True, directions=frozenset({"l2r"}))
    async with _tlcr_udp_link(events=sink, proxy=blocked) as w:
        await w.conn.start()
        transport = w.conn.transport
        await _tlcr_until(lambda: len(_tlcr_carriers(sink)) == 1)
        assert (transport.carrier, transport.fallback_reason) == ("ssh", "udp_silent")
        w.proxies[0].set_faults(ProxyFaults())
        await _tlcr_until(lambda: len(_tlcr_carriers(sink)) == 2)
        assert (transport.carrier, transport.udp_up) == ("udp", True)
        w.proxies[0].set_faults(ProxyFaults(block=True))
        async with asyncio.timeout(WAIT_S):
            while len(_tlcr_carriers(sink)) < 3:
                await w.peer.send_unit(C_JOINTS, b"raw")
                await w.peer.send_counters()
                await asyncio.sleep(0.1)

        brain = str(BRAIN_ID)
        assert _tlcr_carriers(sink) == [
            {"brain_id": brain, "carrier": "ssh", "reason": "udp_silent"},
            {"brain_id": brain, "carrier": "udp", "reason": "udp_clean"},
            {"brain_id": brain, "carrier": "ssh", "reason": "udp_stopped"},
        ]


@pytest.mark.parametrize("end", ["aclose", "eof"])
async def test_a_link_that_ends_during_the_lookup_fails_its_start_and_attaches_nothing(
    end: str, caplog: pytest.LogCaptureFixture
) -> None:
    """K34 a: an end while the stored name's lookup is awaited is the start's failure: no stream
    rows, no recording or stills attachment, no summary task, no transport task."""
    caplog.set_level(logging.INFO, logger=link_connection.__name__)
    began, release = asyncio.Event(), asyncio.Event()

    async def lookup(port: int) -> tuple[str, int]:
        began.set()
        await release.wait()
        return ("127.0.0.1", port)

    sink = _TleSink()
    async with _tlcr_udp_link(lookup, events=sink) as w:
        start = asyncio.create_task(w.conn.start())
        try:
            await asyncio.wait_for(began.wait(), WAIT_S)
            if end == "eof":
                await w.peer.drop_channel()
                await asyncio.wait_for(w.conn.transport.wait_ended(), WAIT_S)
            else:
                await asyncio.wait_for(w.conn.aclose(), WAIT_S)
        finally:
            release.set()
        with pytest.raises(LinkEndedError):
            await asyncio.wait_for(start, WAIT_S)
        assert w.made == [] and w.conn.streams.rows() == []
        assert w.conn._summary is None and w.conn._watch is None
        assert [t for t in w.conn.transport.tasks if not t.done()] == []
        assert w.conn.transport.udp_closed
        assert await asyncio.wait_for(w.conn.wait_ended(), WAIT_S) == (
            "eof" if end == "eof" else "closed"
        )
    assert not any("robot link opened" in r.getMessage() for r in caplog.records)
    assert _tlcr_kinds(sink) == ["bench.robot_link_ended"]


@pytest.mark.parametrize("end", ["aclose", "eof"])
async def test_every_end_is_one_ended_event_with_the_receivers_counts(
    end: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=link_events.__name__)
    sink = _TleSink()
    async with _tlc_link(events=sink) as w:
        await w.conn.start()
        await w.send_until(999, b"x", lambda: _tlcr_dropped(w) > 0)  # no such channel
        received = w.conn.transport.receive_counters
        assert received is not None and received.dropped > 0
        if end == "eof":
            await w.peer.drop_channel()
            await asyncio.wait_for(w.conn.wait_ended(), WAIT_S)
        await w.conn.aclose()
        await w.conn.aclose()

    ended = [payload for event, payload in sink.events if event.endswith("_ended")]
    assert len(ended) == 1 and sink.drained == 1
    assert ended[0]["reason"] == ("closed" if end == "aclose" else "eof")
    assert ended[0]["dropped"] >= received.dropped and ended[0]["packets"] == w.conn.counts.packets
    assert set(ended[0]) == {"brain_id", "reason", "packets", "rejected", "late", "dropped"}
    lines = [r.getMessage() for r in caplog.records if "robot link ended" in r.getMessage()]
    assert len(lines) == 1 and "rejected=" in lines[0] and "late=" in lines[0]


def _tlcr_dropped(w: Any) -> int:
    counters = w.conn.transport.receive_counters
    return 0 if counters is None else int(counters.dropped)


async def test_a_failed_start_still_ends_with_its_event() -> None:
    sink = _TleSink()
    async with _tlc_link(events=sink, sha="ab" * 32) as w:
        with pytest.raises(Exception):  # noqa: B017 - the start's own refusal
            await w.conn.start()

    assert _tlcr_kinds(sink) == ["bench.robot_link_ended"]


async def test_the_summary_line_comes_every_ten_seconds_while_the_link_is_up(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=link_events.__name__)
    beats = _TleBeats()
    async with _tlc_link(sleep=beats.sleep) as w:
        await w.conn.start()
        async with asyncio.timeout(WAIT_S):
            while not beats.slept:
                await asyncio.sleep(0)
        beats.beat()
        async with asyncio.timeout(WAIT_S):
            while not any("summary" in r.getMessage() for r in caplog.records):
                await asyncio.sleep(0.005)
    lines = [r.getMessage() for r in caplog.records if "robot link summary" in r.getMessage()]
    assert lines and lines[0].startswith(f"robot link summary: brain={BRAIN_ID} carrier=ssh ")
    assert beats.slept[0] == link_events.LINK_SUMMARY_S
