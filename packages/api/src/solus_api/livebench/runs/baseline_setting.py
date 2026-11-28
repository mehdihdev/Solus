"""SOLUSDEV-330 P1-11 — making a recorded run the baseline of its subject
(docs/api/bench-runs.md, "Baseline").

Two steps, so a card can show what will be written before it is: `plan_baseline` reads the run
as the caller, through a `RunSignalReader`, and lists a measured band per qualifying channel of
each part, the bands each part holds now and the baseline run it unmarks; `apply_baseline`
writes exactly that plan under the project lock. `baseline_fingerprint` names a plan, so a
confirmation can tell that the run or its parts changed between the card and the approval.

One baseline per `subject_key` (the run's root, or the hash of a rootless run's parts); a run
stored before P1 is matched by its `summary.robot_id`, as `store.baseline_for` reads it.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from solus_api.core.errors import APIError
from solus_api.graph.read_scope import current_scope
from solus_api.livebench.findings.measure_limits import SIGNATURE
from solus_api.livebench.findings.measured_bands import (
    MAX_MEASURED_CHANNELS,
    MeasuredBand,
    band_of_samples,
    read_measured,
    write_measured,
)
from solus_api.livebench.runs import store
from solus_api.livebench.runs.models import RunManifest, RunSummary
from solus_api.livebench.runs.run_signal_reader import manifest_part_channels
from solus_api.livebench.runs.run_signal_types import ChannelSamples, RunSignalReader
from solus_api.models import GraphEntity, User
from solus_api.services.events import emit_event
from solus_api.services.solus_graph import lock_project
from solus_api.storage import ArtifactStore

logger = logging.getLogger(__name__)

BASELINE_SET_EVENT: Final = "bench.baseline_set"


@dataclass(frozen=True)
class PartBands:
    """What a baseline writes on one part: `bands` by channel name (at most
    `MAX_MEASURED_CHANNELS`, the first by name), over the bands it holds now (`before`)."""

    part_id: UUID
    name: str
    bands: Mapping[str, MeasuredBand]
    before: Mapping[str, MeasuredBand]


@dataclass(frozen=True)
class BaselinePlan:
    """What making `run` the baseline writes: the parts with at least one band, and the runs of
    the same `subject_key` it unmarks."""

    run: store.RunRead
    subject_key: str
    replaces: tuple[UUID, ...]
    parts: tuple[PartBands, ...]


def _refuse_running(info: RunSummary) -> None:
    """A running run's next checkpoint rewrites its record whole, the mark with it. On the
    route, which closes a lost run first (review S5.1), a run that reads `running` here is one a
    capture holds."""
    if info.status == "running":
        raise APIError(409, "run_active", "Stop the run before marking it as the baseline")


def _refuse_nothing_mapped(info: RunSummary) -> None:
    """A recording with no robot and no part mapped hashes the empty part list (P6 1.12)."""
    subject = store.run_subject(info)
    if subject.kind == "recording" and not subject.part_ids and info.robot_id is None:
        message = "A recording with no part mapped to it cannot be a baseline."
        raise APIError(409, "nothing_to_baseline", message)


def _baseline_part_ids(
    subject_parts: Sequence[UUID], part_ids: Sequence[UUID] | None
) -> list[UUID]:
    """The parts a plan covers: every part of the run's subject, or the named subset of it."""
    if part_ids is None:
        return list(subject_parts)
    named = list(dict.fromkeys(part_ids))
    if not named or not set(named) <= set(subject_parts):
        raise APIError(422, "validation_error", "Name parts this run recorded")
    return named


