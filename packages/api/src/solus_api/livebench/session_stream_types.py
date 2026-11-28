"""SOLUSDEV-330 P5: a session's streams and the media seam, frozen (P5 spec 1.1;
docs/api/bench-sessions.md section 15). A stream is one camera's video into a `local_media`
session, opened over the media socket (`WS /ws/v1/bench/sessions/{session_id}/media`); its row
rides on `BenchSessionOut.streams`. The bounds below are every list, rate and queue the socket
and the provider keep. Pure types: no database, no session manager.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Final, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from solus_api.connectors.contracts import FrozenModel
from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.livebench.looks.look_types import LOOK_STILLS_MAX
from solus_api.livebench.robot_link.link_types import CODEC_PATTERN, EncoderWord

StreamKind = Literal["video", "scan", "points"]
StreamStatus = Literal["live", "ended"]
StreamEndReason = Literal["closed", "session_ended", "refused"]
SensorKind = Literal["camera", "lidar"]
#: live streams of one session (the cameras of one root; decision 31)
MAX_SESSION_STREAMS: Final = 8
#: rows listed, live and ended; the oldest ended row leaves first
MAX_SESSION_STREAM_ROWS: Final = 32
#: H.264 constrained baseline, level 3.1, Annex B
MEDIA_CODEC: Final = "avc1.42E01F"
MEDIA_PRODUCER: Final = "this-computer"
#: the bench stream socket's bound (`stream.py`)
MEDIA_AUTH_MAX_BYTES: Final = 9216
MEDIA_AUTH_TIMEOUT_SECONDS: Final = 5.0
MEDIA_REAUTHORIZE_SECONDS: Final = 5.0
#: how often the socket asks whether a run records it
MEDIA_POLL_SECONDS: Final = 0.5
MEDIA_SEND_TIMEOUT_SECONDS: Final = 1.0
MEDIA_OPEN_MAX_BYTES: Final = 4096
MEDIA_TEXT_MAX_BYTES: Final = 16 * 1024
#: text frames in any rolling second
MEDIA_TEXT_PER_SECOND: Final = 20
MEDIA_PACKETS_PER_FRAME: Final = 16
#: one binary frame, header included
MEDIA_UNIT_MAX_BYTES: Final = 1024 * 1024
#: binary bytes, averaged over `MEDIA_RATE_WINDOW_SECONDS`
MEDIA_BYTES_PER_SECOND: Final = 1024 * 1024
MEDIA_RATE_WINDOW_SECONDS: Final = 5.0
#: the byte window is kept in buckets this long: at most window / bucket + 1 of them
MEDIA_RATE_BUCKET_SECONDS: Final = 0.1
#: units still in flight after `record off` was sent
MEDIA_RECORD_OFF_GRACE_SECONDS: Final = 2.0
#: a capture time older than now minus this is malformed
MEDIA_CLOCK_BEHIND_SECONDS: Final = 60.0
#: a capture time newer than now plus this is malformed
MEDIA_CLOCK_AHEAD_SECONDS: Final = 5.0
#: `sessions.DEFAULT_MAX_ACTIVE_PER_PROJECT` (4) times `MAX_SESSION_STREAMS`
MEDIA_SOCKETS_PER_USER: Final = 32
MEDIA_SOCKETS_TOTAL: Final = 64
#: connects a minute from one client host (`bridge.service.ConnectRateLimiter`)
MEDIA_CONNECTS_PER_IP: Final = 60
# MEDIA_UNIT_VERSION, MEDIA_UNIT_HEADER_BYTES and MEDIA_FLAG_KEY live in media_units.py
MAX_VIDEO_WIDTH: Final = 1280
MAX_VIDEO_HEIGHT: Final = 720
MAX_VIDEO_FPS: Final = 60.0
_SST_MIN_SIDE: Final = 16
_SST_MAX_GAP_COUNT: Final = 1_000_000
_SST_VIDEO_CODEC: Final = re.compile(CODEC_PATTERN.removeprefix("^").removesuffix("$"))
_SST_SENSOR_KINDS: Final[dict[StreamKind, SensorKind]] = {
    "video": "camera",
    "scan": "lidar",
    "points": "lidar",
}


class StreamClockOut(FrozenModel):
    """How a stream's times are stamped: wall time, by this computer (P5) or by a robot
    computer (P10, on the session's axis through its link's offset)."""

    basis: Literal["wall"]
    stamped_by: Literal["host", "device"]


def _sst_unset(value: object) -> bool:
    """A robot computer's key left at None: out of the dump, so a P5 row dumps as before."""
    return value is None


