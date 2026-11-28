"""SOLUSDEV-330 P5: a run's recorded video, read one span at a time (P5 spec 1.9; docs/api/
bench-runs.md, "The frames route").

`GET /bench/runs/{run_id}/sensors/{artifact_id}/frames` answers the frames body
(`video_frames.frames_body`) of one camera segment of the run: with `from_ms` alone the last key
unit at or before it, with `to_ms` every unit from that key through `to_ms` (when no key unit
lies at or before `from_ms`, from the first key unit inside the window), both counted from the
run's `started_at`. A member's read of what the caller may see, no data event (a read, like
the window route).

What may be read is checked before a byte is read: the run through `store.record`; the artifact
a `camera` row with a `segment` of the VISIBLE manifest's `sensors` (`load_visible`), its id in
the record's `sensor_ids`, its row a `bench.run_sensor` file of the record's project. So a hidden
part's video, another team's and a telemetry segment are one 404, logged with the run and the
artifact ids. The bytes are read here in the system view (never through `segment_fetcher`, which
reads only the record's telemetry segments), at most `SEGMENT_READ_MAX_BYTES`, and parsed in a
worker thread. An answer holds at most 4 MiB and `FRAMES_MAX_UNITS` units (the desktop reader's
bounds); one cut short says so (its truncated bit). A converted recording's camera row of
pictures (`image/jpeg`, `image/png`; P6 spec 1.15) is read by `sensor_frames` behind the same
guard, every picture a key unit, its codec in the body's first reserved byte (1, 2; H.264 0).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.deps import ProjectContext, ProjectCtx, SessionDep, require_role, require_verified
from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.graph.read_scope import system_view
from solus_api.livebench.media_units import AccessUnit
from solus_api.livebench.runs import store
from solus_api.livebench.runs.models import RunManifest, SensorReference
from solus_api.livebench.runs.recording_types import SEGMENT_READ_MAX_BYTES
from solus_api.livebench.runs.run_signal_types import MAX_WINDOW_MS
from solus_api.livebench.runs.run_visibility import load_visible
from solus_api.livebench.runs.sensor_frames import IMAGE_CODEC_BYTES, iter_image_units
from solus_api.livebench.runs.video_frames import (
    FRAMES_MAGIC,
    FRAMES_MAX_SPAN_MS,
    frames_body,
    iter_video_units,
    units_from,
)
from solus_api.models import Artifact, GraphEntity, Role
from solus_api.services.artifacts import RUN_SENSOR_TOOL, fetch_artifact_bytes

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/bench/runs", dependencies=[Depends(require_verified)]
)
logger = logging.getLogger(__name__)

VIDEO_UNITS_MEDIA: Final = "application/vnd.solus.video-units"
#: At most this many units an answer: what the desktop reader takes (`recordedFrames.ts`).
FRAMES_MAX_UNITS: Final = 4096
_RFR_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_RFR_US_PER_MS: Final = 1000
_RFR_FLAGS_AT: Final = len(FRAMES_MAGIC)  # the body's flags byte
_RFR_TRUNCATED: Final = 0x01

FromMillis = Annotated[int, Query(ge=0, le=MAX_WINDOW_MS)]
ToMillis = Annotated[int | None, Query(ge=0, le=MAX_WINDOW_MS)]


def _rfr_span(from_ms: int, to_ms: int | None) -> None:
    """`to_ms`, when given, is from `from_ms` to `FRAMES_MAX_SPAN_MS` after it; else 422."""
    if to_ms is not None and not 0 <= to_ms - from_ms <= FRAMES_MAX_SPAN_MS:
        raise APIError(422, "validation_error", "to_ms must be from from_ms to 120000 ms after it")


def _rfr_refused(entity: GraphEntity, artifact_id: uuid.UUID, reason: str) -> APIError:
    logger.warning(
        "run frames refused run=%s artifact=%s reason=%s", entity.id, artifact_id, reason
    )
    return APIError(404, "not_found", "Sensor file not found")


def _rfr_row(entity: GraphEntity, manifest: RunManifest, artifact_id: uuid.UUID) -> SensorReference:
    """The visible manifest's camera row with a segment for `artifact_id`, which the record's
    `sensor_ids` hold; else 404."""
    row = next((one for one in manifest.sensors if one.artifact_id == artifact_id), None)
    if row is None:
        raise _rfr_refused(entity, artifact_id, "not listed")
    if row.kind != "camera" or row.segment is None:
        raise _rfr_refused(entity, artifact_id, "not a video segment")
    held = entity.attrs.get(store.SENSOR_IDS)
    if not isinstance(held, list) or str(artifact_id) not in held:
        raise _rfr_refused(entity, artifact_id, "not the record's")
    return row


async def _rfr_bytes(
    request: Request,
    session: AsyncSession,
    ctx: ProjectContext,
    entity: GraphEntity,
    artifact_id: uuid.UUID,
) -> bytes:
    """The segment's bytes, read in the system view once its row is a run sensor file of the
    record's project (the row first: no byte of anything else)."""
    found = await session.get(Artifact, artifact_id)
    if (
        found is None
        or found.source_tool != RUN_SENSOR_TOOL
        or found.project_id != entity.project_id
    ):
        raise _rfr_refused(entity, artifact_id, "not a run sensor file")
    try:
        with system_view():
            _, data = await fetch_artifact_bytes(
                session,
                request.app.state.artifact_store,
                project_id=ctx.project.id,
                artifact_id=artifact_id,
                requester_id=ctx.user.id,
                ttl_seconds=request.app.state.settings.artifact_ttl_seconds,
                max_bytes=SEGMENT_READ_MAX_BYTES,
            )
    except APIError as exc:
        logger.warning(
            "run frames unreadable run=%s artifact=%s reason=%s", entity.id, artifact_id, exc.code
        )
        raise
    return data


