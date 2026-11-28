"""SOLUSDEV-330 P10-13: one robot computer's link as a session connection (P10 spec 1.10, 1.9).

Against the P10-10 peer (the real wire and control protocol over pipes, SSH carrier) with a
scripted planner and a fake decoder (the real child is P10-11's): the connection is a
`TappableConnection` and a robot link; its status moves connected, streaming, disconnected;
numbers reach the tap stamped by the robot; video units pass their check or are dropped and
counted; stills come back as the camera's measures; CAN frames reach a `FrameFeed`; the stream
rows say the encoder, the codec, the device stamp, the brain and the CPU; the device facts hold
1.10's tables, bounded and read by the session index; the factories run once after `opened`
and are closed first on every end path; the queue drops new past its bound.
"""

from __future__ import annotations

import asyncio
import struct
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from robot_link_peer import PEER_NONCE, PEER_SHA, RobotLinkPeer, default_peer_script
from solus_api.agent.interfaces import TelemetryWindow
from solus_api.connectors.live import LiveStatus
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench import bench_session_index as index
from solus_api.livebench.robot_link import link_connection
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link.link_connection import (
    LinkStreamUnit,
    RobotLinkConnection,
    RobotLinkSetup,
)
from solus_api.livebench.robot_link.link_decoder import (
    DecodedLidar,
    DecodedMeasures,
    DecodedOutput,
    DecodedReadings,
    DecodedRefusal,
    DecoderStats,
)
from solus_api.livebench.robot_link.link_errors import link_error_sentence
from solus_api.livebench.robot_link.link_offer import (
    OfferCamera,
    OfferPlan,
    OfferSettings,
    OfferTopic,
)
from solus_api.livebench.robot_link.link_wire import FLAG_KEY_UNIT
from solus_api.livebench.session_streams import SessionStreams
from solus_api.livebench.sessions import TappableConnection

from livebench import local

WAIT_S = 5.0
BRAIN, BRAIN_ID = "ssh:" + "A" * 43, uuid.UUID("00000000-0000-4000-8000-0000000000b1")
ARM, LIDAR = uuid.UUID(int=0xA1), uuid.UUID(int=0xA2)
CAM, OTHER = uuid.UUID(int=0xA3), uuid.UUID(int=0xB1)
LANDING = frozenset({ARM, LIDAR, CAM})  # the session robot's parts (the planner's landing set)
JOINTS_T, SCAN_T = "demo_msgs/msg/Joints", "demo_msgs/msg/Scan"
C_JOINTS, C_SCAN, C_ODOM, C_CAM, C_LIB, C_CAN = 0, 1, 2, 600, 700, 710
PLAN = OfferPlan(
    BRAIN, 64,
    topics=(
        OfferTopic("/arm/joints", JOINTS_T, "numbers", ARM, "/arm/joints", ("/arm/joints/elbow",)),
        OfferTopic("/scan", SCAN_T, "scan", LIDAR, "/scan", ("/scan",)),
        OfferTopic("/odom", JOINTS_T, "numbers"),
    ),
    cameras=(OfferCamera("/dev/video0", CAM, "cam-front"),),
    can=("vcan0",),
)  # fmt: skip
H264_KEY = b"\x00\x00\x00\x01\x09\xf0\x00\x00\x00\x01\x65\x88\x84\x00"
H264_LIE = b"\x00\x00\x00\x01\x41\x9a\x02\x03"  # flagged key, holds no IDR
VP8_KEY = b"\x10\x02\x00\x9d\x01\x2a\x80\x02\xe0\x01"
STILL = b"\xff\xd8\xff\xe0" + bytes(16) + b"\xff\xd9"
STAMP_US = 1_763_900_000_123_456
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class _PeerProcess:
    def __init__(self, peer: RobotLinkPeer, out: asyncio.StreamReader, inp: asyncio.StreamWriter):
        self.peer, self.stdout, self.stdin = peer, out, inp
        self.kills = 0

    async def wait(self) -> object:
        return await self.peer.wait_ended(WAIT_S * 4)

    def kill_group(self) -> None:
        self.kills += 1


class _Planner:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def plan(self, hello: lt.StreamerHello, offered: lt.StreamerOffered | None) -> OfferPlan:
        assert offered is not None and hello.sha == PEER_SHA
        self.calls.append("plan")
        return PLAN

    async def landing(self) -> frozenset[uuid.UUID]:
        self.calls.append("landing")
        return LANDING


