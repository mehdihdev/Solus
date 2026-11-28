"""Strict portable recording format. Imported origins are claims, never live proof."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    SerializerFunctionWrapHandler,
    ValidationInfo,
    field_validator,
    model_serializer,
    model_validator,
)

from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.runs.recording_types import (
    MAX_FINDING_CAUSES,
    MAX_OCCURRENCES,
    MAX_OVERVIEW_ROWS,
    MAX_RECORDING_DEVICES,
    MAX_REVISIONS,
    MAX_SAMPLE_CELL_MS,
    MAX_SEGMENTS,
    FindingOccurrence,
    OverviewRow,
    RecordingSegment,
    RunCause,
    RunRevision,
    SensorSegment,
)
from solus_api.livebench.runs.run_clock_types import MAX_RUN_CLOCKS, RunClock

MAX_BYTES = 8 * 1024 * 1024
MAX_PACKETS = 10000
Text = Annotated[str, Field(min_length=1, max_length=512)]
Signal = Annotated[str, Field(min_length=1, max_length=128)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class PartEvidence(StrictModel):
    entity_id: UUID
    name: Text
    device_id: Text
    current_signal: Signal | None = None
    position_signal: Signal | None = None
    command_signal: Signal | None = None
    stall_current_a: Annotated[FiniteFloat, Field(gt=0)] | None = None
    position_min: FiniteFloat | None = None
    position_max: FiniteFloat | None = None
    position_unit: Annotated[str, Field(max_length=32)] | None = None
    code_site: Text | None = None
    cad_revision: Text | None = None


class SensorReference(StrictModel):
    artifact_id: UUID
    timestamp: AwareDatetime
    kind: Literal["camera", "lidar"]
    device_id: Text
    #: reserved for camera and lidar segments (P5, P6); no P4 code writes it
    segment: SensorSegment | None = None


class RevisionSnapshot(StrictModel):
    entity_id: UUID
    kind: Text
    name: Text
    source_id: UUID | None = None
    revision: Text | None = None
    # JSON serialized CONFIG/graph data, individually bounded and inert.
    data: Annotated[str, Field(max_length=65536)] | None = None
    #: the entity's payload digest at Record (SOLUSDEV-330 P4)
    digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None


#: The graph findings one run's manifest carries at most (SOLUSDEV-321 P2-T7).
MAX_RUN_FINDINGS = 64


class RunFinding(StrictModel):
    """A graph finding the run's bench session raised while it ran (`runs/capture.py`): its id,
    and what compare matches it on across runs — `rule_id` and the sorted `subjects`, since a
    finding's id is per bench session — with how often and when it showed."""

    finding_id: UUID
    rule_id: Annotated[str, Field(min_length=1, max_length=128)]
    subjects: Annotated[list[UUID], Field(max_length=64), AfterValidator(sorted)]
    severity: Literal["info", "warning", "critical"]
    count: int = Field(ge=1, le=10**9)
    first_seen: AwareDatetime
    last_seen: AwareDatetime
    #: SOLUSDEV-330 P4: cut to 512 by the capture (a finding's own headline may be longer)
    headline: Text | None = None
    occurrences: list[FindingOccurrence] = Field(default_factory=list, max_length=MAX_OCCURRENCES)
    causes: list[RunCause] = Field(default_factory=list, max_length=MAX_FINDING_CAUSES)


class SimRunInfo(StrictModel):
    """What a simulated run (`origin="sim"`, SOLUSDEV-322 P5-T4) was run with: the provider,
    its family and version when the companion said, the graph model's asset hash, the world or
    stage it ran in (root-relative, never an absolute path) and the routine as requested."""

    provider: Text
    family: Text | None = None
    version: Text | None = None
    model_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None
    scene_ref: Text | None = None
    routine: Annotated[dict[str, Any], Field(max_length=64)] = Field(default_factory=dict)


SubjectSource = Literal["live", "sim_session", "recording"]
MAX_RUN_SESSIONS = 4


class RunSubject(StrictModel):
    """What a run is of (SOLUSDEV-330 P1): a robot, one lone part, some parts, or a recording.
    `root_id` is the robot, or the part itself for `part`; a run of parts of several roots has
    none. `part_ids` are the recorded parts: exactly `[root_id]` for `part`, never empty for
    `parts`, and empty on the derived summary subject of a run stored before P1 (not stated)."""

    kind: Literal["robot", "part", "parts", "recording"]
    root_id: UUID | None = None
    part_ids: Annotated[list[UUID], Field(max_length=256), AfterValidator(sorted)] = Field(
        default_factory=list
    )
    source: SubjectSource = "live"

    @model_validator(mode="after")
    def _parts_as_the_kind_states(self) -> Self:
        if self.kind == "part" and (self.root_id is None or self.part_ids != [self.root_id]):
            raise ValueError("a part subject names its part as its root and its only part")
        if self.kind == "parts" and not self.part_ids:
            raise ValueError("a parts subject names at least one part")
        return self


