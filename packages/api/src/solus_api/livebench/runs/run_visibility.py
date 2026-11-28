"""SOLUSDEV-330 P1: a run as its reader may read it (docs/api/bench-runs.md, "Per viewer").

A run a member may see can still hold hardware hidden from them (docs/api/hardware.md §1a): a
part recorded under a robot in the graph, later taken off it and kept out of the graph. Every
reader of a run's manifest loads it here (`load_visible`, `load_visible_runs`): the detail,
findings, narrate and compare routes and SOL's run tools. So the route and the tool leave the
same things out, and nothing is computed, or sent to a model, from hidden hardware. That
includes what a kept snapshot tells of it: the robot's recorded configuration is read without
the rows that wired a hidden part.

A recording of a real session also keeps the devices that are none of its parts' for its
recorder (`recorder_only_devices`): an unresolved device is its session owner's alone on the
bench (docs/api/bench-sessions.md §6), and in a run the capture took it only from its recorder's
own sessions.

The generic artifact routes serve a run's saved manifest as it is stored and can leave nothing
out, so they ask here whether the reader may have it at all (`raw_manifest_withheld`): never
when a read through `load_visible` would be refused or would leave something out.

The reader is the bound read scope's viewer (`current_scope`): a route's caller, or the member a
tool bound. The system view hides nothing.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from solus_api.core.errors import APIError
from solus_api.graph.read_scope import current_scope
from solus_api.livebench.runs import store
from solus_api.livebench.runs.models import (
    RevisionSnapshot,
    RunManifest,
    RunSummary,
    manifest_devices,
)
from solus_api.livebench.runs.recording_types import RunRecording
from solus_api.livebench.runs.video_device_totals import seen_video_totals

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from solus_api.models import GraphEntity
    from solus_api.storage import ArtifactStore

#: The lists of a comparison whose items name hardware (`analysis.compare`).
COMPARED_LISTS: Final = (
    "config_changes",
    "divergences",
    "finding_deltas",
    "clamp_attributions",
    "insufficient",
)


@dataclass(frozen=True)
class VideoSight:
    """What of a run's video totals a reader may read (`recording_seen`): `whole` (`video_whole`)
    the five stored totals; else only those of `cameras`, the devices of the `camera` rows their
    visible manifest lists (P5b, decision 34). `nothing_withheld` (P7-14): the reader's manifest
    keeps every part, device and sensor row of the stored one, camera or not: who may read what
    only a reader of the whole run may (the run's `model_calls`)."""

    whole: bool
    cameras: frozenset[str] = frozenset()
    nothing_withheld: bool = False


@dataclass(frozen=True)
class VisibleRuns:
    """Runs read together as one reader may read them, in the order asked. `withheld` is what
    names the hardware left out, as text: the ids hidden from the reader and the device ids of
    the hidden parts these runs recorded. Empty when nothing is hidden. `video_whole`: per run,
    what of its video totals the reader may read (`video_sight`)."""

    manifests: tuple[RunManifest, ...]
    withheld: frozenset[str]
    video_whole: tuple[VideoSight, ...] = ()


def hidden_texts(manifests: Sequence[RunManifest], hidden: frozenset[UUID]) -> frozenset[str]:
    """What names hidden hardware in these runs, as text: the hidden ids and the device ids of
    the hidden parts any of the runs recorded. Empty when nothing is hidden."""
    if not hidden:
        return frozenset()
    devices = {
        part.device_id for run in manifests for part in run.parts if part.entity_id in hidden
    }
    return frozenset({str(entity_id) for entity_id in hidden} | devices)


def _ids_named(text: str, hidden: frozenset[str]) -> bool:
    """Whether `text` holds the id of hidden hardware (`hidden`: the ids as lower-case text),
    found as a save lists them in the record (`store.ids_in`)."""
    return not hidden.isdisjoint(store.ids_in(text))


def _is_hidden(value: object, hidden: frozenset[str]) -> bool:
    return isinstance(value, str) and value.lower() in hidden


def _record_path(path: str, moved: Mapping[str, int], hidden: frozenset[str]) -> str | None:
    """Where a configuration's record of `path` sits once its bus rows have moved (`moved`: a
    kept row's old place to its new one). None for the record of a dropped row or of a hidden
    part."""
    head, _, rest = path.partition(".")
    place, _, leaf = rest.partition(".")
    if head == "parts":
        return None if place.lower() in hidden else path
    if head != "bus_map" or not rest:
        return path
    if place not in moved:
        return None
    return f"bus_map.{moved[place]}" + (f".{leaf}" if leaf else "")


def _config_without(document: Mapping[str, Any], hidden: frozenset[str]) -> dict[str, Any]:
    """A stored configuration (hardware/config.py) without the hidden parts: no bus row wired to
    one, no entry of one under `parts`, and no record of either. The records of the rows that
    stay follow them to their new places. A copy."""
    cleaned = dict(document)
    rows, parts, records = (document.get(key) for key in ("bus_map", "parts", "provenance"))
    moved: dict[str, int] = {}
    if isinstance(rows, list):
        wired = (row.get("part_entity_id") if isinstance(row, Mapping) else None for row in rows)
        kept = [place for place, part in enumerate(wired) if not _is_hidden(part, hidden)]
        moved = {str(old): new for new, old in enumerate(kept)}
        cleaned["bus_map"] = [rows[place] for place in kept]
    if isinstance(parts, Mapping):
        cleaned["parts"] = {key: held for key, held in parts.items() if key.lower() not in hidden}
    if isinstance(records, Mapping):
        paths = ((_record_path(path, moved, hidden), record) for path, record in records.items())
        cleaned["provenance"] = {path: record for path, record in paths if path is not None}
    return cleaned


def _data_without(data: str, hidden: frozenset[str]) -> str | None:
    """A kept snapshot's data without the hidden parts it names. None when it is not a JSON
    object, when it still names one after the known places are cleaned, or when it would outgrow
    the stored text (so it fits wherever that fitted): data that cannot be cleaned is withheld,
    never answered (fail closed)."""
    try:
        document = json.loads(data)
        if not isinstance(document, dict):
            return None
        cleaned = json.dumps(_config_without(document, hidden), allow_nan=False)
    except (ValueError, RecursionError):
        return None
    return None if len(cleaned) > len(data) or _ids_named(cleaned, hidden) else cleaned


def _snapshots_without(
    snapshots: Sequence[RevisionSnapshot], hidden: frozenset[UUID]
) -> list[RevisionSnapshot]:
    """The snapshots of the hardware the reader may see. One whose data names hidden hardware (a
    robot's or a board's accepted configuration that wired a part since hidden) is answered
    without it (`_data_without`); every other one is the stored snapshot."""
    texts = frozenset(str(entity_id) for entity_id in hidden)
    return [
        snap.model_copy(update={"data": _data_without(snap.data, texts)})
        if snap.data is not None and _ids_named(snap.data, texts)
        else snap
        for snap in snapshots
        if snap.entity_id not in hidden
    ]


def without_hidden(
    manifest: RunManifest, hidden: frozenset[UUID], devices: frozenset[str] = frozenset()
) -> RunManifest:
    """The manifest as the reader may read it: no part, snapshot or finding of hardware hidden
    from them, no row of a kept configuration snapshot that names it (`_snapshots_without`), no
    revision row of a hidden subject, no packet, sensor file, clock row, `devices` entry or
    overview row of a dropped part's device (or of `devices`: a hidden part's in a run read
    beside this one, and the run's recorder's alone, `recorder_only_devices`), and no hidden id
    in `subject.part_ids`. Segment rows name no device, so they are kept whole: the recording's
    reader decodes only the visible manifest's `devices`. A copy; the stored manifest is not
    touched. Nothing hidden answers the manifest itself."""
    if not hidden and not devices:
        return manifest
    dropped = devices | {part.device_id for part in manifest.parts if part.entity_id in hidden}
    subject = manifest.subject
    if subject is not None:
        seen = [part for part in subject.part_ids if part not in hidden]
        subject = subject.model_copy(update={"part_ids": seen})
    return manifest.model_copy(
        update={
            "subject": subject,
            "parts": [part for part in manifest.parts if part.entity_id not in hidden],
            "snapshots": _snapshots_without(manifest.snapshots, hidden),
            "findings": [f for f in manifest.findings if not hidden & set(f.subjects)],
            "revisions": [row for row in manifest.revisions if row.subject_id not in hidden],
            **_device_rows_without(manifest, dropped),
        }
    )


def _device_rows_without(manifest: RunManifest, dropped: frozenset[str]) -> dict[str, Any]:
    """The manifest's lists that are kept per device, without the `dropped` devices'."""
    return {
        "packets": [packet for packet in manifest.packets if packet.device_id not in dropped],
        "sensors": [sensor for sensor in manifest.sensors if sensor.device_id not in dropped],
        "clocks": [row for row in manifest.clocks if row.device_id not in dropped],
        "devices": [device for device in manifest.devices if device not in dropped],
        "overview": [row for row in manifest.overview if row.device_id not in dropped],
    }


def compared_unhidden(result: Mapping[str, Any], hidden: frozenset[str]) -> dict[str, Any]:
    """The comparison as the reader may read it: no item naming hidden hardware (`hidden` holds
    its entity ids and device ids as text) and no residual of a hidden part. A copy. The
    manifests compared are already read without hidden hardware; this is the second check."""
    if not hidden:
        return dict(result)

    def kept(item: Mapping[str, Any]) -> bool:
        named = {item.get("entity_id"), item.get("device_id"), *item.get("subjects", ())}
        return not hidden & named

    lists = {key: [item for item in result.get(key) or () if kept(item)] for key in COMPARED_LISTS}
    evidence = result.get("evidence")
    if not evidence or "residuals" not in evidence:
        return {**result, **lists}
    residuals = {part: held for part, held in evidence["residuals"].items() if part not in hidden}
    return {**result, **lists, "evidence": {**evidence, "residuals": residuals}}


def summary_without_hidden[Run: RunSummary](info: Run, hidden: frozenset[UUID]) -> Run:
    """The summary as the reader may read it: `subject.part_ids` names no hidden part, so a
    count of them is of the parts the reader may see. A copy; nothing hidden answers `info`."""
    subject = info.subject
    if subject is None or not hidden.intersection(subject.part_ids):
        return info
    seen = [part for part in subject.part_ids if part not in hidden]
    return info.model_copy(update={"subject": subject.model_copy(update={"part_ids": seen})})


def _withheld_sizes(manifest: RunManifest) -> tuple[int, int, int]:
    """What `without_hidden` can leave out of a manifest, counted: its parts, its devices
    (`manifest_devices`) and its sensor rows."""
    return len(manifest.parts), len(manifest_devices(manifest)), len(manifest.sensors)


def _nothing_withheld(stored: RunManifest, visible: RunManifest) -> bool:
    """Whether `visible`, the manifest as the reader reads it, keeps every part, device and
    sensor row of the `stored` one."""
    return _withheld_sizes(visible) == _withheld_sizes(stored)


def video_whole(stored: RunManifest, visible: RunManifest) -> bool:
    """Whether the reader of `visible` may read the run's video totals: the `stored` manifest
    lists a `camera` row, and nothing of the run is withheld from the reader (`visible`, read
    from it by `without_hidden`, keeps every part, device and sensor row). The totals also count
    a stream that has no listed row (entry 13), whose device the capture lists among the run's
    devices from its first open (`RunCaptureManager.video_sink`)."""
    listed = any(row.kind == "camera" for row in stored.sensors)
    return listed and _nothing_withheld(stored, visible)


def video_sight(stored: RunManifest, visible: RunManifest) -> VideoSight:
    """What the reader of `visible` may read of the run: whole (`video_whole`), the devices of
    the `camera` rows `visible` lists, and whether nothing of the run is withheld from them,
    whether or not it has a camera (`VideoSight.nothing_withheld`)."""
    cameras = frozenset(row.device_id for row in visible.sensors if row.kind == "camera")
    return VideoSight(video_whole(stored, visible), cameras, _nothing_withheld(stored, visible))


def recording_seen(recording: RunRecording | None, seen: VideoSight | bool) -> RunRecording | None:
    """The record's `recording` as the reader may read it (P5 1.7, P5b decision 34). Its five
    `sensor_*` fields are the run's totals over every stream, a stream with no listed row too, so
    only a reader from whom nothing of the run is withheld (`seen.whole`; a bare bool is it with
    no camera seen) reads them as stored. Any other reader reads the totals of the cameras they
    see, from the record's per-camera share (`seen_video_totals`): one who sees no camera learns
    nothing of its video, one who sees one camera of two reads that camera's own, and a run with
    no share (recorded before P5b) reads the defaults. The share itself is never answered. A
    copy; else unchanged."""
    if recording is None:
        return None
    sight = seen if isinstance(seen, VideoSight) else VideoSight(seen)
    shown = recording.model_copy(update={"sensor_devices": None, "source": None})
    if sight.whole:
        return shown
    totals = seen_video_totals(recording.sensor_devices or [], sight.cameras)
    return shown.model_copy(update=totals)


async def visible_summary(session: AsyncSession, entity: GraphEntity) -> store.RunRead:
    """The run's summary as the bound reader may read it (`summary_without_hidden`): what a
    route that answers one run's summary answers."""
    hidden = await current_scope(entity.project_id).hidden_ids(session)
    return summary_without_hidden(store.summary(entity), hidden)


def _recorded_by(entity: GraphEntity, viewer_id: UUID) -> bool:
    """Whether `viewer_id` recorded the run. A record that names no recorder was recorded by
    nobody: only the system reads what is the recorder's alone."""
    return entity.attrs.get(store.RECORDED_BY) == str(viewer_id)


def recorder_only_devices(
    entity: GraphEntity, manifest: RunManifest, viewer_id: UUID | None
) -> frozenset[str]:
    """The devices of `manifest` whose data `viewer_id` may not read: in a recording of a real
    session (`store.keeps_unmapped_private`), every device the run took that is none of its
    parts' (`store.unmapped_devices`, from `devices`: also one whose packets all fell out of the
    sample), for anyone but the run's recorder. None for the recorder, for the system view, and
    in a simulated or imported run."""
    if viewer_id is None or _recorded_by(entity, viewer_id):
        return frozenset()
    if not store.keeps_unmapped_private(entity.attrs):
        return frozenset()
    return store.unmapped_devices(manifest)


def _recorder_only_held(entity: GraphEntity, viewer_id: UUID) -> bool:
    """Whether the run's saved manifest holds packets `viewer_id` may not read for being its
    recorder's alone: the record's marker says. A record saved before the marker says nothing,
    and is taken to hold them when it is a recording of a real session."""
    marked = entity.attrs.get(store.RECORDER_ONLY)
    if marked is False or _recorded_by(entity, viewer_id):
        return False
    return marked is True or store.keeps_unmapped_private(entity.attrs)


async def raw_manifest_withheld(session: AsyncSession, entity: GraphEntity) -> bool:
    """Whether the bound reader may NOT have the run's saved manifest as it is stored: what the
    generic artifact routes ask of a checkpoint or a filed manifest. Withheld whenever a read
    through `load_visible` would be refused or would leave something out, decided from the
    record alone, and whenever the record cannot tell (fail closed):

    - the run is not the reader's to read (`store.record`: its flags, `only_for`, a hidden root);
    - its manifest holds packets only its recorder may read (`_recorder_only_held`);
    - an entity the manifest names is hidden from the reader (`store.manifest_ids`), or the
      record does not list them and anything in the project is hidden from the reader.

    The reader still reads the run through the run routes. The system view withholds nothing."""
    scope = current_scope(entity.project_id)
    if scope.viewer_id is None:
        return False
    try:
        await store.record(session, entity.project_id, entity.id)
    except APIError:
        return True
    if _recorder_only_held(entity, scope.viewer_id):
        return True
    hidden = await scope.hidden_ids(session)
    if not hidden:
        return False
    named = store.manifest_ids(entity)
    return named is None or not hidden.isdisjoint(named)


#: How many checkpoints in a row a reader follows before it gives up (they are 2 s apart).
_RELOADS: Final = 3


async def _current_manifest(
    session: AsyncSession,
    artifacts: ArtifactStore,
    entity: GraphEntity,
    user_id: UUID,
    ttl_seconds: int,
) -> RunManifest:
    """`store.load`, again for a running record whose manifest was replaced: each save retires
    the checkpoint before it, so one that landed between the caller's read of the record and this
    load took the manifest the record named. The record is read again, the reader's right to it
    judged again (`store.record`), and the manifest it now names loaded, for at most `_RELOADS`
    checkpoints in a row. A manifest that is gone with no new one named keeps its 404."""
    for _ in range(_RELOADS):
        named = entity.attrs.get("checkpoint_id")
        try:
            return await store.load(session, artifacts, entity, user_id, ttl_seconds)
        except APIError as gone:
            if gone.status_code != 404 or store.summary(entity).status != "running":
                raise
            await session.refresh(entity)
            await store.record(session, entity.project_id, entity.id)
            if entity.attrs.get("checkpoint_id") == named:
                raise
    return await store.load(session, artifacts, entity, user_id, ttl_seconds)


async def load_visible_runs(
    session: AsyncSession,
    artifacts: ArtifactStore,
    entities: Sequence[GraphEntity],
    user_id: UUID,
    ttl_seconds: int,
) -> VisibleRuns:
    """The manifests of runs of one project read together (a comparison), as the bound reader may
    read them (`without_hidden`). A device that is a hidden part's in one of them is left out of
    all of them. The caller has read each record through `store.record`."""
    stored = [
        await _current_manifest(session, artifacts, entity, user_id, ttl_seconds)
        for entity in entities
    ]
    if not entities:
        return VisibleRuns((), frozenset())
    scope = current_scope(entities[0].project_id)
    hidden = await scope.hidden_ids(session)
    named = hidden_texts(stored, hidden)
    read = tuple(
        without_hidden(run, hidden, named | recorder_only_devices(entity, run, scope.viewer_id))
        for entity, run in zip(entities, stored, strict=True)
    )
    sights = tuple(video_sight(run, seen) for run, seen in zip(stored, read, strict=True))
    return VisibleRuns(read, named, sights)


async def load_visible(
    session: AsyncSession,
    artifacts: ArtifactStore,
    entity: GraphEntity,
    user_id: UUID,
    ttl_seconds: int,
) -> RunManifest:
    """One run's manifest as the bound reader may read it: the one loader every read of a run's
    manifest shares."""
    runs = await load_visible_runs(session, artifacts, [entity], user_id, ttl_seconds)
    return runs.manifests[0]