class _Decoder:
    """Defines all but `/odom` (refused `view`); a message's data names what it decodes to."""

    def __init__(self, deliver: Callable[[DecodedOutput], None], log: list[str]) -> None:
        self.deliver, self.log = deliver, log
        self.defined: dict[int, str] = {}
        self.messages: list[tuple[int, int, bytes]] = []
        self.stills: list[tuple[int, int]] = []
        self.closed = False

    @property
    def stats(self) -> DecoderStats:
        if self.log and self.log[0] == "unconfined":  # the cage did not apply (K23)
            return DecoderStats("unconfined", "decoder_unconfined", 0, 0, 0)
        return DecoderStats("idle", None, 0, 0, 0)

    def define(self, c: int, topic: str, type_name: str, view: str, text: str | None) -> bool:
        self.defined[c] = view
        if topic == "/odom":
            self.deliver(DecodedRefusal(c, "view"))
        return True

    def message(self, c: int, producer_us: int, data: bytes) -> bool:
        self.messages.append((c, producer_us, data))
        at = EPOCH + timedelta(microseconds=producer_us)
        count = 4100 if data == b"many" else 1
        if c == C_SCAN:
            self.deliver(DecodedLidar(c, producer_us, "scan", struct.pack("<ffI", 0, 0.1, 0)))
        packets = tuple(
            TelemetryPacket(device_id="/arm/joints/wrist", timestamp=at, values={"p": float(i)})
            for i in range(count)
        )
        self.deliver(DecodedReadings(c, packets))
        return True

    def still(self, c: int, producer_us: int, jpeg: bytes) -> bool:
        self.stills.append((c, producer_us))
        self.deliver(DecodedMeasures(c, producer_us, {"brightness": 0.5}, {}))
        return True

    async def settled(self) -> None:
        return None

    async def aclose(self) -> None:
        self.closed = True
        self.log.append("decoder")


@dataclass
class _Attachment:
    name: str
    log: list[str]
    conn: RobotLinkConnection

    async def aclose(self) -> None:
        self.log.append(self.name)


@dataclass
class _Tlc:
    peer: RobotLinkPeer
    conn: RobotLinkConnection
    process: _PeerProcess
    planner: _Planner
    decoders: list[_Decoder]
    feed: Any
    log: list[str]
    made: list[_Attachment]
    packets: list[TelemetryPacket] = field(default_factory=list)

    @property
    def decoder(self) -> _Decoder:
        return self.decoders[0]

    async def tap(self, packet: TelemetryPacket) -> None:
        self.packets.append(packet)

    async def send_until(
        self, c: int, unit: bytes, done: Callable[[], bool], *, flags: int = 0
    ) -> None:
        """P10-08's link bucket starts empty: the first unit may be refused, so send again."""
        async with asyncio.timeout(WAIT_S):
            while not done():
                await self.peer.send_unit(c, unit, flags=flags, producer_us=STAMP_US)
                for _ in range(20):
                    if done():
                        return
                    await asyncio.sleep(0.005)


@asynccontextmanager
async def _tlc_link(events: Any = None, sleep: Any = None, **script: Any) -> AsyncIterator[_Tlc]:
    """The link over the peer; `events` and `sleep` are the report's (`test_link_connection_
    report.py`), else none and the real sleep."""
    log: list[str] = []
    decoders: list[_Decoder] = []
    made: list[_Attachment] = []
    feed = local.robot_streams().FrameFeed()
    planner = _Planner()

    def decoder(deliver: Callable[[DecodedOutput], None], _tag: str) -> _Decoder:
        decoders.append(_Decoder(deliver, log))
        return decoders[-1]

    def factory(name: str) -> Callable[[RobotLinkConnection], _Attachment]:
        def make(conn: RobotLinkConnection) -> _Attachment:
            made.append(_Attachment(name, log, conn))
            return made[-1]

        return make

    setup = RobotLinkSetup(
        brain_id=BRAIN_ID, brain_ref=BRAIN, nonce=PEER_NONCE, sha=PEER_SHA, planner=planner,
        settings=OfferSettings(telemetry_port=5005), ssh_only=True, can_feeds={"vcan0": feed},
        decoder_factory=decoder, events=events,
    )  # fmt: skip
    extra: dict[str, Any] = {} if sleep is None else {"sleep": sleep}

    async def target(port: int) -> tuple[str, int]:
        return ("127.0.0.1", port)

    async with RobotLinkPeer(default_peer_script(**script)) as peer:
        out, inp = await peer.laptop_streams()
        process = _PeerProcess(peer, out, inp)
        conn = RobotLinkConnection(
            process, setup, udp_target=target, recording_factory=factory("recording"),
            stills_factory=factory("stills"), **extra,
        )  # fmt: skip
        world = _Tlc(peer, conn, process, planner, decoders, feed, log, made)
        conn.tap = world.tap
        try:
            yield world
        finally:
            await conn.aclose()


