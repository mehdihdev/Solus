"""SOLUSDEV-330 P7-20: a recorded look's input and its finding filed into the run (P7 spec 1.18;
bench-runs.md "Looks at a recording"). Built as the VIEWER: a part, camera or lidar hidden from
them gives no picture, scan or number, and no row's bytes are read before the visible manifest
lists it; only P6's and P5's guarded readers touch a segment; H.264 goes to the scheduler's
`StillDecoder` (1.19). A raised finding is filed for the run's recorder only (decision 17)."""

from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Final
from uuid import UUID

import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import single_line
from solus_api.agent.tools.untrusted import redact_text
from solus_api.agent.vision.look_stills import fit_still
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope, resolve_scope, system_view
from solus_api.livebench.looks import look_types as lt
from solus_api.livebench.media_units import AccessUnit
from solus_api.livebench.runs import models as rm
from solus_api.livebench.runs import run_signal_reader as rsr
from solus_api.livebench.runs import sensor_frames as sf
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.capture import run_finding_of
from solus_api.livebench.runs.recording_types import SEGMENT_READ_MAX_BYTES
from solus_api.livebench.runs.run_occurrences import merge_occurrences
from solus_api.livebench.runs.run_signal_types import SignalWindow
from solus_api.livebench.runs.run_visibility import load_visible
from solus_api.livebench.runs.video_frames import iter_video_units, units_from
from solus_api.models import Artifact, GraphEntity, utcnow
from solus_api.services.artifacts import RUN_SENSOR_TOOL, fetch_artifact_bytes
from solus_api.services.solus_graph import lock_project
from solus_api.storage import ArtifactStore

logger = logging.getLogger(__name__)

_LRC_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_LRC_SPREAD_US: Final = lt.LOOK_MOMENT_SPREAD_MS * 1000
_LRC_SCAN_BACK_US: Final = lt.LOOK_NUMBERS_WINDOW_MS * 1000  # an older scan is no scan
_LRC_POINTS: Final = 8
_LRC_SIGNALS_PER_PART: Final = 16
_LRC_UNIT_MAX_CHARS: Final = 16
_LRC_SECTOR_DEG: Final = 360.0 / lt.LOOK_SCAN_SECTORS
_LRC_H264: Final = "avc1."
_LRC_NO_SCAN: Final = lt.ScanNumbers(None, None, (None,) * lt.LOOK_SCAN_SECTORS)
_LRC_BOX: Final = (lt.LOOK_STILL_MAX_WIDTH, lt.LOOK_STILL_MAX_HEIGHT)
_LRC_FIT: Final = {"max_width": lt.LOOK_STILL_MAX_WIDTH, "max_height": lt.LOOK_STILL_MAX_HEIGHT,
                   "max_bytes": lt.LOOK_STILL_MAX_BYTES}  # fmt: skip

_LrcSample = tuple[float, str, int]  # (value, unit, age_ms)
_LrcNumbers = dict[str, dict[str, _LrcSample]]
_LrcStills = tuple[lt.LookStill, ...] | lt.LookOutcome
_LrcRow = rm.SensorReference