def _field(value: Any, name: str) -> Any:
    """`name` of a subject or a part given as a dict (stored JSON) or as a model (assignment)."""
    return value.get(name) if isinstance(value, Mapping) else getattr(value, name, None)


def _as_uuid(value: Any) -> UUID | None:
    """`value` as an id. None for no value, and for one that is not an id: the field's own
    validation says so."""
    if isinstance(value, UUID):
        return value
    try:
        return UUID(value) if isinstance(value, str) else None
    except ValueError:
        return None


_ONE_ROBOT = "robot_id is the root of a robot subject, and null for any other kind"


def _one_robot(data: dict[str, Any], assigned: str | None) -> dict[str, Any]:
    """`robot_id` and a stated subject say one thing: `robot_id` is the root of a robot subject
    and null for every other kind. A robot subject fills an absent `robot_id`; anything else
    that disagrees is refused. On an assignment (`assigned` names the field) the assigned one
    wins and the other follows: a new `robot_id` moves a robot subject's root, a new subject
    sets `robot_id`; a robot run's `robot_id` is never unset. Returns a new dict when something
    follows."""
    subject, robot_id = data["subject"], data.get("robot_id")
    robot_kind = _field(subject, "kind") == "robot"
    root = _as_uuid(_field(subject, "root_id")) if robot_kind else None
    if assigned == "subject":
        return {**data, "robot_id": root}
    moved = assigned == "robot_id" and robot_kind and robot_id is not None
    if moved and isinstance(subject, RunSubject):
        return {**data, "subject": subject.model_copy(update={"root_id": _as_uuid(robot_id)})}
    if assigned is None and robot_id is None and robot_kind:
        return {**data, "robot_id": root}
    if _as_uuid(robot_id) != root:
        raise ValueError(_ONE_ROBOT)
    return data


def _with_subject(
    data: Any, assigned: str | None, source: SubjectSource, part_ids: list[Any]
) -> Any:
    """The `mode="before"` step both run models share, so a run stored before P1 loads: with no
    `subject`, its `robot_id` gives the derived robot subject (`source` and `part_ids` are what
    the model already holds); a stated subject is held to `_one_robot`. Input that is not a dict
    passes through. `validate_assignment` runs this again on every assignment, with the new
    value in `data` and its field's name in `assigned`: a run that already states both is
    returned as it is. A refusal here comes before anything is set. Never touches `data`."""
    if not isinstance(data, dict):
        return data
    if data.get("subject") is not None:
        return _one_robot(data, assigned)
    if assigned == "subject":
        raise ValueError("a run's subject cannot be unset")
    if data.get("robot_id") is None:
        raise ValueError("a run names its subject, or the robot of a run stored before P1")
    derived = {
        "kind": "robot",
        "root_id": data["robot_id"],
        "part_ids": part_ids,
        "source": source,
    }
    return {**data, "subject": derived}


def _robot_matches(robot_id: UUID | None, subject: RunSubject | None) -> None:
    """The typed check behind `_one_robot`, on the validated values."""
    if subject is None:
        raise ValueError("a run names its subject")
    if robot_id != (subject.root_id if subject.kind == "robot" else None):
        raise ValueError(_ONE_ROBOT)