def _tlc_row(conn: RobotLinkConnection, part: uuid.UUID) -> Any:
    return next(row for row in conn.streams.rows() if row.part_id == part)


async def test_it_is_a_tappable_connection_and_its_status_moves() -> None:
    async with _tlc_link() as w:
        typed: TappableConnection = w.conn
        assert typed is w.conn and type(w.conn).robot_link is True
        assert isinstance(w.conn.streams, SessionStreams)
        assert w.conn.status() is LiveStatus.DISCONNECTED  # before the hello
        await w.conn.start()
        assert w.conn.status() is LiveStatus.CONNECTED
        await w.send_until(C_JOINTS, b"raw", lambda: bool(w.decoder.messages))
        assert w.conn.status() is LiveStatus.STREAMING
        await w.conn.aclose()
        assert w.conn.status() is LiveStatus.DISCONNECTED


async def test_what_open_asked_for_and_the_refused_definition() -> None:
    async with _tlc_link() as w:
        await w.conn.start()
        line = await w.peer.wait_line("open", WAIT_S)
        assert isinstance(line, lt.LinkOpen)
        assert [(x.c, x.topic, x.kind) for x in line.want] == [
            (C_JOINTS, "/arm/joints", "numbers"), (C_SCAN, "/scan", "scan"),
        ]  # fmt: skip
        assert [c.dev for c in line.cams] == ["/dev/video0"] and line.carrier == "ssh"
        assert line.lib == lt.WantLib(c=C_LIB, port=5005)
        assert [c.iface for c in line.can] == ["vcan0"]
        assert w.decoder.defined == {C_JOINTS: "numbers", C_SCAN: "scan", C_ODOM: "numbers"}
        assert ("/odom", "view") in w.conn.notes
        assert w.planner.calls == ["plan", "landing"]


async def test_numbers_reach_the_tap_stamped_by_the_robot() -> None:
    async with _tlc_link() as w:
        await w.conn.start()
        await w.conn.subscribe(TelemetryWindow(duration_seconds=10))
        await w.send_until(C_JOINTS, b"raw", lambda: bool(w.packets))
        assert w.decoder.messages[0] == (C_JOINTS, STAMP_US, b"raw")
        packet = w.packets[0]
        assert packet.device_id == "/arm/joints/wrist"
        assert packet.timestamp == EPOCH + timedelta(microseconds=STAMP_US)
        assert w.conn.device_facts["folds"]["/arm/joints/wrist"] == BRAIN
        assert index.alias_source_of(w.conn, "/arm/joints/wrist") == "ros2"


async def test_a_library_line_becomes_a_packet_and_a_bad_line_is_dropped() -> None:
    async with _tlc_link() as w:
        await w.conn.start()
        await w.conn.subscribe(TelemetryWindow(duration_seconds=10))
        await w.send_until(C_LIB, b'{"device_id": "x"}', lambda: w.conn.counts.dropped > 0)
        line = b'{"device_id":"/solus/lib/arm","values":{"v":1.5},"units":{"v":"V"}}\n'
        await w.send_until(C_LIB, line, lambda: bool(w.packets))
        packet = w.packets[0]
        assert (packet.device_id, packet.values, packet.units) == (
            "/solus/lib/arm",
            {"v": 1.5},
            {"v": "V"},
        )
        assert index.alias_source_of(w.conn, "/solus/lib/arm") is None  # its claim is no alias
        assert w.conn.device_facts["folds"]["/solus/lib/arm"] == BRAIN


