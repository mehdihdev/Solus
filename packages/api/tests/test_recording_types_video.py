"""SOLUSDEV-330 P5-02: the recording fields video adds (P5 spec 1.3): a sensor segment's
picture size and frame count, the run's five `sensor_*` fields, and the `local` link carrier.
Pure shapes: no database."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, get_args

import pytest
from pydantic import ValidationError
from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.livebench.runs.models import SensorReference
from solus_api.livebench.runs.recording_types import (
    MAX_RUN_GAPS,
    MAX_VIDEO_SEGMENTS,
    SENSOR_ROW_MAX_BYTES,
    VIDEO_QUEUE_MAX_BYTES,
    RunRecording,
    SensorSegment,
)
from solus_api.livebench.session_link_types import LinkCarrier
from solus_api.livebench.session_stream_types import MEDIA_CODEC, MEDIA_PRODUCER

_RTV_START = datetime(2026, 11, 21, 9, 0, 0, 123_456, tzinfo=UTC)
_RTV_LATER = _RTV_START + timedelta(seconds=59, microseconds=876_543)
_RTV_SENSOR_FIELDS = (
    "sensor_bytes",
    "sensor_dropped",
    "sensor_gaps",
    "sensor_stopped_at",
    "sensor_stop_reason",
)


def _rtv_segment(**fields: Any) -> dict[str, Any]:
    return {
        "from_at": _RTV_START,
        "to_at": _RTV_LATER,
        "codec": MEDIA_CODEC,
        "producer": MEDIA_PRODUCER,
        **fields,
    }


def _rtv_gap(index: int) -> dict[str, Any]:
    at = _RTV_START + timedelta(seconds=index)
    return {"from_at": at, "to_at": at, "count": 1}


def _rtv_p4_dump() -> dict[str, Any]:
    return {
        "mode": "full",
        "segments": [],
        "gaps": [
            {
                "from_at": "2026-11-21T09:00:00.123456Z",
                "to_at": "2026-11-21T09:00:01Z",
                "count": 2,
            }
        ],
        "bytes": 2_048,
        "written": 40,
        "dropped": 1,
        "stopped_at": "2026-11-21T09:01:00Z",
        "stop_reason": "segment_limit",
        "overview_only_reason": None,
    }


def test_the_video_bounds_are_the_specs() -> None:
    assert (MAX_VIDEO_SEGMENTS, VIDEO_QUEUE_MAX_BYTES, SENSOR_ROW_MAX_BYTES) == (
        1024,
        8 * 1024 * 1024,
        1024,
    )


def test_a_sensor_segment_without_the_video_fields_reads_them_none() -> None:
    segment = SensorSegment.model_validate(_rtv_segment())

    assert (segment.width, segment.height, segment.frame_count) == (None, None, None)


def test_a_sensor_segment_takes_its_picture_size_and_frame_count() -> None:
    segment = SensorSegment.model_validate(_rtv_segment(width=640, height=360, frame_count=900))

    assert (segment.width, segment.height, segment.frame_count) == (640, 360, 900)
    assert list(segment.model_dump())[-3:] == ["width", "height", "frame_count"]


@pytest.mark.parametrize(
    "fields",
    [
        {"width": 0},
        {"width": 4097},
        {"height": 0},
        {"height": 4097},
        {"frame_count": 0},
        {"extra": 1},
    ],
)
def test_a_sensor_segment_out_of_its_bounds_is_refused(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SensorSegment.model_validate(_rtv_segment(**fields))


def test_a_sensor_segment_ending_before_it_starts_is_refused() -> None:
    with pytest.raises(ValidationError, match="to_at is before from_at"):
        SensorSegment.model_validate(_rtv_segment(from_at=_RTV_LATER, to_at=_RTV_START))


def test_a_sensor_segment_of_one_instant_is_taken() -> None:
    segment = SensorSegment.model_validate(_rtv_segment(to_at=_RTV_START))

    assert segment.from_at == segment.to_at


def test_a_run_recording_defaults_the_five_sensor_fields() -> None:
    recording = RunRecording(mode="full")

    assert [getattr(recording, name) for name in _RTV_SENSOR_FIELDS] == [0, 0, [], None, None]
    assert list(recording.model_dump())[-5:] == list(_RTV_SENSOR_FIELDS)


def test_a_run_recording_takes_the_sensor_fields() -> None:
    recording = RunRecording.model_validate(
        {
            "mode": "full",
            "sensor_bytes": 4_096,
            "sensor_dropped": 7,
            "sensor_gaps": [_rtv_gap(0)],
            "sensor_stopped_at": _RTV_LATER,
            "sensor_stop_reason": "interrupted",
        }
    )

    assert (recording.sensor_bytes, recording.sensor_dropped) == (4_096, 7)
    assert (recording.sensor_stopped_at, recording.sensor_stop_reason) == (
        _RTV_LATER,
        "interrupted",
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"sensor_bytes": -1},
        {"sensor_dropped": -1},
        {"sensor_gaps": [_rtv_gap(index) for index in range(MAX_RUN_GAPS + 1)]},
        {"sensor_stop_reason": "closed"},
        {"sensor_stopped_at": datetime(2026, 11, 21, 9, 0)},
    ],
)
def test_a_run_recording_refuses_sensor_fields_out_of_bounds(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RunRecording.model_validate({"mode": "full", **fields})


def test_a_run_recording_takes_as_many_sensor_gaps_as_telemetry_gaps() -> None:
    gaps = [_rtv_gap(index) for index in range(MAX_RUN_GAPS)]

    recording = RunRecording.model_validate({"mode": "full", "sensor_gaps": gaps})

    assert len(recording.sensor_gaps) == MAX_RUN_GAPS == 64


def test_a_p4_run_recording_dump_loads_unchanged() -> None:
    dumped = _rtv_p4_dump()

    loaded = RunRecording.model_validate(dumped).model_dump(mode="json")

    assert {key: loaded[key] for key in dumped} == dumped
    assert list(loaded) == [*dumped, *_RTV_SENSOR_FIELDS]
    assert [loaded[name] for name in _RTV_SENSOR_FIELDS] == [0, 0, [], None, None]


def test_the_link_carrier_has_local() -> None:
    assert get_args(LinkCarrier) == ("serial", "bus", "sim", "udp", "ssh", "local")


def test_the_largest_sensor_row_encodes_within_its_bound() -> None:
    row = SensorReference(
        artifact_id=uuid.UUID(int=MAX_SAFE_INT),
        timestamp=_RTV_START,
        kind="camera",
        device_id="d" * 512,
        segment=SensorSegment.model_validate(
            _rtv_segment(width=4096, height=4096, frame_count=MAX_SAFE_INT)
        ),
    )

    encoded = row.model_dump_json().encode()

    assert ".123456" in encoded.decode()
    assert len(encoded) <= SENSOR_ROW_MAX_BYTES
