"""One robot computer's link as a bench session connection (SOLUSDEV-330 P10-13; P10 spec 1.10).

Structurally `sessions.TappableConnection`, like `local_media`'s. `start`: the hello, `offer`, the
planner's map of topics to the session robot's parts (`link_offer`, the owner's scope), each topic
defined in the live decoder child, `open`'s channels, the landing set, then the link. Each released
unit goes by its channel: a raw message or a still to the decoder child (nothing is decoded in
this process), a library line through its strict model, a video unit through its structure check
to the stream's takers, CAN frames to their `FrameFeed`. Packets wait in a bounded queue for the
tap. Every end path closes the recording and stills attachments first. No topic is chosen here,
no device id is built from a datagram, and no name, byte or key from the robot is logged. The
link's events and log lines (1.15, 1.8) are `link_events`'.
"""

from __future__ import annotations

import asyncio
import logging
import struct
import time
import weakref
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal, Protocol, TypeVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from solus_api.agent.interfaces import TelemetryWindow
from solus_api.connectors.live import BatchCallback, LiveStatus
from solus_api.graph.packet import MAX_SAFE_INT, TelemetryPacket
from solus_api.livebench.media_units import UnitError, parse_unit
from solus_api.livebench.robot_link import link_decoder as ld
from solus_api.livebench.robot_link import link_offer as lo
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link.link_control import (
    CONTROL_ASK_S,
    CarrierWord,
    LinkControl,
    LinkEndWord,
    LinkProcess,
)
from solus_api.livebench.robot_link.link_events import (
    LinkEvents,
    LinkReport,
    LinkTakers,
    LinkTally,
)
from solus_api.livebench.robot_link.link_receive import ReceiveCounters, ReleasedUnit
from solus_api.livebench.robot_link.link_transport import LinkTimers, LinkTransport, UdpTarget
from solus_api.livebench.runs.recording_types import CHANNEL_NAME_PATTERN
from solus_api.livebench.session_stream_types import (
    MAX_VIDEO_FPS,
    SessionStreamOut,
    StreamClockOut,
    StreamKind,
)
from solus_api.livebench.session_streams import SessionStreams
from solus_api.models import utcnow

logger = logging.getLogger(__name__)

LINK_STREAMING_S: Final = 2.0  # data within this long reads `streaming`
LINK_DEFINE_S: Final = 30.0  # the decoder child's definitions before `open`, its start included
LINK_FACTS_MAX: Final = 4096  # each device table of `device_facts` (1.10)
ROBOT_PRODUCER: Final = "robot-computer"
_LCN_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_LCN_CLOCK: Final = StreamClockOut(basis="wall", stamped_by="device")
_LCN_CAN_HEAD: Final = struct.Struct(">IBB")
_LCN_CAN_DATA_MAX, _LCN_CAN_ID_MASK = 64, 0x1FFFFFFF
_LCN_JPEG, _LCN_VP8_KEY = b"\xff\xd8", b"\x9d\x01\x2a"
_LCN_LIB_DEVICE_MAX: Final = len(lo.LIB_ROOT) + 1 + 500
_LCN_TO_UDP: Final = "udp_clean"  # the carrier event's reason for a return to UDP
# Review round 5: one library id, one computer of a session. The links one session taps share
# its one tap (`BrainsConnection`): keyed by it, each library id's owning computer (its brain id).
_LCN_OWNERS: Final = weakref.WeakKeyDictionary[object, dict[str, UUID]]()
_LCN_REFUSED: Final = "robot link line refused: reason=owned_elsewhere brain=%s owner=%s"
UnitKind = Literal["video", "still", "scan", "points"]
Tap = Callable[[TelemetryPacket], Awaitable[Sequence[TelemetryPacket] | None]]
Taker = Callable[["LinkStreamUnit"], object]
_LcnA = TypeVar("_LcnA", bound=BaseModel)


class LinkPlanner(Protocol):
    """The opener's planner: `link_offer`'s plan and landing set (`landing_set`: the session
    robot's own parts), in a database session of its own under the session owner's scope."""

    async def plan(
        self, hello: lt.StreamerHello, offered: lt.StreamerOffered | None
    ) -> lo.OfferPlan: ...  # fmt: skip

    async def landing(self) -> frozenset[UUID]: ...


class LinkAttachment(Protocol):
    async def aclose(self) -> None: ...


