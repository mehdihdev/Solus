"""SOLUSDEV-330 P6: the shapes of a recording opened from a file (P6 spec 1.2 to 1.5, 1.7, 1.15).
The bounds of the upload, the converter child and the readers; the states and reasons of an
import job; what the child answers (its segments, its sensor rows, its result); and the topics
read. The source a converted run states (`RecordingSource`, its channel table and the bounds it
uses) lives in `runs/recording_types.py` beside the run's recording, which carries it, and is
re-exported here. Every name that comes out of a file is held by a pattern the parent's model
enforces: the parent never trusts the child's grammar. Pure types: no database, no settings.
"""

from __future__ import annotations

import re
from typing import Annotated, Final, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, Field, model_validator

from solus_api.connectors.contracts import FrozenModel
from solus_api.livebench.runs.recording_types import (
    CHANNEL_NAME_PATTERN as CHANNEL_NAME_PATTERN,
)
from solus_api.livebench.runs.recording_types import (
    DEVICE_MAX_CHARS as DEVICE_MAX_CHARS,
)
from solus_api.livebench.runs.recording_types import (
    IMPORT_MAX_BYTES as IMPORT_MAX_BYTES,
)
from solus_api.livebench.runs.recording_types import (
    IMPORT_MIN_BYTES as IMPORT_MIN_BYTES,
)
from solus_api.livebench.runs.recording_types import (
    IMPORT_NAME_MAX_CHARS as IMPORT_NAME_MAX_CHARS,
)
from solus_api.livebench.runs.recording_types import (
    MAX_NUMERIC_LEAVES as MAX_NUMERIC_LEAVES,
)
from solus_api.livebench.runs.recording_types import (
    MAX_RECORDING_CHANNELS as MAX_RECORDING_CHANNELS,
)
from solus_api.livebench.runs.recording_types import (
    MAX_RECORDING_SECONDS as MAX_RECORDING_SECONDS,
)
from solus_api.livebench.runs.recording_types import (
    MAX_RUN_GAPS,
    MAX_VIDEO_DEVICES,
    SegmentGap,
    SensorDeviceTotals,
    SensorSegment,
)
from solus_api.livebench.runs.recording_types import (
    SIGNAL_MAX_CHARS as SIGNAL_MAX_CHARS,
)
from solus_api.livebench.runs.recording_types import (
    SIGNAL_NAME_PATTERN as SIGNAL_NAME_PATTERN,
)
from solus_api.livebench.runs.recording_types import (
    TOPIC_MAX_CHARS as TOPIC_MAX_CHARS,
)
from solus_api.livebench.runs.recording_types import (
    TYPE_MAX_CHARS as TYPE_MAX_CHARS,
)
from solus_api.livebench.runs.recording_types import BagFormat as BagFormat
from solus_api.livebench.runs.recording_types import RawReason as RawReason
from solus_api.livebench.runs.recording_types import (
    RecordingChannel as RecordingChannel,
)
from solus_api.livebench.runs.recording_types import (
    RecordingChannelKind as RecordingChannelKind,
)
from solus_api.livebench.runs.recording_types import (
    RecordingJudged as RecordingJudged,
)
from solus_api.livebench.runs.recording_types import (
    RecordingSource as RecordingSource,
)
from solus_api.livebench.runs.recording_types import SignalName as SignalName
from solus_api.livebench.runs.recording_types import StopWord as StopWord

