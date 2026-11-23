"""Strict portable recording format. Imported origins are claims, never live proof."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    model_validator,
)

from solus_api.graph.packet import TelemetryPacket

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


class RevisionSnapshot(StrictModel):
    entity_id: UUID
    kind: Text
    name: Text
    source_id: UUID | None = None
    revision: Text | None = None
    # JSON serialized CONFIG/graph data, individually bounded and inert.
    data: Annotated[str, Field(max_length=65536)] | None = None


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
    schema_version: Literal[1] = 1
    robot_id: UUID
    started_at: AwareDatetime
    packets: list[TelemetryPacket] = Field(default_factory=list, max_length=MAX_PACKETS)
    sensors: list[SensorReference] = Field(default_factory=list, max_length=10000)
    parts: list[PartEvidence] = Field(default_factory=list, max_length=256)
    snapshots: list[RevisionSnapshot] = Field(default_factory=list, max_length=256)
    # Optional, so every manifest recorded before findings existed still loads.
    findings: list[RunFinding] = Field(default_factory=list, max_length=MAX_RUN_FINDINGS)
    # Optional: only a simulated run carries it.
    sim: SimRunInfo | None = None
    # Optional: only a run a hardware routine moved the robot for carries it.
    routine: RoutineRecord | None = None

    @model_validator(mode="after")
    def unique_parts(self) -> Self:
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


def parse_manifest(data: bytes) -> RunManifest:
    if len(data) > MAX_BYTES:
        raise ValueError("run exceeds 8 MiB")
    return RunManifest.model_validate_json(data)


def encode_manifest(manifest: RunManifest) -> bytes:
    data = manifest.model_dump_json().encode()
    if len(data) > MAX_BYTES:
        raise ValueError("run exceeds 8 MiB")
    return data


class RunSummary(StrictModel):
    id: UUID
    robot_id: UUID
    session_id: UUID | None = None
    name: Annotated[str, Field(min_length=1, max_length=120)]
    origin: Literal["live", "recorded", "synthetic", "sim"]
    status: Literal["running", "completed", "truncated", "interrupted"]
    started_at: datetime
    ended_at: datetime | None = None
    packet_count: int = Field(default=0, ge=0)
    drop_count: int = Field(default=0, ge=0)
    artifact_id: UUID | None = None