def _rfr_us(at: datetime) -> int:
    return (at - _RFR_EPOCH) // timedelta(microseconds=1)


def _rfr_body(units: list[AccessUnit], codec: int) -> bytes:
    """The frames body of at most `FRAMES_MAX_UNITS` units, its truncated bit set when more were
    asked for (`frames_body` sets it at 4 MiB)."""
    body = frames_body(units[:FRAMES_MAX_UNITS], codec=codec)
    if len(units) <= FRAMES_MAX_UNITS:
        return body
    flags = bytes([body[_RFR_FLAGS_AT] | _RFR_TRUNCATED])
    return body[:_RFR_FLAGS_AT] + flags + body[_RFR_FLAGS_AT + 1 :]


def _rfr_units(data: bytes, row: SensorReference, end_us: int) -> tuple[int, Iterator[AccessUnit]]:
    """The body's codec byte and the row's units: a recording's pictures (P6: `image/jpeg`,
    `image/png`, every one a key unit) through `sensor_frames`, any other row as H.264."""
    codec = IMAGE_CODEC_BYTES.get(row.segment.codec if row.segment is not None else "", 0)
    if codec == 0:
        return codec, iter_video_units(data, device_id=row.device_id, end_us=end_us)
    return codec, iter_image_units(data, device_id=row.device_id, codec=codec, end_us=end_us)


def _rfr_answer(data: bytes, row: SensorReference, from_us: int, to_us: int | None) -> bytes:
    """The units of the row's device the span asks for, as a frames body (a worker thread's)."""
    end_us = min(from_us if to_us is None else to_us, MAX_SAFE_INT)
    codec, units = _rfr_units(data, row, end_us)
    return _rfr_body(units_from(units, from_us=from_us, to_us=to_us), codec)


async def _rfr_read(
    entity: GraphEntity, row: SensorReference, data: bytes, from_ms: int, to_ms: int | None
) -> bytes:
    """The span, counted from the run's `started_at`, read off the event loop. A segment no
    MCAP reader can walk is 500 `recording_unreadable`."""
    origin = _rfr_us(store.summary(entity).started_at)
    from_us = origin + from_ms * _RFR_US_PER_MS
    to_us = None if to_ms is None else origin + to_ms * _RFR_US_PER_MS
    try:
        return await asyncio.to_thread(_rfr_answer, data, row, from_us, to_us)
    except ValueError as exc:  # its text names a refusal or a reader failure's type, no bytes
        logger.warning(
            "run frames unreadable run=%s artifact=%s error=%s", entity.id, row.artifact_id, exc
        )
        raise APIError(500, "recording_unreadable", "The run's video could not be read") from None


@router.get("/{run_id}/sensors/{artifact_id}/frames", response_model=None)
async def run_sensor_frames(
    ctx: ProjectCtx,
    session: SessionDep,
    request: Request,
    run_id: uuid.UUID,
    artifact_id: uuid.UUID,
    from_ms: FromMillis,
    to_ms: ToMillis = None,
) -> Response:
    """One camera segment's units for the caller: one key unit, or a span of at most 120 s."""
    require_role(ctx, Role.MEMBER)
    _rfr_span(from_ms, to_ms)
    entity = await store.record(session, ctx.project.id, run_id)
    ttl = request.app.state.settings.artifact_ttl_seconds
    artifacts = request.app.state.artifact_store
    manifest = await load_visible(session, artifacts, entity, ctx.user.id, ttl)
    row = _rfr_row(entity, manifest, artifact_id)
    data = await _rfr_bytes(request, session, ctx, entity, artifact_id)
    body = await _rfr_read(entity, row, data, from_ms, to_ms)
    return Response(content=body, media_type=VIDEO_UNITS_MEDIA)
