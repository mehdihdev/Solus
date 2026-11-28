"""SOLUSDEV-330 P5-02: a session's streams and the media socket's wire messages (P5 spec 1.1),
and the `local_media` provider's config (1.4). Pure shapes: no database."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError
from solus_api.livebench import sessions
from solus_api.livebench.bench_subject_types import LocalMediaRealConfig
from solus_api.livebench.session_stream_types import (
    MAX_SESSION_STREAMS,
    MAX_VIDEO_FPS,
    MAX_VIDEO_HEIGHT,
    MAX_VIDEO_WIDTH,
    MEDIA_CODEC,
    MEDIA_PACKETS_PER_FRAME,
    MEDIA_PRODUCER,
    MEDIA_SOCKETS_PER_USER,
    MediaAuthenticate,
    MediaGap,
    MediaOpen,
    MediaPackets,
    MediaStillsSent,
    MediaText,
    SessionStreamOut,
    StreamKind,
    sensor_kind_of,
)

_SST_AT = datetime(2026, 11, 21, 9, 0, tzinfo=UTC)
_SST_PART = uuid.UUID(int=0x5501)
_SST_TEXT: TypeAdapter[MediaPackets | MediaGap | MediaStillsSent] = TypeAdapter(MediaText)


def _sst_row(**fields: Any) -> dict[str, Any]:
    return {
        "stream_id": uuid.UUID(int=0x5502),
        "part_id": _SST_PART,
        "device_id": "usb:BENCH-FIXTURE-CAMERA-0001",
        "kind": "video",
        "codec": MEDIA_CODEC,
        "width": 640,
        "height": 360,
        "fps": 15.0,
        "clock": {"basis": "wall", "stamped_by": "host"},
        "producer": MEDIA_PRODUCER,
        "status": "live",
        "started_at": _SST_AT,
        **fields,
    }


def _sst_ended(**fields: Any) -> dict[str, Any]:
    ended = {
        "status": "ended",
        "ended_at": _SST_AT + timedelta(seconds=5),
        "end_reason": "closed",
    }
    return _sst_row(**{**ended, **fields})


def _sst_open(**fields: Any) -> dict[str, Any]:
    return {
        "type": "open",
        "part_id": str(_SST_PART),
        "kind": "video",
        "codec": MEDIA_CODEC,
        "width": 640,
        "height": 360,
        "fps": 15.0,
        **fields,
    }


def _sst_auth(**fields: Any) -> dict[str, Any]:
    return {"type": "authenticate", "token": "t", "project_id": str(uuid.uuid4()), **fields}


def _sst_packets(count: int = 1, **fields: Any) -> dict[str, Any]:
    return {"type": "packets", "packets": [{"n": index} for index in range(count)], **fields}


def _sst_gap(**fields: Any) -> dict[str, Any]:
    return {"type": "gap", "from_us": 1_000, "to_us": 2_000, "count": 3, **fields}


def test_a_live_and_an_ended_row_are_taken_with_their_defaults() -> None:
    live = SessionStreamOut.model_validate(_sst_row())
    ended = SessionStreamOut.model_validate(_sst_ended(units=12, bytes=4_096))

    assert (live.status, live.ended_at, live.end_reason, live.units, live.bytes) == (
        "live",
        None,
        None,
        0,
        0,
    )
    assert (ended.end_reason, ended.units, ended.bytes) == ("closed", 12, 4_096)
    assert live.clock.model_dump() == {"basis": "wall", "stamped_by": "host"}


def test_a_row_without_its_size_is_taken() -> None:
    row = SessionStreamOut.model_validate(_sst_row(width=None, height=None, fps=None))

    assert (row.width, row.height, row.fps) == (None, None, None)


@pytest.mark.parametrize(
    "fields",
    [
        {"extra": 1},
        {"width": 0},
        {"width": MAX_VIDEO_WIDTH + 1},
        {"height": 0},
        {"height": MAX_VIDEO_HEIGHT + 1},
        {"fps": 0},
        {"fps": 61},
        {"device_id": ""},
        {"device_id": "d" * 513},
        {"kind": "audio"},
        {"units": -1},
        {"clock": {"basis": "since_boot", "stamped_by": "host"}},
        {"started_at": datetime(2026, 11, 21, 9, 0)},
    ],
)
def test_a_row_out_of_its_bounds_is_refused(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SessionStreamOut.model_validate(_sst_row(**fields))


@pytest.mark.parametrize("missing", ["ended_at", "end_reason"])
def test_an_ended_row_needs_its_end_time_and_reason(missing: str) -> None:
    with pytest.raises(ValidationError, match="ended"):
        SessionStreamOut.model_validate(_sst_ended(**{missing: None}))


@pytest.mark.parametrize(
    "fields",
    [{"ended_at": _SST_AT}, {"end_reason": "closed"}],
)
def test_a_live_row_has_no_end(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="ended"):
        SessionStreamOut.model_validate(_sst_row(**fields))


def test_a_row_is_frozen() -> None:
    row = SessionStreamOut.model_validate(_sst_row())

    with pytest.raises(ValidationError):
        row.units = 3


@pytest.mark.parametrize(
    ("kind", "sensor"),
    [("video", "camera"), ("scan", "lidar"), ("points", "lidar")],
)
def test_each_stream_kind_files_its_sensor_kind(kind: StreamKind, sensor: str) -> None:
    assert sensor_kind_of(kind) == sensor


def test_the_wire_messages_take_their_happy_shapes() -> None:
    auth = MediaAuthenticate.model_validate(_sst_auth(token="x" * 8192))
    opened = MediaOpen.model_validate(_sst_open(width=16, height=16, fps=MAX_VIDEO_FPS))
    packets = MediaPackets.model_validate(_sst_packets(MEDIA_PACKETS_PER_FRAME))
    gap = MediaGap.model_validate(_sst_gap(from_us=5, to_us=5))

    assert len(auth.token) == 8192
    assert "x" * 8 not in repr(auth)
    assert (opened.width, opened.part_id) == (16, _SST_PART)
    assert len(packets.packets) == MEDIA_PACKETS_PER_FRAME
    assert (gap.from_us, gap.to_us, gap.count) == (5, 5, 3)


@pytest.mark.parametrize(
    ("model", "payload"),
    [
        (MediaAuthenticate, _sst_auth(extra=1)),
        (MediaAuthenticate, _sst_auth(token="")),
        (MediaAuthenticate, _sst_auth(token="x" * 8193)),
        (MediaAuthenticate, _sst_auth(project_id="not-a-uuid")),
        (MediaOpen, _sst_open(extra=1)),
        (MediaOpen, _sst_open(width=15)),
        (MediaOpen, _sst_open(width=MAX_VIDEO_WIDTH + 1)),
        (MediaOpen, _sst_open(height=15)),
        (MediaOpen, _sst_open(height=MAX_VIDEO_HEIGHT + 1)),
        (MediaOpen, _sst_open(fps=0)),
        (MediaOpen, _sst_open(fps=MAX_VIDEO_FPS + 1)),
        (MediaOpen, _sst_open(codec="avc1.640028")),
        (MediaOpen, _sst_open(kind="scan")),
        (MediaPackets, _sst_packets(extra=1)),
        (MediaPackets, _sst_packets(0)),
        (MediaPackets, _sst_packets(MEDIA_PACKETS_PER_FRAME + 1)),
        (MediaGap, _sst_gap(extra=1)),
        (MediaGap, _sst_gap(from_us=2_000, to_us=1_000)),
        (MediaGap, _sst_gap(from_us=-1)),
        (MediaGap, _sst_gap(to_us=2**53)),
        (MediaGap, _sst_gap(count=0)),
        (MediaGap, _sst_gap(count=1_000_001)),
    ],
)
def test_each_wire_message_refuses_an_extra_key_and_each_bound(
    model: type[Any], payload: dict[str, Any]
) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(payload)


def test_a_text_frame_is_picked_by_its_type() -> None:
    assert isinstance(_SST_TEXT.validate_python(_sst_packets()), MediaPackets)
    assert isinstance(_SST_TEXT.validate_python(_sst_gap()), MediaGap)


def test_the_text_adapter_picks_stills_sent_by_its_type() -> None:
    body = {"type": "stills_sent", "request_id": str(uuid.UUID(int=0x5503)), "count": 2}
    sent = _SST_TEXT.validate_python(body)
    assert isinstance(sent, MediaStillsSent) and sent.count == 2


@pytest.mark.parametrize("payload", [_sst_open(), _sst_auth(), {"packets": [{}]}])
def test_a_text_frame_of_another_type_is_refused(payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _SST_TEXT.validate_python(payload)


def test_the_local_media_config_takes_up_to_its_parts() -> None:
    parts = [uuid.UUID(int=0x5600 + index) for index in range(4)]

    cfg = LocalMediaRealConfig.model_validate({"provider": "local_media", "part_ids": parts})

    assert cfg.part_ids == parts


@pytest.mark.parametrize(
    "part_ids",
    [
        [],
        [uuid.UUID(int=0x5700 + index) for index in range(MAX_SESSION_STREAMS + 1)],
        [_SST_PART, _SST_PART],
    ],
)
def test_the_local_media_config_refuses_no_parts_too_many_and_a_repeat(
    part_ids: list[uuid.UUID],
) -> None:
    with pytest.raises(ValidationError):
        LocalMediaRealConfig.model_validate({"provider": "local_media", "part_ids": part_ids})


@pytest.mark.parametrize(
    "payload",
    [
        {"provider": "parts", "part_ids": [str(_SST_PART)]},
        {"provider": "local_media", "part_ids": [str(_SST_PART)], "window_seconds": 1.0},
    ],
)
def test_the_local_media_config_refuses_another_provider_and_an_extra_key(
    payload: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        LocalMediaRealConfig.model_validate(payload)


def test_one_users_socket_cap_holds_every_stream_of_every_active_session() -> None:
    assert MEDIA_SOCKETS_PER_USER >= sessions.DEFAULT_MAX_ACTIVE_PER_PROJECT * MAX_SESSION_STREAMS
