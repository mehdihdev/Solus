"""SOLUSDEV-330 P4: a run's files (P4 spec 1.11; docs/api/bench-runs.md, "A run's files").

Four member-only reads of one run: a window of its signals, its full-rate recording as one MCAP,
its session file (the manifest) and one of its sensor files. Each reads the run through
`store.record` (an unknown, foreign, hidden or deleted run is 404) and its manifest through
`run_visibility.load_visible`, so a caller only ever gets what that visible manifest holds: the
segments it lists, decoded for its `devices` only (decision 17), and the sensors it lists. The
segments are read in the system view through `segment_fetcher`, which checks the row's project.

The two downloads emit `bench.run_exported` and commit it before their first byte; a download
refused before then emits nothing. One export is in flight a person (in-process).
"""

from __future__ import annotations

import asyncio
import logging
import re
import tempfile
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, replace
from functools import partial
from typing import IO, Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.core.responses import envelope
from solus_api.deps import ProjectContext, ProjectCtx, SessionDep, require_role, require_verified
from solus_api.graph.read_scope import system_view
from solus_api.livebench.runs import store
from solus_api.livebench.runs.models import RunManifest, encode_manifest, manifest_devices
from solus_api.livebench.runs.recording_reader import RecordingRewrite
from solus_api.livebench.runs.recording_types import RecordingSegment
from solus_api.livebench.runs.run_signal_reader import (
    RecordedRunReader,
    SegmentFetch,
    recorded_manifest,
    segment_fetcher,
)
from solus_api.livebench.runs.run_signal_types import (
    MAX_SERIES_POINTS,
    MAX_WINDOW_MS,
    MAX_WINDOW_SERIES,
)
from solus_api.livebench.runs.run_visibility import load_visible
from solus_api.models import GraphEntity, Role
from solus_api.services.artifacts import RECORDING_TOOL, fetch_artifact_bytes
from solus_api.services.events import emit_event

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/bench/runs", dependencies=[Depends(require_verified)]
)
logger = logging.getLogger(__name__)

RUN_EXPORTED: Final = "bench.run_exported"
MCAP_MEDIA: Final = "application/x-mcap"
RUN_FILE_MEDIA: Final = "application/vnd.solus.bench-run+json"
#: At most this many people may have an export in flight in one process.
MAX_EXPORTS: Final = 1024
#: An export's claim lapses when nothing refreshed it for this long: a stall bound, not a bound
#: on the whole export (each segment the rewrite adds and each chunk the stream sends refreshes
#: it, so a long rewrite that keeps progressing keeps its claim).
EXPORT_HOLD_SECONDS: Final = 15 * 60
_RF_WINDOW_PARTS: Final = 16
_RF_MIN_POINTS: Final = 16
_RF_SPOOL_BYTES: Final = 8 * 1024 * 1024  # an export past this spills to disk
_RF_CHUNK_BYTES: Final = 1024 * 1024
_RF_FETCH_SECONDS: Final = 60.0
_RF_NAME_MAX: Final = 80
_RF_UNSAFE: Final = re.compile(r"[^A-Za-z0-9 ._-]")

PartIds = Annotated[list[uuid.UUID], Query(min_length=1, max_length=_RF_WINDOW_PARTS)]
Signal = Annotated[str, StringConstraints(min_length=1, max_length=128)]
Signals = Annotated[list[Signal] | None, Query(max_length=MAX_WINDOW_SERIES)]
Millis = Annotated[int | None, Query(ge=0, le=MAX_WINDOW_MS)]
Points = Annotated[int, Query(ge=_RF_MIN_POINTS, le=MAX_SERIES_POINTS)]


@dataclass(frozen=True)
class _RfClaim:
    """One person's export claim: when it was last refreshed, its token, and what closes its
    stream's file when it lapses (None until the file exists)."""

    at: float
    token: object
    on_lapse: Callable[[], None] | None = None


def _rf_lapse(user_id: uuid.UUID, claim: _RfClaim) -> None:
    """Close a lapsed claim's file; a failing close is logged, never raised."""
    if claim.on_lapse is None:
        return
    try:
        claim.on_lapse()
    except Exception as exc:  # the next claim never fails on the old file's close
        logger.warning("run export file close failed user=%s error=%s", user_id, type(exc).__name__)


