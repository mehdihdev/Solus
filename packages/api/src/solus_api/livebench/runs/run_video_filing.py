"""SOLUSDEV-330 P5-13: the video filing body (P5 spec 1.7, R1), apart from the video ledger.

`_rvr_file` files one closed video segment as P4 files a telemetry segment (`file_segment`), as
`bench.run_sensor` (`RUN_SENSOR_TOOL`, never `RECORDING_TOOL`); `_rvr_row` is the row it files;
`_rvr_fits` is the row-size check `open_video` refuses a stream by. `run_video_recorder.py`
(the ledger and the sinks) imports this module at its top; this module names it for types only.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store
from solus_api.livebench.runs.models import SensorReference
from solus_api.livebench.runs.run_recorder import (
    SEGMENT_MEDIA_TYPE,
    _rrec_drop_bytes,
    _RrecNotRunningError,
    _RrecStoreTap,
)
from solus_api.livebench.runs.video_segment_writer import VideoSegmentClosed
from solus_api.livebench.session_stream_types import (
    MEDIA_PRODUCER,
    SessionStreamOut,
    StreamKind,
    sensor_kind_of,
)
from solus_api.services.artifacts import RUN_SENSOR_TOOL, add_artifact_row, store_artifact_bytes
from solus_api.storage import ArtifactStore

if TYPE_CHECKING:
    from solus_api.livebench.runs.run_recorder import RunRecorder
    from solus_api.livebench.runs.run_video_recorder import _RvrVideo

logger = logging.getLogger(__name__)

#: The widest instant a row can state (the row-size check, 1.7): a stored time may carry three
#: more fraction digits than Python writes, for each of a row's three times.
_RVR_LATEST: Final = datetime(9999, 12, 31, 23, 59, 59, 999_999, tzinfo=UTC)
_RVR_FRACTION_SLACK: Final = 9


def _rvr_reference(
    artifact_id: uuid.UUID, kind: StreamKind, device_id: str, span: tuple[datetime, datetime],
    **segment: Any,
) -> SensorReference:  # fmt: skip
    """One sensor row (R1): `segment` holds the `SensorSegment`'s fields beside its times."""
    sensor = rt.SensorSegment(from_at=span[0], to_at=span[1], **segment)
    kind_of = sensor_kind_of(kind)
    return SensorReference(
        artifact_id=artifact_id,
        timestamp=span[0],
        kind=kind_of,
        device_id=device_id,
        segment=sensor,
    )


def _rvr_fits(stream: SessionStreamOut) -> bool:
    """Whether the row the stream would file encodes within `SENSOR_ROW_MAX_BYTES` (1.7): its
    device key, codec, producer and size as the stream states them, every time at its widest."""
    widest, sides = (_RVR_LATEST, _RVR_LATEST), {"width": stream.width, "height": stream.height}
    probe = _rvr_reference(
        uuid.UUID(int=0), stream.kind, stream.device_id, widest, codec=stream.codec,
        producer=stream.producer, frame_count=MAX_SAFE_INT, **sides,
    )  # fmt: skip
    return len(probe.model_dump_json().encode()) + _RVR_FRACTION_SLACK <= rt.SENSOR_ROW_MAX_BYTES


def _rvr_logged(
    level: int, what: str, recorder: RunRecorder, closed: VideoSegmentClosed,
    exc: BaseException | None = None, *, artifact: str | None = None,
) -> None:  # fmt: skip
    """One line with the run, stream and index and the error's type, never a byte. A line that
    says the bytes were kept names them too (`artifact`, their key: an id)."""
    error = "" if exc is None else type(exc).__name__
    named = "" if artifact is None else f" artifact={artifact}"
    message = "run video segment %s: run=%s stream=%s index=%s%s error=%s"
    logger.log(level, message, what, recorder.run_id, closed.stream_id, closed.index, named, error)


def _rvr_row(
    video: _RvrVideo, closed: VideoSegmentClosed, artifact_id: uuid.UUID
) -> SensorReference:
    """The row a filed segment joins the run's sensors as (R1): `camera` for a video stream."""
    sink = video.sinks.get(closed.stream_id)
    kind: StreamKind = sink.stream.kind if sink is not None else "video"
    return _rvr_reference(
        artifact_id, kind, closed.device_id, (closed.from_at, closed.to_at), codec=closed.codec,
        producer=MEDIA_PRODUCER, width=closed.width, height=closed.height,
        frame_count=closed.frame_count,
    )  # fmt: skip


