"""SOLUSDEV-330 P6-09: the converter child (P6 spec 1.7, 1.10, 1.11, 1.20): a bag in, a run's files
out. The child runs in-process through `convert()` for speed, and once through a real `-I`
subprocess with the parent's five-name environment (its limits and its imports).
"""

from __future__ import annotations

import io
import json
import logging
import os
import random
import re
import resource
import subprocess
import sys
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4, uuid5

import pytest
from mcap.reader import SeekingReader
from mcap.writer import Writer
from PIL import Image
from recording_cdr import definition_text, encode_message
from solus_api.core.logging import _ConsoleFormatter
from solus_api.graph.codec import encode_json
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.recordings import convert_child as cc
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings.ros2 import BagChannel, open_bag
from solus_api.livebench.recordings.ros2.ros2_decode import compile_definitions
from solus_api.livebench.runs import capture
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import video_frames as vf
from solus_api.livebench.runs.models import RunManifest, parse_manifest
from solus_api.livebench.runs.recording_reader import ReadTally, iter_segment
from solus_api.livebench.runs.recording_writer import SegmentClosed, SegmentWriter

_TCC_FIXTURES = Path(__file__).parent / "fixtures" / "recordings"
_TCC_FIXTURE_FORMATS: dict[str, it.BagFormat] = {
    "bench_mcap_plain.mcap": "mcap",
    "bench_mcap_zstd.mcap": "mcap",
    "bench_sqlite.db3": "ros2_db3",
}
_TCC_JOINTS = ("arm", "wheel_left_joint", "wheel_right_joint")
_TCC_KINDS = {
    "/battery/voltage": ("scalar", 120),
    "/camera/image/compressed": ("camera", 60),
    "/camera/image_raw": ("camera", 60),
    "/cmd_vel": ("scalar", 120),
    "/diagnostics": ("raw", 12),
    "/imu/data": ("scalar", 1200),
    "/scan": ("lidar", 120),
    **{f"/joint_states/{joint}": ("scalar", 600) for joint in _TCC_JOINTS},
}
_TCC_FLOAT = "std_msgs/msg/Float64"
_TCC_IMAGE = "sensor_msgs/msg/Image"
_TCC_T0 = 1_795_000_000_000_000_000  # ns, 2026
_TCC_SECOND = 1_000_000_000
_TCC_LIMITED = ("RLIMIT_AS", "RLIMIT_CPU", "RLIMIT_FSIZE", "RLIMIT_NPROC")
_TCC_ABSENT = (
    "solus_api.core.db",
    "solus_api.core.config",
    "asyncpg",
    "httpx",
    "anthropic",
    "rclpy",
    "rosbag2_py",
)


# ── helpers ──────────────────────────────────────────────────────────────────────────────────


def _tcc_convert(bag: Path, out: Path, fmt: it.BagFormat = "mcap") -> tuple[int, UUID]:
    run_id = uuid4()
    return cc.convert(bag, out, run_id, fmt), run_id


def _tcc_result(out: Path) -> it.ConvertResult:
    return it.ConvertResult.model_validate_json((out / "result.json").read_bytes())


def _tcc_manifest(out: Path) -> RunManifest:
    return parse_manifest((out / "manifest.json").read_bytes())


def _tcc_ros(type_name: str) -> tuple[str, str, bytes]:
    return (type_name, "ros2msg", definition_text(type_name).encode())


def _tcc_payload(type_name: str, value: dict[str, Any]) -> bytes:
    return encode_message(compile_definitions(type_name, definition_text(type_name)), value)


def _tcc_mcap(
    path: Path,
    channels: Sequence[tuple[str, str, tuple[str, str, bytes]]],
    messages: Iterable[tuple[int, int, bytes]],
    *,
    profile: str = "ros2",
) -> Path:
    """An MCAP of `channels` (topic, encoding, schema) and `messages` (position, ns, data)."""
    stream = io.BytesIO()
    writer = Writer(stream, chunk_size=1024 * 1024)
    writer.start(profile=profile, library="tcc")
    ids = []
    for topic, encoding, schema in channels:
        ids.append(writer.register_channel(topic, encoding, writer.register_schema(*schema)))
    for position, at, data in messages:
        writer.add_message(ids[position], at, data, at)
    writer.finish()
    path.write_bytes(stream.getvalue())
    return path