@pytest.mark.parametrize("encoder", ["x264", "vp8"])
async def test_video_units_pass_their_check_and_reach_the_subscribers(encoder: str) -> None:
    async with _tlc_link(encoder=encoder) as w:
        await w.conn.start()
        row = _tlc_row(w.conn, CAM)
        seen: list[LinkStreamUnit] = []
        stop = w.conn.subscribe_stream(row.stream_id, seen.append)
        good, bad = (VP8_KEY, b"\x11\x00") if encoder == "vp8" else (H264_KEY, H264_LIE)
        await w.send_until(C_CAM, bad, lambda: w.conn.counts.units_dropped > 0, flags=FLAG_KEY_UNIT)
        assert seen == []
        await w.send_until(C_CAM, good, lambda: bool(seen), flags=FLAG_KEY_UNIT)
        unit = seen[0]
        assert (unit.kind, unit.key, unit.producer_us, unit.payload) == (
            "video",
            True,
            STAMP_US,
            good,
        )
        stop()
        before, later = len(seen), list[LinkStreamUnit]()
        w.conn.subscribe_stream(row.stream_id, later.append)
        await w.send_until(C_CAM, good, lambda: bool(later), flags=FLAG_KEY_UNIT)
        assert len(seen) == before and later[0].stream_id == row.stream_id
        with pytest.raises(KeyError):
            w.conn.subscribe_stream(uuid.UUID(int=1), later.append)


async def test_stills_come_back_as_the_cameras_measures() -> None:
    async with _tlc_link() as w:
        await w.conn.start()
        await w.conn.subscribe(TelemetryWindow(duration_seconds=10))
        seen: list[LinkStreamUnit] = []
        w.conn.subscribe_stream(_tlc_row(w.conn, CAM).stream_id, seen.append)
        await w.send_until(C_CAM, STILL, lambda: bool(w.packets))
        assert w.decoder.stills[0] == (C_CAM, STAMP_US)
        assert (w.packets[0].device_id, w.packets[0].values) == ("cam-front", {"brightness": 0.5})
        assert seen and seen[0].kind == "still"


async def test_scans_reach_the_lidar_rows_subscribers() -> None:
    async with _tlc_link() as w:
        await w.conn.start()
        row = _tlc_row(w.conn, LIDAR)
        assert (row.kind, row.codec) == ("scan", "solus.scan")
        seen: list[LinkStreamUnit] = []
        w.conn.subscribe_stream(row.stream_id, seen.append)
        await w.send_until(C_SCAN, b"raw scan", lambda: bool(seen))
        assert seen[0].kind == "scan" and seen[0].producer_us == STAMP_US


async def test_can_frames_reach_the_frame_feed() -> None:
    async with _tlc_link() as w:
        await w.conn.start()
        frames = struct.pack(">IBB", 0x123, 2, 0) + b"\xab\xcd" + struct.pack(">IBB", 0x7FF, 0, 0)
        await w.send_until(C_CAN, b"\x00\x00", lambda: w.conn.counts.dropped > 0)  # malformed
        got: list[Any] = []

        def taken() -> bool:
            frame = w.feed.get(0)
            got.extend([frame] if frame is not None else [])
            return len(got) >= 2

        await w.send_until(C_CAN, frames, taken)
        assert [(f.payload, f.address) for f in got[:2]] == [(b"\xab\xcd", "0x123"), (b"", "0x7ff")]


async def test_the_stream_rows_say_encoder_codec_device_stamp_brain_and_cpu() -> None:
    async with _tlc_link() as w:
        await w.conn.start()
        await w.peer.send_counters()
        async with asyncio.timeout(WAIT_S):
            while w.conn.recording_state is None:
                await asyncio.sleep(0.005)
        row = _tlc_row(w.conn, CAM)
        assert (row.kind, row.codec, row.encoder, row.brain_id) == (
            "video", "avc1.42e01f", "x264", BRAIN_ID,
        )  # fmt: skip
        assert (row.clock.stamped_by, row.producer, row.device_id) == (
            "device", "robot-computer", "cam-front",
        )  # fmt: skip
        assert row.encoder_cpu_pct == 12.5 and row.status == "live"
        await w.conn.aclose()
        assert all(r.status == "ended" for r in w.conn.streams.rows())


async def test_the_device_facts_hold_the_tables_of_1_10() -> None:
    async with _tlc_link() as w:
        await w.conn.start()
        facts = w.conn.device_facts
        assert set(facts) == {"offsets", "folds", "alias_source", "allowed", "link"}
        assert isinstance(facts["allowed"], list) and set(facts["allowed"]) == LANDING
        assert list(facts["offsets"]) == [BRAIN] and isinstance(facts["offsets"][BRAIN], int)
        assert index.offsets_of(w.conn)() == facts["offsets"]
        folds = index.folds_of(w.conn)
        assert folds == {"/arm/joints": BRAIN, "/arm/joints/elbow": BRAIN, "/scan": BRAIN}
        assert index.allowed_of(w.conn, "/arm/joints/elbow") == LANDING
        assert OTHER not in LANDING
        link = index.link_facts_of(w.conn)[BRAIN]
        assert (link.carrier, link.fallback_reason, link.encoders) == ("ssh", "ssh_only", ["x264"])
        assert all(len(facts[name]) <= index.MAX_LINK_FACT_ENTRIES for name in facts)