class CanFeed(Protocol):
    """`livebench.stream.FrameFeed` as the link feeds it (reached through `robot_streams()`)."""

    def put(self, frame: Any) -> bool: ...

    def close(self) -> None: ...


#: (deliver, link tag) → the link's decoder: `link_decoder.LinkDecoder` or a test's double
DecoderFactory = Callable[[Callable[[ld.DecodedOutput], None], str], Any]
AttachmentFactory = Callable[["RobotLinkConnection"], LinkAttachment]


def _lcn_decoder(deliver: Callable[[ld.DecodedOutput], None], tag: str) -> ld.LinkDecoder:
    return ld.LinkDecoder(deliver, link_id=tag)


@dataclass(frozen=True, slots=True)
class RobotLinkSetup:
    """One link's fixed inputs: the computer, the launched streamer, the planner, the card;
    `events` the session owner's (`link_events.LinkEventSink`), None for no data events."""

    brain_id: UUID
    brain_ref: str  # `ssh:<fingerprint>`
    nonce: str = field(repr=False)
    sha: str
    planner: LinkPlanner = field(repr=False)
    settings: lo.OfferSettings = lo.OfferSettings()
    ssh_only: bool = False
    can_feeds: Mapping[str, CanFeed] = field(default_factory=dict, repr=False)
    timers: LinkTimers | None = None
    decoder_factory: DecoderFactory = field(default=_lcn_decoder, repr=False)
    events: LinkEvents | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class LinkCanFrame:
    """One CAN frame as a driver reads a `Frame`: its data, its arbitration id as `0x…`."""

    payload: bytes
    address: str


@dataclass(frozen=True, slots=True)
class LinkStreamUnit:
    stream_id: UUID
    kind: UnitKind
    key: bool
    producer_us: int
    payload: bytes = field(repr=False)  # Annex-B or VP8, a JPEG still, or P6's lidar layout


@dataclass(slots=True)
class LinkCounts:
    packets: int = 0
    dropped: int = 0  # units no channel or the decoder takes, bad lines/CAN, off-topic, untabled
    units_dropped: int = 0  # video units that failed their check
    queue_dropped: int = 0
    can_dropped: int = 0  # frames a full feed refused
    refused: int = 0  # the decoder's refusals after `open`
    unowned: int = 0  # library lines of an id another computer of the session owns (`rejected`)


class _LcnLibLine(BaseModel):
    """A telemetry library line (its own keys beyond these are not read)."""

    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)
    device_id: str = Field(max_length=_LCN_LIB_DEVICE_MAX, pattern=CHANNEL_NAME_PATTERN)
    values: dict[str, float] = Field(max_length=256)
    units: dict[str, str] = Field(default_factory=dict, max_length=256)


class _LcnControl(LinkControl):
    """The hello is read once: the transport's `start` finds it read. Each carrier switch the
    transport asks is told to `on_switch` first (the transport's own state is not read here)."""

    on_switch: Callable[[CarrierWord], None] | None = None

    async def start(self) -> lt.StreamerHello:
        return self.hello if self.hello is not None else await super().start()

    async def ask(
        self, line: BaseModel, answer: type[_LcnA], timeout: float = CONTROL_ASK_S
    ) -> _LcnA:
        if isinstance(line, lt.LinkCarrierSwitch) and self.on_switch is not None:
            self.on_switch(line.to)
        return await super().ask(line, answer, timeout)


class RobotLinkStreams(SessionStreams):
    """The link's video, scan and point rows; a video row's CPU, size and rate read live from
    the robot's counters (the asked size and rate stand only until the first counters)."""

    def __init__(self, loads: Callable[[], Mapping[int, lt.EncoderLoad]]) -> None:
        super().__init__()
        self._loads, self._channel_of = loads, dict[UUID, int]()

    def open_robot(
        self, channel: lo.LinkChannel, kind: StreamKind, brain_id: UUID,
        video: lt.OpenedVideo | None = None,
    ) -> SessionStreamOut:  # fmt: skip
        assert channel.part_id is not None and channel.device_key is not None
        shape = (
            video.model_dump(include={"codec", "width", "height", "fps", "encoder"})
            if video
            else {}
        )
        row = SessionStreamOut.model_validate({
            "stream_id": uuid4(), "part_id": channel.part_id, "device_id": channel.device_key,
            "kind": kind, "codec": f"solus.{kind}", "clock": _LCN_CLOCK, "status": "live",
            "producer": ROBOT_PRODUCER, "started_at": utcnow(), "brain_id": brain_id, **shape,
        })  # fmt: skip
        self._rows[row.stream_id] = row
        self._channel_of = {**self._channel_of, row.stream_id: channel.c}
        self._trim()
        return row

    def rows(self) -> list[SessionStreamOut]:
        loads = self._loads()
        return [
            row.model_copy(update=_lcn_measured(loads[self._channel_of[row.stream_id]]))
            if row.encoder and self._channel_of.get(row.stream_id) in loads else row
            for row in super().rows()
        ]  # fmt: skip


