"""Capture accepted graph identity, never infer a part from a device's label.

SOLUSDEV-330 P1 (docs/api/bench-runs.md, "How a recording's subject is chosen"): a run is of a
subject — a robot, one lone part, or some parts. `subject_of_sessions` names it from the
sessions a run records; `snapshot_subject` reads it as the caller and returns a manifest whose
`subject.part_ids` are exactly its `parts`.
"""

import hashlib
import json
import math
import re
from collections.abc import Collection, Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.read_scope import IN_GRAPH, ONBOARDED_BY, current_scope
from solus_api.graph.resolver import ALIASES
from solus_api.hardware.config import EntityHardwareConfig, PartConfig, is_private_source
from solus_api.hardware.runtime import bound_refs, resolve_runtime_config
from solus_api.hardware.store import PART_KINDS, config_of, configuration_entries, robot_root
from solus_api.livebench.findings.measured_bands import MEASURED_ATTR
from solus_api.livebench.focus_scope import focus_entity_ids
from solus_api.livebench.recordings.recording_mapping import ROS2_ALIAS_TAG, resolve_channels
from solus_api.livebench.runs.models import (
    PartEvidence,
    RevisionSnapshot,
    RunFinding,
    RunManifest,
    RunSubject,
    SubjectSource,
)
from solus_api.livebench.sessions import BenchSessionOut
from solus_api.models import GraphEdge, GraphEntity, SolusEntry, Source, SourceStatus, utcnow
from solus_api.services.physical_robots import ownership_edge

_SENSITIVE = ("secret", "token", "password", "credential", "grant", "machine_id", "local_root")
_PATH = re.compile(r"(^|[\s\"'=])(?:/|~[/\\]|[A-Za-z]:[/\\]|file:)")
#: The entity attrs a run's snapshot keeps.
_SNAPSHOT_ATTRS = frozenset(
    {"specs", "code_site", "cad_revision", "microversion", "model_id", "units"}
)
#: The attrs an entity's digest skips besides `*_at` stamps (SOLUSDEV-330 P4): what a baseline,
#: an Add/Remove from graph or a session check writes without a change of the entity.
_DIGEST_SKIPS = frozenset({MEASURED_ATTR, IN_GRAPH, ONBOARDED_BY, "missing_signals"})
MAX_SNAPSHOT_PARTS = 256
NOTHING_TO_RECORD = "Nothing on these sessions has resolved to a part yet."
PART_NOT_ON_SESSIONS = "Part not found on these sessions"


def _portable(value: Any, depth: int = 0) -> Any:
    if depth > 20:
        raise ValueError("snapshot nesting exceeds limit")
    if isinstance(value, dict):
        if len(value) > 2048:
            raise ValueError("snapshot object exceeds limit")
        return {
            str(key): _portable(item, depth + 1)
            for key, item in value.items()
            if not any(word in str(key).lower() for word in _SENSITIVE)
        }
    if isinstance(value, list):
        if len(value) > 256:
            raise ValueError("snapshot array exceeds limit")
        return [_portable(item, depth + 1) for item in value]
    if isinstance(value, str):
        if len(value) > 4096:
            raise ValueError("snapshot text exceeds limit")
        return "[local path omitted]" if is_private_source(value) or _PATH.search(value) else value
    if value is None or isinstance(value, (bool, int, float)):
        return value
    raise ValueError("invalid snapshot value")


def portable_json(value: Any) -> str:
    data = json.dumps(_portable(value), allow_nan=False)
    if len(data.encode()) > 65536:
        raise ValueError("snapshot exceeds size limit")
    return data


def _text(value: Any) -> str | None:
    return (
        value
        if isinstance(value, str)
        and 0 < len(value) <= 512
        and not is_private_source(value)
        and not _PATH.search(value)
        else None
    )


