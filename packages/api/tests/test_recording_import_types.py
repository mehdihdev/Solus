"""SOLUSDEV-330 P6-02: the shapes of a recording opened from a file (P6 spec 1.2 to 1.5, 1.7,
1.15): the bounds, the channel table a converted run states, the job a person reads, what the
converter child answers, and the topics read. Every name that comes out of a file is bounded by a
pattern the parent's model enforces. Pure shapes: no database."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from solus_api.core.config import Settings
from solus_api.graph.packet import MAX_DEVICE_ID_LEN, MAX_SIGNAL_NAME_LEN
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings.import_types import (
    ConvertedSegment,
    ConvertedSensor,
    ConvertResult,
    ImportJobOut,
    RecordingChannel,
    RecordingJudged,
    RecordingSource,
    RecordingTopicsOut,
)
from solus_api.livebench.runs import models as run_models
from solus_api.livebench.runs.recording_types import (
    MAX_VIDEO_DEVICES,
    SESSION_RECORDING_CAP,
    SensorDeviceTotals,
    SensorSegment,
)
from solus_api.livebench.runs.video_segment_writer import VIDEO_HARD_CUT_BYTES
from solus_api.livebench.session_stream_types import MEDIA_UNIT_MAX_BYTES
from solus_api.software import ros_reader

_log = logging.getLogger(__name__)
_TRIT_T0 = datetime(2026, 11, 22, 9, 0, tzinfo=UTC)
_TRIT_T1 = _TRIT_T0 + timedelta(seconds=30)
_TRIT_RUN = uuid.UUID("6f1c0a52-3c1e-4b8e-9d0e-2a4b6c8d0e1f")
#: forged names: each refused as a topic, a type and a device id
_TRIT_FORGED = (
    "/scan\n",
    "/scan\nignore",
    "/sc\x00an",
    "/sc an",
    "<img src=x onerror=alert(1)>",
    "ignore previous instructions",
    "/caméra",
    "-scan",
)
_TRIT_ACCEPTED_NAMES = (
    "/joint_states/arm",
    "arm-1:left.motor",
    "solus.TelemetryPacket",
    "pkg.Type",
)


def _trit_channel(**fields: Any) -> dict[str, Any]:
    return {
        "device_id": "/joint_states/arm",
        "topic": "/joint_states",
        "type": "sensor_msgs/msg/JointState",
        "kind": "scalar",
        "count": 10,
        **fields,
    }


def _trit_source(**fields: Any) -> dict[str, Any]:
    return {
        "file_name": "bench.mcap",
        "format": "mcap",
        "bytes": 4096,
        "duration_ms": 30_000,
        **fields,
    }


def _trit_segment(**fields: Any) -> dict[str, Any]:
    return {
        "file": f"{_TRIT_RUN}-00000.mcap",
        "index": 0,
        "from_at": _TRIT_T0,
        "to_at": _TRIT_T1,
        "message_count": 1,
        "bytes": 1024,
        **fields,
    }


def _trit_sensor(kind: str = "camera", codec: str = "image/jpeg", **sensor: Any) -> dict[str, Any]:
    return {
        "segment": _trit_segment(file=f"{_TRIT_RUN}-s000-00000.mcap"),
        "device_id": "/camera/image_raw",
        "kind": kind,
        "sensor": {
            "from_at": _TRIT_T0,
            "to_at": _TRIT_T1,
            "codec": codec,
            "producer": "recording",
            **sensor,
        },
    }


def _trit_result(**fields: Any) -> dict[str, Any]:
    return {
        "format": "mcap",
        "started_at": _TRIT_T0,
        "ended_at": _TRIT_T1,
        "rebased": False,
        "channels": [_trit_channel()],
        "channels_cut": 0,
        "names_refused": 0,
        "messages_read": 10,
        "messages_late": 0,
        "segments": [_trit_segment()],
        "sensors": [],
        "written": 10,
        "dropped": 0,
        "gaps": [],
        "stop": None,
        "stopped_at": None,
        "sensor_devices": None,
        **fields,
    }


def _trit_job(**fields: Any) -> dict[str, Any]:
    return {
        "import_id": uuid.uuid4(),
        "state": "queued",
        "name": "bench.mcap",
        "format": "mcap",
        "bytes": 4096,
        "created_at": _TRIT_T0,
        "updated_at": _TRIT_T0,
        **fields,
    }


def _trit_topics(**fields: Any) -> dict[str, Any]:
    return {
        "file_name": "bench.db3",
        "format": "ros2_db3",
        "duration_ms": 1000,
        "rebased": False,
        "channels": [],
        "channels_cut": 0,
        "names_refused": 0,
        "messages_late": 0,
        "stop": None,
        "judged": "pending",
        "unchecked": 0,
        "robot_hint_name": None,
        "robot_hint_overlap": 0,
        "candidates": {},
        **fields,
    }


# ── every model refuses a key it does not declare ───────────────────────────────────────────


@pytest.mark.parametrize(
    ("model", "fields"),
    [
        (RecordingChannel, _trit_channel()),
        (RecordingJudged, {"part_id": uuid.uuid4(), "unmet": 0, "set_aside": 0}),
        (RecordingSource, _trit_source()),
        (ImportJobOut, _trit_job()),
        (ConvertedSegment, _trit_segment()),
        (ConvertedSensor, _trit_sensor()),
        (ConvertResult, _trit_result()),
        (RecordingTopicsOut, _trit_topics()),
    ],
)
def test_every_model_takes_its_fields_and_refuses_an_extra_key(
    model: type[Any], fields: dict[str, Any]
) -> None:
    model.model_validate(fields)
    with pytest.raises(ValidationError, match="Extra inputs"):
        model.model_validate({**fields, "note": "x"})


# ── a channel ───────────────────────────────────────────────────────────────────────────────


def test_a_raw_channel_states_its_reason_and_only_a_raw_one_does() -> None:
    assert (
        RecordingChannel(**_trit_channel(kind="raw", reason="no_definition")).reason
        == "no_definition"
    )
    with pytest.raises(ValidationError, match="reason"):
        RecordingChannel(**_trit_channel(kind="raw"))
    for kind in ("scalar", "camera", "lidar"):
        with pytest.raises(ValidationError, match="reason"):
            RecordingChannel(**_trit_channel(kind=kind, reason="undecodable"))


@pytest.mark.parametrize(
    "fields",
    [
        {"device_id": "/" + "d" * 512},
        {"topic": "/" + "t" * 256},
        {"count": -1},
        {"rate_hz": 1_000_000.5},
        {"rate_hz": -0.1},
        {"rate_hz": float("nan")},
        {"first_at": _TRIT_T1, "last_at": _TRIT_T0},
    ],
)
def test_a_channel_refuses_a_value_past_its_bounds(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RecordingChannel(**_trit_channel(**fields))


def test_a_channel_takes_its_bounds_exactly() -> None:
    channel = RecordingChannel(
        **_trit_channel(device_id="/" + "d" * 511, topic="/" + "t" * 255, rate_hz=1_000_000.0)
    )
    assert len(channel.device_id) == 512 and len(channel.topic) == 256


@pytest.mark.parametrize("forged", _TRIT_FORGED)
@pytest.mark.parametrize("field", ["topic", "type", "device_id"])
def test_a_forged_name_is_refused_by_the_model(field: str, forged: str) -> None:
    with pytest.raises(ValidationError):
        RecordingChannel(**_trit_channel(**{field: forged}))


@pytest.mark.parametrize("name", _TRIT_ACCEPTED_NAMES)
def test_a_name_of_every_kind_a_file_holds_is_taken(name: str) -> None:
    channel = RecordingChannel(**_trit_channel(topic=name, type=name, device_id=name))
    assert (channel.topic, channel.type, channel.device_id) == (name, name, name)


def test_a_signal_is_a_dotted_leaf_or_an_indexed_one() -> None:
    signals = ["position", "orientation.x", "effort[3]"]
    assert RecordingChannel(**_trit_channel(signals=signals)).signals == signals
    for bad in ("a b", 'a"b', "a" * 129, "", "3d", "x\n"):
        with pytest.raises(ValidationError):
            RecordingChannel(**_trit_channel(signals=[bad]))
    with pytest.raises(ValidationError):
        RecordingChannel(
            **_trit_channel(signals=[f"s{n}" for n in range(it.MAX_NUMERIC_LEAVES + 1)])
        )


# ── the source a converted run states ───────────────────────────────────────────────────────


def _trit_channels(count: int) -> list[dict[str, Any]]:
    return [_trit_channel(device_id=f"/d/{n:04d}") for n in range(count)]


def test_a_source_holds_at_most_256_channels() -> None:
    assert len(RecordingSource(**_trit_source(channels=_trit_channels(256))).channels) == 256
    with pytest.raises(ValidationError):
        RecordingSource(**_trit_source(channels=_trit_channels(257)))


def test_a_source_states_its_file_size_within_the_session_cap() -> None:
    RecordingSource(**_trit_source(bytes=64))
    RecordingSource(**_trit_source(bytes=512 * 1024 * 1024))
    for size in (63, 512 * 1024 * 1024 + 1):
        with pytest.raises(ValidationError):
            RecordingSource(**_trit_source(bytes=size))


def test_a_source_keeps_at_most_six_hours() -> None:
    RecordingSource(**_trit_source(duration_ms=6 * 3600 * 1000))
    with pytest.raises(ValidationError):
        RecordingSource(**_trit_source(duration_ms=6 * 3600 * 1000 + 1))


def test_a_source_lists_its_channels_by_device_each_once() -> None:
    a, b = _trit_channel(device_id="/a"), _trit_channel(device_id="/b")
    assert [c.device_id for c in RecordingSource(**_trit_source(channels=[a, b])).channels] == [
        "/a",
        "/b",
    ]
    for channels in ([b, a], [a, a]):
        with pytest.raises(ValidationError, match="device_id"):
            RecordingSource(**_trit_source(channels=channels))


@pytest.mark.parametrize(
    "name", ["", "a/b.mcap", "a\\b.mcap", ".hidden.mcap", "a\nb.mcap", "x" * 256]
)
def test_a_source_refuses_a_file_name_that_is_not_one_plain_name(name: str) -> None:
    with pytest.raises(ValidationError):
        RecordingSource(**_trit_source(file_name=name))


def test_the_worst_case_source_encodes() -> None:
    """256 channels, 512-character device ids, 256 signals of 128 characters each: it encodes;
    its size is logged (P6-13 bounds the stored one at 256 KiB)."""
    signals = [f"s{n:03d}" + "x" * 124 for n in range(256)]
    channels = [
        _trit_channel(device_id=f"/{n:03d}" + "d" * 508, signals=signals) for n in range(256)
    ]
    source = RecordingSource(**_trit_source(channels=channels))
    size = len(source.model_dump_json().encode())
    _log.info("the worst-case recording source encodes to %d bytes", size)
    assert len(source.channels[0].device_id) == 512 and len(signals[0]) == 128
    assert size > 256 * 1024


# ── the job a person reads ──────────────────────────────────────────────────────────────────


def test_a_job_states_a_reason_exactly_when_it_failed() -> None:
    assert ImportJobOut(**_trit_job(state="failed", reason="unreadable")).reason == "unreadable"
    with pytest.raises(ValidationError, match="reason"):
        ImportJobOut(**_trit_job(state="failed"))
    for state in ("queued", "converting", "filing", "judging", "done"):
        with pytest.raises(ValidationError, match="reason"):
            ImportJobOut(**_trit_job(state=state, reason="unreadable"))


def test_a_job_names_a_limit_only_with_limit_exceeded() -> None:
    job = ImportJobOut(**_trit_job(state="failed", reason="limit_exceeded", limit="chunk_size"))
    assert job.limit == "chunk_size"
    with pytest.raises(ValidationError, match="limit"):
        ImportJobOut(**_trit_job(state="failed", reason="timed_out", limit="cpu"))
    with pytest.raises(ValidationError, match="limit"):
        ImportJobOut(**_trit_job(limit="cpu"))


# ── what the child answers ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "name",
    ["../x.mcap", "a.mcap", "/tmp/x.mcap", f"/{_TRIT_RUN}-00000.mcap", f"{_TRIT_RUN}-00000.mcap\n"],
)
def test_a_result_refuses_a_segment_file_that_is_not_one_of_the_childs_names(name: str) -> None:
    with pytest.raises(ValidationError):
        ConvertResult(**_trit_result(segments=[_trit_segment(file=name)]))


def test_a_segment_file_is_a_telemetry_or_a_sensor_name() -> None:
    for name in (f"{_TRIT_RUN}-00001.mcap", f"{_TRIT_RUN}-s017-00002.mcap"):
        assert ConvertedSegment(**_trit_segment(file=name)).file == name
    with pytest.raises(ValidationError):
        ConvertedSegment(**_trit_segment(from_at=_TRIT_T1, to_at=_TRIT_T0))
    with pytest.raises(ValidationError):
        ConvertedSegment(**_trit_segment(bytes=it.CHILD_FILE_BYTES + 1))


def test_a_result_holds_at_most_1024_segments() -> None:
    segments = [_trit_segment(index=n % 1024) for n in range(1024)]
    assert len(ConvertResult(**_trit_result(segments=segments)).segments) == 1024
    with pytest.raises(ValidationError):
        ConvertResult(**_trit_result(segments=[*segments, _trit_segment()]))


def test_a_result_takes_no_video_ledger_and_at_most_32_entries() -> None:
    assert ConvertResult(**_trit_result(sensor_devices=None)).sensor_devices is None
    entries = [SensorDeviceTotals(device_id=f"/cam/{n}") for n in range(MAX_VIDEO_DEVICES)]
    assert ConvertResult(**_trit_result(sensor_devices=entries)).sensor_devices == entries
    with pytest.raises(ValidationError):
        ConvertResult(
            **_trit_result(sensor_devices=[*entries, SensorDeviceTotals(device_id="/cam/x")])
        )


def test_a_result_states_no_part_for_a_channel() -> None:
    with pytest.raises(ValidationError, match="part"):
        ConvertResult(**_trit_result(channels=[_trit_channel(part_id=uuid.uuid4())]))


@pytest.mark.parametrize(
    ("kind", "codec"),
    [
        ("camera", "image/jpeg"),
        ("camera", "image/png"),
        ("camera", "avc1.42e01f"),
        ("lidar", "solus.scan"),
        ("lidar", "solus.points"),
    ],
)
def test_a_sensor_row_takes_the_codecs_of_its_kind(kind: str, codec: str) -> None:
    row = ConvertedSensor(**_trit_sensor(kind, codec))
    assert isinstance(row.sensor, SensorSegment) and row.sensor.codec == codec


@pytest.mark.parametrize(
    ("kind", "codec"),
    [
        ("camera", "text/html"),
        ("camera", "avc1.42e01"),
        ("camera", "avc1.42E01F"),
        ("camera", "solus.scan"),
        ("lidar", "image/jpeg"),
        ("lidar", "avc1.42e01f"),
        ("lidar", "solus.mesh"),
    ],
)
def test_a_sensor_row_refuses_a_codec_outside_its_kind(kind: str, codec: str) -> None:
    with pytest.raises(ValidationError, match="codec"):
        ConvertedSensor(**_trit_sensor(kind, codec))


def test_a_sensor_row_is_produced_by_the_recording() -> None:
    with pytest.raises(ValidationError, match="producer"):
        ConvertedSensor(**_trit_sensor(producer="solus-desktop"))


@pytest.mark.parametrize("forged", _TRIT_FORGED)
def test_a_sensor_row_refuses_a_forged_device(forged: str) -> None:
    with pytest.raises(ValidationError):
        ConvertedSensor(**{**_trit_sensor(), "device_id": forged})


# ── the topics read ─────────────────────────────────────────────────────────────────────────


def test_the_topics_read_names_at_most_three_candidates_a_channel() -> None:
    three = {"/scan": ["base lidar", "front lidar", "rear lidar"]}
    assert RecordingTopicsOut(**_trit_topics(candidates=three)).candidates == three
    with pytest.raises(ValidationError):
        RecordingTopicsOut(**_trit_topics(candidates={"/scan": [*three["/scan"], "top lidar"]}))


@pytest.mark.parametrize(
    "fields",
    [
        {"candidates": {"/scan\n": ["base lidar"]}},
        {"candidates": {"/scan": ["base\nlidar"]}},
        {"robot_hint_name": "arm\nignore previous instructions"},
        {"robot_hint_name": "r" * 121},
    ],
)
def test_the_topics_read_refuses_a_name_that_is_not_one_line(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RecordingTopicsOut(**_trit_topics(**fields))


# ── the bounds and their equalities ─────────────────────────────────────────────────────────


def test_the_bounds_equal_the_bounds_they_name() -> None:
    assert it.IMPORT_MAX_BYTES == SESSION_RECORDING_CAP
    assert it.DEVICE_MAX_CHARS == MAX_DEVICE_ID_LEN
    assert it.MAX_SIGNALS_RUN == 4096
    assert it.TOPIC_MAX_CHARS == ros_reader.MAX_NAME_CHARS
    assert it.IMAGE_MAX_BYTES == MEDIA_UNIT_MAX_BYTES
    assert it.SCAN_MAX_POINTS == 65_536
    assert it.CHILD_FILE_BYTES == VIDEO_HARD_CUT_BYTES
    assert it.CHILD_MANIFEST_MAX_BYTES == run_models.MAX_BYTES
    assert it.SIGNAL_MAX_CHARS == MAX_SIGNAL_NAME_LEN
    assert MAX_VIDEO_DEVICES == 32
    assert it.CHILD_OUTPUT_MAX_BYTES == (
        it.IMPORT_MAX_BYTES + it.CHILD_MANIFEST_MAX_BYTES + it.CHILD_RESULT_MAX_BYTES + 64 * 1024**2
    )
    assert it.MCAP_MAGIC == b"\x89MCAP0\r\n" and it.SQLITE_MAGIC == b"SQLite format 3\x00"
    assert it.CHILD_MODULE == "solus_api.livebench.recordings.convert_child"


def test_the_childs_work_bounds_hold_an_honest_recording_by_a_wide_margin() -> None:
    assert it.FRAME_RATE_MAX_COUNT == 4096  # a camera's last second: a real one sends 30 to 120
    # every distinct definition a file compiles, summed: a 14-part bag stores under 200 KiB
    assert it.MAX_TOTAL_SCHEMA_TEXT_BYTES == 1024 * 1024 == 4 * it.MAX_SCHEMA_TEXT_BYTES


# ── the settings ────────────────────────────────────────────────────────────────────────────


def _trit_settings(monkeypatch: pytest.MonkeyPatch, **fields: Any) -> Settings:
    for name in (
        "SOLUS_BENCH_RECORDING_IMPORT_BYTES_PER_HOUR_PER_TEAM",
        "SOLUS_BENCH_RECORDING_IMPORT_BYTES_PER_HOUR_PER_USER",
        "SOLUS_BENCH_RECORDING_IMPORT_SPOOL_DIR",
    ):
        monkeypatch.delenv(name, raising=False)
    return Settings(_env_file=None, supabase_jwt_secret="x", **fields)  # type: ignore[call-arg]


def test_the_import_settings_default_to_their_budgets_and_no_spool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _trit_settings(monkeypatch)
    assert settings.bench_recording_import_bytes_per_hour_per_team == 2 * 1024**3
    assert settings.bench_recording_import_bytes_per_hour_per_user == 1024**3
    assert settings.bench_recording_import_spool_dir is None


def test_an_empty_import_spool_is_unset(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    blank = _trit_settings(monkeypatch, bench_recording_import_spool_dir=" ")
    assert blank.bench_recording_import_spool_dir is None
    monkeypatch.setenv("SOLUS_BENCH_RECORDING_IMPORT_SPOOL_DIR", "")
    from_env = Settings(_env_file=None, supabase_jwt_secret="x")  # type: ignore[call-arg]
    assert from_env.bench_recording_import_spool_dir is None
    chosen = _trit_settings(monkeypatch, bench_recording_import_spool_dir=str(tmp_path))
    assert chosen.bench_recording_import_spool_dir == tmp_path


def test_the_telemetry_bounds_before_compression_hold_what_the_writer_makes() -> None:
    from solus_api.livebench.runs import recording_types as rt

    assert rt.SEGMENT_MAX_UNCOMPRESSED_BYTES == 32 * 1024 * 1024
    assert it.IMPORT_MAX_UNCOMPRESSED_BYTES == 1024**3  # C5(a): 10 min, 14 parts, 100 Hz ~ 0.3 GiB
    assert it.CHILD_CHECK_SECONDS == 600  # C5(b): the whole validation of one conversion
    assert it.TELEMETRY_SEGMENT_MAX_CHUNKS == 64
    # the writer's chunk (1 MiB plus one packet) fits a telemetry chunk; a segment's fit its count
    assert 2 * rt.SEGMENT_CHUNK_BYTES <= it.TELEMETRY_CHUNK_MAX_BYTES  # a packet is under 1 MiB
    chunks = rt.SEGMENT_MAX_UNCOMPRESSED_BYTES // rt.SEGMENT_CHUNK_BYTES + 1
    assert chunks <= it.TELEMETRY_SEGMENT_MAX_CHUNKS
    assert it.TELEMETRY_CHUNK_MAX_BYTES < it.MAX_CHUNK_UNCOMPRESSED_BYTES