def _lcn_measured(load: lt.EncoderLoad) -> dict[str, Any]:
    """What the robot measured: video units a second (none while none arrive), the size."""
    fps = min(load.fps, MAX_VIDEO_FPS) if load.fps > 0 else None
    size = {"width": load.width, "height": load.height} if load.width and load.height else {}
    return {"encoder_cpu_pct": load.cpu_pct, "fps": fps, **size}


def _lcn_at(producer_us: int) -> datetime:
    return _LCN_EPOCH + timedelta(microseconds=producer_us)


def _lcn_h264_ok(unit: ReleasedUnit) -> bool:
    head = bytes([1, 1 if unit.key else 0]) + unit.producer_us.to_bytes(8, "big", signed=True)
    try:
        parse_unit(head + unit.payload)
    except UnitError:
        return False
    return True


def _lcn_vp8_ok(unit: ReleasedUnit) -> bool:
    """A VP8 frame whose key bit matches the unit's flag; a key frame has its start code."""
    data = unit.payload
    if len(data) < 3 or unit.key == bool(data[0] & 1):
        return False
    return not unit.key or (len(data) >= 10 and data[3:6] == _LCN_VP8_KEY)


def _lcn_can_frames(data: bytes) -> list[LinkCanFrame] | None:
    """`can_id u32 ‖ len u8 ‖ flags u8 ‖ data[len]`, 1 to 32 of them; None when malformed."""
    frames: list[LinkCanFrame] = []
    at = 0
    while at < len(data):
        if len(data) - at < _LCN_CAN_HEAD.size or len(frames) >= lt.CAN_FRAMES_PER_DATAGRAM:
            return None
        can_id, size, _flags = _LCN_CAN_HEAD.unpack_from(data, at)
        at += _LCN_CAN_HEAD.size
        if size > _LCN_CAN_DATA_MAX or at + size > len(data):
            return None
        frames.append(LinkCanFrame(data[at : at + size], f"0x{can_id & _LCN_CAN_ID_MASK:03x}"))
        at += size
    return frames or None


def _lcn_lib_packet(unit: ReleasedUnit) -> TelemetryPacket | None:
    """A library line as a packet stamped by the robot; None when it fails any bound."""
    if len(unit.payload) > lt.LIB_LINE_MAX or not 0 <= unit.producer_us <= MAX_SAFE_INT:
        return None
    try:
        line = _LcnLibLine.model_validate_json(unit.payload)
        if not line.device_id.startswith(lo.LIB_ROOT + "/"):
            return None
        return TelemetryPacket(
            device_id=line.device_id, timestamp=_lcn_at(unit.producer_us), values=line.values,
            units=line.units, seq=unit.seq,
        )  # fmt: skip
    except ValidationError:
        return None