@dataclass(frozen=True, slots=True)
class _LrcAsk:
    artifacts: ArtifactStore
    project_id: UUID
    team_id: UUID
    viewer_id: UUID
    run_id: UUID
    at_ms: int
    part_id: UUID | None
    question: str | None
    ttl: int

    def said(self, why: str) -> None:
        logger.info("recorded look input: run=%s viewer=%s %s", self.run_id, self.viewer_id, why)

    async def build(self, db: AsyncSession,
                    decoder: lt.StillDecoder) -> lt.LookRequest | lt.LookOutcome:  # fmt: skip
        try:
            scope = await resolve_scope(db, self.project_id, self.viewer_id)
            with bind_scope(scope):
                return await self.request(db, scope, decoder)
        except APIError as error:
            if error.status_code == 404:  # a run or part hidden or unknown
                self.said(f"refused={error.code}")
                return "not_found"
            logger.warning("recorded look input failed: run=%s viewer=%s code=%s",
                           self.run_id, self.viewer_id, error.code)  # fmt: skip
            return "failed"
        except Exception as error:
            logger.warning("recorded look input failed: run=%s viewer=%s error=%s",
                           self.run_id, self.viewer_id, type(error).__name__)  # fmt: skip
            return "failed"

    async def request(self, db: AsyncSession, scope: GraphReadScope,
                      decoder: lt.StillDecoder) -> lt.LookRequest | lt.LookOutcome:  # fmt: skip
        run = await _lrc_run(db, scope, self)
        camera = None if isinstance(run, str) else run.camera()
        if isinstance(run, str) or camera is None:
            return run if isinstance(run, str) else "no_picture"
        stills = await run.stills(camera[0], decoder)
        if isinstance(stills, str) or not stills:
            return stills if isinstance(stills, str) else "no_picture"
        offered, numbers = await run.offered(camera[1])
        scan, scan_device = await run.scan()
        question = None if self.question is None else redact_text(self.question)
        return lt.LookRequest(
            project_id=self.project_id, team_id=self.team_id, billed_user=self.viewer_id,
            bucket=self.run_id, recorded=True, recording_run=None, camera=offered[0],
            offered=offered, moment=run.at, stills=stills, numbers=numbers, scan=scan,
            question=None if question is None else question[: lt.LOOK_QUESTION_MAX_CHARS],
            trigger="asked", root_id=run.visible.robot_id or camera[1],
            scan_device=scan_device)  # fmt: skip

    async def after(self, db: AsyncSession, finding: UUID) -> None:
        await file_look_finding(db, self.artifacts, project_id=self.project_id, run_id=self.run_id,
                                finding_id=finding, asker=self.viewer_id, ttl=self.ttl)  # fmt: skip


@dataclass(frozen=True, slots=True)
class RecordedLookSeam:
    """One member's `look_recording` arguments: the moment, `build`, `after_raise` (or None)."""

    moment: datetime
    build: Callable[[AsyncSession, lt.StillDecoder], Awaitable[lt.LookRequest | lt.LookOutcome]]
    after_raise: Callable[[AsyncSession, UUID], Awaitable[None]] | None


def _lrc_returns(message: bytes, kind: int) -> tuple[np.ndarray, np.ndarray]:
    """A stored scan's ranges in metres and bearings in degrees: polar (1) or points (2)."""
    if kind == 1:
        angle_min, step = np.frombuffer(message, "<f4", count=2).astype(np.float64)
        count = int.from_bytes(message[8:12], "little")
        ranges = np.frombuffer(message, "<f4", count=count, offset=12).astype(np.float64)
        return ranges, np.degrees(angle_min + step * np.arange(count))
    count = int.from_bytes(message[0:4], "little")
    flat = np.frombuffer(message, "<f4", count=count * 3, offset=4).astype(np.float64)
    x, y, z = flat[0::3], flat[1::3], flat[2::3]
    return np.sqrt(x**2 + y**2 + z**2), np.degrees(np.arctan2(y, x))


