"""Project-scoped durable run records and their saved manifests.

A finished run is not filed into `.solus` (SOLUSDEV-330 P4, decision 22): its final save names
its retained manifest (`summary.artifact_id`). A save also states the run's full-rate recording
(`recording`), its manifest's sensor files (`sensor_ids`) and, once stopped, its `write_up`.

SOLUSDEV-330 P1 (docs/api/bench-runs.md, "The record's attrs"): a record states what its run is
of beside the summary — `subject_ids` (what `?subject=` matches), `subject_roots` (what
Add/Remove from graph matches), `subject_key` (one baseline per key) and `model_calls`. A save
replaces the attrs whole, so it carries them over; a record stored before P1 has none of them
and is found by its `summary.robot_id`.

A run takes the most restrictive visibility of everything it records ("Per viewer"): its flags
are those of the first of its roots that is out of the graph, `only_for` makes it one member's
alone, and a reader who may not see one of its roots does not find it (`record`,
`list_records`).

A record also states what a reader must know of the saved manifest without loading it: who
recorded the run (`recorded_by`), whether a real session was recorded (`real_sessions`), whether
the manifest holds packets only its recorder may read (`recorder_only`) and every entity it
names (`manifest_ids`). `run_visibility` decides from them what a viewer reads.
"""

import asyncio
import hashlib
import logging
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any, Final, get_args
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import Text, cast, func, not_, or_, select, tuple_
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from solus_api.core.errors import APIError
from solus_api.graph.read_scope import (
    IN_GRAPH,
    ONBOARDED_BY,
    GraphReadScope,
    bind_scope,
    current_scope,
    flags_of,
    system_view,
    visible_to,
)
from solus_api.livebench.bench_subject_types import ModelCallKind
from solus_api.livebench.runs.models import (
    RunManifest,
    RunSubject,
    RunSummary,
    encode_manifest,
    manifest_devices,
    parse_manifest,
)
from solus_api.livebench.runs.recording_types import RecordingMode, RunRecording, RunWriteUp
from solus_api.livebench.runs.store_saving import _after_failed_save
from solus_api.livebench.runs.store_saving import _drop_unsaved as _drop_unsaved
from solus_api.livebench.runs.store_saving import _retain_sensors as _retain_sensors
from solus_api.livebench.runs.store_saving import _retire_checkpoint as _retire_checkpoint
from solus_api.models import (
    Domain,
    GraphEntity,
    SolusEntry,
    SolusEntryKind,
)
from solus_api.services.artifacts import (
    CAPTURE_TOOL,
    add_artifact_row,
    fetch_artifact_bytes,
    store_artifact_bytes,
)
from solus_api.services.solus_graph import lock_project
from solus_api.storage import ArtifactStore

RUN_KIND = "bench_run"
#: `subject_ids` holds the root and at most 256 parts; `subject_roots` at most one root for
#: each part (256), so the root of a recorded part is never cut.
MAX_SUBJECT_IDS: Final = 257
MAX_SUBJECT_ROOTS: Final = MAX_SUBJECT_IDS - 1
#: The record attr naming the one member a run is visible to, whatever its roots do: it
#: recorded a raw device session of theirs beside others (bench-runs.md, "Per viewer").
ONLY_FOR: Final = "only_for"
#: The record attr naming the member who recorded the run (their id): stated by `new_record`,
#: kept by every save, whoever makes it.
RECORDED_BY: Final = "recorded_by"
#: The record attr (true) of a run that recorded a real session; kept by every save.
REAL_SESSIONS: Final = "real_sessions"
#: The record attr every save states: whether the saved manifest holds packets or sensor
#: references only the run's recorder may read (`keeps_unmapped_private`, `unmapped_devices`).
RECORDER_ONLY: Final = "recorder_only"
#: The record attr listing every entity the saved manifest names (`_manifest_attrs`); a
#: manifest that names more than `MAX_MANIFEST_IDS` states none.
MANIFEST_IDS: Final = "manifest_ids"
MAX_MANIFEST_IDS: Final = 1024
MODEL_CALL_KINDS: Final[frozenset[str]] = frozenset(get_args(ModelCallKind))
logger = logging.getLogger(__name__)


