"""SOLUSDEV-330 P7-08: a live look's input (P7 spec 1.8 "The live input"; bench-sessions.md §16).

`camera_session(s_of)` find a live camera session in memory; `live_look_request` builds one look
as its OWNER, every part read under the owner's own scope (`resolve_scope`, never `current_scope`,
the system view outside a turn): a hidden part is never offered nor its numbers read, a hidden
camera is `not_found` (decision 17). Stills come only from the owner's app, fitted again here."""

from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import single_line
from solus_api.agent.tools.untrusted import redact_text
from solus_api.agent.vision.look_stills import fit_still
from solus_api.graph.buffer import TelemetryBuffer
from solus_api.graph.read_scope import GraphReadScope, bind_scope, resolve_scope
from solus_api.livebench.bench_subjects import recording_of
from solus_api.livebench.local_media import (
    LOCAL_MEDIA,
    LocalMediaConnection,
    LocalMediaRegistry,
    _lm_of_root,
)
from solus_api.livebench.looks import look_types as lt
from solus_api.livebench.looks.still_broker import StillBroker
from solus_api.livebench.looks.still_port import RawStill
from solus_api.livebench.sessions import BenchSessionOut, SessionManager, SessionNotFoundError
from solus_api.models import GraphEntity

if TYPE_CHECKING:
    from solus_api.livebench.runs.capture import RunCaptureManager

logger = logging.getLogger(__name__)

_LL_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_LL_SIGNALS_PER_PART: Final = 16
_LL_SIGNALS_TRIED: Final = 64  # signal names tried a part: stale names cost bounded reads
_LL_WANTED_MAX: Final = 64  # ids loaded: the camera, the trigger's subjects, the session's parts
_LL_UNIT_MAX_CHARS: Final = 16
_LL_FIT: Final = partial(
    fit_still,
    max_width=lt.LOOK_STILL_MAX_WIDTH,
    max_height=lt.LOOK_STILL_MAX_HEIGHT,
    max_bytes=lt.LOOK_STILL_MAX_BYTES,
)

_LlSample = tuple[float, str, int]  # (value, unit, age_ms)
_LlNumbers = dict[str, dict[str, _LlSample]]


@dataclass(frozen=True, slots=True)
class CameraSession:
    """A live camera session and its camera; `part_ids`: its picked parts, then those resolved."""

    session_id: UUID
    owner_id: UUID
    root_id: UUID
    camera_id: UUID
    recording_run: UUID | None
    part_ids: tuple[UUID, ...] = ()


@dataclass(frozen=True, slots=True)
class LiveCameras:
    """This process's live cameras: the app's `local_media` connections, and the still ports
    of a robot computer's cameras (P10-27S), whose session holds no connection."""

    media: LocalMediaRegistry
    broker: StillBroker


_LlCams = LocalMediaRegistry | LiveCameras


def _ll_cams(media: _LlCams) -> LiveCameras:
    """A bare media registry is its connections alone (no port of a robot computer)."""
    return media if isinstance(media, LiveCameras) else LiveCameras(media, StillBroker())


@dataclass(frozen=True, slots=True)
class _LlLive:
    record: BenchSessionOut
    cameras: tuple[UUID, ...]
    owner: UUID
    root: UUID
    picked: tuple[UUID, ...]
    order: tuple[UUID, ...]  # the cameras tried, in turn, when none is asked


def _ll_media(record: BenchSessionOut, conn: LocalMediaConnection | None) -> tuple[UUID, ...]:
    """A `local_media` session's cameras: its bound open connection's; none without one."""
    root = None if record.subject is None else record.subject.root_id
    if root is None or conn is None or conn.closed or not _lm_of_root(record, root):
        return ()
    return tuple(conn.cameras)