class RecordedPacket(TelemetryPacket):
    """A packet as a run keeps it (SOLUSDEV-330 P3): `timestamp` on its session's time axis;
    `producer_at` the producer's own timestamp as sent, set only when the session placed the
    packet. Manifest-only: the packet contract (`graph/packet.py`, telemetry-packet.md) is
    untouched. A packet with no `producer_at` dumps without the key, exactly as before P3."""

    producer_at: AwareDatetime | None = None

    @model_serializer(mode="wrap")
    def _without_null_producer_at(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        dumped: dict[str, Any] = handler(self)
        if self.producer_at is not None:
            return dumped
        return {key: value for key, value in dumped.items() if key != "producer_at"}


def _recorded(packet: Any) -> Any:
    """A telemetry packet that is not a recorded one, as a recorded one with no `producer_at`
    (its values already validated); anything else as it is."""
    if not isinstance(packet, TelemetryPacket) or isinstance(packet, RecordedPacket):
        return packet
    return RecordedPacket.model_construct(_fields_set=set(packet.model_fields_set), **dict(packet))


def _lifted(packets: Any) -> Any:
    """`packets` with each plain telemetry packet (the simulator's runs, the twin's run) lifted
    into a recorded one: Pydantic refuses a parent-class instance for a subclass field. A new
    list; never touches `packets`. Anything but a list passes through."""
    if not isinstance(packets, list):
        return packets
    return [_recorded(packet) for packet in packets]


class RoutineRecord(StrictModel):
    """The hardware routine a Run filed under (SOLUSDEV-326 P8): what was approved, by whom, and
    how it ended. Optional on the manifest, so every older manifest still loads."""

    kind: Literal["jog", "sweep", "joint_trajectory"]
    args: Annotated[dict[str, Any], Field(max_length=64)]
    bounds: Annotated[dict[str, Any], Field(max_length=8)]
    torque_limit_fraction: Annotated[FiniteFloat, Field(gt=0, le=1)]
    approver_id: UUID
    confirmation_id: Annotated[str, Field(min_length=1, max_length=128)]
    from_sim_run: UUID | None = None
    end_reason: Annotated[str, Field(min_length=1, max_length=64)] | None = None


class RunManifest(StrictModel):
    #: writes 3 (SOLUSDEV-330 P4: the recording's keys after `clocks`); versions 1 and 2 still
    #: load (P3: `clocks`, `producer_at`)
    schema_version: Literal[1, 2, 3] = 3
    #: set only when `subject.kind == "robot"` (SOLUSDEV-330 P1)
    robot_id: UUID | None = None
    #: never None after validation: a manifest stored before P1 derives it from `robot_id`
    subject: RunSubject | None = None
    started_at: AwareDatetime
    packets: list[RecordedPacket] = Field(default_factory=list, max_length=MAX_PACKETS)
    sensors: list[SensorReference] = Field(default_factory=list, max_length=10000)
    parts: list[PartEvidence] = Field(default_factory=list, max_length=256)
    snapshots: list[RevisionSnapshot] = Field(default_factory=list, max_length=256)
    # Optional, so every manifest recorded before findings existed still loads.
    findings: list[RunFinding] = Field(default_factory=list, max_length=MAX_RUN_FINDINGS)
    # Optional: only a simulated run carries it.
    sim: SimRunInfo | None = None
    #: each recorded device's clock over the run (SOLUSDEV-330 P3); empty before version 2
    clocks: list[RunClock] = Field(default_factory=list, max_length=MAX_RUN_CLOCKS)
    #: every device id the run took a packet of, first seen first; empty before version 3
    #: (`manifest_devices` derives them)
    devices: list[Text] = Field(default_factory=list, max_length=MAX_RECORDING_DEVICES)
    #: 0: no overview
    overview_bucket_ms: int = Field(default=0, ge=0)
    overview: list[OverviewRow] = Field(default_factory=list, max_length=MAX_OVERVIEW_ROWS)
    #: the sample's cell (`packets`); 0: every packet kept
    sample_cell_ms: int = Field(default=0, ge=0, le=MAX_SAMPLE_CELL_MS)
    segments: list[RecordingSegment] = Field(default_factory=list, max_length=MAX_SEGMENTS)
    revisions: list[RunRevision] = Field(default_factory=list, max_length=MAX_REVISIONS)
    # Optional: only a run a hardware routine moved the robot for carries it.
    routine: RoutineRecord | None = None

    if TYPE_CHECKING:
        # The constructor as a type checker sees it: `packets` takes any telemetry packets,
        # since `_lift_packets` lifts them; every other field as declared above.
        def __init__(
            self,
            *,
            schema_version: Literal[1, 2, 3] = ...,
            robot_id: UUID | None = ...,
            subject: RunSubject | None = ...,
            started_at: datetime,
            packets: Sequence[TelemetryPacket] = ...,
            sensors: list[SensorReference] = ...,
            parts: list[PartEvidence] = ...,
            snapshots: list[RevisionSnapshot] = ...,
            findings: list[RunFinding] = ...,
            sim: SimRunInfo | None = ...,
            clocks: list[RunClock] = ...,
            devices: list[str] = ...,
            overview_bucket_ms: int = ...,
            overview: list[OverviewRow] = ...,
            sample_cell_ms: int = ...,
            segments: list[RecordingSegment] = ...,
            revisions: list[RunRevision] = ...,
            routine: RoutineRecord | None = ...,
        ) -> None: ...

    @field_validator("packets", mode="before")
    @classmethod
    def _lift_packets(cls, packets: Any) -> Any:
        """Plain telemetry packets given in `packets` become recorded ones (`_lifted`). A field
        step, not a model one: on an assignment Pydantic 2.13 validates the assigned value, not
        what a model `before` step returns."""
        return _lifted(packets)

    @model_validator(mode="before")
    @classmethod
    def _derive_subject(cls, data: Any, info: ValidationInfo) -> Any:
        """A manifest stored before P1 is of its robot, and its recorded parts are its `parts`."""
        parts = _field(data, "parts")
        part_ids = [_field(part, "entity_id") for part in parts] if isinstance(parts, list) else []
        source: SubjectSource = "sim_session" if _field(data, "sim") else "live"
        return _with_subject(data, info.field_name, source, part_ids)

    @model_validator(mode="after")
    def unique_parts(self) -> Self:
        _robot_matches(self.robot_id, self.subject)
        if len({part.entity_id for part in self.parts}) != len(self.parts):
            raise ValueError("duplicate part identity")
        if len({part.device_id for part in self.parts}) != len(self.parts):
            raise ValueError("ambiguous part device identity")
        signals: set[tuple[str, str]] = set()
        for packet in self.packets:
            signals.update((packet.device_id, name) for name in packet.values)
            if len(signals) > 4096:
                raise ValueError("at most 4096 distinct device signals per run")
        return self


def manifest_devices(manifest: RunManifest) -> list[str]:
    """The devices a run took a packet of: its `devices` when set (version 3), else its
    packets' and then its sensors' device ids, first seen first (versions 1 and 2)."""
    if manifest.devices:
        return list(manifest.devices)
    seen = [packet.device_id for packet in manifest.packets]
    seen.extend(sensor.device_id for sensor in manifest.sensors)
    return list(dict.fromkeys(seen))


def parse_manifest(data: bytes) -> RunManifest:
    if len(data) > MAX_BYTES:
        raise ValueError("run exceeds 8 MiB")
    return RunManifest.model_validate_json(data)


def encode_manifest(manifest: RunManifest) -> bytes:
    data = manifest.model_dump_json().encode()
    if len(data) > MAX_BYTES:
        raise ValueError("run exceeds 8 MiB")
    return data


_SOURCE_OF_ORIGIN: dict[str, SubjectSource] = {"sim": "sim_session", "recorded": "recording"}


_FIRST_SESSION = "session_id is the first of session_ids"


def _with_sessions(data: Any, assigned: str | None) -> Any:
    """`session_ids` absent: `[session_id]` when that is set, else none. Present: `session_id`
    is the first of them, filled when absent and refused when it is another. On an assignment
    (`assigned` names the field) a new `session_ids` moves `session_id` with it. Input that is
    not a dict passes through. Never touches `data`."""
    if not isinstance(data, dict):
        return data
    session_id, session_ids = data.get("session_id"), data.get("session_ids")
    if session_ids is None:
        return {**data, "session_ids": [session_id] if session_id is not None else []}
    first = _as_uuid(session_ids[0]) if isinstance(session_ids, list) and session_ids else None
    if assigned == "session_ids" or (session_id is None and assigned != "session_id"):
        return {**data, "session_id": first}
    if _as_uuid(session_id) != first:
        raise ValueError(_FIRST_SESSION)
    return data


class RunSummary(StrictModel):
    id: UUID
    #: set only when `subject.kind == "robot"` (SOLUSDEV-330 P1)
    robot_id: UUID | None = None
    #: never None after validation: a summary stored before P1 derives it from `robot_id`
    subject: RunSubject | None = None
    #: the sessions the run records, at most four; `session_id` stays, the first of them
    session_ids: Annotated[list[UUID], Field(max_length=MAX_RUN_SESSIONS)] = Field(
        default_factory=list
    )
    session_id: UUID | None = None
    name: Annotated[str, Field(min_length=1, max_length=120)]
    origin: Literal["live", "recorded", "synthetic", "sim"]
    status: Literal["running", "completed", "truncated", "interrupted"]
    started_at: datetime
    ended_at: datetime | None = None
    packet_count: int = Field(default=0, ge=0)
    drop_count: int = Field(default=0, ge=0)
    #: the packets the capture took, counted from SOLUSDEV-330 P4; None before
    recorded_count: int | None = Field(default=None, ge=0)
    artifact_id: UUID | None = None

    @model_validator(mode="before")
    @classmethod
    def _derive_subject(cls, data: Any, info: ValidationInfo) -> Any:
        """A summary stored before P1 is of its robot; its `origin` says where it came from."""
        source = _SOURCE_OF_ORIGIN.get(str(_field(data, "origin")), "live")
        stated = _with_subject(data, info.field_name, source, [])
        return _with_sessions(stated, info.field_name)

    @model_validator(mode="after")
    def _one_subject_and_first_session(self) -> Self:
        """The typed checks behind the `before` step, on the validated values."""
        _robot_matches(self.robot_id, self.subject)
        if self.session_id != (self.session_ids[0] if self.session_ids else None):
            raise ValueError(_FIRST_SESSION)
        return self