def _tcc_float(value: float) -> bytes:
    return _tcc_payload(_TCC_FLOAT, {"data": value})


def _tcc_floats(path: Path, times: Sequence[int]) -> Path:
    channels = [("/battery/voltage", "cdr", _tcc_ros(_TCC_FLOAT))]
    return _tcc_mcap(path, channels, [(0, at, _tcc_float(12.0)) for at in times])


def _tcc_export(path: Path, packets: Sequence[TelemetryPacket]) -> Path:
    """A Solus export: one json `solus.TelemetryPacket` channel a device (written directly)."""
    schema = ("solus.TelemetryPacket", "jsonschema", b"{}")
    devices = list(dict.fromkeys(packet.device_id for packet in packets))
    channels = [(device, "json", schema) for device in devices]
    messages = [
        (devices.index(p.device_id), _TCC_T0 + i * 10_000_000, encode_json(p).encode())
        for i, p in enumerate(packets)
    ]
    return _tcc_mcap(path, channels, messages, profile="")


def _tcc_packet(device: str, values: dict[str, float], units: dict[str, str] | None = None) -> Any:
    at = datetime.fromtimestamp(_TCC_T0 / _TCC_SECOND, UTC)
    return TelemetryPacket(device_id=device, timestamp=at, values=values, units=units or {})


def _tcc_guarded(path: Path) -> list[tuple[str, int]]:
    """A sensor segment's messages through the committed frames guard's structure checks."""
    data = path.read_bytes()
    indexes = vf._vf_chunk_indexes(data)
    for index in indexes:
        vf._vf_plain(data, index)
    reader = SeekingReader(io.BytesIO(data))
    vf._vf_agreed(reader, indexes)
    return [(c.topic, m.log_time) for _s, c, m in reader.iter_messages(log_time_order=True)]


def _tcc_read(out: Path, manifest: RunManifest, file: str) -> list[Any]:
    tally = ReadTally()
    devices = frozenset(manifest.devices)
    data = (out / file).read_bytes()
    return list(iter_segment(data, devices=devices, placed=frozenset(), tally=tally))


def _tcc_names_only(out: Path) -> None:
    names = {entry.name for entry in out.iterdir()}
    pattern = r"^[0-9a-f-]{36}-(s[0-9]{3}-)?[0-9]{5}\.mcap$"
    other = {name for name in names if name not in ("result.json", "manifest.json")}
    assert all(re.fullmatch(pattern, name) for name in other), sorted(other)