async def _baseline_parts(
    db: AsyncSession, project_id: UUID, ids: Sequence[UUID], *, named: bool, lock: bool = False
) -> dict[UUID, GraphEntity]:
    """The live part rows of `ids`, in that order, read as the caller (the bound scope). A part
    hidden from the caller is 404; a part deleted since the run is 404 when it was named, and
    left out when the plan covers the whole subject."""
    query = select(GraphEntity).where(
        GraphEntity.project_id == project_id,
        GraphEntity.id.in_(ids),
        GraphEntity.deleted_at.is_(None),
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    rows = {row.id: row for row in await db.scalars(query)}
    scope = current_scope(project_id)
    missing = [part for part in ids if part not in rows]
    if any(scope.hides(row.attrs) for row in rows.values()) or (missing and named):
        raise APIError(404, "not_found", "Part not found")
    if missing:
        logger.info("baseline leaves out deleted parts project=%s parts=%s", project_id, missing)
    return {part: rows[part] for part in ids if part in rows}


def _channel_band(samples: ChannelSamples, run_id: UUID) -> MeasuredBand | None:
    """The band one channel's samples give (`band_of_samples`: every sample the reader read);
    None with two units, too few samples, or a value a band cannot carry (a unit past its
    length)."""
    found = band_of_samples(samples)
    if found is None or samples.last_at is None:
        return None
    lo, hi, hz, unit = found
    try:
        return MeasuredBand(
            lo=lo,
            hi=hi,
            hz=hz,
            unit=unit,
            n=len(samples.values),
            run_id=run_id,
            measured_at=samples.last_at,
            truncated=samples.truncated,
        )
    except ValidationError:
        logger.warning("baseline channel gives no band it can keep run=%s unit=%r", run_id, unit)
        return None


async def _planned_channels(
    manifest: RunManifest, parts: Mapping[UUID, GraphEntity]
) -> dict[UUID, list[tuple[str, str]]]:
    """Each part's first `MAX_MEASURED_CHANNELS` channels by name as (channel name, device),
    listed from the manifest whatever the time of their samples: the ones `_part_bands` keeps,
    so the plan reads what the reader reads and never the samples of a channel it drops. A frame
    signature (`SIGNATURE`) is an identity, not a value: it gets no band and takes no slot."""
    return {
        part: [
            (name, device)
            for name, device in await manifest_part_channels(manifest, part)
            if name.rsplit(".", 1)[-1] != SIGNATURE
        ][:MAX_MEASURED_CHANNELS]
        for part in parts
    }


def _part_bands(
    part: GraphEntity,
    channels: Sequence[tuple[str, str]],
    samples: Mapping[tuple[str, str], ChannelSamples],
    run_id: UUID,
) -> PartBands:
    """The part's bands, the first `MAX_MEASURED_CHANNELS` qualifying channels by name, so the
    plan never lists a band the write would drop."""
    bands: dict[str, MeasuredBand] = {}
    for name, device in channels:
        if len(bands) == MAX_MEASURED_CHANNELS:
            break
        band = _channel_band(samples[(device, name)], run_id)
        if band is not None:
            bands[name] = band
    return PartBands(part.id, part.name, bands, read_measured(part.attrs))


def _of_subject_key(key: str) -> ColumnElement[bool]:
    """Runs of one subject key; a run stored before P1 by the robot its summary names."""
    return or_(
        GraphEntity.attrs["subject_key"].astext == key,
        GraphEntity.attrs["summary"]["robot_id"].astext == key,
    )


async def _marked_baselines(
    db: AsyncSession, project_id: UUID, key: str, run_id: UUID, *, lock: bool = False
) -> list[GraphEntity]:
    """The other live runs marked as the baseline of `key`; with `lock`, read again under their
    row locks, so the rewrite that unmarks them keeps what another writer just committed (a
    pin, a counted model call)."""
    query = (
        select(GraphEntity)
        .where(
            GraphEntity.project_id == project_id,
            GraphEntity.kind == store.RUN_KIND,
            GraphEntity.origin == "system",
            GraphEntity.deleted_at.is_(None),
            GraphEntity.id != run_id,
            GraphEntity.attrs["baseline"].astext == "true",
            _of_subject_key(key),
        )
        .order_by(GraphEntity.id)
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return list(await db.scalars(query))


def _run_subject_key(entity: GraphEntity, info: RunSummary) -> str:
    """The key the record states, else the one its summary's subject gives (a run stored
    before P1)."""
    held = entity.attrs.get("subject_key")
    return held if isinstance(held, str) and held else store.subject_key(store.run_subject(info))


async def plan_baseline(
    db: AsyncSession,
    reader: RunSignalReader,
    artifacts: ArtifactStore,
    project_id: UUID,
    user_id: UUID,
    run_id: UUID,
    part_ids: Sequence[UUID] | None,
    *,
    ttl_seconds: int,
) -> BaselinePlan:
    """What making the run the baseline would write, read as the caller (the bound scope). Writes
    nothing. 404 for a run or part out of reach, 409 `run_active`, 422 `validation_error` for
    `part_ids` outside the run's subject, 422 `no_band` when no channel qualifies."""
    entity = await store.record(db, project_id, run_id)
    info = store.summary(entity)
    _refuse_running(info)
    _refuse_nothing_mapped(info)
    manifest = await store.load(db, artifacts, entity, user_id, ttl_seconds)
    subject = store.one_subject(info, manifest)
    wanted = _baseline_part_ids(subject.part_ids, part_ids)
    parts = await _baseline_parts(db, project_id, wanted, named=part_ids is not None)
    channels = await _planned_channels(manifest, parts)
    # one read for every planned channel: a recording is decoded once, its asked devices only
    keys = list(dict.fromkeys((device, name) for one in channels.values() for name, device in one))
    samples = await reader.samples_of_channels(entity, manifest, keys)
    planned = [_part_bands(row, channels[part], samples, entity.id) for part, row in parts.items()]
    kept = tuple(part for part in planned if part.bands)
    if not kept:
        raise APIError(422, "no_band", "No channel of this run has enough samples of one unit")
    key = _run_subject_key(entity, info)
    replaces = tuple(row.id for row in await _marked_baselines(db, project_id, key, run_id))
    return BaselinePlan(run=info, subject_key=key, replaces=replaces, parts=kept)


async def apply_baseline(
    db: AsyncSession, project_id: UUID, user: User, team_id: UUID | None, plan: BaselinePlan
) -> int:
    """Write `plan` under the project lock, the run and its parts read again as the caller: each
    part's bands (`write_measured`), the run marked and the other baselines of its subject key
    unmarked, `bench.baseline_set` emitted. Flushes; the caller commits and publishes one
    `graph.changed`. Answers how many parts changed (its `entities_updated`)."""
    await lock_project(db, project_id)
    entity = await store.record(db, project_id, plan.run.id, lock=True)
    _refuse_running(store.summary(entity))
    ids = [part.part_id for part in plan.parts]
    rows = await _baseline_parts(db, project_id, ids, named=True, lock=True)
    written = sum(1 for part in plan.parts if write_measured(rows[part.part_id], part.bands))
    previous = await _marked_baselines(db, project_id, plan.subject_key, entity.id, lock=True)
    for row in previous:
        row.attrs = {key: value for key, value in row.attrs.items() if key != "baseline"}
    if entity.attrs.get("baseline") is not True:
        entity.attrs = {**entity.attrs, "baseline": True}
    replaced = [str(row.id) for row in previous]
    payload = {
        "run_id": str(entity.id),
        "parts": len(plan.parts),
        "bands": sum(len(part.bands) for part in plan.parts),
        "replaced": replaced,
    }
    emit_event(
        db,
        user=user,
        event_type=BASELINE_SET_EVENT,
        team_id=team_id,
        project_id=project_id,
        payload=payload,
    )
    await db.flush()
    logger.info(
        "run made baseline project=%s run=%s key=%s parts=%s written=%s unmarked=%s",
        project_id,
        entity.id,
        plan.subject_key,
        len(plan.parts),
        written,
        replaced,
    )
    return written


def baseline_fingerprint(plan: BaselinePlan) -> str:
    """The sha256 of the plan's canonical JSON: its run, its parts and their bands, and the runs
    it unmarks. Equal plans print equal; a changed band, part set or replaced run does not."""
    canonical = {
        "run": str(plan.run.id),
        "parts": [
            {
                "part_id": str(part.part_id),
                "bands": {
                    name: part.bands[name].model_dump(mode="json") for name in sorted(part.bands)
                },
            }
            for part in sorted(plan.parts, key=lambda part: str(part.part_id))
        ],
        "replaces": sorted(str(run) for run in plan.replaces),
    }
    text = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()