class RobotLinkConnection:
    """One SSH brain's link in a bench session (1.10). `robot_link` is what
    `BrainsConnection.links()` reads; `on_batch` is kept and never called (6.B17)."""

    robot_link: Final = True

    def __init__(
        self, process: LinkProcess, setup: RobotLinkSetup, *, udp_target: UdpTarget,
        recording_factory: AttachmentFactory | None = None,
        stills_factory: AttachmentFactory | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:  # fmt: skip
        self._tap: Tap | None = None
        self._owners: dict[str, UUID] = {}  # the link's own until a session taps it, then its
        self._unowned = frozenset[str]()  # the library ids it refused (logged once each)
        self.counts, self.notes = LinkCounts(), tuple[tuple[str, str], ...]()
        self._setup, self._clock, self._brain = setup, clock, setup.brain_id
        self._factories = tuple(f for f in (recording_factory, stills_factory) if f is not None)
        self._control = _LcnControl(process, nonce=setup.nonce, sha=setup.sha)
        self.transport = LinkTransport(
            self._control, udp_target=udp_target, ssh_only=setup.ssh_only, timers=setup.timers,
            on_units=self._units,
        )  # fmt: skip
        self._report = LinkReport(setup.brain_id, setup.events, sleep=sleep)
        self._received: ReceiveCounters | None = None  # the receiver's last, read before its end
        forget, self._control.on_switch = self._control.on_closed, self._switched
        self._control.on_closed = lambda: self._closed(forget)
        self.streams = RobotLinkStreams(self._enc_loads)
        self._decoder: ld.LinkDecoder = setup.decoder_factory(self._decoded, str(setup.brain_id))
        self._queue: asyncio.Queue[TelemetryPacket] = asyncio.Queue(lt.LINK_QUEUE_MAX)
        self._channels: dict[int, lo.LinkChannel] = {}
        self._stream_of: dict[int, UUID] = {}
        self._codecs: dict[int, str] = {}
        self._takers = LinkTakers()
        self._defines: dict[int, str] = {}  # the decoder's refusals of definitions before `open`
        self._folds: dict[str, str] = {}
        self._aliases: dict[str, str] = {}
        self._allowed: list[UUID] = []  # the landing set: the only parts its packets land on
        self._attached: tuple[LinkAttachment, ...] = ()
        self._callbacks: dict[str, BatchCallback] = {}
        self._pump: asyncio.Task[None] | None = None
        self._watch: asyncio.Task[None] | None = None
        self._summary: asyncio.Task[None] | None = None
        self._last: float | None = None
        self._ended: LinkEndWord | None = None
        self._closing, self._done = False, asyncio.Event()

    def _warn(self, what: str, exc: BaseException) -> None:
        logger.warning("robot link %s failed: brain=%s error=%s", what, self._brain,
                       type(exc).__name__)  # fmt: skip

    # --- the start ------------------------------------------------------------------------------
    async def start(self) -> None:
        """Hello, offer, definitions, `open`. Any failure ends the link and raises."""
        try:
            choice = await self._choose()
            self._allowed = sorted(await self._setup.planner.landing())
            opened = await self.transport.start(choice.ask, choice.receive)
        except BaseException:
            await self.aclose()
            raise
        self._opened(choice, opened.video, {r.c for r in opened.refused})
        self._watch = asyncio.create_task(self._watch_end())
        self._summary = asyncio.create_task(self._report.run(self._summary_read))

    async def _choose(self) -> lo.LinkChoice:
        hello, settings = await self._control.start(), self._setup.settings
        line = lo.offer_line(settings, hello)
        offered = await self._control.ask(line, lt.StreamerOffered) if line else None
        plan = await self._setup.planner.plan(hello, offered)
        decoded = await self._define(plan)
        feeds = [iface for iface in self._setup.can_feeds if iface in hello.can]
        choice = lo.choose_channels(
            plan, decoded, lib_port=settings.telemetry_port, can_ifaces=feeds
        )
        self.notes, self._folds = choice.notes, dict(choice.folds)
        self._aliases = {device_id: "ros2" for device_id in choice.folds}
        return choice

    async def _define(self, plan: lo.OfferPlan) -> dict[int, str | None]:
        """Each decode ask defined in the decoder child: None, or its refusal word."""
        asks = lo.decode_asks(plan)
        if not asks:
            return {}
        types = list(dict.fromkeys(ask.type for ask in asks))
        answer = await self._control.ask(lt.LinkDefsAsk(types=types), lt.StreamerDefs)
        texts = {d.type: d.text for d in answer.defs if d.type in types}
        decoded: dict[int, str | None] = {}
        for ask in asks:
            text = texts.get(ask.type)
            taken = text is not None and self._decoder.define(
                ask.c, ask.topic, ask.type, ask.view, text
            )
            decoded[ask.c] = None if taken else "no_definition"
        try:
            async with asyncio.timeout(LINK_DEFINE_S):
                await self._decoder.settled()
        except TimeoutError:  # the link opens with no topic rather than not at all
            return dict.fromkeys(decoded, "decoder_deadline")
        stats = self._decoder.stats
        stopped = stats.reason if stats.state not in ("idle", "running") else None
        return {c: stopped or self._defines.get(c) or word for c, word in decoded.items()}

    def _opened(
        self, choice: lo.LinkChoice, opened: Sequence[lt.OpenedVideo], refused: set[int]
    ) -> None:
        self._channels = {c: ch for c, ch in choice.channels.items() if c not in refused}
        videos = {v.c: v for v in opened}
        for c, channel in self._channels.items():
            video = videos.get(c) if channel.stream == "video" else None
            if video is not None or channel.stream in ("scan", "points"):
                kind: StreamKind = "video" if video else channel.stream or "scan"
                self._stream_of[c] = self.streams.open_robot(
                    channel, kind, self._brain, video
                ).stream_id
            self._codecs = {**self._codecs, **({c: video.codec} if video else {})}
        self._attached = tuple(factory(self) for factory in self._factories)
        logger.info("robot link opened: brain=%s channels=%d refused=%d streams=%d", self._brain,
                    len(self._channels), len(refused), len(self._stream_of))  # fmt: skip

    # --- what the link reports (1.15, 1.8) -------------------------------------------------------
    def _first_data(self) -> None:
        """`bench.robot_link_opened` at the first verified data after `start` (once)."""
        hello = self._control.hello
        if self._watch is not None and hello is not None:
            self._report.opened(self.transport.carrier, hello.cipher, len(self._channels))

    def _switched(self, to: CarrierWord) -> None:
        """A carrier switch the transport asks: its event, the transport's own word its reason."""
        reason = self.transport.fallback_reason if to == "ssh" else None
        self._report.switched(to, reason or ("udp_silent" if to == "ssh" else _LCN_TO_UDP))

    def _closed(self, forget: Callable[[], None] | None) -> None:
        """The control's last end step: the receiver's counts are kept, then its keys go."""
        self._received = self.transport.receive_counters or self._received
        if forget is not None:
            forget()

    def _tally(self) -> LinkTally:
        got = self.transport.receive_counters or self._received
        self._received, c = got, self.counts
        lost = c.dropped + c.units_dropped + c.queue_dropped + c.can_dropped
        if got is None:
            return LinkTally(c.packets, c.unowned, 0, lost, c.queue_dropped)
        rejected = got.rejected + c.unowned  # a library line another computer owns, as the row
        return LinkTally(c.packets, rejected, got.late, got.dropped + lost, c.queue_dropped)

    def _summary_read(self) -> tuple[LinkTally, str]:
        return self._tally(), self.transport.carrier

    # --- units in -------------------------------------------------------------------------------
    def _units(self, units: list[ReleasedUnit]) -> None:
        """The transport's released units (never raises: a bad unit is dropped and counted)."""
        self._last = self._clock()
        self._first_data()
        for unit in units:
            channel = self._channels.get(unit.channel)
            if channel is None:
                self.counts.dropped += 1
            elif channel.payload == "ros":
                self._count(self._decoder.message(unit.channel, unit.producer_us, unit.payload))
            elif channel.payload == "line":
                packet = _lcn_lib_packet(unit)
                self._count(packet is not None)
                self._emit(packet, alias=False) if packet is not None else None
            elif channel.payload == "video":
                self._video(unit)
            else:
                self._can(channel, unit)

    def _count(self, taken: bool) -> None:
        self.counts.dropped += not taken

    def _video(self, unit: ReleasedUnit) -> None:
        c, at, data = unit.channel, unit.producer_us, unit.payload
        if data.startswith(_LCN_JPEG):
            self._count(self._decoder.still(c, at, data))
            self._publish(c, "still", False, at, data)
        elif _lcn_vp8_ok(unit) if self._codecs.get(c) == "vp8" else _lcn_h264_ok(unit):
            self._publish(c, "video", unit.key, at, data)
        else:
            self.counts.units_dropped += 1

    def _can(self, channel: lo.LinkChannel, unit: ReleasedUnit) -> None:
        frames = _lcn_can_frames(unit.payload)
        feed = self._setup.can_feeds.get(channel.iface or "")
        if frames is None or feed is None:
            self.counts.dropped += 1
            return
        self.counts.can_dropped += sum(not feed.put(frame) for frame in frames)

    def _decoded(self, output: ld.DecodedOutput) -> None:
        """The decoder child's checked outputs (a refusal before `open` refuses the topic)."""
        if isinstance(output, ld.DecodedRefusal):
            if self._watch is None:
                self._defines = {**self._defines, output.c: output.reason}
            self.counts.refused += self._watch is not None
        elif isinstance(output, ld.DecodedReadings):
            self._readings(output)
        elif isinstance(output, ld.DecodedLidar):
            self._publish(output.c, output.kind, True, output.at_us, output.body)
        else:
            self._measures(output)

    def _readings(self, output: ld.DecodedReadings) -> None:
        """An opened `ros` channel's packets of its topic or under it (`<topic>/…`: the child
        built each id from the robot's bytes); any other packet is dropped and counted."""
        channel = self._channels.get(output.c)
        topic = channel.topic if channel is not None and channel.payload == "ros" else None
        for packet in output.packets:
            key = packet.device_id
            under = topic is not None and (key == topic or key.startswith(topic + "/"))
            self._emit(packet, alias=True) if under else self._count(False)

    def _measures(self, output: ld.DecodedMeasures) -> None:
        """A still's measures as a packet of its camera part's device key."""
        channel = self._channels.get(output.c)
        if channel is None or channel.device_key is None:
            return
        try:
            packet = TelemetryPacket(
                device_id=channel.device_key, timestamp=_lcn_at(output.at_us),
                values=dict(output.values), units=dict(output.units),
            )  # fmt: skip
        except ValidationError:
            self.counts.dropped += 1
            return
        self._emit(packet, alias=channel.topic is not None)

    def _emit(self, packet: TelemetryPacket, *, alias: bool) -> None:
        """Declare the device (folded under the computer, `ros2` when from ROS), queue the packet;
        a device the full tables cannot declare or one past `LINK_QUEUE_MAX` is dropped, counted."""
        device_id = packet.device_id
        if device_id not in self._folds:
            if self._owners.get(device_id, self._brain) != self._brain:
                self._refuse(device_id)  # another computer of the session folds it
                return
            if len(self._folds) >= LINK_FACTS_MAX:
                self.counts.dropped += 1
                return
            self._folds = {**self._folds, device_id: self._setup.brain_ref}
            self._aliases = {**self._aliases, **({device_id: "ros2"} if alias else {})}
            if device_id.startswith(lo.LIB_ROOT + "/"):  # a ROS topic is planned one computer
                self._owners[device_id] = self._brain
        try:
            self._queue.put_nowait(packet)
            self.counts.packets += 1
        except asyncio.QueueFull:
            self.counts.queue_dropped += 1

    def _refuse(self, device_id: str) -> None:
        """A library line of an id another computer of the session owns: never ingested, counted
        in the row's `rejected`, one log line per id (bounded as the folds)."""
        self.counts.unowned += 1
        if device_id in self._unowned or len(self._unowned) >= LINK_FACTS_MAX:
            return
        self._unowned = self._unowned | {device_id}
        logger.info(_LCN_REFUSED, self._brain, self._owners.get(device_id))

    @property
    def tap(self) -> Tap | None:
        return self._tap

    @tap.setter
    def tap(self, value: Tap | None) -> None:
        """The session's tap. The library ids folded before it are settled against the session's
        owners: one another computer took first is unfolded, its queued lines refused."""
        self._tap = value
        if value is None:
            return
        owners = _LCN_OWNERS.setdefault(value, {})
        mine, self._owners = self._owners, owners
        lost = {d for d in mine if owners.setdefault(d, self._brain) != self._brain}
        if not lost:
            return
        self._folds = {d: ref for d, ref in self._folds.items() if d not in lost}
        for packet in [self._queue.get_nowait() for _ in range(self._queue.qsize())]:
            if packet.device_id not in lost:
                self._queue.put_nowait(packet)
                continue
            self.counts.packets -= 1
            self._refuse(packet.device_id)

    @property
    def unowned_lib(self) -> frozenset[str]:
        """The library ids this link refused: another computer of its session owns each."""
        return self._unowned

    # --- streams --------------------------------------------------------------------------------
    def subscribe_stream(
        self, stream_id: UUID, taker: Taker, *, person: UUID | None = None, owner: bool = False
    ) -> Callable[[], None]:
        """`taker` gets each unit of one of this link's stream rows, on the event loop (it must
        not block); answers its unsubscribe. `person`: a socket's caller (`owner`: the session's),
        None for the server's own taker (`LinkTakers`). `KeyError`: no such row; `ValueError`:
        no room for it."""
        if stream_id not in self._stream_of.values():
            raise KeyError("no such stream")
        return self._takers.add(stream_id, taker, person, owner)

    def _publish(self, c: int, kind: UnitKind, key: bool, at_us: int, payload: bytes) -> None:
        stream_id = self._stream_of.get(c)
        if stream_id is None:
            return
        unit = LinkStreamUnit(stream_id, kind, key, at_us, payload)
        for taker in self._takers.of(stream_id):
            try:
                taker(unit)
            except Exception as exc:  # a taker's fault never stops the link
                self._warn("stream taker", exc)

    def _enc_loads(self) -> Mapping[int, lt.EncoderLoad]:
        counters = self._control.last_counters
        return {load.c: load for load in counters.enc} if counters else {}

    # --- the session's surface ------------------------------------------------------------------
    @property
    def device_facts(self) -> dict[str, Any]:
        """1.10's tables, read live: the offset, folds, alias sources, landing set, row facts."""
        ref, offset = self._setup.brain_ref, self.transport.link_offset_us
        facts, stats = self.transport.row_facts(), self._decoder.stats
        update: dict[str, Any] = {"rejected": facts.rejected + self.counts.unowned}
        if facts.error is None and stats.reason == "decoder_unconfined":
            update["error"] = stats.reason
        facts = facts.model_copy(update=update)
        return {
            "offsets": {} if offset is None else {ref: offset}, "folds": self._folds,
            "alias_source": self._aliases, "allowed": self._allowed, "link": {ref: facts},
        }  # fmt: skip

    @property
    def recording_state(self) -> lt.CounterRec | None:
        """The robot's recording as its last `counters` said (P10-19's poller reads it)."""
        counters = self._control.last_counters
        return counters.rec if counters else None

    async def send_record(self, run_id: UUID) -> lt.StreamerRecording:
        return await self._control.ask(lt.LinkRunAsk(op="record", run=run_id), lt.StreamerRecording)

    async def send_record_stop(self, run_id: UUID) -> lt.StreamerRecorded:
        ask = lt.LinkRunAsk(op="record_stop", run=run_id)
        return await self._control.ask(ask, lt.StreamerRecorded)

    async def subscribe(self, window: TelemetryWindow) -> str:
        """Start the pump (once); the window is not read: no summaries are built."""
        if self._pump is None and not self._closing:
            self._pump = asyncio.create_task(self._pump_packets())
        return "robot-link"

    def on_batch(self, handle: str, callback: BatchCallback) -> None:
        self._callbacks[handle] = callback

    def status(self) -> LiveStatus:
        if self._ended is not None or self._closing or self._control.hello is None:
            return LiveStatus.DISCONNECTED
        recent = self._last is not None and self._clock() - self._last < LINK_STREAMING_S
        return LiveStatus.STREAMING if recent else LiveStatus.CONNECTED

    async def _pump_packets(self) -> None:
        while True:
            packet = await self._queue.get()
            try:
                await (self.tap(packet) if self.tap is not None else asyncio.sleep(0))
            except Exception as exc:
                self._warn("tap", exc)

    # --- the end --------------------------------------------------------------------------------
    async def wait_ended(self) -> LinkEndWord:
        """The link's end word, once every end step ran."""
        await self._done.wait()
        return self._ended or "closed"

    async def _watch_end(self) -> None:
        await self._finish(await self.transport.wait_ended())

    async def _close_attached(self) -> None:
        attached, self._attached = self._attached, ()
        for item in attached:
            try:
                await item.aclose()
            except Exception as exc:
                self._warn("attachment close", exc)

    async def _finish(self, reason: LinkEndWord) -> None:
        """The end steps once: the summary, attachments, stream rows, the decoder, the CAN feeds,
        then the end line and `bench.robot_link_ended` (1.15: every end path)."""
        if self._ended is not None:
            return
        self._ended = reason
        if self._summary is not None:
            self._summary.cancel()
            await asyncio.wait({self._summary})
        await self._close_attached()
        self.streams.end_all("session_ended", utcnow())
        await self._decoder.aclose()
        for feed in self._setup.can_feeds.values():
            feed.close()
        self._takers.clear()
        await self._report.ended(reason, self._tally())
        self._done.set()

    async def aclose(self) -> None:
        """Attachments first, then the link (bye, stdin, the group, the keys), then every end
        step. Idempotent."""
        if self._closing:
            await self._done.wait()
            return
        self._closing = True
        await self._close_attached()
        await self.transport.aclose()
        if self._watch is not None:
            await asyncio.wait({self._watch})
        await self._finish(self._control.ended or "closed")
        if self._pump is not None:
            self._pump.cancel()
            await asyncio.wait({self._pump})
