"""SOLUSDEV-330 P7: the look's frozen shapes (P7 spec 1.2 to 1.5, 1.8, 1.11, 1.12, 1.19;
docs/api/bench-sessions.md section 16). The bounds, the fixed words, one look's request and result,
the closed answer a vision model may give, the route models, the session wire's looks, and the
decoder interface a recorded look reads H.264 through.

Pure types. Imports nothing from `agent/`, `livebench.findings` or `livebench.sessions`
(`sessions.py` imports this module: a cycle otherwise).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import Final, Literal, Protocol
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, field_validator

from solus_api.connectors.contracts import FrozenModel
from solus_api.livebench.media_units import AccessUnit

# --- one look (1.2) ---
#: stills a look sends, and a finding keeps (decision 38, 7.3)
LOOK_STILLS_MAX: Final = 3
#: = cameraSource.CAMERA_WIDTH and P6's IMAGE_OUT_WIDTH
LOOK_STILL_MAX_WIDTH: Final = 640
LOOK_STILL_MAX_HEIGHT: Final = 360
#: one still after the server's re-encode (JPEG q75)
LOOK_STILL_MAX_BYTES: Final = 160 * 1024
#: the images of one look together
LOOK_BYTES_MAX: Final = 480 * 1024
LOOK_JPEG_QUALITY: Final = 75
#: the stills: the moment, 1 s before, 1 s after
LOOK_MOMENT_SPREAD_MS: Final = 1000
LOOK_QUESTION_MAX_CHARS: Final = 300
#: labels P1..P8 (the camera is P1)
LOOK_OFFERED_PARTS_MAX: Final = 8
#: a part name inside the block, one line, redacted
LOOK_NAME_MAX_CHARS: Final = 80
LOOK_NUMBERS_MAX_CHANNELS: Final = 64
#: the numbers' JSON inside the block
LOOK_NUMBERS_MAX_BYTES: Final = 4096
#: a sample counts when at most 2 s older than the moment
LOOK_NUMBERS_WINDOW_MS: Final = 2000
#: 30 degree sectors of a lidar snapshot
LOOK_SCAN_SECTORS: Final = 12
#: = prompt.DATA_CAP
LOOK_BLOCK_MAX_CHARS: Final = 8000
#: = vision_extract.EXTRACT_MAX_TOKENS (900 truncated reads)
LOOK_MAX_TOKENS: Final = 1500
#: a longer answer is not read at all
LOOK_ANSWER_MAX_BYTES: Final = 4096
LOOK_SEES_MAX_CHARS: Final = 400
LOOK_WHAT_MAX_CHARS: Final = 200
#: asyncio.wait_for around the call (the adapter's own is 120 s); scheduled AND watch looks
LOOK_TIMEOUT_SCHEDULED_S: Final = 20.0
LOOK_TIMEOUT_TOOL_S: Final = 30.0
#: the bench.look descriptor's timeout_seconds
LOOK_TOOL_TIMEOUT_S: Final = 45.0
# --- guards (1.8) ---
#: at most one look a camera session every 5 s; early triggers merge
LOOK_SPACING_S: Final = 5.0
#: looks of every kind charged to one live session, or to one (run, person)
LOOK_SESSION_CAP: Final = 40
#: looks billed to one person, any session, a rolling hour
LOOK_HOURLY_PER_USER: Final = 120
#: looks billed to one team's members, a rolling hour
LOOK_HOURLY_PER_TEAM: Final = 600
LOOK_CADENCE_DEFAULT_S: Final = 5
LOOK_CADENCE_MIN_S: Final = 5
#: 0 is off
LOOK_CADENCE_MAX_S: Final = 60
#: a 429 pauses scheduled looks for its retry_after, in 5..60
LOOK_PAUSE_MIN_S: Final = 5
LOOK_PAUSE_MAX_S: Final = 60
#: a 402 pauses scheduled looks of that session for 5 minutes
LOOK_BUDGET_PAUSE_S: Final = 300
#: failures or timeouts in a row
LOOK_BREAKER_FAILURES: Final = 3
LOOK_BREAKER_OFF_S: Final = 60
#: scheduler records a process holds (one a live camera session)
LOOK_RECORDS_MAX: Final = 64
#: finding ids a record remembers as heard
LOOK_SEEN_MAX: Final = 1024
# --- watch (1.8) ---
WATCH_SECONDS_MAX: Final = 60
WATCH_STILL_HZ: Final = 2
WATCH_STILLS_PER_LOOK: Final = 10
WATCH_LOOKS_MAX: Final = 12
WATCH_STILL_MAX_WIDTH: Final = 320
WATCH_STILL_MAX_HEIGHT: Final = 180
WATCH_STILL_MAX_BYTES: Final = 40 * 1024
WATCH_SEES_KEPT: Final = 12
# --- the still request (1.6) ---
#: media_units.MEDIA_UNIT_VERSION is 1
STILL_FRAME_VERSION: Final = 2
#: version 1, index 1, request id 16, capture_us 8
STILL_HEADER_BYTES: Final = 26
#: one still as the app sends it, header excluded
STILL_WIRE_MAX_BYTES: Final = 256 * 1024
#: a request is open this long; then the look goes on with what came
STILL_ANSWER_S: Final = 2.0
#: a still captured longer ago than this is refused
STILL_MAX_AGE_S: Final = 5.0
#: requests the server sends one socket a second, at most
STILL_REQUESTS_PER_S: Final = 2
#: late or unasked stills a socket may send; one more closes it 4429
STILL_DROPS_MAX: Final = 8
#: stills the app keeps (decision 38, 7.1)
STILL_RING_SIZE: Final = 3
STILL_RING_HZ: Final = 1
# --- evidence (1.9, 1.10) ---
LOOK_NOTE_MAX_BYTES: Final = 4096
#: stills and notes of one session or one run (decision 38, 7.3)
LOOK_BUCKET_MAX_BYTES: Final = 8 * 1024 * 1024

# --- words (1.3) ---
LookTrigger = Literal["finding", "change", "cadence", "asked", "watch"]
LookOutcome = Literal[
    "looked",  # the model answered; nothing raised
    "raised",  # the model answered with a valid concern; one warning raised or bumped
    "unreadable",  # the model answered outside the schema; nothing raised, never retried
    "no_picture",  # no still came (the app closed, the camera stopped, nothing in the window)
    "not_found",  # the session, run, camera or finding is unknown or hidden from the asker
    "owner_only",  # a live camera asked for by someone whose app does not hold it
    "not_live",  # a session that is not a live local_media session
    "unavailable",  # this API has no live cameras (not a local, non-production API)
    "h264_unavailable",  # a recording's H.264 video and no decoder on this API
    "pixels_refused",  # the turn's scope planner refused pixels (as render_view)
    "turn_budget",  # the turn's model calls are spent (take_model_call False); nothing sent
    "cap_reached",
    "hourly",
    "team_hourly",
    "spacing",
    "in_flight",
    "turn",
    "budget",  # a 402: trial cap, trial ended, no credits
    "rate_limited",  # a 429 (frequency or refusal cap)
    "breaker",  # the provider's breaker or this session's is open
    "timed_out",
    "failed",
]
LookNote = Literal["cap_reached", "budget", "rate_limited", "breaker", "turn", "no_picture"]
#: "breaker": the provider's breaker answered, or three of the watch's looks in a row ended
#: timed_out or failed
WatchEnd = Literal["time", "cap", "camera_stopped", "session_ended", "budget", "breaker"]
LOOK_RULE_ID: Final = "sol_look"
#: names no part (1.9)
LOOK_HEADLINE: Final = "SOL's look found something to check"
#: the tool's `note`, fixed, one line each
LOOK_WORDS: Final[Mapping[LookOutcome, str]] = MappingProxyType(
    {
        "looked": "SOL looked.",
        "raised": "SOL looked and raised one warning for a person to check.",
        "unreadable": "SOL could not read what the vision model answered. Nothing was raised.",
        "no_picture": "No picture came from that camera. Is it on the bench and is the app open?",
        "not_found": "That is not something you can look at here.",
        "owner_only": (
            "Only the person whose app holds this camera can show it to SOL. "
            "Look at a recording of it instead."
        ),
        "not_live": "That session has no live camera.",
        "unavailable": "Live cameras are reached only on this computer's own Solus.",
        "h264_unavailable": (
            "This recording's video is H.264, which Solus cannot read on the server yet. "
            "SOL can look at it live, or at stills kept with a finding."
        ),
        "pixels_refused": (
            "SOL answers this from the bench's numbers and connections, not from pictures."
        ),
        "turn_budget": "SOL has no model calls left in this answer to look with.",
        "cap_reached": "This session has used its 40 looks.",
        "hourly": "You have used your 120 looks this hour.",
        "team_hourly": "Your team has used its looks for this hour.",
        "spacing": "SOL looked less than 5 seconds ago. Ask again in a moment.",
        "in_flight": "SOL is already looking at this camera.",
        "turn": "SOL waits while it answers you.",
        "budget": "SOL could not look: your credits or your trial limit stop it.",
        "rate_limited": "SOL is making too many model calls this minute. Ask again in a moment.",
        "breaker": "The vision model is failing. SOL stopped looking for a minute.",
        "timed_out": "The vision model took too long. Nothing was raised.",
        "failed": "The look failed. Nothing was raised.",
    }
)

#: a live camera session's id, or (run id, asker) for a recording (1.8)
GuardKey = UUID | tuple[UUID, UUID]


# --- the answer (1.5) ---
class LookConcern(FrozenModel):
    """What a person should check, on one offered part (a label of the block, never an id)."""

    part: str = Field(pattern=r"^P[1-8]$")
    what: str = Field(min_length=1, max_length=LOOK_WHAT_MAX_CHARS)


class LookAnswer(FrozenModel):
    """The one closed shape a vision model's answer is read into; anything else is unreadable."""

    sees: str = Field(min_length=1, max_length=LOOK_SEES_MAX_CHARS)
    concern: LookConcern | None


