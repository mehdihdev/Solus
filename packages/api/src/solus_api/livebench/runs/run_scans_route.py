"""SOLUSDEV-330 P6: a recorded lidar's scans, read one span at a time (P6 spec 1.15; docs/api/
bench-runs.md, "The scans route").

`GET /bench/runs/{run_id}/sensors/{artifact_id}/scans` answers the SSC1 body
(`sensor_frames.scans_body`) of one lidar segment of the run: with `from_ms` alone the one scan
at or before it, with `to_ms` every scan from `from_ms` through `to_ms` (a span of at most 30 s),
both counted from the run's `started_at`. A member's read of what the caller may see, no data
event (a read, like the frames route).

What may be read is checked as the frames route checks it, before a byte is read: the run
through `store.record`; the artifact a `lidar` row with a `segment` of a scan codec in the
VISIBLE manifest's `sensors` (`load_visible`: a hidden part's lidar and a teammate's unmapped
channel are not listed), its id in the record's `sensor_ids`, its row a `bench.run_sensor` file
of the record's project (`run_frames_route._rfr_bytes`, which reads at most
`SEGMENT_READ_MAX_BYTES`). Anything else is one 404, logged with the run and artifact ids. The
segment is parsed in a worker thread behind the frames guard (nothing is decompressed); a
malformed scan is skipped, a segment the guard refuses is 500 `recording_unreadable`. An answer
holds at most 4 MiB and 512 scans; one cut short says so (its truncated bit).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Final

from fastapi import APIRouter, Depends, Request, Response

from solus_api.core.errors import APIError
from solus_api.deps import ProjectCtx, SessionDep, require_role, require_verified
from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.livebench.runs import store
from solus_api.livebench.runs.models import RunManifest, SensorReference
from solus_api.livebench.runs.run_frames_route import FromMillis, ToMillis, _rfr_bytes, _rfr_us
from solus_api.livebench.runs.run_visibility import load_visible
from solus_api.livebench.runs.sensor_frames import (
    SCAN_KINDS,
    SCANS_MAX_SPAN_MS,
    iter_scans,
    scans_at,
    scans_body,
)
from solus_api.models import GraphEntity, Role

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/bench/runs", dependencies=[Depends(require_verified)]
)
logger = logging.getLogger(__name__)

SCANS_MEDIA: Final = "application/vnd.solus.scans"
_RSR_US_PER_MS: Final = 1000


def _rsr_span(from_ms: int, to_ms: int | None) -> None:
    """`to_ms`, when given, is from `from_ms` to `SCANS_MAX_SPAN_MS` after it; else 422."""
    if to_ms is not None and not 0 <= to_ms - from_ms <= SCANS_MAX_SPAN_MS:
        raise APIError(422, "validation_error", "to_ms must be from from_ms to 30000 ms after it")


def _rsr_refused(entity: GraphEntity, artifact_id: uuid.UUID, reason: str) -> APIError:
    logger.warning("run scans refused run=%s artifact=%s reason=%s", entity.id, artifact_id, reason)
    return APIError(404, "not_found", "Sensor file not found")


def _rsr_row(
    entity: GraphEntity, manifest: RunManifest, artifact_id: uuid.UUID
) -> tuple[SensorReference, int]:
    """The visible manifest's lidar row with a scan segment for `artifact_id`, which the
    record's `sensor_ids` hold, and its body's kind byte; else 404."""
    row = next((one for one in manifest.sensors if one.artifact_id == artifact_id), None)
    if row is None:
        raise _rsr_refused(entity, artifact_id, "not listed")
    codec = row.segment.codec if row.segment is not None else ""
    kind = SCAN_KINDS.get(codec) if row.kind == "lidar" else None
    if kind is None:
        raise _rsr_refused(entity, artifact_id, "not a scan segment")
    held = entity.attrs.get(store.SENSOR_IDS)
    if not isinstance(held, list) or str(artifact_id) not in held:
        raise _rsr_refused(entity, artifact_id, "not the record's")
    return row, kind


def _rsr_answer(
    data: bytes, row: SensorReference, kind: int, from_us: int, to_us: int | None
) -> bytes:
    """The scans of the row's device the span asks for, as an SSC1 body (a worker thread's).
    A span reads from `from_us` on; one scan needs everything before it."""
    end_us = min(from_us if to_us is None else to_us, MAX_SAFE_INT)
    start_us = None if to_us is None else from_us
    scans = iter_scans(data, device_id=row.device_id, kind=kind, start_us=start_us, end_us=end_us)
    return scans_body(scans_at(scans, from_us=from_us, to_us=to_us), kind=kind)


async def _rsr_read(
    entity: GraphEntity,
    row: SensorReference,
    kind: int,
    data: bytes,
    span: tuple[int, int | None],
) -> bytes:
    """The span, counted from the run's `started_at`, read off the event loop. A segment the
    guard refuses is 500 `recording_unreadable`."""
    from_ms, to_ms = span
    origin = _rfr_us(store.summary(entity).started_at)
    from_us = origin + from_ms * _RSR_US_PER_MS
    to_us = None if to_ms is None else origin + to_ms * _RSR_US_PER_MS
    try:
        return await asyncio.to_thread(_rsr_answer, data, row, kind, from_us, to_us)
    except ValueError as exc:  # its text names a refusal or a reader failure's type, no bytes
        logger.warning(
            "run scans unreadable run=%s artifact=%s error=%s", entity.id, row.artifact_id, exc
        )
        raise APIError(500, "recording_unreadable", "The run's scans could not be read") from None


@router.get("/{run_id}/sensors/{artifact_id}/scans", response_model=None)
async def run_sensor_scans(
    ctx: ProjectCtx,
    session: SessionDep,
    request: Request,
    run_id: uuid.UUID,
    artifact_id: uuid.UUID,
    from_ms: FromMillis,
    to_ms: ToMillis = None,
) -> Response:
    """One lidar segment's scans for the caller: one scan, or a span of at most 30 s."""
    require_role(ctx, Role.MEMBER)
    _rsr_span(from_ms, to_ms)
    entity = await store.record(session, ctx.project.id, run_id)
    ttl = request.app.state.settings.artifact_ttl_seconds
    manifest = await load_visible(
        session, request.app.state.artifact_store, entity, ctx.user.id, ttl
    )
    row, kind = _rsr_row(entity, manifest, artifact_id)
    data = await _rfr_bytes(request, session, ctx, entity, artifact_id)
    body = await _rsr_read(entity, row, kind, data, (from_ms, to_ms))
    return Response(content=body, media_type=SCANS_MEDIA)