def _ll_one(
    manager: SessionManager, cams: LiveCameras, project_id: UUID, record: BenchSessionOut
) -> _LlLive | None:
    """The session as a live camera session: a `local_media` one with its connection, or any
    other (a robot computer's) whose cameras have ports; None without an owner or a camera."""
    owner, subject = manager.owner_of(project_id, record.id), record.subject
    picked = () if subject is None else tuple(subject.part_ids)
    if record.provider == LOCAL_MEDIA:
        root = None if subject is None else subject.root_id
        cameras, order = _ll_media(record, cams.media.get(project_id, record.id)), picked
    else:
        root = record.robot_entity_id or (None if subject is None else subject.root_id)
        cameras = cams.broker.parts_of(project_id, record.id)
        order = (*picked, *cameras)
    if owner is None or root is None or not cameras:
        return None
    return _LlLive(record, cameras, owner, root, picked, order)


def _ll_live(manager: SessionManager, media: _LlCams, project_id: UUID) -> Iterator[_LlLive]:
    """Each active live camera session (`_ll_one`), oldest first."""
    cams = _ll_cams(media)
    for record in manager.list(project_id, status="active"):
        live = _ll_one(manager, cams, project_id, record)
        if live is not None:
            yield live


def _ll_camera(live: _LlLive, part: UUID | None) -> UUID | None:
    """The asked camera when the session holds it, else the first of its order it holds."""
    if part in live.cameras:
        return part
    return next((camera for camera in live.order if camera in live.cameras), None)


def _ll_made(live: _LlLive, camera: UUID, captures: RunCaptureManager | None) -> CameraSession:
    record, recording = live.record, recording_of(captures, live.record.id)
    return CameraSession(
        session_id=record.id,
        owner_id=live.owner,
        root_id=live.root,
        camera_id=camera,
        recording_run=None if recording is None else recording.run_id,
        part_ids=tuple(dict.fromkeys((*live.picked, *record.part_ids))),
    )


def camera_session(
    manager: SessionManager,
    media: _LlCams,
    *,
    project_id: UUID,
    owner_id: UUID,
    root_id: UUID,
    part_id: UUID | None,
    captures: RunCaptureManager | None = None,
) -> CameraSession | None:
    """The owner's live camera session of the root (`_ll_one`) and its camera (`part_id` when
    the session holds it, else its first picked one; a robot's: else its first port's); None
    otherwise. Nobody else's: a robot camera answers only the person who connected it."""
    for live in _ll_live(manager, media, project_id):
        camera = _ll_camera(live, part_id)
        if live.owner == owner_id and live.root == root_id and camera is not None:
            return _ll_made(live, camera, captures)
    return None


def cadence_target(
    manager: SessionManager | None,
    media: _LlCams | None,
    project_id: UUID,
    session_id: UUID,
) -> UUID:
    """The session a test's cadence arms: a camera session (an app's, or a robot computer's with
    ports) is itself; a real session (a robot's bus) is its owner's live camera session of its
    robot when there is one; else itself."""
    cams = None if media is None else _ll_cams(media)
    if manager is None or cams is None or cams.media.get(project_id, session_id) is not None:
        return session_id
    if cams.broker.parts_of(project_id, session_id):
        return session_id
    try:
        record = manager.get(project_id, session_id)
        owner = manager.owner_of(project_id, session_id)
    except SessionNotFoundError:
        return session_id
    root = record.robot_entity_id or (record.subject.root_id if record.subject else None)
    if record.mode != "real" or owner is None or root is None:
        return session_id
    cam = camera_session(
        manager, cams, project_id=project_id, owner_id=owner, root_id=root, part_id=None
    )
    return session_id if cam is None else cam.session_id


def cadence_refs(
    manager: SessionManager | None, project_id: UUID, session_id: UUID
) -> frozenset[str]:
    """The session's adapter (its `device.device_ref`, as a hardware test's brain is chosen by),
    read once at a test's arm; none for a session with no device or one no longer kept."""
    try:
        device = None if manager is None else manager.get(project_id, session_id).device
    except SessionNotFoundError:
        return frozenset()
    ref = (device or {}).get("device_ref")
    return frozenset({ref}) if isinstance(ref, str) and ref else frozenset()