# ── 1.2 the file ─────────────────────────────────────────────────────────────────────────────
#: the stream's read size (services/artifacts._READ_CHUNK_BYTES)
IMPORT_READ_CHUNK_BYTES: Final = 64 * 1024
#: free disk asked before reading: the declared size + CHILD_OUTPUT_MAX_BYTES + this
IMPORT_SPOOL_FREE_SLACK: Final = 64 * 1024 * 1024
#: C10: the longest wait for a body's next chunk, and the longest a body may take in all; past
#: either the upload ends `short_body` (a sender that stalls or trickles would otherwise hold
#: its reservation, one of the process's four, and its byte budget for ever)
IMPORT_BODY_IDLE_SECONDS: Final = 30.0
IMPORT_BODY_WALL_SECONDS: Final = 900.0
#: uploads and conversions of one person at once (a reservation)
IMPORT_IN_FLIGHT_PER_USER: Final = 1
#: uploads reading or conversions waiting in one API process; a 5th is 429
IMPORT_QUEUE_MAX: Final = 4
#: re-judges after a mapping waiting in one process (their own queue)
IMPORT_REJUDGE_QUEUE_MAX: Final = 16
#: finished jobs a process remembers (oldest leaves first), and for at most this long
IMPORT_JOBS_KEPT: Final = 64
IMPORT_JOB_KEPT_SECONDS: Final = 3600
MCAP_MAGIC: Final = b"\x89MCAP0\r\n"
SQLITE_MAGIC: Final = b"SQLite format 3\x00"

# ── 1.2 the child ────────────────────────────────────────────────────────────────────────────
CHILD_MODULE: Final = "solus_api.livebench.recordings.convert_child"
#: the parent ends the child's process group past this
CHILD_WALL_SECONDS: Final = 900
#: RLIMIT_CPU
CHILD_CPU_SECONDS: Final = 600
#: RLIMIT_AS (not applied on macOS: the code bounds hold alone there)
CHILD_ADDRESS_BYTES: Final = 2 * 1024**3
#: RLIMIT_FSIZE: one segment's hard cut (video_segment_writer.VIDEO_HARD_CUT_BYTES)
CHILD_FILE_BYTES: Final = 24 * 1024 * 1024
#: RLIMIT_NOFILE: an open segment for each of up to 256 sensor channels, plus the readers
CHILD_OPEN_FILES: Final = 1024
#: RLIMIT_NPROC: the child forks nothing (a non-root uid cannot fork, so nothing leaves the group)
CHILD_PROCESSES: Final = 0
#: result.json
CHILD_RESULT_MAX_BYTES: Final = 1024 * 1024
#: manifest.json (= runs/models.MAX_BYTES)
CHILD_MANIFEST_MAX_BYTES: Final = 8 * 1024 * 1024
#: 1,024 telemetry + 1,024 sensor segments
CHILD_OUTPUT_MAX_FILES: Final = 2048
#: the out dir's total, watched by the parent while the child runs
CHILD_OUTPUT_MAX_BYTES: Final = (
    IMPORT_MAX_BYTES + CHILD_MANIFEST_MAX_BYTES + CHILD_RESULT_MAX_BYTES + 64 * 1024 * 1024
)
#: how often the parent sums the out dir
CHILD_WATCH_SECONDS: Final = 1.0
#: an import's telemetry before compression: past it the child stops writing (`session_cap`); a
#: 10-minute recording of 14 parts at 100 Hz is about 0.3 GiB, and at this cap the parent's
#: validation costs about 4 CPU minutes at worst (C5(a))
IMPORT_MAX_UNCOMPRESSED_BYTES: Final = 1024 * 1024 * 1024
#: the parent's whole validation of one conversion, monotonic: a belt to the data bounds (C5(b))
CHILD_CHECK_SECONDS: Final = 600
#: a telemetry chunk's declared size: the writer's chunks are 1 MiB plus one packet
TELEMETRY_CHUNK_MAX_BYTES: Final = 4 * 1024 * 1024
#: chunks in one telemetry segment: 32 MiB of 1 MiB chunks, with room
TELEMETRY_SEGMENT_MAX_CHUNKS: Final = 64