def _number(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            number = float(value)
            return number if math.isfinite(number) else None
        except OverflowError:
            pass
    return None


def part_evidence(
    entity: GraphEntity, config: PartConfig | None, device_id: str | None = None
) -> PartEvidence:
    """`device_id`: the device the part was mapped by when it has no `external_ref` (its `ros2`
    alias, `_alias_devices`)."""
    attrs = entity.attrs or {}
    specs = attrs.get("specs", {})
    rating = _number(specs.get("stall_current_a")) if isinstance(specs, dict) else None
    evidence = PartEvidence(
        entity_id=entity.id,
        name=entity.name or "Unnamed part",
        device_id=entity.external_ref or device_id or str(entity.id),
        stall_current_a=rating if rating and rating > 0 else None,
        code_site=_text(attrs.get("code_site")),
        cad_revision=_text(attrs.get("cad_revision")),
    )
    if config is None:
        return evidence
    roles: dict[str, list[tuple[str, str | None]]] = {"position": [], "current": [], "command": []}
    for channel in config.telemetry:
        suffix = channel.name.rsplit(".", 1)[-1]
        role = "command" if suffix == "commanded_position" else suffix
        if role in roles:
            roles[role].append((channel.name, channel.unit))
    for role, channels in roles.items():
        if len(channels) != 1:
            continue
        name, unit = channels[0]
        setattr(evidence, f"{role}_signal", name)
        if role == "position":
            evidence.position_unit = unit
    if config.limits and evidence.position_unit:
        unit = evidence.position_unit
        evidence.position_min = _number(config.limits.values.get(f"position_min_{unit}"))
        evidence.position_max = _number(config.limits.values.get(f"position_max_{unit}"))
    return evidence


def _entity_snapshot(entity: GraphEntity) -> RevisionSnapshot:
    """One entity as a run keeps it: its revision, the portable attrs a run is read against, and
    (SOLUSDEV-330 P4) the sha256 of all its attrs before masking, without `_DIGEST_SKIPS` and
    every `*_at` stamp. Only the hash is kept."""
    attrs = entity.attrs or {}
    kept = {key: value for key, value in attrs.items() if key in _SNAPSHOT_ATTRS}
    stable = {
        key: value
        for key, value in attrs.items()
        if key not in _DIGEST_SKIPS and not key.endswith("_at")
    }
    stated = json.dumps(stable, sort_keys=True, separators=(",", ":"), default=str)
    return RevisionSnapshot(
        entity_id=entity.id,
        kind=entity.kind,
        name=entity.name or "Unnamed",
        source_id=entity.source_id,
        revision=str(entity.version),
        data=portable_json(kept),
        digest=hashlib.sha256(stated.encode()).hexdigest(),
    )


def _config_snapshots(entries: Sequence[SolusEntry]) -> list[RevisionSnapshot]:
    """The accepted hardware configuration of each configured entity, as a run keeps it."""
    return [
        RevisionSnapshot(
            entity_id=entry.configured_entity_id,
            kind="hardware_config",
            name="Accepted hardware configuration",
            revision=str(entry.config_version),
            data=portable_json(entry.payload),
        )
        for entry in entries
        if entry.configured_entity_id is not None
    ]


def _matches_identity(
    bench: BenchSessionOut, accepted_devices: Collection[str], robot_ids: Collection[UUID]
) -> bool:
    """Whether the session is of the robot. A hardware session: its selected device, or one it
    streams, is one the robot accepted. A simulator session streams simulator devices, never the
    robot's refs: its identity is its mapping, so it matches when it resolved a part and every
    part it resolved is the robot's own (P9 item 10); one that resolved nothing never matches."""
    if bench.mode == "sim":
        return bool(bench.part_ids) and set(bench.part_ids) <= set(robot_ids)
    selected = str((bench.device or {}).get("device_ref") or "")
    if not selected:
        serial = (bench.device or {}).get("serial_number")
        selected = f"usb:{serial}" if serial else ""
    return selected in accepted_devices or bool(set(bench.device_ids) & set(accepted_devices))


async def snapshot(
    session: AsyncSession,
    project_id: UUID,
    robot_id: UUID,
    benches: Sequence[BenchSessionOut],
) -> RunManifest:
    """The robot's snapshot when its sessions match its accepted identity; else 404. Hardware
    sessions alone: one matching suffices (as before, pinned in test_run_subject). With a
    simulator session among them, EVERY session must match on its own: a simulator session
    vouches for itself only, never for a real one beside it."""
    await robot_root(session, project_id, robot_id)
    ids = await _robot_entity_ids(session, project_id, robot_id)
    if len(ids) > 256:
        raise APIError(422, "snapshot_too_large", "Robot topology exceeds the run snapshot limit")
    entities = list(
        await session.scalars(
            select(GraphEntity).where(
                GraphEntity.project_id == project_id,
                GraphEntity.id.in_(ids),
                GraphEntity.deleted_at.is_(None),
            )
        )
    )
    configs = await configuration_entries(session, project_id, list(ids))
    accepted_devices = {entity.external_ref for entity in entities if entity.external_ref}
    # Runtime config supplies confirmed bus-part associations even when the
    # additive visual topology has not yet been populated for an old robot.
    runtime = await resolve_runtime_config(session, project_id, robot_id)
    accepted_devices.update(bound_refs(runtime))  # every brain (SOLUSDEV-326)
    components = dict(runtime.parts)
    for target in entities:
        config = await resolve_runtime_config(session, project_id, target.id)
        components.update(config.parts)
        accepted_devices.update(bound_refs(config))
    held = all if any(bench.mode == "sim" for bench in benches) else any
    if not held(_matches_identity(bench, accepted_devices, ids) for bench in benches):
        raise APIError(404, "not_found", "Session does not match this robot's accepted identity")
    aliased = await _alias_devices(session, project_id, robot_id, entities)
    parts = [
        part_evidence(entity, components.get(str(entity.id)), aliased.get(entity.id))
        for entity in entities
        if entity.kind == "part" and (entity.external_ref or entity.id in aliased)
    ]
    snapshots = [*(_entity_snapshot(entity) for entity in entities), *_config_snapshots(configs)]
    return RunManifest(robot_id=robot_id, started_at=utcnow(), parts=parts, snapshots=snapshots)


async def _robot_entity_ids(session: AsyncSession, project_id: UUID, robot_id: UUID) -> set[UUID]:
    """The robot's entities a run lists and an import accepts (one set for both): its topology
    and the parts it owns, as the bound reader sees them."""
    ids: set[UUID] = await focus_entity_ids(session, project_id, robot_id)
    return ids | await _owned_visible(session, project_id, robot_id)


async def _owned_visible(session: AsyncSession, project_id: UUID, robot_id: UUID) -> set[UUID]:
    """The live parts the robot holds (`ownership_edge`, as the robot link's `landing_set`) that
    the bound reader may see: a robot computer's parts have no topology edge to follow."""
    owned = select(GraphEdge.dst_id).where(ownership_edge(project_id), GraphEdge.src_id == robot_id)
    stmt = select(GraphEntity.id).where(
        current_scope(project_id).entity_predicate(),
        GraphEntity.id.in_(owned),
        GraphEntity.kind.in_(PART_KINDS),
        GraphEntity.deleted_at.is_(None),
    )
    return set(await session.scalars(stmt.limit(MAX_SNAPSHOT_PARTS + 1)))


def _ros2_keys(entity: GraphEntity) -> set[str]:
    rows = (entity.attrs or {}).get(ALIASES)
    return {
        row["device_id"]
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict)
        and row.get("provider") == ROS2_ALIAS_TAG
        and isinstance(row.get("device_id"), str)
    }


