"""SOLUSDEV-330 P10-27S: a robot computer's camera stills for looks (P10 spec 1.11a; API plan
bench-sessions section 15.3, "Stills from a robot computer's cameras").

The port alone (injected clocks): it keeps at most `STILL_RING` stills a camera, in memory; `ring`
answers up to three nearest the moment, `next` the next still within its answer window, else ();
a still that is not a JPEG by its header, past its bounds, out of time or past the rate is dropped
and counted; its bytes reach no log record, no repr and no file. Then the attachment on a real
link (the P10-10 peer over pipes, a fake decoder): a port a live camera row, registered after
`opened` for the session's owner, unregistered first on every end path, and nothing is sent to
the robot for a still.
"""

from __future__ import annotations

import asyncio
import builtins
import io
import logging
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import pytest
from PIL import Image
from robot_link_peer import PEER_NONCE, PEER_SHA, RobotLinkPeer, default_peer_script
from solus_api.livebench.looks.look_types import (
    LOOK_STILL_MAX_HEIGHT,
    LOOK_STILL_MAX_WIDTH,
    STILL_ANSWER_S,
    WATCH_STILL_MAX_HEIGHT,
    WATCH_STILL_MAX_WIDTH,
)
from solus_api.livebench.looks.still_broker import StillBroker
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link.link_connection import (
    LinkStreamUnit,
    RobotLinkConnection,
    RobotLinkSetup,
)
from solus_api.livebench.robot_link.link_decoder import DecodedOutput, DecoderStats
from solus_api.livebench.robot_link.link_offer import OfferCamera, OfferPlan, OfferSettings
from solus_api.livebench.robot_link.link_stills import (
    ROBOT_STILL_MAX_BYTES,
    ROBOT_STILL_PORTS_MAX,
    ROBOT_STILLS_PER_S,
    RobotStillPort,
    robot_stills_factory,
)
from solus_api.livebench.session_stream_types import MAX_SESSION_STREAMS

WAIT_S = 5.0
OWNER, MATE = uuid.UUID(int=0x0A), uuid.UUID(int=0x0B)
PROJECT, SESSION = uuid.UUID(int=0x1A), uuid.UUID(int=0x1B)
CAM, STREAM = uuid.UUID(int=0xA3), uuid.UUID(int=0xC1)
BRAIN, BRAIN_ID = "ssh:" + "A" * 43, uuid.UUID("00000000-0000-4000-8000-0000000000b1")
C_CAM = 600  # the plan's first camera channel (link_offer)
NOW_US = 1_790_000_000_000_000
SECOND = 1_000_000
LOOK = {"max_width": LOOK_STILL_MAX_WIDTH, "max_height": LOOK_STILL_MAX_HEIGHT}
WATCH = {"max_width": WATCH_STILL_MAX_WIDTH, "max_height": WATCH_STILL_MAX_HEIGHT}


def _jpeg(width: int = 64, height: int = 36, shade: int = 40, fmt: str = "JPEG") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), (shade, shade, shade)).save(out, format=fmt)
    return out.getvalue()


def _tls_unit(payload: bytes, at_us: int, kind: Any = "still") -> LinkStreamUnit:
    return LinkStreamUnit(STREAM, kind, False, at_us, payload)


class _Clocks:
    """The wall (µs) and the monotonic clock (s) a port reads, moved by the test."""

    def __init__(self) -> None:
        self.wall, self.mono = NOW_US, 100.0

    def wall_us(self) -> int:
        return self.wall

    def mono_s(self) -> float:
        return self.mono


def _tls_port(
    clocks: _Clocks, *, offset: int | None = None, answer_s: float = STILL_ANSWER_S
) -> RobotStillPort:
    return RobotStillPort(
        user_id=OWNER, project_id=PROJECT, session_id=SESSION, part_id=CAM,
        offset_us=lambda: offset, wall_us=clocks.wall_us, mono=clocks.mono_s, answer_s=answer_s,
    )  # fmt: skip


def _take_spaced(port: RobotStillPort, clocks: _Clocks, stamps: list[int], data: bytes) -> None:
    for at in stamps:
        clocks.mono += 1.0  # one still a second: never past the rate
        port.take(_tls_unit(data, at))