async def test_an_unconfined_decoder_asks_for_no_topic_and_says_so() -> None:
    async with _tlc_link() as w:
        w.log.append("unconfined")
        await w.conn.start()
        line = await w.peer.wait_line("open", WAIT_S)
        assert isinstance(line, lt.LinkOpen) and line.want == [] and len(line.cams) == 1
        assert ("/arm/joints", "decoder_unconfined") in w.conn.notes
        error = index.link_facts_of(w.conn)[BRAIN].error
        assert error == link_error_sentence("decoder_unconfined") and error != "decoder_unconfined"


def _tlc_readings(c: int, *devices: str) -> DecodedReadings:
    at = EPOCH + timedelta(microseconds=STAMP_US)
    packets = tuple(TelemetryPacket(device_id=d, timestamp=at, values={"p": 1.0}) for d in devices)
    return DecodedReadings(c, packets)


async def _tlc_tapped(w: _Tlc, count: int) -> list[str]:
    """The device ids the tap received once `count` packets are queued and drained."""
    async with asyncio.timeout(WAIT_S):
        while len(w.packets) < count or not w.conn._queue.empty():
            await asyncio.sleep(0.005)
    return [p.device_id for p in w.packets]


async def test_a_decoded_reading_is_queued_only_under_its_channels_topic() -> None:
    """S1: the decoder's device ids are built from the robot's bytes; each is held under its
    channel's topic (the topic itself or `<topic>/...`) at the parent, the rest dropped."""
    async with _tlc_link() as w:
        await w.conn.start()
        await w.conn.subscribe(TelemetryWindow(duration_seconds=10))
        bad = ("/scan", "/arm/jointsX/a", "/wrist", "/other/arm/joints/a", "arm/joints/a")
        good = ("/arm/joints", "/arm/joints/wrist")
        w.decoder.deliver(_tlc_readings(C_JOINTS, bad[0], good[0], *bad[1:], good[1]))
        assert await _tlc_tapped(w, 2) == list(good)
        assert w.conn.counts.dropped == len(bad) and w.conn.counts.packets == 2
        assert not set(bad[1:]) & set(w.conn.device_facts["folds"])  # `/scan` is folded at start


@pytest.mark.parametrize(
    "c", [C_ODOM, 99, C_CAM, C_LIB, C_CAN], ids=["refused", "unknown", "video", "line", "can"]
)
async def test_a_reading_of_a_channel_not_an_opened_ros_one_is_dropped(c: int) -> None:
    async with _tlc_link() as w:
        await w.conn.start()
        await w.conn.subscribe(TelemetryWindow(duration_seconds=10))
        w.decoder.deliver(_tlc_readings(c, "/arm/joints/wrist", "cam-front", "/solus/lib/arm"))
        w.decoder.deliver(_tlc_readings(C_JOINTS, "/arm/joints"))
        assert await _tlc_tapped(w, 1) == ["/arm/joints"]
        assert w.conn.counts.dropped == 3 and w.conn.counts.packets == 1


