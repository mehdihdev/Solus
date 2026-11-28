"""SOLUSDEV-330 P10-12: a robot computer's stream rows (P10 spec 1.10,
docs/api/bench-sessions.md section 15, "A robot computer's streams").

A robot link lists its video, scan and point streams in the session's table. For them the row
widens: a video codec is `avc1.` and six hex digits of either case, or `vp8`; the device stamps
the times; the producer may be `robot-computer`; three optional keys name the computer's brain,
its encoder word and the encoder's CPU. A P5 row dumps exactly as before.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError
from solus_api.livebench.session_stream_types import MEDIA_CODEC, MEDIA_PRODUCER, SessionStreamOut

_TSR_AT = datetime(2026, 11, 23, 9, 0, tzinfo=UTC)
_TSR_BRAIN = uuid.UUID(int=0x1012)
#: a P5 row as it dumped before P10, key for key
_TSR_P5_DUMP = {
    "stream_id": "00000000-0000-0000-0000-000000005502",
    "part_id": "00000000-0000-0000-0000-000000005501",
    "device_id": "usb:BENCH-FIXTURE-CAMERA-0001",
    "kind": "video",
    "codec": MEDIA_CODEC,
    "width": 640,
    "height": 360,
    "fps": 15.0,
    "clock": {"basis": "wall", "stamped_by": "host"},
    "producer": MEDIA_PRODUCER,
    "status": "live",
    "started_at": "2026-11-23T09:00:00Z",
    "ended_at": None,
    "end_reason": None,
    "units": 0,
    "bytes": 0,
}


def _tsr_row(**fields: Any) -> dict[str, Any]:
    return {
        "stream_id": uuid.UUID(int=0x5502),
        "part_id": uuid.UUID(int=0x5501),
        "device_id": "usb:BENCH-FIXTURE-CAMERA-0001",
        "kind": "video",
        "codec": MEDIA_CODEC,
        "width": 640,
        "height": 360,
        "fps": 15.0,
        "clock": {"basis": "wall", "stamped_by": "host"},
        "producer": MEDIA_PRODUCER,
        "status": "live",
        "started_at": _TSR_AT,
        **fields,
    }


def _tsr_robot(**fields: Any) -> dict[str, Any]:
    robot: dict[str, Any] = {
        "device_id": "/camera/front/image_raw",
        "codec": "avc1.64001f",
        "clock": {"basis": "wall", "stamped_by": "device"},
        "producer": "robot-computer",
        "brain_id": _TSR_BRAIN,
        "encoder": "x264",
        "encoder_cpu_pct": 37.5,
    }
    return _tsr_row(**{**robot, **fields})


@pytest.mark.parametrize(
    "codec", ["vp8", "avc1.64001f", "avc1.42E01F", "avc1.4d401F"], ids=lambda c: c
)
def test_a_video_row_takes_an_h264_or_vp8_codec(codec: str) -> None:
    assert SessionStreamOut.model_validate(_tsr_robot(codec=codec)).codec == codec


@pytest.mark.parametrize(
    "codec",
    ["text/html", "avc1.zz0000", "avc1.42E01", "avc1.42E01F0", "VP8", " vp8", "avc1.42E01F\n"],
    ids=["html", "not-hex", "five-digits", "seven-digits", "upper-vp8", "space", "newline"],
)
def test_any_other_video_codec_is_refused(codec: str) -> None:
    with pytest.raises(ValidationError):
        SessionStreamOut.model_validate(_tsr_robot(codec=codec))


def test_a_robot_row_carries_its_brain_encoder_and_the_device_stamp() -> None:
    row = SessionStreamOut.model_validate(_tsr_robot())

    assert (row.brain_id, row.encoder, row.encoder_cpu_pct) == (_TSR_BRAIN, "x264", 37.5)
    assert (row.clock.stamped_by, row.producer) == ("device", "robot-computer")
    dumped = row.model_dump(mode="json")
    assert list(dumped)[-3:] == ["brain_id", "encoder", "encoder_cpu_pct"]
    assert dumped["brain_id"] == str(_TSR_BRAIN)


@pytest.mark.parametrize(
    "fields",
    [
        {"encoder": "h264"},
        {"encoder_cpu_pct": -0.1},
        {"encoder_cpu_pct": 1600.1},
        {"brain_id": "not-a-uuid"},
        {"clock": {"basis": "wall", "stamped_by": "unknown"}},
        {"producer": "x" * 129},
    ],
    ids=["encoder-word", "negative-cpu", "cpu-past-16-cores", "brain-id", "stamped-by", "long"],
)
def test_a_robot_rows_new_fields_are_bounded(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SessionStreamOut.model_validate(_tsr_robot(**fields))


def test_the_cpu_bound_is_sixteen_cores() -> None:
    row = SessionStreamOut.model_validate(_tsr_robot(encoder_cpu_pct=1600))

    assert row.encoder_cpu_pct == 1600


def test_a_p5_row_dumps_exactly_as_before() -> None:
    row = SessionStreamOut.model_validate(_tsr_row())

    assert row.model_dump(mode="json") == _TSR_P5_DUMP
    assert list(row.model_dump(mode="json")) == list(_TSR_P5_DUMP)
    assert json.loads(row.model_dump_json()) == _TSR_P5_DUMP


def test_a_scan_row_keeps_its_codec_as_text() -> None:
    """Only a video row's codec is a video codec (the desktop's `streamCodecFits` reads so)."""
    row = SessionStreamOut.model_validate(
        _tsr_robot(kind="scan", codec="zlib", width=None, height=None, fps=None, encoder=None)
    )

    assert row.codec == "zlib"
    assert "encoder" not in row.model_dump(mode="json")