# --- the look (1.4) ---
@dataclass(frozen=True, slots=True)
class LookStill:
    """One still already made fit for a look (1.7)."""

    at_us: int
    jpeg: bytes
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class OfferedPart:
    """A part offered to the model by label only: `label` "P1".."P8"; `name` one line, at most
    80 characters, redacted."""

    label: str
    part_id: UUID
    name: str


@dataclass(frozen=True, slots=True)
class ScanNumbers:
    """A lidar snapshot as numbers: the closest return and its bearing, and the closest return
    in each of `LOOK_SCAN_SECTORS` sectors."""

    closest_m: float | None
    bearing_deg: float | None
    sectors_m: tuple[float | None, ...]


@dataclass(frozen=True, slots=True)
class LookRequest:
    """One look. `bucket`: the camera's live session id, or the run id (the evidence's bucket).
    `recording_run`: live only, the run the camera session records at the moment, else None.
    `camera` is always label "P1" and `offered` holds it first. `numbers`: label -> signal ->
    (value, unit, age_ms). `scan` None: "no scan" is said in the block. `root_id`: the
    evidence's robot_id (the camera's root). `scan_device`: the device whose scan a recorded
    look used, else None; kept in the stored note only (who may read the note)."""

    project_id: UUID
    team_id: UUID
    billed_user: UUID
    bucket: UUID
    recorded: bool
    recording_run: UUID | None
    camera: OfferedPart
    offered: tuple[OfferedPart, ...]
    moment: datetime
    stills: tuple[LookStill, ...]
    numbers: Mapping[str, Mapping[str, tuple[float, str, int]]]
    scan: ScanNumbers | None
    question: str | None
    trigger: LookTrigger
    root_id: UUID
    watch: bool = False
    scan_device: str | None = None  # a recorded look: the device whose scan it used (server-only)