async def _alias_devices(
    session: AsyncSession, project_id: UUID, robot_id: UUID, entities: Sequence[GraphEntity]
) -> dict[UUID, str]:
    """Each part with no `external_ref` → the device id it is mapped by, as the live robot link
    maps it (`link_offer.plan_offer`): its `ros2` alias keys in name order through P6's
    `resolve_channels` with the robot. A key answered by two of the robot's visible parts maps
    neither; a part with two keys keeps the first that resolves to it (`resolve_channels` gives a
    part one key); a key resolving to a part this robot does not hold maps nothing."""
    keys = sorted(
        {k for e in entities if e.kind == "part" and not e.external_ref for k in _ros2_keys(e)}
    )
    if not keys:
        return {}
    resolved = await resolve_channels(session, project_id, keys, robot_id=robot_id)
    return {part_id: device_id for device_id, part_id in resolved.items()}


def _session_root(bench: BenchSessionOut) -> UUID | None:
    """The root a session is of: its subject's, else the robot or lone part it was started on
    (a session started with no subject, a simulator session that adopted a robot)."""
    stated = bench.subject.root_id if bench.subject is not None else None
    return stated or bench.robot_entity_id


def _session_kind(bench: BenchSessionOut) -> str:
    """`part` for a lone part's session (stated, or a root that resolved as one of its own
    parts: a robot is never one of its parts), `parts` for a picked subset, else `whole`."""
    stated = bench.subject.kind if bench.subject is not None else None
    root = _session_root(bench)
    if stated == "part" or (root is not None and root in bench.part_ids):
        return "part"
    return "parts" if stated == "parts" else "whole"