def scan_numbers(scan: sf.ScanRecord, kind: int = 1) -> lt.ScanNumbers:
    """A stored scan (`kind` 1 polar, 2 points): the closest return, its bearing (-180..180 deg),
    the closest in each 30-degree sector; NaN, inf or <= 0 is no return. Never raises."""
    try:
        ranges, bearings = _lrc_returns(scan.message, kind)
    except ValueError:
        return _LRC_NO_SCAN
    kept = np.isfinite(ranges) & np.isfinite(bearings) & (ranges > 0)
    ranges, bearings = ranges[kept], bearings[kept]
    if not ranges.size:
        return _LRC_NO_SCAN
    nearest = int(ranges.argmin())
    bearing = (float(bearings[nearest]) + 180.0) % 360.0 - 180.0
    sector = (np.mod(bearings, 360.0) // _LRC_SECTOR_DEG).astype(int) % lt.LOOK_SCAN_SECTORS
    each = [ranges[sector == n] for n in range(lt.LOOK_SCAN_SECTORS)]
    sectors = tuple(round(float(held.min()), 3) if held.size else None for held in each)
    return lt.ScanNumbers(round(float(ranges[nearest]), 3), round(bearing, 3), sectors)


def _lrc_off(row: _LrcRow, at: datetime) -> timedelta:
    held = row.segment  # how far the moment lies outside the row's segment (zero inside it)
    return timedelta.max if held is None else max(held.from_at - at, at - held.to_at, timedelta(0))


def _lrc_pictures(data: bytes, row: _LrcRow, at_us: int) -> list[AccessUnit]:
    """The picture nearest the moment, then those nearest 1 s before and after, each once."""
    codec, spread = sf.IMAGE_CODEC_BYTES[row.segment.codec if row.segment else ""], _LRC_SPREAD_US
    left = list(sf.iter_image_units(data, device_id=row.device_id, codec=codec,
                                    start_us=at_us - spread, end_us=at_us + spread))  # fmt: skip
    picked: list[AccessUnit] = []
    for target in (at_us, at_us - spread, at_us + spread):
        nearest = min(left, key=lambda unit: abs(unit.capture_us - target), default=None)
        if nearest is not None:
            left, picked = [u for u in left if u is not nearest], [*picked, nearest]
    return sorted(picked, key=lambda unit: unit.capture_us)


async def _lrc_fitted(pictures: Sequence[tuple[int, bytes]]) -> tuple[lt.LookStill, ...]:
    """Each picture through the look's still check; one that fails it is dropped."""
    fitted = [await asyncio.to_thread(partial(fit_still, raw, at_us=at_us, **_LRC_FIT))
              for at_us, raw in pictures]  # fmt: skip
    return tuple(still for still in fitted if still is not None)


def _lrc_samples(window: SignalWindow, run: _LrcRun) -> dict[UUID, dict[str, _LrcSample]]:
    """part -> signal -> the newest bucket at or before the moment: its middle, unit and age."""
    at_ms = round((run.at - (window.t0 or run.visible.started_at)) / timedelta(milliseconds=1))
    found: dict[UUID, dict[str, _LrcSample]] = {}
    for series in window.series:
        held = {} if series.part_id is None else found.get(series.part_id, {})
        before = [n for n, t in enumerate(series.t_ms) if t <= at_ms]
        value = (series.lo[before[-1]] + series.hi[before[-1]]) / 2 if before else math.nan
        if series.part_id is None or not math.isfinite(value) or len(held) >= _LRC_SIGNALS_PER_PART:
            continue
        age = max(0, at_ms - (series.t_ms[before[-1]] + window.bucket_ms - 1))  # 0: in its bucket
        unit = single_line(series.unit or "", _LRC_UNIT_MAX_CHARS)
        found[series.part_id] = {**held, series.signal: (float(value), unit, age)}
    return found


def _lrc_numbered(offered: Sequence[lt.OfferedPart],
                  samples: Mapping[UUID, Mapping[str, _LrcSample]]) -> _LrcNumbers:  # fmt: skip
    """label -> signal -> sample: at most 64 channels and 4 KiB of JSON."""
    numbers: _LrcNumbers = {}
    for part in offered:
        for signal, sample in samples.get(part.part_id, {}).items():
            trial = {**numbers, part.label: {**numbers.get(part.label, {}), signal: sample}}
            count = sum(len(signals) for signals in trial.values())
            if count > lt.LOOK_NUMBERS_MAX_CHANNELS or len(json.dumps(trial)) > lt.LOOK_NUMBERS_MAX_BYTES:  # fmt: skip  # noqa: E501
                return numbers
            numbers = trial
    return numbers


@dataclass(frozen=True, slots=True)
class _LrcRun:
    """The run as the viewer reads it (its session and ask), the moment (and in µs), names."""

    db: AsyncSession
    ask: _LrcAsk
    entity: GraphEntity
    visible: rm.RunManifest
    at: datetime
    at_us: int
    names: Mapping[UUID, str]

    def camera(self) -> tuple[_LrcRow, UUID] | None:
        """The asked (else the first) camera part's visible row nearest the moment, and its part."""
        owner = {p.device_id: p.entity_id for p in self.visible.parts if p.entity_id in self.names}
        rows = [(r, owner[r.device_id]) for r in self.visible.sensors if r.device_id in owner
                and r.kind == "camera" and r.segment is not None]  # fmt: skip
        asked = [pair for pair in rows if pair[1] == self.ask.part_id] or rows
        mine = [pair for pair in asked if pair[1] == asked[0][1]] if asked else []
        return min(mine, key=lambda pair: _lrc_off(pair[0], self.at), default=None)

    async def segment(self, row: _LrcRow) -> bytes | None:
        """A listed row's segment once the record holds it as a run sensor file (the row first)."""
        held, found = self.entity.attrs.get(run_store.SENSOR_IDS), await self.db.get(Artifact, row.artifact_id)  # fmt: skip  # noqa: E501
        ours = isinstance(held, list) and str(row.artifact_id) in held
        if not ours or found is None or found.source_tool != RUN_SENSOR_TOOL:
            self.ask.said(f"segment={row.artifact_id} refused=not the record's sensor file")
            return None
        try:
            with system_view():
                _, data = await fetch_artifact_bytes(
                    self.db, self.ask.artifacts, project_id=self.entity.project_id,
                    artifact_id=row.artifact_id, requester_id=self.ask.viewer_id,
                    ttl_seconds=self.ask.ttl, max_bytes=SEGMENT_READ_MAX_BYTES)  # fmt: skip
        except APIError as error:
            self.ask.said(f"segment={row.artifact_id} unreadable={error.code}")
            return None
        return data

    async def decoded(self, data: bytes, camera: _LrcRow, decoder: lt.StillDecoder) -> _LrcStills:
        """H.264 units from the last key unit at or before the earliest wanted time to the latest
        (P5's `units_from`) to the decoder; a stretch past its bounds is no picture, no child."""
        want = (self.at_us - _LRC_SPREAD_US, self.at_us, self.at_us + _LRC_SPREAD_US)
        read = iter_video_units(data, device_id=camera.device_id, end_us=want[-1])
        units = await asyncio.to_thread(units_from, read, from_us=want[0], to_us=want[-1])
        size = sum(len(unit.payload) for unit in units)
        if not units or len(units) > lt.DECODE_MAX_UNITS or size > lt.DECODE_MAX_INPUT_BYTES:
            self.ask.said(f"video units={len(units)} refused=none or too long")
            return "no_picture"
        scope = lt.DecodeScope(self.ask.viewer_id, self.ask.run_id, camera.artifact_id)
        await self.db.commit()  # read-only: no pooled connection idles in a transaction across
        # the child (expire_on_commit=False keeps what was read; later reads begin anew)
        answer = await decoder.decode(lt.DecodeRequest(scope, tuple(units), want, *_LRC_BOX))
        if isinstance(answer, lt.DecodeRefusal):
            self.ask.said(f"decoder refused={answer.reason}")
            return "h264_unavailable" if answer.reason == "unavailable" else "no_picture"
        return await _lrc_fitted([(still.at_us, still.jpeg) for still in answer])

    async def stills(self, camera: _LrcRow, decoder: lt.StillDecoder) -> _LrcStills:
        codec = camera.segment.codec if camera.segment is not None else ""
        is_video = codec.startswith(_LRC_H264)
        data = await self.segment(camera) if is_video or codec in sf.IMAGE_CODEC_BYTES else None
        if data is None:
            return "no_picture"
        try:
            if is_video:
                return await self.decoded(data, camera, decoder)
            units = await asyncio.to_thread(_lrc_pictures, data, camera, self.at_us)
        except ValueError as error:  # the guard's refusal, naming no byte
            self.ask.said(f"segment={camera.artifact_id} unreadable={error}")
            return "no_picture"
        return await _lrc_fitted([(unit.capture_us, unit.payload) for unit in units])

    async def scan(self) -> tuple[lt.ScanNumbers | None, str | None]:
        """The scan at or before the moment of the visible lidar row nearest in time, and the
        device it is of; (None, None): none."""
        rows = [r for r in self.visible.sensors if r.kind == "lidar" and r.segment is not None
                and r.segment.codec in sf.SCAN_KINDS]  # fmt: skip
        row = min(rows, key=lambda r: _lrc_off(r, self.at), default=None)
        data = None if row is None else await self.segment(row)
        if row is None or row.segment is None or data is None:
            return None, None
        at_us, kind = self.at_us, sf.SCAN_KINDS[row.segment.codec]
        read = sf.iter_scans(data, device_id=row.device_id, kind=kind,
                             start_us=at_us - _LRC_SCAN_BACK_US, end_us=at_us)  # fmt: skip
        scans = sf.scans_at(read, from_us=at_us, to_us=None)  # both lazy: read in the thread
        try:
            last = await asyncio.to_thread(next, scans, None)
        except ValueError as error:
            self.ask.said(f"segment={row.artifact_id} unreadable={error}")
            return None, None
        return (None, None) if last is None else (scan_numbers(last, kind), row.device_id)

    async def window(self, parts: Sequence[UUID]) -> SignalWindow | None:
        """`parts`' window, 2 s either side of the moment on its own axis (`recorded_origin`)."""
        offset = round((self.at - rsr.recorded_origin(self.visible)) / timedelta(milliseconds=1))
        reach, ask = lt.LOOK_NUMBERS_WINDOW_MS, self.ask
        fetch = rsr.segment_fetcher(self.db, ask.artifacts, self.entity, user_id=ask.viewer_id,
                                    ttl_seconds=ask.ttl)  # fmt: skip
        try:
            return await rsr.RecordedRunReader(fetch).window(
                self.entity, self.visible, part_ids=list(parts), signals=None, points=_LRC_POINTS,
                from_ms=max(0, offset - reach), to_ms=offset + reach)  # fmt: skip
        except (APIError, ValueError) as error:
            ask.said(f"numbers unread={type(error).__name__}")
            return None

    async def offered(self, camera: UUID) -> tuple[tuple[lt.OfferedPart, ...], _LrcNumbers]:
        """The camera as P1, then the visible parts with signals in the window (8 at most)."""
        parts = [p for p in dict.fromkeys([camera, *(p.entity_id for p in self.visible.parts)])
                 if p in self.names]  # fmt: skip
        window = await self.window(parts)
        samples = {} if window is None else _lrc_samples(window, self)
        chosen = [camera, *(p for p in parts if p != camera and p in samples)]
        offered = tuple(lt.OfferedPart(label=f"P{n}", part_id=p, name=self.names[p] or "part")
                        for n, p in enumerate(chosen[: lt.LOOK_OFFERED_PARTS_MAX], 1))  # fmt: skip
        return offered, _lrc_numbered(offered, samples)


async def _lrc_run(db: AsyncSession, scope: GraphReadScope,
                   ask: _LrcAsk) -> _LrcRun | lt.LookOutcome:  # fmt: skip
    entity = await run_store.record(db, ask.project_id, ask.run_id)
    visible = await load_visible(db, ask.artifacts, entity, ask.viewer_id, ask.ttl)
    info = run_store.summary(entity)
    at = info.started_at + timedelta(milliseconds=ask.at_ms)
    ids = [*([] if ask.part_id is None else [ask.part_id]), *(p.entity_id for p in visible.parts)]
    rows = await db.execute(select(GraphEntity.id, GraphEntity.name).where(
        GraphEntity.id.in_(list(dict.fromkeys(ids))), GraphEntity.deleted_at.is_(None),
        scope.entity_predicate()))  # fmt: skip
    names = {row.id: single_line(redact_text(row.name), lt.LOOK_NAME_MAX_CHARS) for row in rows}
    if ask.part_id is not None and ask.part_id not in names:
        return "not_found"
    if info.ended_at is not None and at > info.ended_at:
        return "no_picture"
    at_us = (at - _LRC_EPOCH) // timedelta(microseconds=1)
    return _LrcRun(db, ask, entity, visible, at, at_us, names)


async def recorded_look_request(
    db: AsyncSession, artifacts: ArtifactStore, *, project_id: UUID, team_id: UUID,
    viewer_id: UUID, run_id: UUID, at_ms: int, part_id: UUID | None, question: str | None,
    decoder: lt.StillDecoder, ttl: int) -> lt.LookRequest | lt.LookOutcome:  # fmt: skip
    """One look at a run at `at_ms` (from `started_at`) as `viewer_id`: `not_found` for a run or
    part hidden or unknown, else `no_picture`, `h264_unavailable` or `failed`. Never raises."""
    ask = _LrcAsk(artifacts, project_id, team_id, viewer_id, run_id, at_ms, part_id, question, ttl)
    return await ask.build(db, decoder)


def _lrc_merged(held: Sequence[rm.RunFinding], found: rm.RunFinding) -> list[rm.RunFinding]:
    """By id, the new row winning with the windows of both; the latest `MAX_RUN_FINDINGS`."""
    old = next((f.occurrences for f in reversed(held) if f.finding_id == found.finding_id), [])
    merged = found.model_copy(update={"occurrences": merge_occurrences(old, found.occurrences)})
    kept = {**{finding.finding_id: finding for finding in held}, found.finding_id: merged}
    return sorted(kept.values(), key=lambda f: f.last_seen, reverse=True)[: rm.MAX_RUN_FINDINGS]


def _lrc_cut(info: run_store.RunRead, row: GraphEntity) -> tuple[run_store.RunRead, datetime]:
    """The span the look's row is cut on, as `recording_judge._rj_cut` cuts a run's: the recorded
    span AND the look's wall clock (`raise_finding` stamps `first_seen` with it; the window sits at
    the recorded moment), from the earlier of the recorded start and the row's `first_seen` to the
    later of now and the recorded end; `session_ids` the run. A recording ahead of the server's
    clock, or rebased long ago, keeps its look."""
    now, stamped = utcnow(), (row.attrs or {}).get("first_seen")
    try:
        began = datetime.fromisoformat(stamped) if isinstance(stamped, str) else info.started_at
    except ValueError:
        began = info.started_at
    began = began if began.tzinfo is not None else info.started_at  # an unzoned stamp: unread
    axis = {"session_ids": [info.id], "started_at": min(info.started_at, began)}
    return info.model_copy(update=axis), max(now, info.ended_at or now)


async def _lrc_file(db: AsyncSession, ask: _LrcAsk, finding_id: UUID) -> str | None:
    """The filing under the project's and the record's locks; why it was not, else None."""
    await lock_project(db, ask.project_id)
    entity = await run_store.record(db, ask.project_id, ask.run_id, lock=True)
    recorder, info = entity.attrs.get("created_by"), run_store.summary(entity)
    if recorder != str(ask.viewer_id) or info.status == "running":
        return "not the recorder's ended run"
    row = await db.get(GraphEntity, finding_id)
    if row is None or row.project_id != ask.project_id or row.deleted_at is not None or (
            row.attrs or {}).get("rule_id") != lt.LOOK_RULE_ID:  # fmt: skip
        return "no such look finding"
    found = run_finding_of(row, *_lrc_cut(info, row))
    if found is None:
        return "not of this run"
    manifest = await run_store.load(db, ask.artifacts, entity, ask.viewer_id, ask.ttl)
    filed = manifest.model_copy(update={"findings": _lrc_merged(manifest.findings, found)})
    await run_store.save(db, ask.artifacts, entity, info, filed, UUID(recorder), final=True)
    return None


async def file_look_finding(
    db: AsyncSession, artifacts: ArtifactStore, *, project_id: UUID, run_id: UUID,
    finding_id: UUID, asker: UUID, ttl: int) -> bool:  # fmt: skip
    """A raised look's finding merged by id into the STORED manifest as the run's recorder, only
    the findings changed; False, logged, for anyone else or a record changed. Never raises."""
    ask = _LrcAsk(artifacts, project_id, project_id, asker, run_id, 0, None, None, ttl)
    try:
        with system_view():
            refused = await _lrc_file(db, ask, finding_id)
    except Exception as error:
        refused = f"error={type(error).__name__}"
    if refused is not None:
        await db.rollback()
        logger.warning("look finding not filed: run=%s finding=%s %s", run_id, finding_id, refused)
        return False
    logger.info("look finding filed: run=%s finding=%s", run_id, finding_id)
    return True


async def recorded_look_seam(
    db: AsyncSession, artifacts: ArtifactStore, *, project_id: UUID, team_id: UUID,
    viewer_id: UUID, run_id: UUID, at_ms: int, part_id: UUID | None, question: str | None,
    ttl: int) -> RecordedLookSeam | None:  # fmt: skip
    """The tool's recorded look: None for a run the member may not read; `after_raise` only for
    its recorder (`str(asker) == record.attrs["created_by"]`)."""
    if not await run_store.readable_by(db, project_id, run_id, viewer_id):
        return None
    with system_view():
        entity = await run_store.record(db, project_id, run_id)
    ask = _LrcAsk(artifacts, project_id, team_id, viewer_id, run_id, at_ms, part_id, question, ttl)
    moment = run_store.summary(entity).started_at + timedelta(milliseconds=at_ms)
    after = ask.after if entity.attrs.get("created_by") == str(viewer_id) else None
    return RecordedLookSeam(moment, ask.build, after)