@pytest.fixture(scope="module", params=sorted(_TCC_FIXTURE_FORMATS))
def converted(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> tuple[str, Path, int]:
    name: str = request.param
    out = tmp_path_factory.mktemp("out") / "run"
    code, _ = _tcc_convert(_TCC_FIXTURES / name, out, _TCC_FIXTURE_FORMATS[name])
    return name, out, code


# ── the committed fixtures ───────────────────────────────────────────────────────────────────


def test_each_fixture_converts_and_both_files_validate(converted: tuple[str, Path, int]) -> None:
    _, out, code = converted
    assert code == 0
    result, manifest = _tcc_result(out), _tcc_manifest(out)
    assert result.stop is None and not result.rebased
    assert sorted(manifest.devices) == sorted(c.device_id for c in result.channels)
    assert manifest.subject is not None and manifest.subject.kind == "recording"
    assert manifest.subject.source == "recording" and manifest.robot_id is None
    _tcc_names_only(out)


def test_the_channels_table_lists_every_device(converted: tuple[str, Path, int]) -> None:
    result = _tcc_result(converted[1])
    table = {c.device_id: (c.kind, c.count) for c in result.channels}
    assert table == _TCC_KINDS
    by_id = {c.device_id: c for c in result.channels}
    assert by_id["/diagnostics"].reason == "not_numeric"
    assert {"voltage", "data"} & set(by_id["/battery/voltage"].signals)
    assert set(by_id["/joint_states/arm"].signals) == {"position", "velocity", "effort"}
    assert all(c.part_id is None for c in result.channels)
    assert [c.device_id for c in result.channels] == sorted(by_id)
    assert all(c.rate_hz is not None and c.rate_hz > 0 for c in result.channels)


def test_telemetry_segments_read_back_and_sensor_segments_pass_the_guard(
    converted: tuple[str, Path, int],
) -> None:
    out = converted[1]
    result, manifest = _tcc_result(out), _tcc_manifest(out)
    assert result.segments and result.written > 0
    read = 0
    for segment in result.segments:
        packets = _tcc_read(out, manifest, segment.file)
        assert len(packets) == segment.message_count
        read += len(packets)
    assert read == result.written
    kinds = {(s.device_id, s.kind, s.sensor.codec) for s in result.sensors}
    assert ("/scan", "lidar", "solus.scan") in kinds
    assert ("/camera/image_raw", "camera", "image/jpeg") in kinds
    for sensor in result.sensors:
        messages = _tcc_guarded(out / sensor.segment.file)
        assert {topic for topic, _ in messages} == {sensor.device_id}
        assert len(messages) == sensor.segment.message_count == sensor.sensor.frame_count
    assert result.sensor_devices is not None and len(result.sensor_devices) == 3


def test_the_overview_and_the_sample(converted: tuple[str, Path, int]) -> None:
    out = converted[1]
    result, manifest = _tcc_result(out), _tcc_manifest(out)
    rows = {(row.device_id, row.signal) for row in manifest.overview}
    scalar = {(c.device_id, s) for c in result.channels if c.kind == "scalar" for s in c.signals}
    assert scalar and scalar <= rows
    assert sum(cc._cc_cost(p) for p in manifest.packets) <= it.CONVERT_SAMPLE_BYTES
    assert manifest.overview_bucket_ms > 0
    files = {s.file for s in result.segments} | {s.segment.file for s in result.sensors}
    run_id = UUID(next(iter(files))[:36])
    assert {s.artifact_id for s in manifest.segments} == {
        uuid5(run_id, s.file) for s in result.segments
    }
    assert {s.artifact_id for s in manifest.sensors} == {
        uuid5(run_id, s.segment.file) for s in result.sensors
    }


def test_the_camera_measures_show_the_frozen_and_dark_stretches(
    converted: tuple[str, Path, int],
) -> None:
    out = converted[1]
    result, manifest = _tcc_result(out), _tcc_manifest(out)
    packets = [
        p
        for segment in result.segments
        for p in _tcc_read(out, manifest, segment.file)
        if p.device_id == "/camera/image_raw"
    ]
    assert packets and all("brightness" in p.values for p in packets)
    first = min(p.timestamp for p in packets)

    def within(low: float, high: float) -> list[Any]:
        span = (timedelta(seconds=low), timedelta(seconds=high))
        return [p for p in packets if span[0] <= p.timestamp - first <= span[1]]

    frozen, dark = within(4.3, 7.7), within(8.3, 12.0)
    assert len(frozen) >= 10 and len(dark) >= 10
    assert len({p.values["frame_signature"] for p in frozen}) == 1
    assert all(p.values["brightness"] < 2.0 for p in dark)
    assert len({p.values["frame_signature"] for p in within(0.0, 3.7)}) > 5


def test_times_are_in_order_and_start_at_the_first_receive_time(
    converted: tuple[str, Path, int],
) -> None:
    name, out, _ = converted
    result, manifest = _tcc_result(out), _tcc_manifest(out)
    _, items = open_bag(_TCC_FIXTURES / name, _TCC_FIXTURE_FORMATS[name])
    first_us = min(item.log_time_ns for item in items) // 1000
    assert result.started_at == datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=first_us)
    assert manifest.started_at == result.started_at and result.ended_at > result.started_at
    times = [p.timestamp for p in manifest.packets]
    assert times == sorted(times)
    for segment in result.segments:
        stamps = [p.timestamp for p in _tcc_read(out, manifest, segment.file)]
        assert stamps == sorted(stamps) and stamps[0] >= result.started_at


# ── built files ──────────────────────────────────────────────────────────────────────────────


def test_a_summary_only_channel_is_listed_empty(tmp_path: Path) -> None:
    channels = [
        ("/battery/voltage", "cdr", _tcc_ros(_TCC_FLOAT)),
        ("/parameter_events", "cdr", _tcc_ros(_TCC_FLOAT)),
    ]
    bag = _tcc_mcap(tmp_path / "a.mcap", channels, [(0, _TCC_T0, _tcc_float(1.0))])
    assert _tcc_convert(bag, tmp_path / "out")[0] == 0
    by_id = {c.device_id: c for c in _tcc_result(tmp_path / "out").channels}
    empty = by_id["/parameter_events"]
    assert (empty.kind, empty.reason, empty.count, empty.rate_hz) == ("raw", "empty", 0, None)
    assert by_id["/battery/voltage"].count == 1


