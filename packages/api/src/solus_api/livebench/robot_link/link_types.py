"""The robot link's shared shapes (P10-02; spec 1.2, 1.6, 1.7, 1.10, 1.13, 1.18).

The bounds both ends of the link enforce (the robot repeats the ones it enforces as literals;
the golden vectors in `tests/fixtures/robot_link/` hold the two equal), the encoder words, the
strict models of the streamer's control lines, the link row's facts and the robot recordings'
read. A control line from the robot is untrusted: every model forbids extra keys, bounds each
list and string, keeps P6's name grammar, and hides its input from validation errors. The
randoms a line carries (the session key, the laptop's salt) are left out of every `repr`.
"""

from __future__ import annotations

from typing import Annotated, Final, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    model_validator,
)

from solus_api.connectors.contracts import FrozenModel
from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.livebench.recordings.import_types import POINTS_MAX_HZ as POINTS_MAX_HZ
from solus_api.livebench.recordings.import_types import SCAN_MAX_HZ as SCAN_MAX_HZ
from solus_api.livebench.robot_link.link_errors import link_error_sentence
from solus_api.livebench.runs.recording_types import (
    CHANNEL_NAME_PATTERN,
    MAX_SEGMENTS,
    SESSION_RECORDING_CAP,
    TOPIC_MAX_CHARS,
    TYPE_MAX_CHARS,
)

# --- 1.2 bounds (each number's reason is in the P10 spec, section 1.2) ----------------------
LINK_PROTO: Final = "SOLUS-STREAM/1"
DATAGRAM_MAX: Final = 1200  # IPv6 minimum MTU less headers, 32 bytes spare: never fragmented
RECV_BUFFER: Final = 2048
OUTER_BYTES: Final = 20
INNER_BYTES: Final = 20
TAG_BYTES: Final = 16
PAYLOAD_MAX: Final = DATAGRAM_MAX - OUTER_BYTES - INNER_BYTES - TAG_BYTES  # 1144
UNIT_MAX_BYTES: Final = 1024 * 1024  # = session_stream_types.MEDIA_UNIT_MAX_BYTES (a test)
FRAG_MAX: Final = 917  # ceil(UNIT_MAX_BYTES / PAYLOAD_MAX)
COUNTER_MAX: Final = 2**48  # a sender stops before it; far below the 2**64 nonce space
REPLAY_WINDOW: Final = 2048
REORDER_WAIT_MS: Final = 50
REORDER_MAX: Final = 64
REASSEMBLY_UNITS: Final = 2
REASSEMBLY_MS: Final = 250
REASSEMBLY_BYTES: Final = 8 * 1024 * 1024
LINK_DATAGRAMS_PER_S: Final = 12_000
LINK_BYTES_PER_S: Final = 8 * 1024 * 1024
BUDGET_SLACK: Final = 1.25
EXCESS_END_S: Final = 5.0
HELLO_EVERY_MS: Final = 250
ACK_WAIT_S: Final = 3.0
UDP_SILENT_S: Final = 3.0
UDP_PROBE_S: Final = 15.0
UDP_CLEAN_S: Final = 2.0
ECHO_EVERY_S: Final = 1.0
ROBOT_UDP_QUIET_S: Final = 10.0
HEARTBEAT_EVERY_S: Final = 2.0
HEARTBEAT_LOST_S: Final = 15.0
CONTROL_LINE_MAX: Final = 1024 * 1024
HELLO_PREAMBLE_MAX: Final = 64 * 1024
HANDSHAKE_S: Final = 20.0
SSH_QUEUE_BYTES: Final = 2 * 1024 * 1024
PINGS: Final = 8
MAX_TOPICS: Final = 32
MAX_TYPES: Final = 64
DEFINITION_MAX_BYTES: Final = 64 * 1024
NUMBERS_MAX_HZ: Final = 200
MAX_CAMERAS: Final = 4
MAX_LIDARS: Final = 2
MAX_CAN: Final = 2
CAN_FRAMES_PER_DATAGRAM: Final = 32
LINK_AGREED_DATAGRAMS: Final = 10_000
LINK_AGREED_BYTES: Final = 6 * 1024 * 1024
STILL_HZ: Final = 5
STILL_MAX_SIDE: Final = (640, 360)
LINK_QUEUE_MAX: Final = 4096
DECODER_QUEUE_BYTES: Final = 8 * 1024 * 1024
DECODE_DEADLINE_S: Final = 2.0
LINK_STARTS_PER_MINUTE: Final = 6
ROBOT_RUN_CAP: Final = SESSION_RECORDING_CAP
ROBOT_TOTAL_CAP: Final = 2 * 1024 * 1024 * 1024
ROBOT_FREE_FLOOR: Final = 1024 * 1024 * 1024
ROBOT_SEGMENT_BYTES: Final = 16 * 1024 * 1024
ROBOT_SEGMENT_MAX: Final = 17 * 1024 * 1024
ROBOT_SEGMENTS: Final = MAX_SEGMENTS
REC_READ_MAX: Final = 512 * 1024
REC_READ_S: Final = 30.0
LEFTOVERS_MAX: Final = 64
PULL_WRITE_UP_WAIT_S: Final = 600.0
PULL_STARTS_PER_MINUTE: Final = 4
PROBES_PER_MINUTE: Final = 4
LIB_LINES_PER_S: Final = 200
LIB_BYTES_PER_S: Final = 256 * 1024
LIB_LINE_MAX: Final = 64 * 1024
CAN_DATAGRAMS_PER_S: Final = 500
CAN_BYTES_PER_S: Final = 600 * 1024
READER_RECORD_MAX: Final = 1024 * 1024
IMAGE_RAW_MAX: Final = 1280 * 720 * 4 + 4096
CONTROL_RECORDS_PER_S: Final = 64
CONTROL_BYTES_PER_S: Final = 8 * 1024 * 1024
CONTROL_OFFLOOP_BYTES: Final = 64 * 1024
PULL_PART_TTL_S: Final = 24 * 3600.0
STILL_RING: Final = 3