class SessionStreamOut(FrozenModel):
    """One stream of a session, as `BenchSessionOut.streams` carries it. `device_id`: the part's
    device key, which its measures carry. `units` and `bytes`: the access units a run took of
    it, and their bytes (recording only)."""

    stream_id: UUID
    part_id: UUID
    device_id: str = Field(min_length=1, max_length=512)
    kind: StreamKind
    codec: str = Field(min_length=1, max_length=64)
    width: int | None = Field(default=None, ge=1, le=MAX_VIDEO_WIDTH)
    height: int | None = Field(default=None, ge=1, le=MAX_VIDEO_HEIGHT)
    fps: float | None = Field(default=None, gt=0, le=MAX_VIDEO_FPS)
    clock: StreamClockOut
    producer: str = Field(min_length=1, max_length=128)
    status: StreamStatus
    started_at: AwareDatetime
    ended_at: AwareDatetime | None = None
    end_reason: StreamEndReason | None = None
    units: int = Field(default=0, ge=0)
    bytes: int = Field(default=0, ge=0)
    #: SOLUSDEV-330 P10: a robot computer's stream (§15): its SSH brain, its encoder and the
    #: encoder child's CPU on the robot (100 a core, 16 cores at most)
    brain_id: UUID | None = Field(default=None, exclude_if=_sst_unset)
    encoder: EncoderWord | None = Field(default=None, exclude_if=_sst_unset)
    encoder_cpu_pct: float | None = Field(default=None, ge=0, le=1600, exclude_if=_sst_unset)

    @model_validator(mode="after")
    def _a_video_codec_for_video(self) -> Self:
        """A video row's codec is H.264 (`avc1.` and six hex digits) or `vp8`; a scan or points
        row keeps its codec as text."""
        if self.kind == "video" and not _SST_VIDEO_CODEC.fullmatch(self.codec):
            raise ValueError("a video codec is avc1.<6 hex digits> or vp8")
        return self

    @model_validator(mode="after")
    def _ended_as_its_status_says(self) -> Self:
        has_end = self.ended_at is not None and self.end_reason is not None
        has_any_end = self.ended_at is not None or self.end_reason is not None
        if self.status == "ended" and not has_end:
            raise ValueError("an ended stream has ended_at and end_reason")
        if self.status == "live" and has_any_end:
            raise ValueError("a live stream has not ended: no ended_at, no end_reason")
        return self


def sensor_kind_of(kind: StreamKind) -> SensorKind:
    """The sensor row kind a stream files in a run: video a camera, scan and points a lidar."""
    return _SST_SENSOR_KINDS[kind]


class MediaAuthenticate(BaseModel):
    """The media socket's first frame. A token in the URL is never read."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["authenticate"]
    token: str = Field(min_length=1, max_length=8192, repr=False)
    project_id: UUID


class MediaOpen(BaseModel):
    """The second frame: which part's video the socket carries, and how it is encoded."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["open"]
    part_id: UUID
    kind: Literal["video"]
    codec: Literal["avc1.42E01F"]
    width: int = Field(ge=_SST_MIN_SIDE, le=MAX_VIDEO_WIDTH)
    height: int = Field(ge=_SST_MIN_SIDE, le=MAX_VIDEO_HEIGHT)
    fps: float = Field(gt=0, le=MAX_VIDEO_FPS)
    #: SOLUSDEV-330 P7: the app answers still requests (a pre-P7 app sends none: never asked)
    stills: bool = False


class MediaStillsSent(BaseModel):
    """SOLUSDEV-330 P7: the app's answer to one still request is complete; `count` stills were sent
    as version-2 binary frames before it (0 when it had none)."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["stills_sent"]
    request_id: UUID
    count: int = Field(ge=0, le=LOOK_STILLS_MAX)


class MediaPackets(BaseModel):
    """A batch of measure packets, each decoded by `graph.codec.from_wire` by the socket."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["packets"]
    packets: list[dict[str, Any]] = Field(min_length=1, max_length=MEDIA_PACKETS_PER_FRAME)


class MediaGap(BaseModel):
    """Frames the app did not send, between two capture times (µs since the Unix epoch)."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["gap"]
    from_us: int = Field(ge=0, le=MAX_SAFE_INT)
    to_us: int = Field(ge=0, le=MAX_SAFE_INT)
    count: int = Field(ge=1, le=_SST_MAX_GAP_COUNT)

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        if self.to_us < self.from_us:
            raise ValueError("to_us is before from_us")
        return self


#: every text frame after `open`, picked by its `type`
MediaText = Annotated[MediaPackets | MediaGap | MediaStillsSent, Field(discriminator="type")]