def test_a_solus_export_keeps_its_device_ids_and_drops_a_bad_signal(tmp_path: Path) -> None:
    spool, closed = tmp_path / "spool", list[SegmentClosed]()
    writer = SegmentWriter(spool, uuid4(), on_closed=closed.append, on_dropped=lambda *_: None)
    start = datetime(2026, 11, 22, 12, tzinfo=UTC)
    for i in range(20):
        at = start + timedelta(milliseconds=100 * i)
        for device in ("zeta", "arm-1:left.motor"):
            values = {"current": 1.0 + i, "bad name": 2.0}
            packet = TelemetryPacket(device_id=device, timestamp=at, values=values, units={})
            assert writer.put(packet, None)
    writer.close()
    files: list[SegmentClosed] = closed
    assert len(files) == 1
    out = tmp_path / "out"
    assert _tcc_convert(files[0].path, out)[0] == 0
    result = _tcc_result(out)
    assert [c.device_id for c in result.channels] == ["arm-1:left.motor", "zeta"]
    assert all(c.signals == ["current"] and c.count == 20 for c in result.channels)
    assert result.names_refused == 40
    assert result.started_at == start
    assert b"bad name" not in (out / "manifest.json").read_bytes()


def test_a_file_from_1970_is_rebased(tmp_path: Path) -> None:
    bag = _tcc_floats(tmp_path / "a.mcap", [_TCC_SECOND, 2 * _TCC_SECOND])
    before = datetime.now(UTC)
    assert _tcc_convert(bag, tmp_path / "out")[0] == 0
    result = _tcc_result(tmp_path / "out")
    assert result.rebased
    assert before - timedelta(seconds=5) <= result.started_at <= datetime.now(UTC)
    assert result.ended_at - result.started_at == timedelta(seconds=1)


def test_two_messages_ten_years_apart_stop_at_six_hours(tmp_path: Path) -> None:
    ten_years = 10 * 365 * 24 * 3600 * _TCC_SECOND
    bag = _tcc_floats(tmp_path / "a.mcap", [_TCC_T0, _TCC_T0 + ten_years])
    assert _tcc_convert(bag, tmp_path / "out")[0] == 0
    result = _tcc_result(tmp_path / "out")
    assert result.stop == "duration_limit" and not result.rebased
    assert result.ended_at == result.started_at and result.channels[0].count == 1


def test_thirty_three_cameras_leave_the_ledger_none(tmp_path: Path) -> None:
    frame = {"height": 4, "width": 4, "encoding": "rgb8", "is_bigendian": 0, "step": 12}
    frame = {**frame, "data": bytes(range(48)), "header": {"frame_id": "c"}}
    plan = compile_definitions(_TCC_IMAGE, definition_text(_TCC_IMAGE))
    value = _tcc_full(plan, frame)
    channels = [(f"/cam{i:02d}/image", "cdr", _tcc_ros(_TCC_IMAGE)) for i in range(33)]
    messages = [(i, _TCC_T0 + i * 1000, encode_message(plan, value)) for i in range(33)]
    bag = _tcc_mcap(tmp_path / "a.mcap", channels, messages)
    assert _tcc_convert(bag, tmp_path / "out")[0] == 0
    result = _tcc_result(tmp_path / "out")
    assert [c.kind for c in result.channels] == ["camera"] * 33
    assert len(result.sensors) == 33 and result.sensor_devices is None


def _tcc_full(plan: Any, given: dict[str, Any]) -> dict[str, Any]:
    """An Image value: the header's stamp and every field `given` leaves out."""
    stamp = {"sec": 0, "nanosec": 0}
    header = {"stamp": stamp, **given.get("header", {})}
    return {**{f.name: 0 for f in plan.root.fields}, **given, "header": header}


@pytest.mark.parametrize("count", [1, 16, 256])
def test_the_childs_cost_equals_the_captures(count: int) -> None:
    values = {f"signal_with_a_long_name_{i:03d}.x[1]": float(i) for i in range(count)}
    units = {name: "rev/min/squared" for name in values}
    packet = _tcc_packet("robot/" + "d" * 300, values, units)
    assert cc._cc_cost(packet) == capture._cost(packet)


