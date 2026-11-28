"""SOLUSDEV-330 P1: what a bench session is of (its subject), and the frozen shapes the session
and recording services share. Imports nothing from `sessions.py` at run time, so `sessions.py`
can import this module without a cycle (docs/api/bench-sessions.md sections 3 and 7)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from solus_api.livebench.session_stream_types import MAX_SESSION_STREAMS

if TYPE_CHECKING:
    from solus_api.graph.live import LiveHub
    from solus_api.livebench.local_media import LocalMediaRegistry
    from solus_api.livebench.looks.look_scheduler import LookScheduler
    from solus_api.livebench.recordings.import_jobs import RecordingImports
    from solus_api.livebench.runs.capture import RunCaptureManager
    from solus_api.livebench.sessions import BenchSessionOut, SessionManager
    from solus_api.models import User
    from solus_api.storage.artifact_store import ArtifactStore

StartedVia = Literal["bench", "sol", "hardware", "sim", "api"]
SubjectKind = Literal["robot", "parts", "part", "recording", "scene", "device"]
ModelCallKind = Literal["notice", "look", "watch", "narrator", "summary"]
RestartPolicy = Literal["allow", "refuse", "approved"]
MAX_SUBJECT_PARTS: Final = 64
WINDOW_SECONDS_MAX: Final = 60.0


class SubjectRecording(BaseModel):
    """The recording a `recording` subject replays; `run_id` once it is a stored run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    run_id: UUID | None = None


class BenchSubject(BaseModel):
    """What a session is of. `root_id`: the robot, the part itself for kind `part`, else None.
    `part_ids`: the picked subset; empty means everything that resolves."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: SubjectKind
    root_id: UUID | None = None
    name: str = Field(min_length=1, max_length=160)
    part_ids: list[UUID] = Field(default_factory=list, max_length=MAX_SUBJECT_PARTS)
    recording: SubjectRecording | None = None


class SessionRecording(BaseModel):
    """The run a session is being recorded into, as one viewer sees it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: UUID
    started_at: AwareDatetime


class PartsRealConfig(BaseModel):
    """Real-mode config of the `parts` provider: the picked parts, no duplicates."""

    model_config = ConfigDict(extra="forbid")

    provider: Literal["parts"]
    part_ids: list[UUID] = Field(min_length=1, max_length=MAX_SUBJECT_PARTS)
    window_seconds: float = Field(default=1.0, gt=0, le=WINDOW_SECONDS_MAX)

    @field_validator("part_ids")
    @classmethod
    def _no_duplicate_parts(cls, value: list[UUID]) -> list[UUID]:
        if len(set(value)) != len(value):
            raise ValueError("part_ids must not repeat a part")
        return value


class LocalMediaRealConfig(BaseModel):
    """Real-mode config of the `local_media` provider (P5): the camera parts whose video and
    measures this computer streams, one to `MAX_SESSION_STREAMS`, no duplicates."""

    model_config = ConfigDict(extra="forbid")

    provider: Literal["local_media"]
    part_ids: list[UUID] = Field(min_length=1, max_length=MAX_SESSION_STREAMS)

    @field_validator("part_ids")
    @classmethod
    def _no_duplicate_cameras(cls, value: list[UUID]) -> list[UUID]:
        if len(set(value)) != len(value):
            raise ValueError("part_ids must not repeat a part")
        return value


@dataclass(frozen=True)
class BenchDeps:
    """What the session and recording services need. `local` is None on a hosted API."""

    local: Any | None
    settings: Any
    manager: SessionManager
    captures: RunCaptureManager | None
    artifacts: ArtifactStore | None
    hub: LiveHub | None
    #: SOLUSDEV-330 P5: the `local_media` connections (`app.state.bench_media`); None: no cameras
    media: LocalMediaRegistry | None = None
    #: SOLUSDEV-330 P7: the app's one look scheduler (`app.state.bench_looks`); None: no looks
    looks: LookScheduler | None = None
    #: SOLUSDEV-330 P6: the recording import runner (`app.state.bench_recordings`); None: none
    recordings: RecordingImports | None = None


@dataclass(frozen=True)
class BenchActor:
    """Who starts or stops a session or a recording, in which project, and through what."""

    project_id: UUID
    team_id: UUID
    user: User
    via: StartedVia


@dataclass(frozen=True)
class StartedSession:
    """The session service's answer to a start. `attached`: an existing session of the caller
    was widened and nothing opened. `restarted`: device refs whose boards this open restarted.
    `widened`: other sessions of the caller that took some of the picked parts."""

    record: BenchSessionOut
    attached: bool = False
    restarted: tuple[str, ...] = ()
    widened: tuple[UUID, ...] = ()