# ── 1.2 decompression and containers ─────────────────────────────────────────────────────────
#: a chunk's declared size, checked before any allocation
MAX_CHUNK_UNCOMPRESSED_BYTES: Final = 32 * 1024 * 1024
#: one top-level record (a chunk as stored) read whole
MAX_TOP_RECORD_BYTES: Final = MAX_CHUNK_UNCOMPRESSED_BYTES + 4096
MAX_CHUNKS: Final = 65_536
#: MCAP channels or sqlite topics in a file
MAX_CHANNELS: Final = 1024
MAX_SCHEMAS: Final = 1024
MAX_SCHEMA_TEXT_BYTES: Final = 256 * 1024
#: the distinct definitions one file compiles, summed (a 14-part bag stores under 200 KiB)
MAX_TOTAL_SCHEMA_TEXT_BYTES: Final = 4 * MAX_SCHEMA_TEXT_BYTES
#: read at most; the rest is cut, counted, the run truncated
MAX_MESSAGES: Final = 50_000_000
#: one message (a raw 1080p frame is about 6 MiB)
MAX_MESSAGE_BYTES: Final = 16 * 1024 * 1024
#: a Metadata record or the sqlite metadata row
MAX_METADATA_BYTES: Final = 64 * 1024
#: messages held to put a file's out-of-order times in order
REORDER_WINDOW: Final = 65_536
REORDER_WINDOW_BYTES: Final = 64 * 1024 * 1024
#: rows a fixed statement reads at once (keyset paging)
SQLITE_PAGE_ROWS: Final = 1024
#: the progress handler's budget of VM steps between rows
SQLITE_STEPS: Final = 50_000_000
#: SQLITE_LIMIT_SQL_LENGTH
SQLITE_SQL_BYTES: Final = 64 * 1024
#: SQLITE_LIMIT_EXPR_DEPTH
SQLITE_EXPR_DEPTH: Final = 64

# ── 1.2 message definitions and payload decoding ─────────────────────────────────────────────
#: types one definition holds, dependencies included
MAX_TYPES: Final = 64
#: fields of one type
MAX_FIELDS: Final = 256
#: nesting (= livebench telemetry normalize's depth cap)
MAX_DEPTH: Final = 8
#: and never more than the bytes that remain
MAX_ARRAY_ITEMS: Final = 16_777_216
#: values one message decodes into (a numeric array read whole counts once)
MAX_DECODED_NODES: Final = 1_048_576
#: one decoded string
MAX_STRING_BYTES: Final = 64 * 1024
#: an array of numbers longer than this is not a leaf
MAX_LEAF_ARRAY: Final = 16

# ── 1.2 what the run keeps (the source's own bounds are re-exported above) ───────────────────
#: distinct (device, signal) pairs (= RunManifest.unique_parts)
MAX_SIGNALS_RUN: Final = 4096
#: the manifest's packet sample (below capture's 5,258,240)
CONVERT_SAMPLE_BYTES: Final = 4 * 1024 * 1024
#: one judging's wall clock; past it `judged: "failed"`
JUDGE_WALL_SECONDS: Final = 900
JOINT_MAX_CHARS: Final = 64
AVC_CODEC_PATTERN: Final = r"^avc1\.[0-9a-f]{6}$"
#: or AVC_CODEC_PATTERN
SENSOR_CODECS: Final = frozenset({"image/jpeg", "image/png", "solus.scan", "solus.points"})