def subject_of_sessions(benches: Sequence[BenchSessionOut]) -> RunSubject:
    """What a run of these sessions is of. Pure: it reads the session records only.

    One root shared by every session: `part` when it is a lone part, `robot` when a session is
    of the whole robot, else `parts` under that robot. Sessions of several roots, or of none (a
    raw device), give `parts` with no root. The parts of a `parts` subject are the ones that
    resolved; with none of them there is `409 nothing_to_record`. `source` is `sim_session` when
    a session is simulated."""
    source: SubjectSource = "sim_session" if any(b.mode == "sim" for b in benches) else "live"
    roots = {_session_root(bench) for bench in benches}
    root = next(iter(roots)) if len(roots) == 1 else None
    session_kinds = {_session_kind(bench) for bench in benches}
    if root is not None and "part" in session_kinds:
        return RunSubject(kind="part", root_id=root, part_ids=[root], source=source)
    if root is not None and "whole" in session_kinds:
        return RunSubject(kind="robot", root_id=root, source=source)
    resolved = sorted({part for bench in benches for part in bench.part_ids})
    if not resolved:
        raise APIError(409, "nothing_to_record", NOTHING_TO_RECORD)
    return RunSubject(
        kind="parts", root_id=root, part_ids=resolved[:MAX_SNAPSHOT_PARTS], source=source
    )


def _restated(manifest: RunManifest, subject: RunSubject) -> RunManifest:
    """A copy of `manifest` stating `subject`, whose parts are exactly the manifest's `parts`."""
    stated = RunSubject(
        kind=subject.kind,
        root_id=subject.root_id,
        part_ids=[part.entity_id for part in manifest.parts],
        source=subject.source,
    )
    return manifest.model_copy(update={"subject": stated})


def _own_components(entries: Sequence[SolusEntry]) -> dict[str, PartConfig]:
    """Each configured part's own accepted component config, by part id."""
    components: dict[str, PartConfig] = {}
    for entry in entries:
        config = config_of(entry)
        if not isinstance(config, EntityHardwareConfig) or config.component is None:
            continue
        if config.entity_id == entry.configured_entity_id:
            components[str(config.entity_id)] = config.component
    return components


async def _parts_snapshot(
    session: AsyncSession,
    project_id: UUID,
    subject: RunSubject,
    benches: Sequence[BenchSessionOut],
) -> RunManifest:
    """A lone part's or some parts' snapshot: the part rows as the caller may read them, their
    accepted configs and the evidence built from both. Sessions that resolved nothing yet (a
    lone part's silent board) are `409 nothing_to_record`; a subject part that is not among the
    parts they resolved, or that is not the caller's to read, is 404."""
    wanted = set(subject.part_ids)
    resolved = {part for bench in benches for part in bench.part_ids}
    if not resolved:
        raise APIError(409, "nothing_to_record", NOTHING_TO_RECORD)
    entities = list(
        await session.scalars(
            select(GraphEntity).where(
                current_scope(project_id).entity_predicate(),
                GraphEntity.id.in_(wanted),
                GraphEntity.kind.in_(PART_KINDS),
                GraphEntity.deleted_at.is_(None),
            )
        )
    )
    if not wanted <= resolved or {entity.id for entity in entities} != wanted:
        raise APIError(404, "not_found", PART_NOT_ON_SESSIONS)
    entities.sort(key=lambda entity: str(entity.id))
    configs = await configuration_entries(session, project_id, sorted(wanted, key=str))
    components: dict[str, PartConfig] = {}
    if subject.root_id is not None and subject.root_id not in wanted:
        # parts picked on a robot: a robot's older config states its parts' configs itself
        components.update(
            (await resolve_runtime_config(session, project_id, subject.root_id)).parts
        )
    components.update(_own_components(configs))
    parts = [part_evidence(entity, components.get(str(entity.id))) for entity in entities]
    snapshots = [*(_entity_snapshot(entity) for entity in entities), *_config_snapshots(configs)]
    manifest = RunManifest(subject=subject, started_at=utcnow(), parts=parts, snapshots=snapshots)
    return _restated(manifest, subject)


async def snapshot_subject(
    session: AsyncSession,
    project_id: UUID,
    subject: RunSubject,
    benches: Sequence[BenchSessionOut],
) -> RunManifest:
    """The manifest a recording of `subject` over `benches` starts from, read as the caller
    (the bound scope). A robot subject is the robot snapshot, held to the robot's identity
    (`snapshot`); a part or parts subject reads those parts. In every case the
    returned manifest's `subject.part_ids` are the ids of its `parts`: a robot run lists the
    robot's configured parts, a `part` run lists itself."""
    if subject.kind == "robot" and subject.root_id is not None:
        manifest = await snapshot(session, project_id, subject.root_id, benches)
        return _restated(manifest, subject)
    return await _parts_snapshot(session, project_id, subject, benches)


