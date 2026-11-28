"""SOLUSDEV-330 P5-13: the video filing body (P5 spec 1.7, R1; `run_video_filing.py`).

The pure pieces of R1's filing, apart from the database: the row a segment files as (a `camera`
row, `MEDIA_PRODUCER`, its times and counts), the row-size probe `open_video` refuses a stream by
(a 512-character ASCII device key fits; 512 four-byte characters do not), the log line (the run,
stream and index and an error's type, never a byte), and a cancelled filing's cleanup (U1.4: the
bytes deleted before the commit began, kept once it began, nothing stored nothing deleted).
The database paths are `test_run_recorder_video.py`'s.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from solus_api.livebench.runs import run_video_filing
from solus_api.livebench.runs.recording_types import SENSOR_ROW_MAX_BYTES
from solus_api.livebench.runs.run_recorder import _RrecStoreTap
from solus_api.livebench.runs.run_video_filing import (
    _RVR_LATEST,
    _rvr_cancelled,
    _rvr_fits,
    _rvr_logged,
    _rvr_reference,
    _rvr_row,
)
from solus_api.livebench.runs.video_segment_writer import VideoSegmentClosed
from solus_api.livebench.session_stream_types import MEDIA_PRODUCER
from test_run_video_recorder import _trvr_stream

_TRVF_FROM = datetime(2026, 11, 21, 9, 0, tzinfo=UTC)
_TRVF_TO = _TRVF_FROM + timedelta(seconds=4)


def _trvf_closed(stream_id: uuid.UUID, *, index: int = 3) -> VideoSegmentClosed:
    return VideoSegmentClosed(
        path=Path("/nonexistent/segment.mcap"),
        index=index,
        stream_id=stream_id,
        device_id="usb:BENCH-FIXTURE-CAMERA-0001",
        from_at=_TRVF_FROM,
        to_at=_TRVF_TO,
        frame_count=60,
        bytes=4096,
        codec="h264",
        width=640,
        height=360,
    )


class _TrvfArtifacts:
    """An artifact store that only notes the keys it is asked to delete."""

    backend = "memory"

    def __init__(self) -> None:
        self.deleted: list[str] = []

    async def put(self, key: str, data: bytes) -> None:
        return None

    async def get(self, key: str) -> bytes:
        return b""

    async def delete(self, key: str) -> None:
        self.deleted.append(key)


def _trvf_video(listed: bool = False, sinks: dict[uuid.UUID, Any] | None = None) -> Any:
    recorder = SimpleNamespace(run_id=uuid.uuid4())
    return SimpleNamespace(recorder=recorder, sinks=sinks or {}, listed=lambda _index: listed)


def _trvf_tap(artifacts: _TrvfArtifacts, *, key: str | None, committing: bool) -> _RrecStoreTap:
    tap = _RrecStoreTap(artifacts)  # type: ignore[arg-type]
    tap.key, tap.committing = key, committing
    return tap


def test_a_segment_files_as_a_camera_row_with_its_times_and_counts() -> None:
    stream = _trvr_stream()
    closed = _trvf_closed(stream.stream_id)
    artifact_id = uuid.uuid4()
    video = _trvf_video(sinks={stream.stream_id: SimpleNamespace(stream=stream)})

    row = _rvr_row(video, closed, artifact_id)

    assert (row.artifact_id, row.kind, row.device_id, row.timestamp) == (
        artifact_id,
        "camera",
        closed.device_id,
        _TRVF_FROM,
    )
    segment = row.segment
    assert segment is not None
    assert (segment.from_at, segment.to_at, segment.frame_count) == (_TRVF_FROM, _TRVF_TO, 60)
    assert (segment.codec, segment.producer, segment.width, segment.height) == (
        "h264",
        MEDIA_PRODUCER,
        640,
        360,
    )


def test_a_segment_whose_sink_is_gone_still_files_as_a_camera_row() -> None:
    row = _rvr_row(_trvf_video(), _trvf_closed(uuid.uuid4()), uuid.uuid4())

    assert row.kind == "camera"


def test_the_reference_states_its_first_time_as_the_rows_timestamp() -> None:
    span = (_RVR_LATEST, _RVR_LATEST)
    row = _rvr_reference(
        uuid.UUID(int=0), "video", "k", span, codec="h264", producer=MEDIA_PRODUCER, frame_count=1
    )

    assert row.timestamp == _RVR_LATEST and row.segment is not None
    assert row.segment.to_at == _RVR_LATEST


def test_the_row_size_probe_admits_an_ascii_key_and_refuses_a_wide_one() -> None:
    ascii_key = _trvr_stream().model_copy(update={"device_id": "c" * 512})
    wide_key = _trvr_stream().model_copy(update={"device_id": "\U0001f4f7" * 512})

    assert _rvr_fits(ascii_key) is True
    assert _rvr_fits(wide_key) is False
    assert len(wide_key.device_id.encode()) > SENSOR_ROW_MAX_BYTES


def test_the_log_line_names_the_run_stream_index_and_error_type_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = SimpleNamespace(run_id=uuid.uuid4())
    closed = _trvf_closed(uuid.uuid4(), index=7)

    with caplog.at_level(logging.ERROR, logger=run_video_filing.__name__):
        _rvr_logged(logging.ERROR, "not filed", recorder, closed, ValueError("secret bytes"))  # type: ignore[arg-type]

    assert [r.getMessage() for r in caplog.records] == [
        f"run video segment not filed: run={recorder.run_id} stream={closed.stream_id}"
        " index=7 error=ValueError"
    ]


async def test_a_filing_cancelled_before_its_commit_deletes_its_bytes() -> None:
    artifacts = _TrvfArtifacts()
    tap = _trvf_tap(artifacts, key="runs/abc", committing=False)

    await _rvr_cancelled(_trvf_video(), tap, artifacts, _trvf_closed(uuid.uuid4()))  # type: ignore[arg-type]

    assert artifacts.deleted == ["runs/abc"]


async def test_a_filing_cancelled_inside_its_commit_keeps_its_bytes(
    caplog: pytest.LogCaptureFixture,
) -> None:
    artifacts = _TrvfArtifacts()
    tap = _trvf_tap(artifacts, key="runs/abc", committing=True)

    with caplog.at_level(logging.WARNING, logger=run_video_filing.__name__):
        await _rvr_cancelled(_trvf_video(), tap, artifacts, _trvf_closed(uuid.uuid4()))  # type: ignore[arg-type]

    assert artifacts.deleted == []
    assert any("commit cancelled" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(("key", "listed"), [(None, False), ("runs/abc", True)])
async def test_a_cancel_with_nothing_stored_or_already_listed_deletes_nothing(
    key: str | None, listed: bool
) -> None:
    artifacts = _TrvfArtifacts()
    tap = _trvf_tap(artifacts, key=key, committing=False)

    await _rvr_cancelled(_trvf_video(listed), tap, artifacts, _trvf_closed(uuid.uuid4()))  # type: ignore[arg-type]

    assert artifacts.deleted == []