# ── 1.2 media ────────────────────────────────────────────────────────────────────────────────
#: a decoded picture's side (bridge/service.py's gate)
IMAGE_MAX_SIDE: Final = 4096
#: Pillow's MAX_IMAGE_PIXELS in the child
IMAGE_MAX_PIXELS: Final = 16_777_216
#: one stored picture (= session_stream_types.MEDIA_UNIT_MAX_BYTES)
IMAGE_MAX_BYTES: Final = 1024 * 1024
#: a raw frame is scaled to fit 640 x 360
IMAGE_OUT_WIDTH: Final = 640
IMAGE_OUT_HEIGHT: Final = 360
IMAGE_JPEG_QUALITY: Final = 75
#: pictures kept a camera a second: 2 s of frames fit the 4 MiB frames body
IMAGE_MAX_FPS: Final = 10
#: camera measures a second (= frameMeasures.FRAME_TAP_HZ)
MEASURE_HZ: Final = 5
#: a camera's messages held to count its last second (a real one sends 30 to 120); past it
#: `frame_rate` reads this
FRAME_RATE_MAX_COUNT: Final = 4096
#: = D/windows/lidarScan.MAX_SCAN_POINTS
SCAN_MAX_POINTS: Final = 65_536
#: polar scans kept a second
SCAN_MAX_HZ: Final = 10
#: a cloud kept (strided): 192 KiB of float32 xyz
POINTS_MAX_POINTS: Final = 16_384
POINTS_MAX_HZ: Final = 2
#: an H.264 unit passed through (= MEDIA_UNIT_MAX_BYTES)
VIDEO_UNIT_MAX_BYTES: Final = 1024 * 1024
#: a name the topics read shows (a robot's, a part's): one line, at most this
_SHOWN_NAME_MAX_CHARS: Final = 120
#: candidate parts the topics read names for one unmapped channel
_CANDIDATES_MAX: Final = 3

# ── 1.3 states, reasons and words ────────────────────────────────────────────────────────────
ImportState = Literal["queued", "converting", "filing", "judging", "done", "failed"]
ImportReason = Literal[
    "not_a_recording",
    "too_large",
    "short_body",
    "unreadable",
    "unsupported",
    "limit_exceeded",
    "timed_out",
    "converter_failed",
    "project_cap",
    "interrupted",
    "filing_failed",
]
ImportLimit = Literal[
    "chunk_size",
    "chunks",
    "channels",
    "schemas",
    "schema_text",
    "message_size",
    "metadata",
    "types",
    "fields",
    "depth",
    "array",
    "string",
    "image",
    "file_size",
    "cpu",
]


def _it_one_line(value: str) -> str:
    """A name shown to a person or given to SOL: one printable line."""
    if not value.isprintable():
        raise ValueError("a name is one printable line")
    return value


_ShownName = Annotated[
    str,
    Field(min_length=1, max_length=_SHOWN_NAME_MAX_CHARS),
    AfterValidator(_it_one_line),
]
_FileName = Annotated[
    str, Field(min_length=1, max_length=IMPORT_NAME_MAX_CHARS), AfterValidator(_it_one_line)
]
_DeviceId = Annotated[
    str, Field(min_length=1, max_length=DEVICE_MAX_CHARS, pattern=CHANNEL_NAME_PATTERN)
]


def _it_codec_fits(kind: Literal["camera", "lidar"], codec: str) -> bool:
    """A camera's pictures are JPEG, PNG or H.264 (`avc1.` and its profile); a lidar's scans
    are Solus's own two layouts."""
    if kind == "lidar":
        return codec in SENSOR_CODECS and codec.startswith("solus.")
    if codec in SENSOR_CODECS:
        return codec.startswith("image/")
    return re.fullmatch(AVC_CODEC_PATTERN, codec) is not None


# ── 1.5 the job a person reads ───────────────────────────────────────────────────────────────


class ImportJobOut(FrozenModel):
    """One upload and its conversion, as its uploader reads it. `run_id` is set from `filing`
    on; `reason` exactly when the job failed; `limit` only with `limit_exceeded`."""

    import_id: UUID
    state: ImportState
    name: _FileName
    format: BagFormat
    bytes: int = Field(ge=IMPORT_MIN_BYTES, le=IMPORT_MAX_BYTES)
    run_id: UUID | None = None
    reason: ImportReason | None = None
    limit: ImportLimit | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime

    @model_validator(mode="after")
    def _as_its_state_states(self) -> Self:
        if (self.state == "failed") != (self.reason is not None):
            raise ValueError("a job states a reason exactly when it failed")
        if self.limit is not None and self.reason != "limit_exceeded":
            raise ValueError("a job names a limit only with reason limit_exceeded")
        return self


# ── 1.7 what the child answers ───────────────────────────────────────────────────────────────


