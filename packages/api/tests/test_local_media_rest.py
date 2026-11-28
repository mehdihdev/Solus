"""SOLUSDEV-330 P5 (B4-stream-rest): `LocalMediaConnection.after_queued`, how the media socket
rests a part only once the packets its stream sent went through the session's pump, so a packet
still queued at the close never notes the part live again (docs/api/bench-sessions.md 15.3).

A plain connection, a tap that records what it saw; no app, no database, no socket.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import pytest
from solus_api.agent.interfaces import TelemetryWindow
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.local_media import LocalMediaConnection, LocalMediaRegistry

_TLR_KEY = "cam-key"


class _TlrTap:
    """A tap that notes each packet's seq, held while `gate` is clear."""

    def __init__(self, seen: list[str]) -> None:
        self.seen, self.gate = seen, asyncio.Event()
        self.gate.set()

    async def __call__(self, packet: TelemetryPacket) -> Sequence[TelemetryPacket] | None:
        await self.gate.wait()
        self.seen.append(f"packet {packet.seq}")
        return None


def _tlr_packet(seq: int) -> TelemetryPacket:
    return TelemetryPacket(
        device_id=_TLR_KEY, timestamp=datetime.now(UTC), values={"brightness": 1.0}, seq=seq
    )


async def _tlr_conn(seen: list[str]) -> tuple[LocalMediaConnection, _TlrTap]:
    conn = LocalMediaConnection(cameras={uuid.uuid4(): _TLR_KEY}, registry=LocalMediaRegistry())
    tap = _TlrTap(seen)
    conn.tap = tap
    await conn.subscribe(TelemetryWindow(duration_seconds=1.0))
    return conn, tap


async def _tlr_until(seen: list[str], count: int) -> None:
    async with asyncio.timeout(2.0):
        while len(seen) < count:
            await asyncio.sleep(0.005)


async def test_with_nothing_queued_the_callback_runs_at_once() -> None:
    seen: list[str] = []
    conn, _ = await _tlr_conn(seen)

    conn.after_queued(uuid.uuid4(), lambda: seen.append("rest"))

    assert seen == ["rest"]
    await conn.aclose()


async def test_the_callback_waits_for_the_packets_fed_before_it_and_not_for_later_ones() -> None:
    seen: list[str] = []
    conn, tap = await _tlr_conn(seen)
    tap.gate.clear()  # the pump is held on the first packet
    conn.feed([_tlr_packet(0), _tlr_packet(1)])

    conn.after_queued(uuid.uuid4(), lambda: seen.append("rest"))
    conn.feed([_tlr_packet(2)])  # the next stream's first packet
    await asyncio.sleep(0.02)
    assert seen == []  # nothing tapped yet: nothing rested

    tap.gate.set()
    await _tlr_until(seen, 4)

    assert seen == ["packet 0", "packet 1", "rest", "packet 2"]
    await conn.aclose()


async def test_a_second_call_for_one_key_replaces_the_first() -> None:
    seen: list[str] = []
    conn, tap = await _tlr_conn(seen)
    tap.gate.clear()
    part = uuid.uuid4()
    conn.feed([_tlr_packet(0)])
    conn.after_queued(part, lambda: seen.append("first"))
    conn.feed([_tlr_packet(1)])
    conn.after_queued(part, lambda: seen.append("second"))

    tap.gate.set()
    await _tlr_until(seen, 3)

    assert seen == ["packet 0", "packet 1", "second"]  # one waiting a key: bounded by the parts
    await conn.aclose()


async def test_a_closed_connection_never_calls_back() -> None:
    seen: list[str] = []
    conn, tap = await _tlr_conn(seen)
    tap.gate.clear()
    conn.feed([_tlr_packet(0)])
    conn.after_queued(uuid.uuid4(), lambda: seen.append("waiting"))

    await conn.aclose()
    conn.after_queued(uuid.uuid4(), lambda: seen.append("after"))

    assert seen == []


async def test_without_a_pump_the_callback_runs_at_once() -> None:
    seen: list[str] = []
    conn = LocalMediaConnection(cameras={uuid.uuid4(): _TLR_KEY}, registry=LocalMediaRegistry())
    conn.feed([_tlr_packet(0)])  # queued, and nothing pumps it

    conn.after_queued(uuid.uuid4(), lambda: seen.append("rest"))

    assert seen == ["rest"]
    await conn.aclose()


async def test_a_callback_that_raises_is_logged_and_the_pump_goes_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    seen: list[str] = []
    conn, tap = await _tlr_conn(seen)
    tap.gate.clear()
    conn.feed([_tlr_packet(0)])

    def broken() -> None:
        raise LookupError("the session left the ring")

    conn.after_queued(uuid.uuid4(), broken)
    with caplog.at_level(logging.WARNING):
        tap.gate.set()
        await _tlr_until(seen, 1)
        conn.feed([_tlr_packet(1)])
        await _tlr_until(seen, 2)
        conn.after_queued(uuid.uuid4(), broken)  # at once: raises nothing either

    assert seen == ["packet 0", "packet 1"]
    failed = [r.getMessage() for r in caplog.records if "after the queue failed" in r.getMessage()]
    assert len(failed) == 2 and all("error=LookupError" in line for line in failed)
    await conn.aclose()