class _RfExports:
    """The people with an export in flight, in this process: one each, `limit` in all. Each
    chunk a stream sends refreshes its claim (`touch`); a claim not refreshed for
    `hold_seconds` (monotonic clock) lapses, and a stream whose claim lapsed stops at its next
    chunk, so a lapse frees only a stream that is gone or stalled, never one still flowing. A
    lapse also closes the stream's file (`attach`), once, when the claim is pruned or touched
    after its hold: a stalled stream never reaches its next chunk. A release frees only its own
    claim."""

    def touch(self, user_id: uuid.UUID, token: object) -> bool:
        """Refresh this claim; False when it is no longer held (lapsed, released, replaced)."""
        held, now = self._held.get(user_id), self._clock()
        if held is None or held.token is not token:
            return False
        if now - held.at >= self._hold:
            del self._held[user_id]
            _rf_lapse(user_id, held)
            return False
        self._held[user_id] = replace(held, at=now)
        return True

    def __init__(
        self,
        limit: int,
        hold_seconds: float = EXPORT_HOLD_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._limit, self._hold, self._clock = limit, hold_seconds, clock
        self._held: dict[uuid.UUID, _RfClaim] = {}

    def claim(self, user_id: uuid.UUID) -> object:
        now = self._clock()
        lapsed = {u: held for u, held in self._held.items() if now - held.at >= self._hold}
        self._held = {u: held for u, held in self._held.items() if u not in lapsed}
        for lapsed_user, held in lapsed.items():
            _rf_lapse(lapsed_user, held)
        if user_id in self._held or len(self._held) >= self._limit:
            raise APIError(409, "export_busy", "An export of yours is already being written")
        token = object()
        self._held[user_id] = _RfClaim(now, token)
        return token

    def attach(self, user_id: uuid.UUID, token: object, on_lapse: Callable[[], None]) -> bool:
        """Keep `on_lapse` (the stream's file's close) with this claim. False, and `on_lapse`
        called at once, when the claim is no longer held."""
        if not self.touch(user_id, token):
            _rf_lapse(user_id, _RfClaim(0.0, token, on_lapse))
            return False
        self._held[user_id] = replace(self._held[user_id], on_lapse=on_lapse)
        return True

    def release(self, user_id: uuid.UUID, token: object) -> None:
        held = self._held.get(user_id)
        if held is not None and held.token is token:
            del self._held[user_id]


_RF_EXPORTS = _RfExports(MAX_EXPORTS)


async def _rf_record(session: AsyncSession, ctx: ProjectContext, run_id: uuid.UUID) -> GraphEntity:
    """The run as the caller may read it: a member's, else 403; an unreadable run is 404."""
    require_role(ctx, Role.MEMBER)
    return await store.record(session, ctx.project.id, run_id)


async def _rf_visible(
    request: Request, session: AsyncSession, ctx: ProjectContext, entity: GraphEntity
) -> RunManifest:
    ttl = request.app.state.settings.artifact_ttl_seconds
    return await load_visible(session, request.app.state.artifact_store, entity, ctx.user.id, ttl)


def _rf_fetch(
    request: Request, session: AsyncSession, ctx: ProjectContext, entity: GraphEntity
) -> SegmentFetch:
    ttl = request.app.state.settings.artifact_ttl_seconds
    artifacts = request.app.state.artifact_store
    return segment_fetcher(session, artifacts, entity, user_id=ctx.user.id, ttl_seconds=ttl)


def _rf_capturing(request: Request, entity: GraphEntity) -> bool:
    """Whether a capture of this process still holds the run: what "running" means to a route
    that refuses one. A lost run (its record `running`, no capture) reads `interrupted`."""
    captures = getattr(request.app.state, "bench_runs", None)
    held = captures is not None and captures.contains(entity.id)
    return store.summary(entity).status == "running" and held


def _rf_safe_name(name: str) -> str:
    """The run's name with every character outside `[A-Za-z0-9 ._-]` replaced by `_`, cut to
    80, else `run`."""
    return _RF_UNSAFE.sub("_", name)[:_RF_NAME_MAX] or "run"


def _rf_disposition(entity: GraphEntity, suffix: str) -> dict[str, str]:
    filename = f"{_rf_safe_name(store.summary(entity).name)}{suffix}"
    return {"Content-Disposition": f'attachment; filename="{filename}"'}


def _rf_exported(
    session: AsyncSession,
    ctx: ProjectContext,
    run_id: uuid.UUID,
    file: Literal["recording", "manifest"],
) -> None:
    emit_event(
        session,
        user=ctx.user,
        event_type=RUN_EXPORTED,
        team_id=ctx.team.id,
        project_id=ctx.project.id,
        payload={"run_id": str(run_id), "file": file},
    )
    logger.info("run exported project=%s run=%s file=%s", ctx.project.id, run_id, file)


# --------------------------------------------------------------------------- the window


@router.get("/{run_id}/window")
async def run_window(
    ctx: ProjectCtx,
    session: SessionDep,
    request: Request,
    run_id: uuid.UUID,
    part_ids: PartIds,
    signals: Signals = None,
    from_ms: Millis = None,
    to_ms: Millis = None,
    points: Points = 600,
) -> dict[str, Any]:
    """A window of the asked parts' signals, read where the run keeps them (the overview, the
    full-rate segments or the sample); a part the visible manifest lacks has no series."""
    entity = await _rf_record(session, ctx, run_id)
    manifest = await _rf_visible(request, session, ctx, entity)
    reader = RecordedRunReader(_rf_fetch(request, session, ctx, entity))
    window = await reader.window(
        entity,
        manifest,
        part_ids=part_ids,
        signals=signals,
        from_ms=from_ms,
        to_ms=to_ms,
        points=points,
    )
    return envelope(window.model_dump(mode="json"))


# --------------------------------------------------------------------------- the recording


async def _rf_one(
    fetch: SegmentFetch, entity: GraphEntity, segment: RecordingSegment
) -> bytes | None:
    """One segment's bytes, fetched on the event loop within `_RF_FETCH_SECONDS` (raises
    `TimeoutError` past it); None (logged by code) when the fetch refuses it: a gap."""
    try:
        async with asyncio.timeout(_RF_FETCH_SECONDS):
            return await fetch(entity.project_id, segment.artifact_id)
    except APIError as exc:
        logger.warning(
            "run export segment unreadable run=%s segment=%s reason=%s",
            entity.id,
            segment.index,
            exc.code,
        )
        return None


def _rf_expired() -> APIError:
    return APIError(503, "export_expired", "The export took too long; try it again")


async def _rf_write(
    fetch: SegmentFetch,
    entity: GraphEntity,
    manifest: RunManifest,
    out: IO[bytes],
    alive: Callable[[], bool],
) -> None:
    """Every message of the visible manifest's devices in its segments, in index order, into
    `out`: each segment fetched on the loop, then handed alone to the writer in a worker thread,
    so one segment is held at a time and no worker ever waits on the loop. Each segment
    refreshes the caller's claim (`alive`); once it is no longer the caller's the rewrite stops
    there, 503 `export_expired`."""
    devices = frozenset(manifest_devices(manifest))
    rewrite = await asyncio.to_thread(RecordingRewrite, out, devices=devices)
    for segment in sorted(manifest.segments, key=lambda one: one.index) if devices else ():
        data = await _rf_one(fetch, entity, segment)
        if data is not None:
            await asyncio.to_thread(rewrite.add, data)
        if not alive():
            logger.warning(
                "run export claim lost during its rewrite run=%s segment=%s",
                entity.id,
                segment.index,
            )
            raise _rf_expired()
    await asyncio.to_thread(rewrite.finish)


async def _rf_rewrite(
    fetch: SegmentFetch, entity: GraphEntity, manifest: RunManifest, alive: Callable[[], bool]
) -> tuple[IO[bytes], int]:
    """The caller's recording rewritten into a spooled temporary file (`_rf_write`). Answers the
    file (at its start) and its size. Bytes no MCAP reader can walk fail the export (500
    `recording_unreadable`); a segment fetch that does not answer in time, 504 `export_timeout`;
    a claim lost mid-rewrite, 503 `export_expired`. A failed rewrite closes its file."""
    # not a `with`: the file outlives this call and is closed when it has been streamed
    out = tempfile.SpooledTemporaryFile(max_size=_RF_SPOOL_BYTES)  # noqa: SIM115
    try:
        await _rf_write(fetch, entity, manifest, out, alive)
    except ValueError as exc:
        out.close()
        logger.warning("run export failed run=%s error=%s", entity.id, type(exc).__name__)
        raise APIError(
            500, "recording_unreadable", "The run's recording could not be read"
        ) from None
    except TimeoutError:
        out.close()
        logger.warning("run export timed out fetching a segment run=%s", entity.id)
        raise APIError(504, "export_timeout", "The run's recording took too long to read") from None
    except BaseException:
        out.close()
        raise
    size = out.tell()
    out.seek(0)
    return out, size


async def _rf_stream(
    out: IO[bytes], done: Callable[[], None], alive: Callable[[], bool]
) -> AsyncIterator[bytes]:
    """The file in chunks, read off the event loop, while its claim holds (each chunk refreshes
    it); it is closed and `done` runs at the end."""
    try:
        while alive() and (chunk := await asyncio.to_thread(out.read, _RF_CHUNK_BYTES)):
            yield chunk
    finally:
        out.close()
        done()


async def _rf_export_file(
    request: Request, session: AsyncSession, ctx: ProjectContext, entity: GraphEntity, token: object
) -> tuple[IO[bytes], int]:
    """The rewritten recording kept with the caller's claim (a lapse closes it), its event
    emitted and committed; the file is closed when the commit fails. A running run's segments
    are its record's (`recorded_manifest`). Each segment the rewrite adds refreshes the claim;
    a claim lost during the rewrite stops it, or has closed the file by the attach: 503
    `export_expired`, nothing emitted."""
    manifest = recorded_manifest(entity, await _rf_visible(request, session, ctx, entity))
    if not manifest.segments:
        raise APIError(404, "no_recording", "This run has no full-rate recording")
    alive = partial(_RF_EXPORTS.touch, ctx.user.id, token)
    fetch = _rf_fetch(request, session, ctx, entity)
    out, size = await _rf_rewrite(fetch, entity, manifest, alive)
    if not _RF_EXPORTS.attach(ctx.user.id, token, out.close):
        logger.warning("run export claim lapsed during its rewrite run=%s", entity.id)
        raise _rf_expired()
    try:
        _rf_exported(session, ctx, entity.id, "recording")
        await session.commit()
    except BaseException:
        out.close()
        raise
    return out, size


@router.get("/{run_id}/recording", response_model=None)
async def export_recording(
    ctx: ProjectCtx, session: SessionDep, request: Request, run_id: uuid.UUID
) -> StreamingResponse:
    """The run's full-rate recording for the caller: one MCAP of the visible devices' messages
    of every visible segment, written into a temporary file, then streamed."""
    entity = await _rf_record(session, ctx, run_id)
    if _rf_capturing(request, entity):
        raise APIError(409, "run_active", "Stop the run before exporting it")
    token = _RF_EXPORTS.claim(ctx.user.id)
    done = partial(_RF_EXPORTS.release, ctx.user.id, token)
    try:
        out, size = await _rf_export_file(request, session, ctx, entity, token)
    except BaseException:
        done()
        raise
    headers = {**_rf_disposition(entity, ".mcap"), "Content-Length": str(size)}
    alive = partial(_RF_EXPORTS.touch, ctx.user.id, token)
    return StreamingResponse(_rf_stream(out, done, alive), media_type=MCAP_MEDIA, headers=headers)


# --------------------------------------------------------------------------- the session file


@router.get("/{run_id}/manifest", response_model=None)
async def download_manifest(
    ctx: ProjectCtx, session: SessionDep, request: Request, run_id: uuid.UUID
) -> Response:
    """The run's session file as the caller may read it: the visible manifest's bytes."""
    entity = await _rf_record(session, ctx, run_id)
    manifest = await _rf_visible(request, session, ctx, entity)
    data = await asyncio.to_thread(encode_manifest, manifest)
    _rf_exported(session, ctx, run_id, "manifest")
    await session.commit()
    headers = _rf_disposition(entity, ".bench-run.json")
    return Response(content=data, media_type=RUN_FILE_MEDIA, headers=headers)


# --------------------------------------------------------------------------- a sensor file


@router.get("/{run_id}/sensors/{artifact_id}", response_model=None)
async def run_sensor_file(
    ctx: ProjectCtx,
    session: SessionDep,
    request: Request,
    run_id: uuid.UUID,
    artifact_id: uuid.UUID,
) -> Response:
    """One sensor file of the run when the visible manifest lists it, read in the system view
    (the generic routes refuse a run's sensor files). Never a segment: no row with a `segment`
    is served whole, camera or lidar (P6 spec 1.15); a camera's is read through the frames route
    only, a lidar's through the scans route only."""
    entity = await _rf_record(session, ctx, run_id)
    manifest = await _rf_visible(request, session, ctx, entity)
    row = next((one for one in manifest.sensors if one.artifact_id == artifact_id), None)
    if row is None or row.segment is not None:
        raise APIError(404, "not_found", "Sensor file not found")
    settings = request.app.state.settings
    with system_view():
        artifact, data = await fetch_artifact_bytes(
            session,
            request.app.state.artifact_store,
            project_id=ctx.project.id,
            artifact_id=artifact_id,
            requester_id=ctx.user.id,
            ttl_seconds=settings.artifact_ttl_seconds,
            max_bytes=settings.artifact_max_bytes,
        )
    if artifact.source_tool == RECORDING_TOOL:
        raise APIError(404, "not_found", "Sensor file not found")
    return Response(content=data, media_type=artifact.media_type)