# --- the port --------------------------------------------------------------------------------
async def test_the_port_keeps_its_ring_and_answers_ring_nearest_the_moment() -> None:
    clocks, data = _Clocks(), _jpeg()
    port = _tls_port(clocks)
    stamps = [NOW_US - 4 * SECOND + i * SECOND // 5 for i in range(5)]
    _take_spaced(port, clocks, stamps, data)
    assert port.kept == lt.STILL_RING == 3 and port.drops == 0
    got = await port.request(mode="ring", at_us=stamps[2], count=3, **LOOK)
    assert [s.at_us for s in got] == stamps[2:]  # the oldest two left the ring
    assert [s.index for s in got] == [0, 1, 2] and all(s.jpeg == data for s in got)
    one = await port.request(mode="ring", at_us=stamps[4] + 10, count=1, **LOOK)
    assert [s.at_us for s in one] == [stamps[4]]


async def test_ring_answers_nothing_far_from_the_moment() -> None:
    clocks = _Clocks()
    port = _tls_port(clocks)
    _take_spaced(port, clocks, [NOW_US - SECOND], _jpeg())
    assert await port.request(mode="ring", at_us=NOW_US + 60 * SECOND, count=3, **LOOK) == ()


async def test_next_answers_the_next_still_within_its_window() -> None:
    clocks, data = _Clocks(), _jpeg()
    port = _tls_port(clocks)
    _take_spaced(port, clocks, [NOW_US - SECOND], _jpeg(shade=1))
    asking = asyncio.create_task(port.request(mode="next", at_us=NOW_US, count=1, **WATCH))
    await asyncio.sleep(0)
    assert not asking.done()
    _take_spaced(port, clocks, [NOW_US], data)
    async with asyncio.timeout(WAIT_S):
        got = await asking
    assert [(s.at_us, s.jpeg) for s in got] == [(NOW_US, data)]


async def test_next_answers_nothing_when_no_still_comes_in_time() -> None:
    assert _tls_port(_Clocks()).answer_s == STILL_ANSWER_S
    port = _tls_port(_Clocks(), answer_s=0.01)
    async with asyncio.timeout(WAIT_S):
        assert await port.request(mode="next", at_us=NOW_US, count=1, **WATCH) == ()


@pytest.mark.parametrize(
    "case",
    ["png", "garbage", "wide", "tall", "bytes", "old", "ahead", "negative"],
)
async def test_a_still_out_of_its_bounds_is_dropped_and_counted(case: str) -> None:
    clocks = _Clocks()
    port = _tls_port(clocks)
    data, at = _jpeg(), NOW_US
    if case == "png":
        data = _jpeg(fmt="PNG")
    elif case == "garbage":
        data = b"\xff\xd8\xff\xe0" + bytes(40)
    elif case in ("wide", "tall"):
        data = _jpeg(641, 360) if case == "wide" else _jpeg(640, 361)
    elif case == "bytes":
        data = data + bytes(ROBOT_STILL_MAX_BYTES)
    else:
        at = {"old": NOW_US - 6 * SECOND, "ahead": NOW_US + 6 * SECOND, "negative": -1}[case]
    _take_spaced(port, clocks, [at], data)
    assert (port.kept, port.drops) == (0, 1)
    assert await port.request(mode="ring", at_us=NOW_US, count=3, **LOOK) == ()


async def test_a_video_unit_is_no_still_and_no_drop() -> None:
    port = _tls_port(_Clocks())
    port.take(_tls_unit(b"\x00\x00\x00\x01\x65", NOW_US, kind="video"))
    assert (port.kept, port.drops) == (0, 0)


async def test_stills_past_the_rate_are_dropped_before_any_check() -> None:
    clocks, data = _Clocks(), _jpeg()
    port = _tls_port(clocks)
    for _ in range(ROBOT_STILLS_PER_S + 3):
        port.take(_tls_unit(data, NOW_US))  # all within one second
    assert ROBOT_STILLS_PER_S == 2 * lt.STILL_HZ
    assert port.drops == 3 and port.kept == lt.STILL_RING
    clocks.mono += 1.01
    port.take(_tls_unit(data, NOW_US))
    assert port.drops == 3


async def test_a_still_is_placed_on_the_session_axis_by_the_link_offset() -> None:
    clocks = _Clocks()
    port = _tls_port(clocks, offset=-2 * SECOND)  # host minus robot: the robot runs 2 s ahead
    _take_spaced(port, clocks, [NOW_US + 2 * SECOND], _jpeg())
    got = await port.request(mode="ring", at_us=NOW_US, count=1, **LOOK)
    assert [s.at_us for s in got] == [NOW_US]


@pytest.mark.parametrize(
    "ask",
    [
        {"mode": "sometimes", "at_us": NOW_US, "count": 1, **LOOK},
        {"mode": "ring", "at_us": NOW_US, "count": 0, **LOOK},
        {"mode": "ring", "at_us": NOW_US, "count": 4, **LOOK},
        {"mode": "ring", "at_us": -1, "count": 1, **LOOK},
        {"mode": "ring", "at_us": NOW_US, "count": 1, "max_width": 1920, "max_height": 1080},
    ],
)
async def test_a_request_out_of_its_shape_answers_nothing(
    ask: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    clocks = _Clocks()
    port = _tls_port(clocks)
    _take_spaced(port, clocks, [NOW_US], _jpeg())
    with caplog.at_level(logging.INFO):
        assert await port.request(**ask) == ()
    assert f"robot still request refused: session={SESSION} part={CAM}" in caplog.text


async def test_close_answers_a_waiting_next_and_takes_no_more() -> None:
    clocks = _Clocks()
    port = _tls_port(clocks)
    asking = asyncio.create_task(port.request(mode="next", at_us=NOW_US, count=1, **WATCH))
    await asyncio.sleep(0)
    port.close()
    async with asyncio.timeout(WAIT_S):
        assert await asking == ()
    _take_spaced(port, clocks, [NOW_US], _jpeg())
    assert port.kept == 0
    assert await port.request(mode="ring", at_us=NOW_US, count=1, **LOOK) == ()


async def test_its_bytes_reach_no_log_record_no_repr_and_no_file(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    clocks, marker = _Clocks(), b"SECRETSCENE"
    good = _jpeg()
    bad = b"\xff\xd8\xff\xe0" + marker + bytes(8)

    def no_file(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a still never touches a file")

    port = _tls_port(clocks)
    monkeypatch.setattr(builtins, "open", no_file)
    with caplog.at_level(logging.DEBUG, logger="solus_api.livebench.robot_link.link_stills"):
        _take_spaced(port, clocks, [NOW_US, NOW_US + 1], bad + marker)
        _take_spaced(port, clocks, [NOW_US], good)
        got = await port.request(mode="ring", at_us=NOW_US, count=3, **LOOK)
        await port.request(mode="ring", at_us=-5, count=3, **LOOK)
    monkeypatch.undo()
    assert got and port.drops == 2
    texts = [r.getMessage() for r in caplog.records] + [repr(port), repr(got)]
    assert caplog.records and all("SECRETSCENE" not in t for t in texts)
    assert all("\\xff\\xd8" not in t for t in texts)
    assert "robot still dropped: session=" in caplog.text and str(SESSION) in repr(port)


def test_the_port_has_no_way_to_send() -> None:
    port = _tls_port(_Clocks())
    assert not any("send" in name for name in dir(port))


# --- the attachment on a real link ----------------------------------------------------------
class _PeerProcess:
    def __init__(self, peer: RobotLinkPeer, out: asyncio.StreamReader, inp: asyncio.StreamWriter):
        self.peer, self.stdout, self.stdin = peer, out, inp

    async def wait(self) -> object:
        return await self.peer.wait_ended(WAIT_S * 4)

    def kill_group(self) -> None:
        return None


class _Planner:
    """One camera mapped; both names of the parts query (the refuse set, then the allow-list)."""

    async def plan(self, hello: lt.StreamerHello, offered: lt.StreamerOffered | None) -> OfferPlan:
        return OfferPlan(BRAIN, 64, cameras=(OfferCamera("/dev/video0", CAM, "cam-front"),))

    async def refuse(self, roots: tuple[str, ...]) -> frozenset[uuid.UUID]:
        return frozenset()

    async def landing(self, *args: Any) -> frozenset[uuid.UUID]:
        return frozenset({CAM})


class _Decoder:
    def __init__(self, deliver: Callable[[DecodedOutput], None], log: list[str]) -> None:
        self.log = log

    @property
    def stats(self) -> DecoderStats:
        return DecoderStats("idle", None, 0, 0, 0)

    def define(self, *args: Any) -> bool:
        return True

    def message(self, *args: Any) -> bool:
        return True

    def still(self, *args: Any) -> bool:
        return True

    async def settled(self) -> None:
        return None

    async def aclose(self) -> None:
        self.log.append("decoder")


class _SpyBroker(StillBroker):
    """Records, at each unregister, whether the camera's row was still live."""

    def __init__(self, log: list[str]) -> None:
        super().__init__()
        self.log: list[str] = log
        self.conn: RobotLinkConnection | None = None
        self.registered: list[Any] = []

    def register(self, port: Any) -> None:
        self.registered.append(port)
        super().register(port)

    def unregister(self, port: Any) -> None:
        assert self.conn is not None
        live = [r.status for r in self.conn.streams.rows() if r.part_id == CAM] == ["live"]
        self.log.append("unregister:" + ("live" if live else "ended"))
        super().unregister(port)


@dataclass
class _Tls:
    peer: RobotLinkPeer
    conn: RobotLinkConnection
    broker: _SpyBroker
    log: list[str]

    async def send_still(self, data: bytes, done: Callable[[], bool]) -> None:
        """P10-08's link bucket starts empty: the first unit may be refused, so send again."""
        async with asyncio.timeout(WAIT_S):
            while not done():
                await self.peer.send_unit(C_CAM, data, producer_us=time.time_ns() // 1000)
                for _ in range(20):
                    if done():
                        return
                    await asyncio.sleep(0.01)

    async def ask(self, user: uuid.UUID) -> tuple[Any, ...]:
        return await self.broker.ask(
            billed_user=user, project_id=PROJECT, session_id=SESSION, part_id=CAM, mode="ring",
            at_us=time.time_ns() // 1000, count=3, **LOOK,
        )  # fmt: skip


@asynccontextmanager
async def _tls_link() -> AsyncIterator[_Tls]:
    log: list[str] = []
    broker = _SpyBroker(log)
    setup = RobotLinkSetup(
        brain_id=BRAIN_ID, brain_ref=BRAIN, nonce=PEER_NONCE, sha=PEER_SHA, planner=_Planner(),
        settings=OfferSettings(), ssh_only=True,
        decoder_factory=lambda deliver, _tag: _Decoder(deliver, log),
    )  # fmt: skip
    factory = robot_stills_factory(broker, user_id=OWNER, project_id=PROJECT, session_id=SESSION)

    async def target(port: int) -> tuple[str, int]:
        return ("127.0.0.1", port)

    async with RobotLinkPeer(default_peer_script()) as peer:
        out, inp = await peer.laptop_streams()
        conn = RobotLinkConnection(
            _PeerProcess(peer, out, inp), setup, udp_target=target, stills_factory=factory
        )
        broker.conn = conn
        try:
            yield _Tls(peer, conn, broker, log)
        finally:
            await conn.aclose()


async def test_a_camera_port_is_registered_after_opened_for_the_sessions_owner() -> None:
    assert ROBOT_STILL_PORTS_MAX == MAX_SESSION_STREAMS
    async with _tls_link() as w:
        assert not w.broker.has_port(PROJECT, SESSION, CAM)
        await w.conn.start()
        assert w.broker.has_port(PROJECT, SESSION, CAM)
        [port] = w.broker.registered
        assert (port.user_id, port.project_id, port.session_id, port.part_id) == (
            OWNER, PROJECT, SESSION, CAM,
        )  # fmt: skip
        data = _jpeg()
        await w.send_still(data, lambda: port.kept > 0)
        got = await w.ask(OWNER)
        assert got and got[-1].jpeg == data
        assert await w.ask(MATE) == ()  # a teammate's look reads recordings only
        assert not any("still" in line.op for line in w.peer.received)


async def _tls_end_by_eof(w: _Tls) -> None:
    await w.peer.drop_channel()
    assert await w.conn.wait_ended() == "eof"


async def _tls_end_by_error(w: _Tls) -> None:
    await w.peer.send_error("reader")
    assert await w.conn.wait_ended() == "robot_error"


async def _tls_end_by_aclose(w: _Tls) -> None:
    await w.conn.aclose()


@pytest.mark.parametrize("end", ["stop", "crash", "aclose"])
async def test_the_ports_are_unregistered_first_on_every_end_path(end: str) -> None:
    ends = {"stop": _tls_end_by_eof, "crash": _tls_end_by_error, "aclose": _tls_end_by_aclose}
    async with _tls_link() as w:
        await w.conn.start()
        [port] = w.broker.registered
        async with asyncio.timeout(WAIT_S * 2):
            await ends[end](w)
            await w.conn.aclose()
        assert w.log == ["unregister:live", "decoder"]
        assert not w.broker.has_port(PROJECT, SESSION, CAM)
        assert await port.request(mode="ring", at_us=NOW_US, count=1, **LOOK) == ()