@dataclass(frozen=True, slots=True)
class LookResult:
    """What one look came to. `called`: the call was sent, or may have been (a timed-out or
    failed call counts: 1.4's rule). `retry_after_s`: from a 429. `finding_id`: the finding the
    look's concern raised, set by the scheduler on what it answers the tool; None otherwise."""

    outcome: LookOutcome
    sees: str | None
    concern: LookConcern | None
    stills: int
    called: bool
    retry_after_s: int | None = None
    finding_id: UUID | None = None


# --- the routes (1.11) and the session wire (1.12) ---
def _lt_cadence(value: int) -> int:
    if value != 0 and not LOOK_CADENCE_MIN_S <= value <= LOOK_CADENCE_MAX_S:
        raise ValueError(f"cadence_s is 0 or {LOOK_CADENCE_MIN_S}..{LOOK_CADENCE_MAX_S}")
    return value


class LookSettingsIn(BaseModel):
    """`PUT .../bench/sessions/{session_id}/looks`: how often SOL looks while a test runs, in
    seconds; 0 is off."""

    model_config = ConfigDict(extra="forbid")

    cadence_s: StrictInt

    @field_validator("cadence_s")
    @classmethod
    def _in_range(cls, value: int) -> int:
        return _lt_cadence(value)


class LookStillOut(FrozenModel):
    """One still a look kept, as the look's note lists it."""

    artifact_id: UUID
    at: AwareDatetime
    width: int = Field(ge=1, le=LOOK_STILL_MAX_WIDTH)
    height: int = Field(ge=1, le=LOOK_STILL_MAX_HEIGHT)