def session_camera(
    manager: SessionManager | None, media: _LlCams | None,
    captures: RunCaptureManager | None, project: UUID, session: UUID, part: UUID | None,
) -> CameraSession | None:  # fmt: skip
    """The live camera session `session` (moved out of `look_scheduler.py`; `_ll_one`): the
    asked camera when it holds it, else its first picked one; None when it is not one."""
    if manager is None or media is None:
        return None
    lives = _ll_live(manager, media, project)
    live = next((lv for lv in lives if lv.record.id == session), None)
    camera = None if live is None else _ll_camera(live, part)
    return None if live is None or camera is None else _ll_made(live, camera, captures)


def camera_sessions_of(
    manager: SessionManager,
    media: _LlCams,
    *,
    project_id: UUID,
    camera_id: UUID,
    captures: RunCaptureManager | None = None,
) -> tuple[CameraSession, ...]:
    """Every live camera session with an owner (`_ll_one`) that holds the camera."""
    lives = _ll_live(manager, media, project_id)
    return tuple(_ll_made(lv, camera_id, captures) for lv in lives if camera_id in lv.cameras)


async def _ll_offered(
    db: AsyncSession, scope: GraphReadScope, cam: CameraSession, subjects: Sequence[UUID]
) -> tuple[lt.OfferedPart, ...] | None:
    """The visible camera as P1, the trigger's subjects, the session's parts; None: it is hidden."""
    wanted = list(dict.fromkeys((cam.camera_id, *subjects, *cam.part_ids)))[:_LL_WANTED_MAX]
    rows = await db.execute(
        select(GraphEntity.id, GraphEntity.name).where(
            GraphEntity.id.in_(wanted), GraphEntity.deleted_at.is_(None), scope.entity_predicate()
        )
    )
    names = {row.id: single_line(redact_text(row.name), lt.LOOK_NAME_MAX_CHARS) for row in rows}
    if cam.camera_id not in names:
        return None
    visible = [part for part in wanted if part in names][: lt.LOOK_OFFERED_PARTS_MAX]
    return tuple(
        lt.OfferedPart(label=f"P{n}", part_id=part, name=names[part] or "part")
        for n, part in enumerate(visible, start=1)
    )


async def _ll_sample(
    buffer: TelemetryBuffer, project_id: UUID, part_id: UUID, signal: str, at: datetime
) -> _LlSample | None:
    """The newest finite sample at or before the moment and within the window, with its age."""
    since = at - timedelta(milliseconds=lt.LOOK_NUMBERS_WINDOW_MS)
    samples = await buffer.recent(project_id, part_id, signal, since=since)
    before = [s for s in samples if s.timestamp <= at and math.isfinite(s.value)]
    if not before:
        return None
    newest = max(before, key=lambda sample: sample.timestamp)
    age_ms = (at - newest.timestamp) // timedelta(milliseconds=1)
    return (float(newest.value), single_line(newest.unit or "", _LL_UNIT_MAX_CHARS), age_ms)


async def _ll_part_numbers(
    buffer: TelemetryBuffer, project_id: UUID, part_id: UUID, at: datetime, limit: int
) -> dict[str, _LlSample]:
    """At most `limit` of one part's signals; nothing when the buffer fails (logged)."""
    kept: dict[str, _LlSample] = {}
    try:
        for signal in sorted(await buffer.signal_names(project_id, part_id))[:_LL_SIGNALS_TRIED]:
            if len(kept) >= limit:
                break
            sample = await _ll_sample(buffer, project_id, part_id, signal, at)
            kept = kept if sample is None else {**kept, signal: sample}
    except Exception as error:
        logger.warning("look numbers unread: part=%s error=%s", part_id, type(error).__name__)
        return {}
    return kept


async def _ll_numbers(
    buffer: TelemetryBuffer, project_id: UUID, offered: Sequence[lt.OfferedPart], at: datetime
) -> _LlNumbers:
    """label -> signal -> (value, unit, age_ms): at most 16 a part, 64 in all, 4 KiB of JSON."""
    numbers: _LlNumbers = {}
    for part in offered:
        left = lt.LOOK_NUMBERS_MAX_CHANNELS - sum(len(signals) for signals in numbers.values())
        if left <= 0:
            break
        signals = await _ll_part_numbers(
            buffer, project_id, part.part_id, at, min(_LL_SIGNALS_PER_PART, left)
        )
        for signal, sample in signals.items():
            trial = {**numbers, part.label: {**numbers.get(part.label, {}), signal: sample}}
            if len(json.dumps(trial)) > lt.LOOK_NUMBERS_MAX_BYTES:
                return numbers
            numbers = trial
    return numbers