class ConvertedSegment(FrozenModel):
    """One file of the child's output directory: a telemetry segment `<run id>-NNNNN.mcap` or
    a sensor segment `<run id>-sNNN-NNNNN.mcap`, never a path."""

    file: str = Field(pattern=r"^[0-9a-f-]{36}-(s[0-9]{3}-)?[0-9]{5}\.mcap$")
    index: int = Field(ge=0, lt=1024)
    from_at: AwareDatetime
    to_at: AwareDatetime
    message_count: int = Field(ge=1)
    bytes: int = Field(ge=1, le=CHILD_FILE_BYTES)

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        if self.to_at < self.from_at:
            raise ValueError("to_at is before from_at")
        return self


class ConvertedSensor(FrozenModel):
    """One sensor segment and the row it becomes. Its codec fits its kind, and the recording
    produced it."""

    segment: ConvertedSegment
    device_id: _DeviceId
    kind: Literal["camera", "lidar"]
    sensor: SensorSegment

    @model_validator(mode="after")
    def _as_its_kind_encodes(self) -> Self:
        if not _it_codec_fits(self.kind, self.sensor.codec):
            raise ValueError(f"a {self.kind} row's codec is not one Solus plays for it")
        if self.sensor.producer != "recording":
            raise ValueError("a converted sensor row's producer is the recording")
        return self


class ConvertResult(FrozenModel):
    """What the child states of its run (`result.json`), validated by the parent as untrusted.
    `sensor_devices`: one entry a camera or lidar device; None past MAX_VIDEO_DEVICES of them
    (P5b's overflow rule: the ledger dropped, the media kept). No channel names a part here."""

    format: BagFormat
    started_at: AwareDatetime
    ended_at: AwareDatetime
    rebased: bool
    channels: list[RecordingChannel] = Field(max_length=MAX_RECORDING_CHANNELS)
    channels_cut: int = Field(ge=0)
    names_refused: int = Field(ge=0)
    messages_read: int = Field(ge=0)
    messages_late: int = Field(ge=0)
    segments: list[ConvertedSegment] = Field(max_length=1024)
    sensors: list[ConvertedSensor] = Field(max_length=1024)
    written: int = Field(ge=0)
    dropped: int = Field(ge=0)
    gaps: list[SegmentGap] = Field(max_length=MAX_RUN_GAPS)
    stop: StopWord | None
    stopped_at: AwareDatetime | None
    sensor_devices: list[SensorDeviceTotals] | None = Field(max_length=MAX_VIDEO_DEVICES)

    @model_validator(mode="after")
    def _as_a_child_states(self) -> Self:
        if self.ended_at < self.started_at:
            raise ValueError("ended_at is before started_at")
        if any(channel.part_id is not None for channel in self.channels):
            raise ValueError("the child names no part for a channel")
        return self


# ── 1.15 the topics read ─────────────────────────────────────────────────────────────────────


class RecordingTopicsOut(FrozenModel):
    """A converted recording's channel table as one viewer may read it: only the channels whose
    device their visible manifest lists, in the stored order; `candidates` names at most three
    visible parts for each unmapped channel."""

    file_name: _FileName
    format: BagFormat
    duration_ms: int = Field(ge=0, le=MAX_RECORDING_SECONDS * 1000)
    rebased: bool
    channels: list[RecordingChannel] = Field(max_length=MAX_RECORDING_CHANNELS)
    channels_cut: int = Field(ge=0)
    names_refused: int = Field(ge=0)
    messages_late: int = Field(ge=0)
    stop: StopWord | None
    judged: Literal["pending", "done", "failed"]
    #: the sum of `unmet` over the visible parts of `judged_parts`
    unchecked: int = Field(ge=0)
    robot_hint_name: _ShownName | None
    #: 0 when the name is withheld
    robot_hint_overlap: int = Field(ge=0)
    candidates: dict[_DeviceId, Annotated[list[_ShownName], Field(max_length=_CANDIDATES_MAX)]] = (
        Field(max_length=MAX_RECORDING_CHANNELS)
    )