class LookNoteOut(FrozenModel):
    """What a look saw: `GET .../bench/looks/{finding_id}`, under the camera's visibility."""

    finding_id: UUID
    look_id: UUID
    camera_id: UUID
    trigger: LookTrigger
    at: AwareDatetime
    sees: str = Field(max_length=LOOK_SEES_MAX_CHARS)
    what: str | None = Field(default=None, max_length=LOOK_WHAT_MAX_CHARS)
    stills: list[LookStillOut] = Field(default_factory=list, max_length=LOOK_STILLS_MAX)


class SessionLooksOut(FrozenModel):
    """SOL's looks at a live camera session, on `BenchSessionOut.looks` (its owner only).
    `in_flight`: the camera part a look reads now; `watching`: the camera part a watch reads.
    `watching_until`: when the watch stops gathering stills and STARTING looks; a look due at that
    moment still starts, and its answer may come up to 22 s later (it is not when the watch's last
    answer arrives)."""

    used: int = Field(ge=0, le=LOOK_SESSION_CAP)
    cap: int
    cadence_s: int
    test_running: bool
    in_flight: UUID | None = None
    watching: UUID | None = None
    watching_until: AwareDatetime | None = None
    last_at: AwareDatetime | None = None
    note: LookNote | None = None

    @field_validator("cadence_s")
    @classmethod
    def _in_range(cls, value: int) -> int:
        return _lt_cadence(value)


# --- the decoder interface (1.19) ---
#: = LOOK_STILLS_MAX: the cap per request (decision 38, 7.4)
DECODE_MAX_STILLS: Final = 3
#: 20 s at 30 fps; a longer stretch from its key unit is "too_long"
DECODE_MAX_UNITS: Final = 600
DECODE_MAX_INPUT_BYTES: Final = 4 * 1024 * 1024
#: from the first wanted time to the last
DECODE_MAX_SPAN_MS: Final = 10_000
DECODE_WALL_S: Final = 15.0
DECODE_CPU_S: Final = 10
DECODE_ADDRESS_BYTES: Final = 1024**3
#: RLIMIT_FSIZE
DECODE_FILE_BYTES: Final = 2 * 1024 * 1024
DECODE_OPEN_FILES: Final = 32


@dataclass(frozen=True, slots=True)
class DecodeScope:
    """Who asked, for which run and segment: the cache's key (1.20); the decoder reads none."""

    viewer_id: UUID
    run_id: UUID
    artifact_id: UUID


@dataclass(frozen=True, slots=True)
class DecodeRequest:
    """A recorded camera segment's units (Annex-B, in time order, the first a key unit) and 1..3
    sorted capture times wanted, each answered at most `max_width` x `max_height`."""

    scope: DecodeScope
    units: tuple[AccessUnit, ...]
    want_us: tuple[int, ...]
    max_width: int
    max_height: int


@dataclass(frozen=True, slots=True)
class DecodedStill:
    """One decoded, downscaled still (JPEG)."""

    at_us: int
    jpeg: bytes
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class DecodeRefusal:
    """Why no still was decoded. Words only, never bytes of the input."""

    reason: Literal["unavailable", "too_long", "timed_out", "failed", "refused_output"]


DecodeAnswer = tuple[DecodedStill, ...] | DecodeRefusal


class StillDecoder(Protocol):
    """The one narrow way a recorded look turns video into stills."""

    async def decode(self, request: DecodeRequest) -> DecodeAnswer:
        """At most `DECODE_MAX_STILLS` stills, or the refusal; never raises."""
        ...


class _NoDecoder:
    """The decoder of an API that names no decoder binary: every request is unavailable."""

    async def decode(self, request: DecodeRequest) -> DecodeAnswer:
        return DecodeRefusal("unavailable")


NO_DECODER: Final[StillDecoder] = _NoDecoder()