def test_a_session_cap_stops_telemetry_and_the_overview_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rt, "SESSION_RECORDING_CAP", 3 * 1024 * 1024)
    rng = random.Random(7)
    packets = [
        _tcc_packet("motor", {f"s{j:03d}": rng.random() for j in range(256)}) for _ in range(2000)
    ]
    bag = _tcc_export(tmp_path / "a.mcap", packets)
    assert _tcc_convert(bag, tmp_path / "out")[0] == 0
    result, manifest = _tcc_result(tmp_path / "out"), _tcc_manifest(tmp_path / "out")
    assert result.stop == "session_cap" and result.stopped_at is not None
    assert 0 < result.written < 2000
    assert {row.count for row in manifest.overview} == {2000}


def _tcc_uncompressed(out: Path, result: it.ConvertResult) -> int:
    """The telemetry segments' bytes before compression, as their chunk indexes declare."""
    return sum(
        index.uncompressed_size
        for segment in result.segments
        for index in vf._vf_chunk_indexes((out / segment.file).read_bytes())
    )


def test_the_imports_uncompressed_bound_stops_telemetry_as_the_session_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bound = 64 * 1024
    monkeypatch.setattr(it, "IMPORT_MAX_UNCOMPRESSED_BYTES", bound, raising=False)
    code, _ = _tcc_convert(_TCC_FIXTURES / "bench_mcap_plain.mcap", tmp_path / "out")
    assert code == 0
    result, manifest = _tcc_result(tmp_path / "out"), _tcc_manifest(tmp_path / "out")
    assert result.stop == "session_cap" and result.stopped_at is not None
    assert 0 < result.written < result.messages_read
    # stopped at the bound (its records' heads over-counted), past it by one packet at most
    assert bound - 4096 <= _tcc_uncompressed(tmp_path / "out", result) <= bound + 4096
    assert sum(row.count for row in manifest.overview) > result.written  # the overview went on


def _tcc_measures(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The child's measuring encodes ("encode") and packets not written ("dropped"), in order."""
    events: list[str] = []
    encode, dropped = encode_json, cc._CcRun._not_written  # the codec's, as the child imports it

    def spied_encode(packet: Any) -> str:
        events.append("encode")
        return encode(packet)

    def spied_dropped(self: Any, packet: Any) -> None:
        events.append("dropped")
        dropped(self, packet)

    monkeypatch.setattr(cc, "encode_json", spied_encode)
    monkeypatch.setattr(cc._CcRun, "_not_written", spied_dropped)
    return events


def _tcc_after_the_stop(events: list[str]) -> list[str]:
    return [e for e in events[events.index("dropped") :] if e == "encode"]


def test_no_packet_is_measured_after_the_imports_uncompressed_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(it, "IMPORT_MAX_UNCOMPRESSED_BYTES", 64 * 1024, raising=False)
    events = _tcc_measures(monkeypatch)
    assert _tcc_convert(_TCC_FIXTURES / "bench_mcap_plain.mcap", tmp_path / "out")[0] == 0
    result, manifest = _tcc_result(tmp_path / "out"), _tcc_manifest(tmp_path / "out")
    assert result.stop == "session_cap" and 0 < result.written < result.messages_read
    assert events.count("encode") >= result.written and "dropped" in events
    assert _tcc_after_the_stop(events) == []
    assert sum(row.count for row in manifest.overview) > result.written  # the overview went on


def test_no_packet_is_measured_after_the_writers_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rt, "SESSION_RECORDING_CAP", 3 * 1024 * 1024)
    rng = random.Random(7)
    packets = [
        _tcc_packet("motor", {f"s{j:03d}": rng.random() for j in range(256)}) for _ in range(2000)
    ]
    bag = _tcc_export(tmp_path / "a.mcap", packets)
    events = _tcc_measures(monkeypatch)
    assert _tcc_convert(bag, tmp_path / "out")[0] == 0
    result, manifest = _tcc_result(tmp_path / "out"), _tcc_manifest(tmp_path / "out")
    assert result.stop == "session_cap" and 0 < result.written < 2000
    assert "dropped" in events
    assert _tcc_after_the_stop(events) == []
    assert {row.count for row in manifest.overview} == {2000}  # the overview went on


def test_past_max_messages_reading_stops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(it, "MAX_MESSAGES", 100)
    code, _ = _tcc_convert(_TCC_FIXTURES / "bench_mcap_plain.mcap", tmp_path / "out")
    assert code == 0
    result = _tcc_result(tmp_path / "out")
    assert (result.stop, result.messages_read) == ("message_limit", 100)
    assert sum(c.count for c in result.channels if c.kind != "scalar") <= 100


