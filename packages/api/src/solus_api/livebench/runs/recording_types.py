"""SOLUSDEV-330 P4: a run's recording, frozen (P4 spec section 1.1). The bounds of the
full-rate recording (segments, gaps, caps), the overview and the sample a version-3 manifest
carries, the snapshot rows taken at Record and the write-up SOL stores after a stop. Pure types:
no database, no session manager.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Final, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    Field,
    FiniteFloat,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

from solus_api.connectors.contracts import FrozenModel
from solus_api.graph.packet import MAX_SAFE_INT

SEGMENT_MAX_BYTES: Final = 16 * 1024 * 1024
SEGMENT_MAX_SECONDS: Final = 60
#: a recorded segment never expands past this, whatever it compresses to (C4: its reader's work)
SEGMENT_MAX_UNCOMPRESSED_BYTES: Final = 32 * 1024 * 1024
#: what the reader fetches of one segment at most
SEGMENT_READ_MAX_BYTES: Final = 32 * 1024 * 1024
#: the MCAP zstd chunk size
SEGMENT_CHUNK_BYTES: Final = 1024 * 1024
#: decision 21
SESSION_RECORDING_CAP: Final = 512 * 1024 * 1024
#: decision 21
PROJECT_RECORDING_CAP: Final = 20 * 1024 * 1024 * 1024
WRITER_QUEUE_MAX: Final = 16_384
MAX_RECORDING_DEVICES: Final = 4096
MAX_SEGMENTS: Final = 1024
MAX_RUN_GAPS: Final = 64
MAX_OVERVIEW_ROWS: Final = 4096
OVERVIEW_BUCKETS_MAX: Final = 512
OVERVIEW_BUCKETS_MIN: Final = 16
OVERVIEW_FIRST_BUCKET_MS: Final = 100
OVERVIEW_BYTES: Final = 1_572_864
#: bytes a bucket's lo and hi take, values at 6 significant digits
OVERVIEW_BUCKET_COST: Final = 32
SAMPLE_FIRST_CELL_MS: Final = 10
#: 10 ms doubled 16 times
MAX_SAMPLE_CELL_MS: Final = 655_360
MAX_REVISIONS: Final = 512
MAX_OCCURRENCES: Final = 16
MAX_FINDING_CAUSES: Final = 8
#: messages a window read decodes at most
WINDOW_READ_MAX: Final = 200_000
#: a stored write-up's encoded size at most; its field bounds keep it near 46 KB (6.B16)
_WRITE_UP_MAX_BYTES: Final = 64 * 1024
#: video segments of one run, all its streams together (P5)
MAX_VIDEO_SEGMENTS: Final = 1024
#: what one stream's video writer queues at most (P5)
VIDEO_QUEUE_MAX_BYTES: Final = 8 * 1024 * 1024
#: one `SensorReference` row, encoded; `open_video` enforces it (P5 spec 1.7, SENSORS_RESERVE)
SENSOR_ROW_MAX_BYTES: Final = 1024
#: a sensor segment's picture side at most
_SENSOR_SIDE_MAX: Final = 4096
#: cameras a run's share of the video totals holds (P5b): 4 sessions a run x 8 streams a session
MAX_VIDEO_DEVICES: Final = 32
#: one camera's gaps in that share; past it the last gap takes in the rest
MAX_DEVICE_GAPS: Final = 16
# VIDEO_MESSAGE_ENCODING lives in video_frames.py (P5 spec 1.5)
# P6 spec 1.2: the bounds the source of a converted recording states (`RecordingSource`), here
# beside the run's recording so the two modules import one way; recordings/import_types.py holds
# the other bounds and re-exports these.
#: a file name, one printable line, no / or \
IMPORT_NAME_MAX_CHARS: Final = 255
#: smaller than any MCAP or SQLite file with a header
IMPORT_MIN_BYTES: Final = 64
#: one file; = decision 21's session cap (a converted run can never hold more)
IMPORT_MAX_BYTES: Final = SESSION_RECORDING_CAP
#: recorded time a run keeps; past it reading stops (`duration_limit`)
MAX_RECORDING_SECONDS: Final = 6 * 3600
#: devices of one converted run (the rest cut and counted)
MAX_RECORDING_CHANNELS: Final = 256
#: numeric leaves a generic message gives (= a packet's signals)
MAX_NUMERIC_LEAVES: Final = 256
#: = software/ros_reader.MAX_NAME_CHARS
TOPIC_MAX_CHARS: Final = 256
TYPE_MAX_CHARS: Final = 128
#: = graph/packet.MAX_DEVICE_ID_LEN = PartEvidence.device_id
DEVICE_MAX_CHARS: Final = 512
#: = graph/packet.MAX_SIGNAL_NAME_LEN
SIGNAL_MAX_CHARS: Final = 128
#: a topic, a type or a device id: one line, printable ASCII, no space
CHANNEL_NAME_PATTERN: Final = r"^/?[A-Za-z0-9_][A-Za-z0-9_./:@+-]*$"
#: a signal: dotted leaves, name[i]
SIGNAL_NAME_PATTERN: Final = r"^[A-Za-z_][A-Za-z0-9_.\[\]-]*$"

RecordingMode = Literal["full", "overview_only"]
#: why a run records the overview only: the project cap, or a spool that is refused or cannot be
#: made (P4-SEC1; review round 2, T1.6)
OverviewOnlyReason = Literal["project_cap", "spool_unavailable"]
#: set by the writer and the recorder only; the 4,096-signal bound is a counted drop, never a stop
StopReason = Literal["session_cap", "segment_limit", "writer_failed", "interrupted"]
RevisionWhat = Literal[
    "firmware_build", "code_commit", "working_copy", "cad_revision", "config_version"
]
RevisionState = Literal["recorded", "unknown", "not_applicable"]
_CauseText = Annotated[str, Field(min_length=1, max_length=240)]
_FactId = Annotated[str, Field(pattern=r"^f[0-9]{1,3}$")]
# P6 spec 1.3: what a file is, what a channel becomes, why one stays raw, why a run was cut
BagFormat = Literal["mcap", "ros2_db3"]
RecordingChannelKind = Literal["scalar", "camera", "lidar", "raw"]
RawReason = Literal[
    "no_definition",
    "undecodable",
    "not_numeric",
    "too_many_signals",
    "no_key_unit",
    "name_refused",
    "empty",
]
StopWord = Literal["session_cap", "segment_limit", "message_limit", "duration_limit"]
SignalName = Annotated[
    str, Field(min_length=1, max_length=SIGNAL_MAX_CHARS, pattern=SIGNAL_NAME_PATTERN)
]


def _rt_in_order(from_at: datetime, to_at: datetime) -> None:
    """A span never ends before it starts."""
    if to_at < from_at:
        raise ValueError("to_at is before from_at")


class RecordingSegment(FrozenModel):
    """One MCAP artifact of a run: its messages' first and last log time (placed time)."""

    artifact_id: UUID
    index: int = Field(ge=0, lt=MAX_SEGMENTS)
    from_at: AwareDatetime
    to_at: AwareDatetime
    message_count: int = Field(ge=1)
    bytes: int = Field(ge=1, le=SEGMENT_READ_MAX_BYTES)

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        _rt_in_order(self.from_at, self.to_at)
        return self