async def test_a_new_device_past_the_facts_tables_is_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S1: a device the link cannot declare (its tables full) is never queued; one already
    declared still passes. The start declares three: `/arm/joints`, its elbow and `/scan`."""
    monkeypatch.setattr(link_connection, "LINK_FACTS_MAX", 4)
    async with _tlc_link() as w:
        await w.conn.start()
        await w.conn.subscribe(TelemetryWindow(duration_seconds=10))
        w.decoder.deliver(_tlc_readings(C_JOINTS, "/arm/joints/a", "/arm/joints/b"))
        w.decoder.deliver(_tlc_readings(C_JOINTS, "/arm/joints/elbow", "/arm/joints/a"))
        tapped = await _tlc_tapped(w, 3)
        assert tapped == ["/arm/joints/a", "/arm/joints/elbow", "/arm/joints/a"]
        assert w.conn.counts.dropped == 1 and "/arm/joints/b" not in w.conn.device_facts["folds"]
        assert len(w.conn.device_facts["folds"]) == 4


async def test_the_queue_drops_new_past_its_bound_and_counts() -> None:
    async with _tlc_link() as w:
        await w.conn.start()  # no subscribe: nothing drains the queue
        await w.send_until(C_JOINTS, b"many", lambda: w.conn.counts.queue_dropped > 0)
        assert w.conn.counts.queue_dropped >= 4100 - lt.LINK_QUEUE_MAX


async def test_recording_asks_and_the_robots_recording_state() -> None:
    async with _tlc_link() as w:
        await w.conn.start()
        run = uuid.UUID(int=0x5011)
        answer = await w.conn.send_record(run)
        assert (answer.run, answer.ok) == (run, True)
        await w.peer.send_counters()
        async with asyncio.timeout(WAIT_S):
            while w.conn.recording_state is None:
                await asyncio.sleep(0.005)
        assert (w.conn.recording_state.state, w.conn.recording_state.run) == ("on", run)
        stopped = await w.conn.send_record_stop(run)
        assert stopped.run == run


async def _tlc_end_by_eof(w: _Tlc) -> None:
    await w.peer.drop_channel()
    assert await w.conn.wait_ended() == "eof"


async def _tlc_end_by_error(w: _Tlc) -> None:
    await w.peer.send_error("reader")
    assert await w.conn.wait_ended() == "robot_error"


async def _tlc_end_by_aclose(w: _Tlc) -> None:
    await w.conn.aclose()
    assert await w.peer.wait_line("bye", WAIT_S)


@pytest.mark.parametrize("end", ["eof", "error", "aclose"])
async def test_the_factories_run_once_after_opened_and_close_first_on_every_end(end: str) -> None:
    ends = {"eof": _tlc_end_by_eof, "error": _tlc_end_by_error, "aclose": _tlc_end_by_aclose}
    async with _tlc_link() as w:
        assert w.made == []
        await w.conn.start()
        assert [(a.name, a.conn) for a in w.made] == [("recording", w.conn), ("stills", w.conn)]
        async with asyncio.timeout(WAIT_S * 2):
            await ends[end](w)
            await w.conn.aclose()
        assert w.log == ["recording", "stills", "decoder"]
        assert w.decoder.closed and w.conn.status() is LiveStatus.DISCONNECTED
        assert len(w.made) == 2


async def test_a_failed_start_ends_the_link_and_opens_nothing() -> None:
    async with _tlc_link(sha="7f" * 32) as w:
        with pytest.raises(Exception, match="streamer_mismatch"):
            await w.conn.start()
        assert w.made == [] and w.conn.status() is LiveStatus.DISCONNECTED
        assert w.process.kills == 1


def test_a_setup_shows_no_nonce_in_its_repr() -> None:
    setup = RobotLinkSetup(
        brain_id=BRAIN_ID, brain_ref=BRAIN, nonce="n0nce", sha="s", planner=_Planner()
    )
    assert "n0nce" not in repr(setup)


def test_a_video_row_states_the_size_and_rate_the_robot_measures_not_the_asked_ones() -> None:
    """P10 live proof defects 1 and 2: the asked 1280 x 720 at 30 is replaced by the robot's
    counters (the size encoded, video units a second); no rate while none arrive."""
    from solus_api.livebench.robot_link.link_connection import RobotLinkStreams
    from solus_api.livebench.robot_link.link_offer import LinkChannel

    loads: dict[int, lt.EncoderLoad] = {}
    streams = RobotLinkStreams(lambda: loads)
    asked = lt.OpenedVideo(c=600, encoder="x264", codec="avc1.42E01F", width=1280, height=720,
                           fps=30)  # fmt: skip
    channel = LinkChannel(600, "video", "video", "/image", CAM, "cam-front")
    row = streams.open_robot(channel, "video", BRAIN_ID, asked)
    assert (row.width, row.height, row.fps) == (1280, 720, 30)  # no counters yet: as opened
    loads[600] = lt.EncoderLoad(c=600, cpu_pct=4.5, fps=0.0, width=None, height=None)
    (now,) = streams.rows()
    assert (now.width, now.height, now.fps, now.encoder_cpu_pct) == (1280, 720, None, 4.5)
    loads[600] = lt.EncoderLoad(c=600, cpu_pct=6.0, fps=29.4, width=640, height=360)
    (now,) = streams.rows()
    assert (now.width, now.height, now.fps, now.encoder_cpu_pct) == (640, 360, 29.4, 6.0)
    loads[600] = lt.EncoderLoad(c=600, cpu_pct=6.0, fps=118.0, width=640, height=360)
    assert streams.rows()[0].fps == 60.0  # a burst past the row's bound is held to it