def test_the_run_wide_signal_cap_turns_the_next_channel_raw(tmp_path: Path) -> None:
    packets = [_tcc_packet(f"d{i:02d}", {f"s{j:03d}": 1.0 for j in range(256)}) for i in range(17)]
    bag = _tcc_export(tmp_path / "a.mcap", packets)
    assert _tcc_convert(bag, tmp_path / "out")[0] == 0
    result, manifest = _tcc_result(tmp_path / "out"), _tcc_manifest(tmp_path / "out")
    by_id = {c.device_id: c for c in result.channels}
    assert (by_id["d16"].kind, by_id["d16"].reason) == ("raw", "too_many_signals")
    assert all(by_id[f"d{i:02d}"].kind == "scalar" for i in range(16))
    assert len({(p.device_id, s) for p in manifest.packets for s in p.values}) == 4096


# ── the real child ───────────────────────────────────────────────────────────────────────────


def _tcc_env(home: Path, **extra: str) -> dict[str, str]:
    base = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": str(home)}
    return {**base, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", **extra}


def test_the_real_child_converts_under_its_limits(tmp_path: Path) -> None:
    work, out, run_id = tmp_path / "work", tmp_path / "out", uuid4()
    work.mkdir(mode=0o700)
    bag = _TCC_FIXTURES / "bench_mcap_plain.mcap"
    argv = [sys.executable, "-I", "-m", it.CHILD_MODULE, str(bag), str(out), str(run_id), "mcap"]
    env = _tcc_env(work, SOLUS_TEST_CHILD_LIMITS="1")
    done = subprocess.run(
        argv, cwd=work, env=env, stdin=subprocess.DEVNULL, timeout=120, check=False
    )
    assert done.returncode == 0
    data = json.loads((out / "result.json").read_bytes())
    limits = data.pop("limits")  # (soft, hard): only the CPU pair differs, 2 s below its hard
    assert limits == {
        "RLIMIT_AS": [it.CHILD_ADDRESS_BYTES] * 2,
        "RLIMIT_CPU": [it.CHILD_CPU_SECONDS - 2, it.CHILD_CPU_SECONDS],
        "RLIMIT_FSIZE": [it.CHILD_FILE_BYTES] * 2,
        "RLIMIT_NPROC": [it.CHILD_PROCESSES] * 2,
        "RLIMIT_NOFILE": [it.CHILD_OPEN_FILES] * 2,
        "RLIMIT_CORE": [0, 0],
    }
    if os.getuid() != 0:
        assert data.pop("fork_refused") is True
    data.pop("fork_refused", None)
    assert it.ConvertResult.model_validate(data).channels


def test_no_core_file_bound_is_set_after_the_cpu_bound() -> None:
    """SIGXCPU dumps core by default: the core bound (0) is set first, before the CPU one."""
    kinds = [bound[0] for bound in cc._CC_BOUNDS]
    assert kinds.index(resource.RLIMIT_CORE) == 0 < kinds.index(resource.RLIMIT_CPU)
    assert cc._CC_BOUNDS[0][1:] == (0, 0)


def test_the_real_child_refuses_bad_arguments(tmp_path: Path) -> None:
    argv = [sys.executable, "-I", "-m", it.CHILD_MODULE, str(tmp_path / "a"), str(tmp_path)]
    done = subprocess.run(argv, cwd=tmp_path, env=_tcc_env(tmp_path), timeout=60, check=False)
    assert done.returncode not in (0, 3)
    assert not (tmp_path / "result.json").exists()


def test_importing_the_child_loads_no_engine_driver_client_or_ros() -> None:
    script = (
        "import importlib, json, sys\n"
        f"importlib.import_module({it.CHILD_MODULE!r})\n"
        f"sys.stdout.write(json.dumps([n for n in {list(_TCC_ABSENT)!r} if n in sys.modules]))\n"
    )
    argv = [sys.executable, "-I", "-c", script]
    done = subprocess.run(argv, capture_output=True, env=_tcc_env(Path("/tmp")), timeout=60)
    assert done.returncode == 0
    assert json.loads(done.stdout) == []
    assert "solus_api.livebench.runs.capture" not in done.stdout.decode()


_TCC_JOINT_STATE = "sensor_msgs/msg/JointState"


def _tcc_joints(path: Path, names: Sequence[str], repeats: int) -> Path:
    """One JointState channel: `repeats` messages, each naming every joint of `names`."""
    stamp = {"sec": 0, "nanosec": 0}
    value = {"header": {"stamp": stamp, "frame_id": ""}, "name": list(names),
             "position": [1.0] * len(names), "velocity": [], "effort": []}  # fmt: skip
    payload = _tcc_payload(_TCC_JOINT_STATE, value)
    messages = [(0, _TCC_T0 + i * _TCC_SECOND // 10, payload) for i in range(repeats)]
    return _tcc_mcap(path, [("/arm", "cdr", _tcc_ros(_TCC_JOINT_STATE))], messages)


def test_a_cut_id_seen_again_is_not_counted_again_past_the_ids_kept(tmp_path: Path) -> None:
    """Past the 65,536 cut ids remembered, a repeated sighting adds nothing to the count."""
    names = [f"j{i}" for i in range(it.MAX_RECORDING_CHANNELS + cc._CC_CUT_KEPT + 4_000)]
    cuts = []
    for repeats in (1, 4):
        out = tmp_path / f"out{repeats}"
        bag = _tcc_joints(tmp_path / f"{repeats}.mcap", names, repeats)
        assert _tcc_convert(bag, out)[0] == 0
        cuts.append(_tcc_result(out).channels_cut)
    assert cuts[0] == cuts[1]
    assert cc._CC_CUT_KEPT <= cuts[0] <= len(names) - it.MAX_RECORDING_CHANNELS


_TCC_COMPRESSED = "sensor_msgs/msg/CompressedImage"
_TCC_PAIRS = 3  # messages of each channel, a pair at each of these times


def _tcc_jpeg(level: int) -> bytes:
    picture = io.BytesIO()
    Image.new("RGB", (32, 24), (level, level, level)).save(picture, "JPEG")
    return picture.getvalue()


def _tcc_clash(path: Path, other: str, *, joint_first: bool) -> Path:
    """`/arm` (a JointState of joints `cam` and `wrist`) and `/arm/cam` (`other`: a JPEG camera
    or a Float64), a pair of messages at each time, written in the order asked."""
    stamp = {"sec": 0, "nanosec": 0}
    joints = _tcc_payload(_TCC_JOINT_STATE, {
        "header": {"stamp": stamp, "frame_id": ""}, "name": ["cam", "wrist"],
        "position": [1.0, 2.0], "velocity": [], "effort": []})  # fmt: skip
    channels = [("/arm", "cdr", _tcc_ros(_TCC_JOINT_STATE)), ("/arm/cam", "cdr", _tcc_ros(other))]
    messages = []
    for i in range(_TCC_PAIRS):
        at = _TCC_T0 + i * _TCC_SECOND // 4
        if other == _TCC_COMPRESSED:
            frame = {"header": {"stamp": stamp, "frame_id": "c"}, "format": "jpeg"}
            data = _tcc_payload(other, {**frame, "data": _tcc_jpeg(40 * i)})
        else:
            data = _tcc_float(float(i))
        pair = [(0, at, joints), (1, at, data)]
        messages += pair if joint_first else pair[::-1]
    return _tcc_mcap(path, channels, messages)


def _tcc_clash_outcome(out: Path) -> tuple[Any, ...]:
    """What a conversion says, with nothing that differs between runs (ids, file names)."""
    result, manifest = _tcc_result(out), _tcc_manifest(out)
    packets = sorted(
        (p.device_id, p.timestamp, tuple(sorted(p.values)))
        for segment in result.segments
        for p in _tcc_read(out, manifest, segment.file)
    )
    rows = sorted((s.kind, s.device_id, s.sensor.frame_count) for s in result.sensors)
    channels = [c.model_dump() for c in result.channels]
    return channels, rows, packets, result.names_refused, result.channels_cut


@pytest.mark.parametrize("other", [_TCC_COMPRESSED, _TCC_FLOAT])
def test_a_joint_named_as_another_channels_topic_is_dropped_whatever_the_order(
    tmp_path: Path, other: str
) -> None:
    """The topic `/arm/cam` owns its id: `/arm`'s joint `cam` is dropped and counted once."""
    outcomes = []
    for joint_first in (True, False):
        out = tmp_path / f"out{joint_first}"
        bag = _tcc_clash(tmp_path / f"{joint_first}.mcap", other, joint_first=joint_first)
        assert _tcc_convert(bag, out)[0] == 0
        outcomes.append(_tcc_clash_outcome(out))
    assert outcomes[0] == outcomes[1]
    channels, rows, packets, names_refused, channels_cut = outcomes[0]
    by_id = {c["device_id"]: c for c in channels}
    assert set(by_id) == {"/arm/cam", "/arm/wrist"} and channels_cut == 0
    assert names_refused == 1  # one joint name, counted once over the three messages
    cam, wrist = by_id["/arm/cam"], by_id["/arm/wrist"]
    assert (cam["topic"], cam["type"], cam["count"]) == ("/arm/cam", other, _TCC_PAIRS)
    assert (wrist["topic"], wrist["kind"], wrist["count"]) == ("/arm", "scalar", _TCC_PAIRS)
    on_cam = {names for device, _at, names in packets if device == "/arm/cam"}
    assert on_cam and not any("position" in names for names in on_cam)
    if other == _TCC_COMPRESSED:
        assert cam["kind"] == "camera" and all("brightness" in names for names in on_cam)
        assert rows == [("camera", "/arm/cam", _TCC_PAIRS)]
    else:
        assert (cam["kind"], cam["signals"], rows, on_cam) == ("scalar", ["data"], [], {("data",)})


def test_a_device_is_never_handed_to_a_channel_of_another_topic(tmp_path: Path) -> None:
    """The guard behind the joint rule: an id held by one topic, asked by another, is refused
    and counted once, the holder unchanged."""
    plan = compile_definitions(_TCC_FLOAT, definition_text(_TCC_FLOAT))
    bags = [
        BagChannel(0, "/a", _TCC_FLOAT, plan, None),
        BagChannel(1, "/b", _TCC_FLOAT, plan, None),
    ]
    (tmp_path / "out").mkdir()
    run = cc._CcRun(tmp_path / "out", uuid4(), bags, 0)
    try:
        first, second = run._channels
        held = run._device("/a/x", first, "scalar", at_us=1)
        assert held is not None
        assert run._device("/a/x", second, "camera", at_us=2) is None
        assert run._device("/a/x", second, "camera", at_us=3) is None
        assert (held.topic, held.kind, held.count, run.names_refused) == ("/a", "scalar", 1, 1)
        assert run._device("/a/x", first, "scalar", at_us=4) is held and held.count == 2
    finally:
        run.close()


def test_the_camera_picture_is_reencoded_without_metadata(tmp_path: Path) -> None:
    """A JPEG with EXIF in a CompressedImage is stored as Pillow wrote it, with none."""
    picture = io.BytesIO()
    exif = Image.Exif()
    exif[0x010E] = "secret description"
    Image.new("RGB", (32, 24), (200, 10, 10)).save(picture, "JPEG", exif=exif)
    type_name = "sensor_msgs/msg/CompressedImage"
    plan = compile_definitions(type_name, definition_text(type_name))
    value = {"header": {"stamp": {"sec": 0, "nanosec": 0}, "frame_id": "c"}, "format": "jpeg"}
    payload = encode_message(plan, {**value, "data": picture.getvalue()})
    channels = [("/cam/compressed", "cdr", _tcc_ros(type_name))]
    bag = _tcc_mcap(tmp_path / "a.mcap", channels, [(0, _TCC_T0, payload)])
    out = tmp_path / "out"
    assert _tcc_convert(bag, out)[0] == 0
    (sensor,) = _tcc_result(out).sensors
    stored = (out / sensor.segment.file).read_bytes()
    assert b"secret description" not in stored and sensor.sensor.codec == "image/jpeg"


def test_a_refused_conversion_line_names_its_run_and_reason_through_the_sink(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=cc.__name__)
    bag = tmp_path / "secret-bag-name.mcap"
    bag.write_bytes(b"not a recording at all")
    out = tmp_path / "out"
    out.mkdir()

    code, run_id = _tcc_convert(bag, out)

    assert code == cc.EXIT_REFUSED
    sink = _ConsoleFormatter()
    said = [json.loads(sink.format(r))["message"] for r in caplog.records]
    want = f"recording conversion refused: run={run_id} reason=not_a_recording limit=None"
    assert said == [want]
    assert "secret-bag-name" not in caplog.text