class SegmentGap(FrozenModel):
    """Messages the full-rate recording did not write, between two times."""

    from_at: AwareDatetime
    to_at: AwareDatetime
    count: int = Field(ge=1)

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        _rt_in_order(self.from_at, self.to_at)
        return self


class SensorDeviceTotals(FrozenModel):
    """One camera's share of a run's video totals (decision 34)."""

    device_id: str = Field(min_length=1, max_length=512)
    bytes: int = Field(default=0, ge=0)
    dropped: int = Field(default=0, ge=0)
    gaps: list[SegmentGap] = Field(default_factory=list, max_length=MAX_DEVICE_GAPS)
    stopped_at: AwareDatetime | None = None
    stop_reason: StopReason | None = None


def _rt_plain_name(name: str) -> None:
    """A file name as a person sent it: one printable line, no path, not hidden."""
    if not name.isprintable() or any(c in name for c in "/\\") or name.startswith("."):
        raise ValueError("file_name is one printable name with no path")


class RecordingChannel(FrozenModel):
    """One device of a converted run (P6 spec 1.4): its topic, its type, what it became, how
    many messages the run took and at what rate. Every name comes out of a file: the patterns
    hold it to one line of printable ASCII with no space."""

    device_id: str = Field(min_length=1, max_length=DEVICE_MAX_CHARS, pattern=CHANNEL_NAME_PATTERN)
    topic: str = Field(min_length=1, max_length=TOPIC_MAX_CHARS, pattern=CHANNEL_NAME_PATTERN)
    #: "pkg/msg/Type", "solus.TelemetryPacket", another file's type
    type: str = Field(min_length=1, max_length=TYPE_MAX_CHARS, pattern=CHANNEL_NAME_PATTERN)
    kind: RecordingChannelKind
    count: int = Field(ge=0)
    #: count / (last - first); None under 2 messages
    rate_hz: float | None = Field(default=None, ge=0, le=1_000_000)
    first_at: AwareDatetime | None = None
    last_at: AwareDatetime | None = None
    #: scalar channels only
    signals: list[SignalName] = Field(default_factory=list, max_length=MAX_NUMERIC_LEAVES)
    #: set exactly when kind == "raw"
    reason: RawReason | None = None
    #: the part it resolved to at filing or by a mapping; None: unmapped
    part_id: UUID | None = None

    @model_validator(mode="after")
    def _as_its_kind_states(self) -> Self:
        if (self.kind == "raw") != (self.reason is not None):
            raise ValueError("a raw channel states its reason, and only a raw one")
        if self.first_at is not None and self.last_at is not None:
            _rt_in_order(self.first_at, self.last_at)
        return self