async def validate_references(session: AsyncSession, project_id: UUID, run: RunManifest) -> None:
    """Imported metadata cannot reference another project's identities."""
    if run.robot_id is None:  # SOLUSDEV-330 P1: an import needs a robot until recordings land
        raise APIError(422, "validation_error", "An imported run names the robot it was run on")
    await robot_root(session, project_id, run.robot_id)
    accepted = await _robot_entity_ids(session, project_id, run.robot_id)
    runtime = await resolve_runtime_config(session, project_id, run.robot_id)
    accepted.update(UUID(key) for key in runtime.parts)
    part_ids = {part.entity_id for part in run.parts}
    actual_parts = set(
        await session.scalars(
            select(GraphEntity.id).where(
                GraphEntity.project_id == project_id,
                GraphEntity.id.in_(part_ids),
                GraphEntity.kind == "part",
                GraphEntity.deleted_at.is_(None),
            )
        )
    )
    if not part_ids <= accepted or actual_parts != part_ids:
        raise APIError(404, "not_found", "Part does not belong to this robot")
    source_ids = {item.source_id for item in run.snapshots if item.source_id is not None}
    if source_ids:
        allowed_sources = set(
            await session.scalars(
                select(Source.id).where(
                    Source.project_id == project_id,
                    Source.id.in_(source_ids),
                    Source.status != SourceStatus.DISCONNECTED,
                )
            )
        )
        if source_ids != allowed_sources:
            raise APIError(404, "not_found", "Run source reference not found")
    ids = part_ids | {item.entity_id for item in run.snapshots}
    ids |= {f.finding_id for f in run.findings} | {s for f in run.findings for s in f.subjects}
    if ids:
        found = await session.execute(
            select(GraphEntity.id, GraphEntity.kind).where(
                current_scope(project_id).entity_predicate(include_recorded=True),
                GraphEntity.id.in_(ids),
                GraphEntity.deleted_at.is_(None),
            )
        )
        available = {entity_id: kind for entity_id, kind in found.tuples()}
        # A twin's marker names a simulation of this project, never another entity (P4-T5).
        twins = {item.entity_id for item in run.snapshots if item.kind == kinds.SIM_RESULT}
        if set(available) != ids or any(available[twin] != kinds.SIM_RESULT for twin in twins):
            raise APIError(404, "not_found", "Run graph reference not found")


def _portable_texts(texts: Sequence[str]) -> list[str]:
    return [text for text in texts if _text(text) is not None]


def _portable_finding(finding: RunFinding) -> RunFinding:
    """The finding with its headline and its causes' texts through `_text` (`RunCause` is
    frozen: each is rebuilt)."""
    causes = [
        cause.model_copy(
            update={
                "evidence_for": _portable_texts(cause.evidence_for),
                "evidence_against": _portable_texts(cause.evidence_against),
            }
        )
        for cause in finding.causes
    ]
    return finding.model_copy(update={"headline": _text(finding.headline), "causes": causes})


def portable_manifest(run: RunManifest) -> RunManifest:
    """Drop private local paths from imported metadata before project filing. An import names
    no segment and no revision (SOLUSDEV-330 P4, 6.A13): the recorder's own lists are the only
    ones a run's recording is read from. Nor a video segment (P5 review A1): every `sensors`
    row's `segment` is cleared, so only the recorder files a camera row the frames route parses;
    the row stays a sensor file. Overview rows and `devices` pass as packets' device ids do:
    they are what a board sent."""
    result = run.model_copy(deep=True)
    for item in result.snapshots:
        if item.data is not None:
            try:
                item.data = portable_json(json.loads(item.data))
            except (ValueError, RecursionError):
                raise ValueError("invalid snapshot metadata") from None
    for part in result.parts:
        part.code_site = _text(part.code_site)
        part.cad_revision = _text(part.cad_revision)
    findings = [_portable_finding(finding) for finding in result.findings]
    sensors = [sensor.model_copy(update={"segment": None}) for sensor in result.sensors]
    # an approval record is only ever written by a routine's own start, never by an import
    update = {"segments": [], "revisions": [], "findings": findings, "sensors": sensors,
              "routine": None}  # fmt: skip
    return result.model_copy(update=update)