async def _rvr_file(
    recorder: RunRecorder, session: AsyncSession, artifacts: ArtifactStore, user_id: uuid.UUID,
    closed: VideoSegmentClosed, data: bytes, lock: asyncio.Lock | None,
) -> SensorReference | None:  # fmt: skip
    """File one closed video segment (R1), `file_segment`'s steps: the bytes stored outside
    every lock; under `lock` (the capture's) the artifact row, the record's row lock, a record
    not `running` rolled back (V1.2), its `recording` attr and one commit, after which the row is
    the recorder's. Any failure or cancel once the bytes began to be stored and before the
    COMMIT (its flush included) deletes them, shielded; one while the COMMIT is in flight keeps
    them, logged (it may have applied). A failure answers None (the chain counts the units)."""
    tap, video, size = _RrecStoreTap(artifacts), recorder.video, len(data)
    try:
        artifact_id = await store_artifact_bytes(tap, data)
        row = _rvr_row(video, closed, artifact_id)
        async with lock or asyncio.Lock():
            artifact = await add_artifact_row(
                session, tap, artifact_id, project_id=recorder.project_id, created_by=user_id,
                size_bytes=size, media_type=SEGMENT_MEDIA_TYPE, source_tool=RUN_SENSOR_TOOL,
                tool_call_id=None,
            )  # fmt: skip
            artifact.retained = True
            entity = await store.record(session, recorder.project_id, recorder.run_id, lock=True)
            if (status := store.summary(entity).status) != "running":
                await session.rollback()  # no row, and no lock held while the bytes go
                raise _RrecNotRunningError(status)
            stated = recorder.with_sensor(size, closed.device_id).model_dump(mode="json")
            entity.attrs = {**entity.attrs, store.RECORDING: stated}
            await session.flush()  # all but the COMMIT: `committing` is exactly its flight
            tap.committing = True
            await session.commit()
            video.list_row(row, closed.index, size)
    except asyncio.CancelledError:
        await _rvr_cancelled(video, tap, artifacts, closed)
        raise
    except Exception as exc:  # a record closed elsewhere is expected: a warning
        level = logging.WARNING if isinstance(exc, _RrecNotRunningError) else logging.ERROR
        _rvr_logged(level, "not filed", recorder, closed, exc)
        await _rvr_failed(recorder, tap, artifacts, closed, exc)
        return None
    _rvr_logged(logging.INFO, f"filed ({size} bytes)", recorder, closed)
    return row


async def _rvr_failed(
    recorder: RunRecorder, tap: _RrecStoreTap, artifacts: ArtifactStore,
    closed: VideoSegmentClosed, exc: Exception,
) -> None:  # fmt: skip
    """A filing that raised: before its COMMIT (its flush included) nothing applied, so the
    bytes it stored are deleted, shielded; while the COMMIT was in flight it may have applied
    and the record would count them: they are kept, logged with their key. No record ever lists
    the row (it never joins `video.sensors`), so that key is the only name of the blob and, when
    the COMMIT applied, its row: for reconciling by hand."""
    if tap.key is None:
        return
    if tap.committing:
        what = "commit in doubt, bytes kept"
        _rvr_logged(logging.WARNING, what, recorder, closed, exc, artifact=tap.key)
        return
    await asyncio.shield(_rrec_drop_bytes(artifacts, recorder.run_id, tap.key))


async def _rvr_cancelled(
    video: _RvrVideo, tap: _RrecStoreTap, artifacts: ArtifactStore, closed: VideoSegmentClosed
) -> None:
    """A filing cancelled (U1.4): before its COMMIT (its flush included), the bytes it stored are
    deleted, shielded; a cancel inside the COMMIT leaves them (it may have applied), logged with
    their key (`_rvr_failed` says why)."""
    if tap.key is None or video.listed(closed.index):
        return
    if tap.committing:
        _rvr_logged(logging.WARNING, "commit cancelled", video.recorder, closed, artifact=tap.key)
        return
    _rvr_logged(logging.WARNING, "filing cancelled", video.recorder, closed)
    await asyncio.shield(_rrec_drop_bytes(artifacts, video.recorder.run_id, tap.key))