# --- bounds of the control lines' fields (1.7) ----------------------------------------------
CHANNEL_INDEX_MAX: Final = 1023  # channel indexes are 0 to 1023, chosen by the laptop
VIDEO_SIDE_MIN: Final = 16  # P5's caps (session_stream_types; a test holds them equal)
VIDEO_WIDTH_MAX: Final = 1280
VIDEO_HEIGHT_MAX: Final = 720
VIDEO_FPS_MAX: Final = 60
ROS_DOMAIN_MAX: Final = 232  # the largest ROS_DOMAIN_ID ROS 2 accepts
WORKSPACE_MAX_CHARS: Final = 512
OFFERED_MAX: Final = 512  # topics (or refusals) one `offered` line lists
HELLO_CAMS_MAX: Final = 16
HELLO_CAN_MAX: Final = 8
OPEN_CHANNELS_MAX: Final = MAX_TOPICS + 2 * MAX_CAMERAS + MAX_CAN + 1  # every channel of `open`
WORD_MAX_CHARS: Final = 32
ENCODER_CPU_PCT_MAX: Final = 1600.0  # 16 cores
REC_DATA_MAX_CHARS: Final = 4 * ((REC_READ_MAX + 2) // 3)  # base64 of one ranged read
ROBOT_RECORDINGS_MAX: Final = 64  # rows R1 answers (= LEFTOVERS_MAX)
LINK_ERROR_MAX_CHARS: Final = 300
_LT_I64_MAX: Final = 2**63 - 1

HEX16_PATTERN: Final = r"^[0-9a-f]{16}$"
HEX64_PATTERN: Final = r"^[0-9a-f]{64}$"
CAMERA_DEVICE_PATTERN: Final = r"^/dev/video[0-9]{1,2}$"
CAN_IFACE_PATTERN: Final = r"^(can|vcan|slcan)[0-9]{1,3}$"
SEGMENT_NAME_PATTERN: Final = r"^[0-9]{6}\.mcap$"
CODEC_PATTERN: Final = r"^(avc1\.[0-9A-Fa-f]{6}|vp8)$"
WORD_PATTERN: Final = r"^[a-z][a-z0-9_]*$"
BASE64_PATTERN: Final = r"^[A-Za-z0-9+/]*={0,2}$"
# the reader template's grammar, kept to a whitelist: absolute, no space, quote, `;`, `$`,
# backslash or newline (and no `..`, checked below)
WORKSPACE_PATTERN: Final = r"^/[A-Za-z0-9_./+@,:=-]*$"

# --- 1.6 the encoder words, the ROS words, the card ----------------------------------------
EncoderWord = Literal["hardware", "x264", "vp8"]
ENCODER_WORDS: Final[tuple[EncoderWord, ...]] = ("hardware", "x264", "vp8")
# copies of livebench.deploy.ssh_survey's (solus-api never imports livebench; a test)
DistroWord = Literal["humble", "iron", "jazzy", "kilted", "rolling"]
DISTROS: Final[tuple[DistroWord, ...]] = ("humble", "iron", "jazzy", "kilted", "rolling")
RmwWord = Literal["rmw_fastrtps_cpp", "rmw_cyclonedds_cpp", "rmw_connextdds", "rmw_zenoh_cpp"]
RMWS: Final[tuple[RmwWord, ...]] = (
    "rmw_fastrtps_cpp",
    "rmw_cyclonedds_cpp",
    "rmw_connextdds",
    "rmw_zenoh_cpp",
)
INSTALL_STREAMER: Final = "bench.install_streamer"

LinkRefusalWord = Literal[
    "size", "magic", "version", "type", "counter", "link", "replay", "tag", "channel", "frag",
    "flags", "reserved", "payload", "kind", "length", "short", "unit", "key", "exhausted",
    "forgotten",
]  # fmt: skip


class LinkRefusalError(Exception):
    """A refused datagram, record, payload or key use. `reason` is one fixed word, never input.

    The only exception the wire and the keys raise on untrusted bytes; its text is the word.
    """

    def __init__(self, reason: LinkRefusalWord) -> None:
        super().__init__(reason)
        self.reason: LinkRefusalWord = reason


def _lt_no_parent(value: str) -> str:
    if ".." in value:
        raise ValueError("a parent step")
    return value


def _lt_definition_bytes(value: str) -> str:
    if len(value.encode("utf-8")) > DEFINITION_MAX_BYTES:
        raise ValueError("definition too long")
    return value


_Hex16 = Annotated[str, Field(min_length=16, max_length=16, pattern=HEX16_PATTERN)]
_Hex64 = Annotated[str, Field(min_length=64, max_length=64, pattern=HEX64_PATTERN)]
_Topic = Annotated[
    str, Field(min_length=1, max_length=TOPIC_MAX_CHARS, pattern=CHANNEL_NAME_PATTERN)
]
_Type = Annotated[str, Field(min_length=1, max_length=TYPE_MAX_CHARS, pattern=CHANNEL_NAME_PATTERN)]
_Channel = Annotated[int, Field(ge=0, le=CHANNEL_INDEX_MAX)]
_Count = Annotated[int, Field(ge=0, le=MAX_SAFE_INT)]
_Nanos = Annotated[int, Field(ge=-_LT_I64_MAX - 1, le=_LT_I64_MAX)]
_Word = Annotated[str, Field(min_length=1, max_length=WORD_MAX_CHARS, pattern=WORD_PATTERN)]
_Camera = Annotated[str, Field(max_length=13, pattern=CAMERA_DEVICE_PATTERN)]
_CanIface = Annotated[str, Field(max_length=8, pattern=CAN_IFACE_PATTERN)]
_Segment = Annotated[str, Field(max_length=11, pattern=SEGMENT_NAME_PATTERN)]
_Width = Annotated[int, Field(ge=VIDEO_SIDE_MIN, le=VIDEO_WIDTH_MAX)]
_Height = Annotated[int, Field(ge=VIDEO_SIDE_MIN, le=VIDEO_HEIGHT_MAX)]
_Fps = Annotated[int, Field(ge=1, le=VIDEO_FPS_MAX)]
_Offset = Annotated[int, Field(ge=0, le=ROBOT_SEGMENT_MAX)]
_RunSegments = Annotated[int, Field(ge=0, le=ROBOT_SEGMENTS)]
_PyPart = Annotated[int, Field(ge=0, le=999)]
_Workspace = Annotated[
    str,
    Field(min_length=2, max_length=WORKSPACE_MAX_CHARS, pattern=WORKSPACE_PATTERN),
    AfterValidator(_lt_no_parent),
]
_Definition = Annotated[
    str, Field(max_length=DEFINITION_MAX_BYTES), AfterValidator(_lt_definition_bytes)
]
_Units = Annotated[int, Field(ge=1, le=LINK_AGREED_DATAGRAMS)]  # a channel's agreed units a second
_Bytes = Annotated[int, Field(ge=1, le=LINK_AGREED_BYTES)]  # its agreed bytes a second
_RecStop = Literal["run_cap", "total_cap", "disk"]
WantKind = Literal["numbers", "video", "scan", "points"]
_LT_RATE_MAX: Final[dict[WantKind, int]] = {
    "numbers": NUMBERS_MAX_HZ,
    "video": VIDEO_FPS_MAX,
    "scan": SCAN_MAX_HZ,
    "points": POINTS_MAX_HZ,
}


class _LinkLine(FrozenModel):
    """A control line: strict, no extra key, its input never echoed in a validation error."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)


# --- the streamer's hello (1.7) ------------------------------------------------------------
class HelloEncoders(_LinkLine):
    h264: EncoderWord | None
    vp8: bool
    jpeg: bool


class HelloLeftover(_LinkLine):
    run: UUID
    bytes: _Count
    segments: _RunSegments
    complete: bool
    started_us: _Nanos


class StreamerHello(_LinkLine):
    """The JSON of the streamer's hello line (`SOLUS-STREAM/1 <nonce> <json>`)."""

    v: Literal[1]
    sha: _Hex64
    mode: Literal["link", "pull"]
    py: tuple[_PyPart, _PyPart, _PyPart]
    time_ns: _Nanos
    mono_ns: _Nanos
    cipher: Literal["chacha20poly1305", "none"]
    distros: list[DistroWord] = Field(max_length=len(DISTROS))
    encoders: HelloEncoders
    cams: list[_Camera] = Field(max_length=HELLO_CAMS_MAX)
    can: list[_CanIface] = Field(max_length=HELLO_CAN_MAX)
    disk_free: _Count
    rec_used: _Count
    leftovers: list[HelloLeftover] = Field(max_length=LEFTOVERS_MAX)


# --- laptop to robot (1.7) -----------------------------------------------------------------
class OfferRos(_LinkLine):
    distro: DistroWord
    domain: Annotated[int, Field(ge=0, le=ROS_DOMAIN_MAX)] | None
    rmw: RmwWord | None
    workspace: _Workspace | None


class LinkOffer(_LinkLine):
    op: Literal["offer"] = "offer"
    ros: OfferRos


class LinkDefsAsk(_LinkLine):
    op: Literal["defs"] = "defs"
    types: list[_Type] = Field(max_length=MAX_TYPES)


class _WantAgreed(_LinkLine):
    """A ros or video channel's agreed budget, which the robot enforces before it sends and the
    laptop judges it by (17.7, 17.8 step 8); the laptop always sets both."""

    units_per_s: _Units | None = None
    bytes_per_s: _Bytes | None = None


class WantTopic(_WantAgreed):
    c: _Channel
    topic: _Topic
    type: _Type
    kind: WantKind
    rate_hz: Annotated[int, Field(ge=1, le=NUMBERS_MAX_HZ)]

    @model_validator(mode="after")
    def _rate_within_kind(self) -> Self:
        if self.rate_hz > _LT_RATE_MAX[self.kind]:
            raise ValueError("rate past its kind's bound")
        return self


class WantCamera(_WantAgreed):
    c: _Channel
    dev: _Camera
    width: _Width
    height: _Height
    fps: _Fps


class WantImage(_WantAgreed):
    c: _Channel
    topic: _Topic
    width: _Width
    height: _Height
    fps: _Fps


class WantCan(_LinkLine):
    c: _Channel
    iface: _CanIface


class WantLib(_LinkLine):
    c: _Channel
    port: Annotated[int, Field(ge=1024, le=65_535)]


class LinkOpen(_LinkLine):
    """The laptop's `open`: its link id and salt (1.4), its carrier and its channels."""

    op: Literal["open"] = "open"
    link_id: _Hex16
    laptop_salt: _Hex64 = Field(repr=False)
    carrier: Literal["udp", "ssh"]
    want: list[WantTopic] = Field(default_factory=list, max_length=MAX_TOPICS)
    cams: list[WantCamera] = Field(default_factory=list, max_length=MAX_CAMERAS)
    images: list[WantImage] = Field(default_factory=list, max_length=MAX_CAMERAS)
    can: list[WantCan] = Field(default_factory=list, max_length=MAX_CAN)
    lib: WantLib | None = None

    @model_validator(mode="after")
    def _channels_fit(self) -> Self:
        lib = [self.lib.c] if self.lib is not None else []
        indexes = [*(w.c for w in self.want), *(c.c for c in self.cams)]
        indexes += [*(i.c for i in self.images), *(c.c for c in self.can), *lib]
        if len(set(indexes)) != len(indexes):
            raise ValueError("a channel index used twice")
        kinds = [w.kind for w in self.want]
        if len(self.cams) + len(self.images) + kinds.count("video") > MAX_CAMERAS:
            raise ValueError("more video streams than a link carries")
        if kinds.count("scan") + kinds.count("points") > MAX_LIDARS:
            raise ValueError("more lidar streams than a link carries")
        return self


class LinkSignal(_LinkLine):
    """`ping` (answered `pong`), `hb` (no answer), `bye`."""

    op: Literal["ping", "hb", "bye"]


class LinkCarrierSwitch(_LinkLine):
    """`carrier` both ways: the laptop asks, the robot answers with the same shape."""

    op: Literal["carrier"] = "carrier"
    to: Literal["ssh", "udp"]


class LinkRunAsk(_LinkLine):
    """`record`, `record_stop`, `rec_list` or `rec_delete` of one run."""

    op: Literal["record", "record_stop", "rec_list", "rec_delete"]
    run: UUID


class LinkRecRead(_LinkLine):
    op: Literal["rec_read"] = "rec_read"
    run: UUID
    name: _Segment
    offset: _Offset
    n: Annotated[int, Field(ge=1, le=REC_READ_MAX)]


class LinkRecDone(_LinkLine):
    op: Literal["rec_done"] = "rec_done"
    run: UUID
    name: _Segment
    sha256: _Hex64


# --- robot to laptop (1.7) -----------------------------------------------------------------
class OfferedTopic(_LinkLine):
    topic: _Topic
    type: _Type
    pubs: _Count


class RefusedTopic(_LinkLine):
    topic: _Topic
    reason: _Word


class StreamerOffered(_LinkLine):
    op: Literal["offered"]
    topics: list[OfferedTopic] = Field(max_length=OFFERED_MAX)
    refused: list[RefusedTopic] = Field(max_length=OFFERED_MAX)
    workspace_used: bool


class TypeDefinition(_LinkLine):
    type: _Type
    text: _Definition | None


class StreamerDefs(_LinkLine):
    op: Literal["defs"]
    defs: list[TypeDefinition] = Field(max_length=MAX_TYPES)


class OpenedVideo(_LinkLine):
    c: _Channel
    encoder: EncoderWord
    codec: Annotated[str, Field(max_length=11, pattern=CODEC_PATTERN)]
    width: _Width
    height: _Height
    fps: _Fps


class RefusedChannel(_LinkLine):
    c: _Channel
    reason: _Word


class StreamerOpened(_LinkLine):
    """The streamer's `opened`: the one-time session key (1.4), never shown in a `repr`."""

    op: Literal["opened"]
    session_key: _Hex64 = Field(repr=False)
    udp_port: Annotated[int, Field(ge=1, le=65_535)] | None
    video: list[OpenedVideo] = Field(max_length=MAX_CAMERAS)
    refused: list[RefusedChannel] = Field(max_length=OPEN_CHANNELS_MAX)


class StreamerPong(_LinkLine):
    op: Literal["pong"]
    time_ns: _Nanos


class StreamerRecording(_LinkLine):
    op: Literal["recording"]
    run: UUID
    ok: bool
    reason: Literal["run_cap", "total_cap", "disk", "busy"] | None


class StreamerRecorded(_LinkLine):
    op: Literal["recorded"]
    run: UUID
    segments: _RunSegments
    bytes: _Count
    stopped: _RecStop | None


class RecSegment(_LinkLine):
    name: _Segment
    size: Annotated[int, Field(ge=0, le=ROBOT_SEGMENT_MAX)]
    sha256: _Hex64


class StreamerRecList(_LinkLine):
    op: Literal["rec_list"]
    run: UUID
    segments: list[RecSegment] = Field(max_length=ROBOT_SEGMENTS)
    complete: bool


class StreamerRecData(_LinkLine):
    op: Literal["rec_data"]
    run: UUID
    name: _Segment
    offset: _Offset
    data: Annotated[str, Field(max_length=REC_DATA_MAX_CHARS, pattern=BASE64_PATTERN)]
    sha256: _Hex64


class StreamerRecDone(_LinkLine):
    op: Literal["rec_done"]
    run: UUID
    name: _Segment
    removed: bool


class StreamerRecDeleted(_LinkLine):
    op: Literal["rec_deleted"]
    run: UUID
    removed: _RunSegments


class CounterDrops(_LinkLine):
    queue: _Count
    budget: _Count
    reader: _Count


class CounterRec(_LinkLine):
    state: Literal["off", "on", "stopped"]
    run: UUID | None
    bytes: _Count
    reason: _RecStop | None


class EncoderLoad(_LinkLine):
    c: _Channel
    cpu_pct: Annotated[float, Field(ge=0, le=ENCODER_CPU_PCT_MAX)]
    fps: Annotated[float, Field(ge=0, le=2 * VIDEO_FPS_MAX)]  # video units a second, no stills
    #: the size the encoder really encodes (a raw topic's own size); null before its first frame
    width: _Width | None = None
    height: _Height | None = None


class StreamerCounters(_LinkLine):
    op: Literal["counters"]
    sent: _Count
    sent_udp: _Count
    sent_ssh: _Count
    drops: CounterDrops
    rec: CounterRec
    enc: list[EncoderLoad] = Field(max_length=MAX_CAMERAS)


class StreamerError(_LinkLine):
    op: Literal["error"]
    code: _Word


LaptopLine = Annotated[
    LinkOffer | LinkDefsAsk | LinkOpen | LinkSignal | LinkCarrierSwitch | LinkRunAsk
    | LinkRecRead | LinkRecDone,
    Field(discriminator="op"),
]  # fmt: skip
StreamerLine = Annotated[
    StreamerOffered | StreamerDefs | StreamerOpened | StreamerPong | LinkCarrierSwitch
    | StreamerRecording | StreamerRecorded | StreamerRecList | StreamerRecData | StreamerRecDone
    | StreamerRecDeleted | StreamerCounters | StreamerError,
    Field(discriminator="op"),
]  # fmt: skip
_LT_HIDDEN: Final = ConfigDict(hide_input_in_errors=True)
LAPTOP_LINE: Final[TypeAdapter[LaptopLine]] = TypeAdapter(LaptopLine, config=_LT_HIDDEN)
STREAMER_LINE: Final[TypeAdapter[StreamerLine]] = TypeAdapter(StreamerLine, config=_LT_HIDDEN)


# --- 1.10 the link row's facts, 1.13 the robot recordings' read ----------------------------
def _lt_sentence(value: object) -> object:
    return link_error_sentence(value) if value is None or isinstance(value, str) else value


class LinkRowFacts(FrozenModel):
    """What a robot link adds to its session link row, read live at presentation. `error` is
    always one fixed sentence (`link_errors`), checked again on every read of a row."""

    model_config = ConfigDict(revalidate_instances="always")
    carrier: Literal["udp", "ssh"]
    late: _Count = 0
    rejected: _Count = 0
    fallback_reason: Literal["udp_silent", "udp_stopped", "ssh_only", "no_cipher"] | None = None
    error: Annotated[str | None, BeforeValidator(_lt_sentence)] = Field(
        default=None, max_length=LINK_ERROR_MAX_CHARS
    )
    encoders: list[EncoderWord] = Field(default_factory=list, max_length=MAX_CAMERAS)
    #: the share of the datagrams the robot said it sent that never verified, at its last
    #: `counters` line (the row's own `lost_pct`); null before one, or while it sent none
    lost_pct: Annotated[float, Field(ge=0, le=100)] | None = None


class RobotRecordingOut(FrozenModel):
    """One run's recording left on (or being pulled from) a robot computer (R1)."""

    brain_id: UUID
    run_id: UUID
    started_at: AwareDatetime
    bytes: _Count
    segments: _RunSegments
    complete: bool
    state: Literal["left", "pulling"]


class RobotRecordingsOut(FrozenModel):
    """R1's answer: at most 64 rows, then how many more and their bytes."""

    recordings: list[RobotRecordingOut] = Field(max_length=ROBOT_RECORDINGS_MAX)
    others: _Count
    others_bytes: _Count