def _ll_picked(stills: Sequence[RawStill], at_us: int) -> tuple[RawStill, ...]:
    """The still nearest the moment, then those nearest a spread before and after, each once."""
    spread_us = lt.LOOK_MOMENT_SPREAD_MS * 1000
    left, picked = tuple(stills), tuple[RawStill, ...]()
    for target in (at_us, at_us - spread_us, at_us + spread_us):
        if not left:
            break
        nearest = min(left, key=lambda still: abs(still.at_us - target))
        left, picked = tuple(s for s in left if s is not nearest), (*picked, nearest)
    return tuple(sorted(picked, key=lambda still: still.at_us))


async def _ll_stills(
    broker: StillBroker, cam: CameraSession, project_id: UUID, at: datetime
) -> tuple[lt.LookStill, ...]:
    """The owner's app's ring stills, picked and each fitted; a failed one is dropped, counted."""
    at_us = (at - _LL_EPOCH) // timedelta(microseconds=1)
    try:
        raw = await broker.ask(
            billed_user=cam.owner_id,
            project_id=project_id,
            session_id=cam.session_id,
            part_id=cam.camera_id,
            mode="ring",
            at_us=at_us,
            count=lt.LOOK_STILLS_MAX,
            max_width=lt.LOOK_STILL_MAX_WIDTH,
            max_height=lt.LOOK_STILL_MAX_HEIGHT,
        )
    except Exception as error:
        logger.warning("look stills: session=%s error=%s", cam.session_id, type(error).__name__)
        return ()
    picked = _ll_picked(raw, at_us)
    fitted = [await asyncio.to_thread(_LL_FIT, s.jpeg, at_us=s.at_us) for s in picked]
    kept = tuple(still for still in fitted if still is not None)
    if len(kept) < len(picked):
        logger.info("look stills dropped: session=%s n=%d", cam.session_id, len(picked) - len(kept))
    return kept


async def live_look_request(
    db: AsyncSession,
    cam: CameraSession,
    *,
    team_id: UUID,
    buffer: TelemetryBuffer,
    broker: StillBroker,
    project_id: UUID,
    moment: datetime,
    trigger: lt.LookTrigger,
    subjects: Sequence[UUID],
    question: str | None,
    watch_stills: Sequence[lt.LookStill] = (),
) -> lt.LookRequest | lt.LookOutcome:
    """One live look as the owner; `not_found`, `no_picture` or `failed` else. Never raises."""
    if moment.tzinfo is None:  # the moment is aware UTC (1.4)
        logger.warning("live look input: session=%s error=naive moment", cam.session_id)
        return "failed"
    at = moment.astimezone(UTC)
    try:
        scope = await resolve_scope(db, project_id, cam.owner_id)
        with bind_scope(scope):
            offered = await _ll_offered(db, scope, cam, subjects)
            if offered is None:
                return "not_found"
            numbers = await _ll_numbers(buffer, project_id, offered, at)
        given = tuple(watch_stills)[-lt.WATCH_STILLS_PER_LOOK :]
        if not given:  # the reads end first: no connection sits idle in a transaction across
            await db.commit()  # the wait for the owner's app (up to STILL_ANSWER_S)
        stills = given or await _ll_stills(broker, cam, project_id, at)
    except Exception as error:
        logger.warning("live look input: session=%s error=%s", cam.session_id, type(error).__name__)
        return "failed"
    if not stills:
        return "no_picture"
    return lt.LookRequest(
        project_id=project_id,
        team_id=team_id,
        billed_user=cam.owner_id,
        bucket=cam.session_id,
        recorded=False,
        recording_run=cam.recording_run,
        camera=offered[0],
        offered=offered,
        moment=at,
        stills=stills,
        numbers=numbers,
        scan=None,
        question=None if question is None else redact_text(question)[: lt.LOOK_QUESTION_MAX_CHARS],
        trigger=trigger,
        root_id=cam.root_id,
        watch=bool(given),
    )