class RecordingJudged(FrozenModel):
    """What the offline judging could not check of one mapped part (decision 33)."""

    part_id: UUID
    #: rows of `PartCheck.unmet` after set-aside
    unmet: int = Field(ge=0, le=256)
    set_aside: int = Field(ge=0, le=256)


class RecordingSource(FrozenModel):
    """The file a converted run came from and its channel table (P6 spec 1.4). `channels` is
    sorted by device id, each device once: the one order every reader keeps."""

    file_name: str = Field(min_length=1, max_length=IMPORT_NAME_MAX_CHARS)
    format: BagFormat
    bytes: int = Field(ge=IMPORT_MIN_BYTES, le=IMPORT_MAX_BYTES)
    duration_ms: int = Field(ge=0, le=MAX_RECORDING_SECONDS * 1000)
    #: its first time was before 2001 (simulated time): placed at the import's start
    rebased: bool = False
    channels: list[RecordingChannel] = Field(
        default_factory=list, max_length=MAX_RECORDING_CHANNELS
    )
    #: channels past MAX_RECORDING_CHANNELS, named nowhere
    channels_cut: int = Field(default=0, ge=0)
    #: topics or joints whose names failed the grammar, named nowhere
    names_refused: int = Field(default=0, ge=0)
    #: older than the reorder window let through, dropped
    messages_late: int = Field(default=0, ge=0)
    stop: StopWord | None = None
    judged: Literal["pending", "done", "failed"] = "pending"
    judged_parts: list[RecordingJudged] = Field(default_factory=list, max_length=256)
    #: the robot whose surveyed topics match best (shown, never applied)
    robot_hint: UUID | None = None
    robot_hint_overlap: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _one_order(self) -> Self:
        _rt_plain_name(self.file_name)
        devices = [channel.device_id for channel in self.channels]
        if any(a >= b for a, b in zip(devices, devices[1:], strict=False)):
            raise ValueError("channels are sorted by device_id, each device once")
        return self


#: SOLUSDEV-330 P10-19 (K14): the merged spans a pull may say it filled; more is stored as this
ROBOT_FILLED_GAPS: Final = 10_000
_Count = Annotated[int, Field(ge=0, le=MAX_SAFE_INT)]
#: an overview row's (device, signal) as a robot copy's filing marks it: 16 hex of its SHA-256
RobotRowMark = Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]