async def record(
    session: AsyncSession, project_id: UUID, run_id: UUID, *, lock: bool = False
) -> GraphEntity:
    query = select(GraphEntity).where(
        GraphEntity.project_id == project_id,
        GraphEntity.id == run_id,
        GraphEntity.kind == RUN_KIND,
        GraphEntity.origin == "system",
        GraphEntity.deleted_at.is_(None),
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    entity = await session.scalar(query)
    # SOLUSDEV-326: a run of hardware another member keeps out of the graph is unknown here.
    scope = current_scope(project_id)
    if entity is None or scope.hides(entity.attrs) or await _root_hidden(session, scope, entity):
        raise APIError(404, "not_found", "Run not found")
    return entity


async def readable_by(
    session: AsyncSession, project_id: UUID, run_id: UUID, viewer_id: UUID
) -> bool:
    """Whether `viewer_id` may read the run: what `record` answers under that member's view,
    whatever scope is bound here. For a caller that decides for a viewer without reading the
    run (a session naming its recording, bench-sessions.md §7), so the rule stays this one."""
    with bind_scope(GraphReadScope(project_id, viewer_id=viewer_id)):
        try:
            await record(session, project_id, run_id)
        except APIError:
            return False
    return True


class RunRead(RunSummary):
    """A run as the routes and the retrieval tool read it: its summary, whether it is its
    robot's baseline and whether it is pinned. The flags are the record's own attrs
    (`POST …/baseline`, `POST …/pin`), never part of a saved summary (`save` and `new_record`
    leave them out)."""

    baseline: bool = False
    pinned: bool = False
    #: SOLUSDEV-330 P4: the record's `recording.mode`; None for a run saved before P4
    recording_mode: RecordingMode | None = None


#: The read-side flags a saved summary never carries.
FLAGS: set[str] = {"baseline", "pinned", "recording_mode"}
#: The record attrs a save states of the run's recording (SOLUSDEV-330 P4, P4 spec 1.3).
RECORDING: Final = "recording"
WRITE_UP: Final = "write_up"
SENSOR_IDS: Final = "sensor_ids"
_MODES: Final[dict[str, RecordingMode]] = {mode: mode for mode in get_args(RecordingMode)}


def recording_mode_of(entity: GraphEntity) -> RecordingMode | None:
    """The record's `recording.mode`; None for none (saved before P4, no recorder) or no mode."""
    held = entity.attrs.get(RECORDING)
    mode = held.get("mode") if isinstance(held, Mapping) else None
    return _MODES.get(mode) if isinstance(mode, str) else None


def summary(entity: GraphEntity) -> RunRead:
    return RunRead.model_validate(
        {
            **entity.attrs["summary"],
            "baseline": entity.attrs.get("baseline") is True,
            "pinned": entity.attrs.get("pinned") is True,
            "recording_mode": recording_mode_of(entity),
        }
    )


def run_subject(run: RunSummary | RunManifest) -> RunSubject:
    """The subject a validated summary or manifest states (its validators never leave None)."""
    if run.subject is None:
        raise ValueError("a run names its subject")
    return run.subject


def subject_ids(subject: RunSubject) -> list[str]:
    """The root (when rooted) then the parts, each once: what `?subject=` matches."""
    rooted = [subject.root_id] if subject.root_id is not None else []
    return [str(named) for named in dict.fromkeys([*rooted, *subject.part_ids])][:MAX_SUBJECT_IDS]


def subject_key(subject: RunSubject) -> str:
    """The root, else the sha256 of the sorted part ids joined by `,`: one baseline per key."""
    if subject.root_id is not None:
        return str(subject.root_id)
    joined = ",".join(sorted(str(part) for part in subject.part_ids))
    return hashlib.sha256(joined.encode()).hexdigest()


def _capped_roots(run_id: UUID, roots: Iterable[str]) -> list[str]:
    """`roots`, each once, `MAX_SUBJECT_ROOTS` at most. A cut is logged, never silent."""
    named = list(dict.fromkeys(roots))
    if len(named) > MAX_SUBJECT_ROOTS:
        logger.warning("run roots cut: run=%s kept=%s of=%s", run_id, MAX_SUBJECT_ROOTS, len(named))
    return named[:MAX_SUBJECT_ROOTS]


def _subject_roots(run_id: UUID, subject: RunSubject, roots: Sequence[UUID]) -> list[str]:
    """The subject's root (when rooted), then the `roots` stated for the run: those its sessions
    state and the root of each part they resolved. A rootless run recorded with no roots stated
    keeps each part as its own root, so it is never without the visibility of what it is of."""
    rooted = [subject.root_id] if subject.root_id is not None else []
    stated = [*rooted, *roots] or subject.part_ids
    return _capped_roots(run_id, (str(root) for root in stated))


def _stored_roots(entity: GraphEntity) -> list[UUID]:
    """The roots a record holds (`subject_roots`); a value that is not an id reads as absent."""
    roots: list[UUID] = []
    for value in entity.attrs.get("subject_roots") or []:
        try:
            roots.append(UUID(str(value)))
        except ValueError:
            logger.warning("run record holds a root that is not an id: run=%s", entity.id)
    return roots


async def _root_hidden(session: AsyncSession, scope: GraphReadScope, entity: GraphEntity) -> bool:
    """Whether the reader may not see one of the run's roots. The record's own flags are one
    member's: when two members each keep one root of a run out of the graph, nobody sees every
    root of it, and nobody reads it. The system view sees all."""
    roots = _stored_roots(entity)
    if scope.viewer_id is None or not roots:
        return False
    hidden = await session.scalar(
        select(GraphEntity.id)
        .where(
            GraphEntity.project_id == entity.project_id,
            GraphEntity.id.in_(roots),
            not_(visible_to(scope.viewer_id)),
        )
        .limit(1)
    )
    return hidden is not None


def _live_runs(project_id: UUID) -> tuple[ColumnElement[bool], ...]:
    """The live run records of one project."""
    return (
        GraphEntity.project_id == project_id,
        GraphEntity.kind == RUN_KIND,
        GraphEntity.origin == "system",
        GraphEntity.deleted_at.is_(None),
    )


def _of_root(root_id: UUID) -> ColumnElement[bool]:
    """Runs of one root: by the record's `subject_key`, and a run stored before P1 by its
    `summary.robot_id`."""
    return or_(
        GraphEntity.attrs["subject_key"].astext == str(root_id),
        GraphEntity.attrs["summary"]["robot_id"].astext == str(root_id),
    )


async def baseline_for(session: AsyncSession, project_id: UUID, root_id: UUID) -> RunRead | None:
    """The root's baseline run (`POST …/baseline` keeps one per subject key): the marked live
    record of THIS project whose `subject_key` is the root — a robot, or a lone part — or, for a
    run stored before P1, whose summary names the robot. The newest, should two ever be marked;
    None without one. The window evaluator loads its manifest for the learned bounds
    (SOLUSDEV-321 P2-T3, M56)."""
    entity = await session.scalar(
        select(GraphEntity)
        .where(
            *_live_runs(project_id),
            GraphEntity.attrs["baseline"].astext == "true",
            _of_root(root_id),
        )
        .order_by(GraphEntity.updated_at.desc())
        .limit(1)
    )
    return summary(entity) if entity is not None else None


async def _subject_flags(
    session: AsyncSession,
    project_id: UUID,
    subject: RunSubject,
    roots: Sequence[UUID],
    only_for: object = None,
) -> dict[str, Any]:
    """The visibility flags a run takes (SOLUSDEV-326, docs/api/hardware.md §1a), the most
    restrictive of what it recorded: one member's alone when the record says `only_for`; else
    those of the first of its roots that is out of the graph, its subject's root first; else
    its subject root's (in the graph), and none for a rootless run. The caller holds the lock
    Add/Remove from graph flips the run under."""
    if only_for:
        return {IN_GRAPH: False, ONBOARDED_BY: str(only_for)}
    rooted = [subject.root_id] if subject.root_id is not None else []
    named = list(dict.fromkeys([*rooted, *roots]))
    if not named:
        return {}
    rows = await session.execute(
        select(GraphEntity.id, GraphEntity.attrs).where(
            GraphEntity.project_id == project_id, GraphEntity.id.in_(named)
        )
    )
    attrs: dict[UUID, Mapping[str, Any]] = {row_id: held or {} for row_id, held in rows.tuples()}
    hidden = (attrs[root] for root in named if attrs.get(root, {}).get(IN_GRAPH) is False)
    return flags_of(next(hidden, attrs.get(rooted[0], {}) if rooted else {}))


def _call_counts(value: Any) -> dict[str, int]:
    """Model-call counts as a record or a ledger holds them: the known kinds with a whole count
    above zero. Anything else reads as absent."""
    if not isinstance(value, Mapping):
        return {}
    return {
        kind: count
        for kind, count in value.items()
        if kind in MODEL_CALL_KINDS and type(count) is int and count > 0
    }


def unmapped_devices(manifest: RunManifest) -> frozenset[str]:
    """The devices the run took (`manifest_devices`: a version-3 run's `devices`, whatever fell
    out of its sample) or holds sensor references of that are none of its parts': in a
    recording of a real session, the devices that resolved to no recorded part."""
    own = {part.device_id for part in manifest.parts}
    seen = {*manifest_devices(manifest), *(sensor.device_id for sensor in manifest.sensors)}
    return frozenset(seen - own)


def keeps_unmapped_private(attrs: Mapping[str, Any]) -> bool:
    """Whether a run's unmapped devices are its recorder's alone (bench-runs.md, "Per viewer"):
    its record says it recorded a real session (`real_sessions`, written when the record is
    made). A recording saved before records could say so keeps the rule it was recorded under,
    which read such a device with the rest of the run: applying the new rule to it would take
    its saved file away from everyone, its recorder included. A run of simulated sessions only,
    a simulator routine's run and an import are not."""
    return attrs.get(REAL_SESSIONS) is True


def manifest_ids(entity: GraphEntity) -> frozenset[UUID] | None:
    """Every entity the record says its saved manifest names. None when the record does not
    say (it was saved before it could, its manifest names too many, or a value is no id): a
    reader that cannot load the manifest then cannot tell what it holds."""
    held = entity.attrs.get(MANIFEST_IDS)
    if not isinstance(held, list):
        return None
    try:
        return frozenset(UUID(str(value)) for value in held)
    except ValueError:
        logger.warning("run record lists a manifest id that is not an id: run=%s", entity.id)
        return None


#: An entity id as snapshot data writes it.
_ID: Final = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def ids_in(text: str) -> list[str]:
    """Every id `text` names, in lower case, in the order it names them. The one pattern for an
    id inside a snapshot's data: a save lists what it finds (`manifest_ids`) and
    `run_visibility` cleans what it finds, so the two never differ on what the data names."""
    return _ID.findall(text.lower())


def _manifest_attrs(entity: GraphEntity, info: RunSummary, manifest: RunManifest) -> dict[str, Any]:
    """What a save states of the manifest it stores, for a reader that decides without loading
    it (the generic artifact routes): `recorder_only`, and `manifest_ids` — the subject's root
    and parts, the entity of every snapshot, the subjects of every finding and of every revision
    row (a lone part's brain is named only there), and every id a snapshot's data names
    (`ids_in`: a configuration names the parts it wires), each once. A manifest that names more
    than `MAX_MANIFEST_IDS` states none, and says so in the log."""
    named = dict.fromkeys(
        [
            *subject_ids(run_subject(info)),
            *(str(part.entity_id) for part in manifest.parts),
            *(str(snapshot.entity_id) for snapshot in manifest.snapshots),
            *(str(subject) for finding in manifest.findings for subject in finding.subjects),
            *(str(row.subject_id) for row in manifest.revisions if row.subject_id is not None),
            *(found for snapshot in manifest.snapshots for found in ids_in(snapshot.data or "")),
        ]
    )
    private = keeps_unmapped_private(entity.attrs) and bool(unmapped_devices(manifest))
    if len(named) > MAX_MANIFEST_IDS:
        logger.warning("run manifest ids not listed: run=%s names=%s", entity.id, len(named))
        return {RECORDER_ONLY: private}
    return {RECORDER_ONLY: private, MANIFEST_IDS: list(named)}


def _kept_attrs(
    entity: GraphEntity,
    info: RunSummary,
    extra_attrs: Mapping[str, Any] | None,
    roots: Sequence[UUID],
    *,
    final: bool,
) -> dict[str, Any]:
    """What a save carries over from the record it replaces (`model_calls`, `only_for`,
    `recorded_by`, `real_sessions`, the `recording` and `write_up` a save is not given, the
    `FLAGS` marks so no save drops a pin or a baseline, review S5.1, and `subject_roots` with the
    `roots` the run's sessions have rooted since), with `subject_ids` and `subject_key` stated
    again from the summary. A final save adds the ledger's `extra_attrs["model_calls"]`, per
    kind, onto the counts the record holds."""
    subject = run_subject(info)
    carried = ("model_calls", ONLY_FOR, RECORDED_BY, REAL_SESSIONS, RECORDING, WRITE_UP, *FLAGS)
    kept: dict[str, Any] = {key: entity.attrs[key] for key in carried if key in entity.attrs}
    held = entity.attrs.get("subject_roots")
    if held is not None or roots:
        named = [*(str(root) for root in held or ()), *(str(root) for root in roots)]
        kept["subject_roots"] = _capped_roots(entity.id, named)
    added = _call_counts((extra_attrs or {}).get("model_calls")) if final else {}
    if added:
        held = _call_counts(kept.get("model_calls"))
        kept["model_calls"] = {
            kind: held.get(kind, 0) + added.get(kind, 0) for kind in {**held, **added}
        }
    return {**kept, "subject_ids": subject_ids(subject), "subject_key": subject_key(subject)}


def _saved_attrs(
    manifest: RunManifest, recording: RunRecording | None, write_up: RunWriteUp | None, final: bool
) -> dict[str, Any]:
    """The sensor files the manifest lists (what the generic artifact routes refuse), the
    `recording` and `write_up` given (`_kept_attrs` carries them otherwise) and, on a final save,
    what retention reads without loading the manifest (SOLUSDEV-322 P5-T4)."""
    stated: dict[str, Any] = {
        SENSOR_IDS: list(dict.fromkeys(str(sensor.artifact_id) for sensor in manifest.sensors))
    }
    if recording is not None:
        stated[RECORDING] = recording.model_dump(mode="json")
    if write_up is not None:
        stated[WRITE_UP] = write_up.model_dump(mode="json")
    if final:
        stated["sim"] = manifest.sim.model_dump(mode="json") if manifest.sim else None
        stated["findings_linked"] = bool(manifest.findings)
    return stated


async def save(
    session: AsyncSession,
    store: ArtifactStore,
    entity: GraphEntity,
    info: RunSummary,
    manifest: RunManifest,
    user_id: UUID,
    *,
    final: bool,
    extra_attrs: Mapping[str, Any] | None = None,
    roots: Sequence[UUID] = (),
    recording: RunRecording | None = None,
    recorded_count: int | None = None,
    write_up: RunWriteUp | None = None,
) -> None:
    """Save the run: a checkpoint, or (`final`) its last state, which names its retained
    manifest (`info.artifact_id`) and is filed into no `.solus` section (decision 22). `roots`
    (the roots its sessions state or have rooted a part under by now) join `subject_roots`, so
    its flags and Add/Remove from graph follow a part that resolved after the start. The summary
    takes the manifest's parts (`one_subject`). `recording` and `write_up` (final saves only)
    replace what the record holds. A save that fails or is cancelled after the bytes are stored
    deletes them (shielded, bounded), but a failure or cancel while its COMMIT is in flight (it
    may have applied: `_after_failed_save`); all before the COMMIT is flushed explicitly."""
    if write_up is not None and not final:
        raise ValueError("a write-up is saved only by a final save")
    await _retain_sensors(session, entity, manifest)
    data = await asyncio.to_thread(encode_manifest, manifest)
    artifact_id = await store_artifact_bytes(store, data)
    old_id, run_id, project_id = entity.attrs.get("checkpoint_id"), entity.id, entity.project_id
    committing = False
    try:
        artifact = await add_artifact_row(
            session, store, artifact_id, project_id=project_id, created_by=user_id,
            size_bytes=len(data), media_type="application/vnd.solus.bench-run+json",
            source_tool=CAPTURE_TOOL, tool_call_id=None,
        )  # fmt: skip
        artifact.retained = True  # interrupted runs must survive the transient-artifact TTL too
        info.packet_count = len(manifest.packets)
        if recorded_count is not None:
            info.recorded_count = recorded_count
        # a summary that names only its robot (a simulated routine, an import) states its parts
        info.subject = one_subject(info, manifest)
        # SOLUSDEV-326 (docs/api/hardware.md §1a): a run is seen by whoever sees what it is of.
        # Its keys are read under the locks Add/Remove from graph flips a subject's runs under:
        # the project's for a final save, the record's own for a checkpoint.
        if final:
            await lock_project(session, project_id)
            info.artifact_id = artifact.id
        roots_now = [*_stored_roots(entity), *roots]
        only_for = entity.attrs.get(ONLY_FOR)
        flags = await _subject_flags(session, project_id, run_subject(info), roots_now, only_for)
        entity.attrs = {
            **flags,
            "summary": info.model_dump(mode="json", exclude=FLAGS),
            "checkpoint_id": str(artifact.id),
            "created_by": str(user_id),
            **_kept_attrs(entity, info, extra_attrs, roots, final=final),
            **_manifest_attrs(entity, info, manifest),
            **_saved_attrs(manifest, recording, write_up, final),
        }
        await _retire_checkpoint(session, project_id, old_id)
        await session.flush()  # all but the COMMIT: what fails here certainly did not apply
        committing = True
        await session.commit()
    except (Exception, asyncio.CancelledError) as exc:
        logger.warning("run save failed: run=%s error=%s", run_id, type(exc).__name__)
        await _after_failed_save(
            store, run_id, artifact_id, exc, committing=committing, old_id=old_id
        )
        raise
    logger.info(
        "run persisted project=%s run=%s status=%s packets=%s",
        entity.project_id,
        entity.id,
        info.status,
        info.packet_count,
    )
    if old_id:
        # DB now points at the new durable bytes. Cleanup failure must not
        # unwind a committed checkpoint or accidentally repeat an action.
        try:
            await store.delete(old_id)
        except Exception:
            logger.warning("old run checkpoint cleanup failed: run=%s", entity.id)


async def count_run_call(session: AsyncSession, project_id: UUID, run_id: UUID, kind: str) -> None:
    """Add one to the record's `model_calls[kind]`, under the record's row lock (a checkpoint
    rewrites the record whole, and keeps the count). 404 for a run the caller cannot read; the
    caller commits."""
    if kind not in MODEL_CALL_KINDS:
        raise ValueError(f"unknown model call kind: {kind!r}")
    entity = await record(session, project_id, run_id, lock=True)
    counts = _call_counts(entity.attrs.get("model_calls"))
    entity.attrs = {**entity.attrs, "model_calls": {**counts, kind: counts.get(kind, 0) + 1}}
    logger.info("run model call counted project=%s run=%s kind=%s", project_id, run_id, kind)


async def load(
    session: AsyncSession,
    store: ArtifactStore,
    entity: GraphEntity,
    user_id: UUID,
    ttl_seconds: int,
) -> RunManifest:
    """The run's stored manifest, whole. The caller has read `entity` through `record`, which
    decides who reads the run, and reads the manifest through `run_visibility` when it answers
    a viewer. The bytes are fetched in the system view: the generic artifact rule withholds a
    saved manifest from a viewer whenever a read of it would leave something out
    (`run_visibility.raw_manifest_withheld`), and that rule is not for the run's own readers."""
    checkpoint = entity.attrs.get("checkpoint_id")
    if not checkpoint:
        raise APIError(
            409, "checkpoint_unavailable", "No persisted capture checkpoint is available"
        )
    with system_view():
        _, data = await fetch_artifact_bytes(
            session,
            store,
            project_id=entity.project_id,
            artifact_id=UUID(checkpoint),
            requester_id=user_id,
            ttl_seconds=ttl_seconds,
            max_bytes=8 * 1024 * 1024,
        )
    return await asyncio.to_thread(parse_manifest, data)


async def _moving(
    session: AsyncSession,
    project_id: UUID,
    moved: Collection[UUID],
    runs: Sequence[GraphEntity],
) -> list[GraphEntity]:
    """The runs among `runs` that move with the roots `moved` (a root, and what moves together
    with it): every run but one that is one member's alone (`only_for`), and one another of
    whose roots is still out of the graph (one read of those roots). Such a run stays hidden
    until its last hidden root is shown."""

    def others(run: GraphEntity) -> set[UUID]:
        return {other for other in _stored_roots(run) if other not in moved}

    movable = [run for run in runs if not run.attrs.get(ONLY_FOR)]
    named = {other for run in movable for other in others(run)}
    if not named:
        return movable
    hidden = set(
        await session.scalars(
            select(GraphEntity.id).where(
                GraphEntity.project_id == project_id,
                GraphEntity.id.in_(named),
                GraphEntity.attrs.contains({IN_GRAPH: False}),
            )
        )
    )
    return [run for run in movable if not hidden & others(run)]


async def robot_runs(
    session: AsyncSession,
    project_id: UUID,
    robot_id: UUID,
    *,
    together: Collection[UUID] = (),
) -> list[GraphEntity]:
    """The run records that move with a root — a robot or, since SOLUSDEV-330 P1, a part — and
    every `.solus` document filed from a manifest they name (the checkpoint or the saved one: the
    artifacts `owner_attrs` stamps a filing from): what Add/Remove from graph moves with it
    (SOLUSDEV-326). The runs keyed by the root (`subject_key`, or the `summary.robot_id` of a run
    stored before P1) and the runs it is one root of, unless another root holds the run back
    (`_moving`). `together` are the roots that move with this one (a robot and its parts): they
    hold no run back. A record is read under its row lock, since a checkpoint rewrites it whole."""
    candidates = list(
        await session.scalars(
            select(GraphEntity)
            .where(
                *_live_runs(project_id),
                or_(
                    _of_root(robot_id),
                    GraphEntity.attrs["subject_roots"].contains([str(robot_id)]),
                ),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    runs = await _moving(session, project_id, {robot_id, *together}, candidates)
    saved = [run.attrs["summary"].get("artifact_id") for run in runs]
    filed = [*saved, *(run.attrs.get("checkpoint_id") for run in runs)]
    documents = await session.scalars(
        select(GraphEntity)
        .join(SolusEntry, SolusEntry.entity_id == GraphEntity.id)
        .where(
            SolusEntry.project_id == project_id,
            SolusEntry.kind == SolusEntryKind.ARTIFACT,
            SolusEntry.artifact_id.in_([UUID(artifact) for artifact in filed if artifact]),
            SolusEntry.deleted_at.is_(None),
            GraphEntity.project_id == project_id,
            GraphEntity.deleted_at.is_(None),
        )
        .execution_options(populate_existing=True)
    )
    return [*runs, *documents]


async def list_records(
    session: AsyncSession,
    project_id: UUID,
    user_id: UUID,
    *,
    subject: UUID | None = None,
    limit: int,
    cursor: UUID | None,
) -> tuple[list[GraphEntity], str | None]:
    """One page of the project's run records `user_id` may see, newest first, and the cursor of
    the next page (None on the last). `subject` keeps the runs whose root or recorded parts
    include it (`subject_ids`); a run stored before P1 is found by its robot only. `cursor` is a
    run the caller can read (404 otherwise). A run with a root hidden from `user_id` is left
    out, as `record` does not find it."""
    query = select(GraphEntity).where(
        *_live_runs(project_id),
        visible_to(user_id),  # SOLUSDEV-326: runs of another member's un-added hardware
    )
    hidden = await GraphReadScope(project_id, viewer_id=user_id).hidden_ids(session)
    if hidden:
        named = cast(sorted(str(entity_id) for entity_id in hidden), ARRAY(Text))
        rooted_hidden = GraphEntity.attrs["subject_roots"].has_any(named)
        query = query.where(not_(func.coalesce(rooted_hidden, False)))
    if subject is not None:
        query = query.where(
            or_(
                GraphEntity.attrs["subject_ids"].contains([str(subject)]),
                GraphEntity.attrs["summary"]["robot_id"].astext == str(subject),
            )
        )
    if cursor is not None:
        previous = await record(session, project_id, cursor)
        query = query.where(
            tuple_(GraphEntity.created_at, GraphEntity.id) < (previous.created_at, previous.id)
        )
    rows = list(
        await session.scalars(
            query.order_by(GraphEntity.created_at.desc(), GraphEntity.id.desc()).limit(limit + 1)
        )
    )
    return rows[:limit], str(rows[limit - 1].id) if len(rows) > limit else None


def new_record(
    project_id: UUID,
    info: RunSummary,
    user_id: UUID,
    *,
    roots: Sequence[UUID] = (),
    only_for: UUID | None = None,
    real: bool = False,
) -> GraphEntity:
    """The record of a new run, which states `user_id` as its recorder. `roots`: the roots its
    sessions state and the root of each part they resolved (a part's robot, else the part
    itself); a rooted run's subject root comes first. `only_for`: the one member the run is
    visible to, whatever its roots do. `real`: a real session is recorded, so the devices that
    are none of the run's parts' are its recorder's alone (`keeps_unmapped_private`)."""
    subject = run_subject(info)
    return GraphEntity(
        id=info.id,
        project_id=project_id,
        kind=RUN_KIND,
        domain=Domain.PROJECT,
        origin="system",
        name=info.name,
        attrs={
            "summary": info.model_dump(mode="json", exclude=FLAGS),
            "created_by": str(user_id),
            RECORDED_BY: str(user_id),
            "subject_ids": subject_ids(subject),
            "subject_roots": _subject_roots(info.id, subject, roots),
            "subject_key": subject_key(subject),
            **({ONLY_FOR: str(only_for)} if only_for is not None else {}),
            **({REAL_SESSIONS: True} if real else {}),
        },
    )


def one_subject(info: RunSummary, manifest: RunManifest) -> RunSubject:
    """The one subject a run's detail states on both halves: kind, root and source from the
    summary, `part_ids` from the manifest. So an imported run stored before P1 reads
    `recording` on both, though its manifest alone would derive `live`. Halves that cannot be
    one subject (a stored run edited by hand) answer the summary's, and say so in the log.
    Halves that already list the same parts are one subject: a run of picked parts that are all
    hidden from the reader lists none on both, which no stored `parts` subject may."""
    stated = run_subject(info)
    recorded = run_subject(manifest).part_ids
    if recorded == stated.part_ids:
        return stated
    try:
        return RunSubject(
            kind=stated.kind, root_id=stated.root_id, part_ids=recorded, source=stated.source
        )
    except ValidationError:
        logger.warning("run summary and manifest state different subjects: run=%s", info.id)
        return stated


def detail(
    info: RunSummary,
    manifest: RunManifest,
    *,
    recording: RunRecording | None = None,
    write_up: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """A run's detail (P4 spec 1.3): one subject on both halves; the record's `recording`, whole;
    `write_up` as its reader is shown it (`write_up_plan.shown_write_up`), never as stored."""
    subject = one_subject(info, manifest).model_dump(mode="json")
    return {
        "summary": {**info.model_dump(mode="json"), "subject": subject},
        "manifest": {**manifest.model_dump(mode="json"), "subject": subject},
        "recording": recording.model_dump(mode="json") if recording is not None else None,
        "write_up": dict(write_up) if write_up is not None else None,
    }