class RobotPullOut(FrozenModel):
    """The pull of a robot computer's own copy of a run (P10 spec 1.12, K14): counts and words.
    `filled_gaps` and `filled_ms`: the merged time spans the copy filled, and their length."""

    brain_id: UUID | None
    state: Literal[
        "waiting", "pulling", "converting", "filing", "done", "cancelled", "failed", "left",
        "deleted",  # the end word: only the person's own R4 writes it (caps never auto-delete)
    ]  # fmt: skip
    bytes_done: _Count
    bytes_total: _Count
    segments_done: int = Field(ge=0, le=MAX_SEGMENTS)
    segments_total: int = Field(ge=0, le=MAX_SEGMENTS)
    stopped_reason: Literal[
        "run_cap", "total_cap", "disk", "session_cap", "project_cap", "digest", "unreachable",
        "converter_failed", "cancelled",
    ] | None  # fmt: skip
    filled_ms: _Count
    filled_gaps: int = Field(ge=0, le=ROBOT_FILLED_GAPS)
    updated_at: AwareDatetime


class RunRecording(FrozenModel):
    """The record attr `recording`: a run's segments, its gaps and what it wrote and dropped.
    A null `sensor_devices` or `source` is left out of the dump, so a run's `recording` has
    exactly the keys it had before P5b."""

    mode: RecordingMode
    segments: list[RecordingSegment] = Field(default_factory=list, max_length=MAX_SEGMENTS)
    gaps: list[SegmentGap] = Field(default_factory=list, max_length=MAX_RUN_GAPS)
    #: bytes of the uploaded segments
    bytes: int = Field(default=0, ge=0)
    #: messages in the uploaded segments
    written: int = Field(default=0, ge=0)
    #: messages the run took that no segment holds
    dropped: int = Field(default=0, ge=0)
    stopped_at: AwareDatetime | None = None
    stop_reason: StopReason | None = None
    overview_only_reason: OverviewOnlyReason | None = None
    #: bytes of the filed video segments (P5)
    sensor_bytes: int = Field(default=0, ge=0)
    #: access units the run took that no video segment holds
    sensor_dropped: int = Field(default=0, ge=0)
    sensor_gaps: list[SegmentGap] = Field(default_factory=list, max_length=MAX_RUN_GAPS)
    sensor_stopped_at: AwareDatetime | None = None
    #: the video writer sets session_cap, segment_limit, writer_failed; a lost run's close
    #: sets interrupted
    sensor_stop_reason: StopReason | None = None
    #: each camera's share of the five sensor_* totals; None for a run recorded before P5b
    #: and for a run that had more than MAX_VIDEO_DEVICES cameras. Never answered by a route.
    sensor_devices: list[SensorDeviceTotals] | None = Field(
        default=None, max_length=MAX_VIDEO_DEVICES
    )
    #: the file a converted recording came from (P6); None for every recorded session. Never
    #: answered by the run detail (`recording_seen` answers None and the serializer leaves None
    #: out); read only by the topics route, per viewer.
    source: RecordingSource | None = None
    #: P10-19: the pull of a robot computer's own copy; None (left out) for a run without one
    robot: RobotPullOut | None = None
    #: P10-19: a mark of each overview row whose count is a robot copy's (a later segment adds
    #: to it, whichever pull files it); None (left out) for a run without one. Never answered
    #: (`robot_seen` answers None).
    robot_rows: list[RobotRowMark] | None = Field(default=None, max_length=MAX_OVERVIEW_ROWS)

    @model_serializer(mode="wrap")
    def _without_null_devices(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        dumped: dict[str, Any] = handler(self)
        held = ("sensor_devices", "source", "robot", "robot_rows")
        unset = {k for k in held if getattr(self, k) is None}
        return {key: value for key, value in dumped.items() if key not in unset}


class OverviewRow(FrozenModel):
    """One (device, signal) of a run on the overview grid: each bucket's low and high value,
    None for a bucket with no sample."""

    device_id: str = Field(min_length=1, max_length=512)
    signal: str = Field(min_length=1, max_length=128)
    unit: str | None = Field(default=None, max_length=32)
    count: int = Field(ge=1)
    first_at: AwareDatetime
    last_at: AwareDatetime
    min: FiniteFloat
    max: FiniteFloat
    lo: list[FiniteFloat | None] = Field(max_length=OVERVIEW_BUCKETS_MAX)
    hi: list[FiniteFloat | None] = Field(max_length=OVERVIEW_BUCKETS_MAX)

    @model_validator(mode="after")
    def _one_bucket_list_length(self) -> Self:
        if len(self.lo) != len(self.hi):
            raise ValueError("lo and hi hold one value a bucket")
        return self


class FindingOccurrence(FrozenModel):
    """One event window of a finding, on the session axis. `derived`: built from the finding's
    `last_seen_at` and the silence (a stream gap)."""

    from_at: AwareDatetime
    to_at: AwareDatetime
    derived: bool = False

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        _rt_in_order(self.from_at, self.to_at)
        return self


class RunCause(FrozenModel):
    """One candidate cause of a finding, as its evidence states it."""

    kind: str = Field(min_length=1, max_length=64)
    evidence_for: list[_CauseText] = Field(default_factory=list, max_length=4)
    evidence_against: list[_CauseText] = Field(default_factory=list, max_length=4)


class RunRevision(FrozenModel):
    """One thing the snapshot at Record states (P4 spec 1.9): a recorded value, an unknown one
    with its reason, or one that does not apply."""

    what: RevisionWhat
    #: the brain, code root entity, CAD node or configured entity
    subject_id: UUID | None = None
    subject_name: str | None = Field(default=None, min_length=1, max_length=160)
    state: RevisionState
    value: str | None = Field(default=None, min_length=1, max_length=128)
    label: str | None = Field(default=None, min_length=1, max_length=160)
    producer: str | None = Field(default=None, min_length=1, max_length=64)
    as_of: AwareDatetime | None = None
    reason: str | None = Field(default=None, min_length=1, max_length=120)

    @model_validator(mode="after")
    def _as_its_state_states(self) -> Self:
        if self.state == "recorded" and (self.value is None or self.reason is not None):
            raise ValueError("a recorded revision has a value and no reason")
        if self.state == "unknown" and (self.reason is None or self.value is not None):
            raise ValueError("an unknown revision has a reason and no value")
        if self.state == "not_applicable" and self.value is not None:
            raise ValueError("a revision that does not apply has no value")
        return self


class WriteUpLine(FrozenModel):
    """One line SOL writes; `from_ms` and `to_ms` count from the run's `started_at`."""

    text: str = Field(min_length=1, max_length=300)
    fact_ids: list[_FactId] = Field(default_factory=list, max_length=8)
    part_ids: list[UUID] = Field(default_factory=list, max_length=16)
    finding_id: UUID | None = None
    from_ms: int | None = Field(default=None, ge=-MAX_SAFE_INT, le=MAX_SAFE_INT)
    to_ms: int | None = Field(default=None, ge=-MAX_SAFE_INT, le=MAX_SAFE_INT)


class WriteUpBlocks(FrozenModel):
    """The write-up's blocks; None: the block does not exist for this session."""

    what_happened: list[WriteUpLine] = Field(max_length=8)
    findings: list[WriteUpLine] = Field(max_length=16)
    comparison: list[WriteUpLine] | None = Field(default=None, max_length=4)
    what_changed: list[WriteUpLine] | None = Field(default=None, max_length=8)
    try_next: list[WriteUpLine] | None = Field(default=None, max_length=6)


class RunWriteUp(FrozenModel):
    """The record attr `write_up`. Its encoded size is at most 64 KiB; the field bounds cannot
    pass that, so the size check is a guard only (6.B16)."""

    version: Literal[1] = 1
    state: Literal["writing", "written"]
    sol_mode: Literal["guide", "expert"]
    generated_at: AwareDatetime
    model_made: bool
    plan_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    compared_with: UUID | None = None
    blocks: WriteUpBlocks

    @model_validator(mode="after")
    def _within_its_size(self) -> Self:
        if len(self.model_dump_json().encode()) > _WRITE_UP_MAX_BYTES:
            raise ValueError("a write-up encodes to at most 64 KiB")
        return self


class SensorSegment(FrozenModel):
    """One camera or lidar file of a run (P5 writes camera video, P6 lidar): its first and last
    capture time, how it is encoded and by what. `width`, `height`, `frame_count`: a video
    segment's picture size and its access units; None where they do not apply."""

    from_at: AwareDatetime
    to_at: AwareDatetime
    codec: str = Field(min_length=1, max_length=64)
    producer: str = Field(min_length=1, max_length=128)
    width: int | None = Field(default=None, ge=1, le=_SENSOR_SIDE_MAX)
    height: int | None = Field(default=None, ge=1, le=_SENSOR_SIDE_MAX)
    frame_count: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        _rt_in_order(self.from_at, self.to_at)
        return self
