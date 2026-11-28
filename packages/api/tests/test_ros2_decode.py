"""SOLUSDEV-330 P6-06: the ROS adapter's definitions, CDR decoder and views (P6 spec 1.9, 1.10).

Pure: a definition text and payload bytes in, a compiled plan, decoded values and the views'
readings out. The real bytes come from the probe of real jazzy bags (facts.md D, quoted as hex)
and from the committed sqlite fixture (`fixtures/recordings/bench_sqlite.db3`, read with the
standard library); the rest is encoded by the test-only encoder `recording_cdr.py` from the
same compiled plans. No ROS, no database.
"""

from __future__ import annotations

import math
import os
import re
import sqlite3
import struct
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from recording_cdr import FIELDS, definition_text, encode_message, plain, sample_value
from solus_api.livebench.recordings.import_types import (
    MAX_LEAF_ARRAY,
    MAX_NUMERIC_LEAVES,
    POINTS_MAX_POINTS,
    SIGNAL_MAX_CHARS,
)
from solus_api.livebench.recordings.ros2.ros2_decode import (
    VIEW_CHANNEL_KINDS,
    CdrError,
    MessagePlan,
    ViewKind,
    channel_view,
    cloud_of,
    compile_definitions,
    compressed_frame_of,
    decode_message,
    flatten_numeric,
    raw_frame_of,
    scalar_readings,
    scan_of,
)

_TRD_SQLITE = Path(__file__).resolve().parent / "fixtures" / "recordings" / "bench_sqlite.db3"
_TRD_JAZZY = Path("/opt/ros/jazzy/share")

#: facts.md D: the first /joint_states message of the probe's sqlite bag (172 bytes).
TRD_JOINT_HEX = (
    "00010000b3e1026b1e578b0101000000000000000300000011000000776865656c5f6c6566745f6a6f696e74"
    "0000000012000000776865656c5f72696768745f6a6f696e740000000400000061726d000300000000000000"
    "0000e03f000000000000d0bf000000000000f03f03000000000000009a9999999999b93f9a9999999999b9bf"
    "00000000000000000300000000000000000000000000f83f000000000000f43f000000000000e83f"
)
#: facts.md D: /battery/voltage, std_msgs/msg/Float64 12.6 (12 bytes).
TRD_FLOAT64_HEX = "000100003333333333332940"
#: facts.md D: /diagnostics, a DiagnosticArray nested 3 deep, 164 bytes with 1 pad byte.
TRD_DIAG_HEX = (
    "00010000b3e1026bcf61db0101000000000000000200000000000000080000006261747465727900030000"
    "006f6b000005000000626d7330000000000200000008000000766f6c74616765000500000031322e360000"
    "0000050000007469636b0000000002000000300001000b0000006d6f746f725f6c656674000004000000"
    "686f7400030000006d310000010000000700000074656d705f6300000300000037310000"
)

#: the view each known type of 1.10 gets from its jazzy layout
TRD_VIEWS = {
    "sensor_msgs/msg/JointState": "joint_state",
    "sensor_msgs/msg/Imu": "imu",
    "sensor_msgs/msg/BatteryState": "battery",
    "sensor_msgs/msg/Range": "range",
    "nav_msgs/msg/Odometry": "odometry",
    "sensor_msgs/msg/LaserScan": "laser_scan",
    "sensor_msgs/msg/PointCloud2": "point_cloud",
    "sensor_msgs/msg/Image": "image",
    "sensor_msgs/msg/CompressedImage": "compressed_image",
    "std_msgs/msg/Float32": "number",
    "std_msgs/msg/Float64": "number",
    "std_msgs/msg/Int8": "number",
    "std_msgs/msg/UInt64": "number",
    "geometry_msgs/msg/Twist": "generic",
    "diagnostic_msgs/msg/DiagnosticArray": "not_numeric",
}


def _trd_plan(type_name: str) -> MessagePlan:
    return compile_definitions(type_name, definition_text(type_name))


def _trd_fixture() -> sqlite3.Connection:
    if not _TRD_SQLITE.is_file():
        pytest.skip("the committed sqlite fixture (P6-10) is not in this checkout")
    return sqlite3.connect(f"file:{_TRD_SQLITE}?mode=ro&immutable=1", uri=True)


def _trd_fixture_definitions() -> dict[str, str]:
    with _trd_fixture() as conn:
        rows = conn.execute(
            "SELECT topic_type, encoded_message_definition FROM message_definitions"
        )
        return {str(t): str(d) for t, d in rows}


def _trd_first_message(topic: str) -> tuple[str, bytes]:
    """The type and the first message (by time) of a fixture topic."""
    sql = (
        "SELECT t.type, m.data FROM messages m JOIN topics t ON t.id = m.topic_id"
        " WHERE t.name = ? ORDER BY m.timestamp, m.id LIMIT 1"
    )
    with _trd_fixture() as conn:
        type_name, data = conn.execute(sql, (topic,)).fetchone()
    return str(type_name), bytes(data)


def _trd_fixture_decoded(topic: str) -> dict[str, Any]:
    type_name, data = _trd_first_message(topic)
    plan = compile_definitions(type_name, _trd_fixture_definitions()[type_name])
    return decode_message(plan, data)


def _trd_one(
    view: ViewKind, topic: str, message: Mapping[str, Any]
) -> tuple[dict[str, float], dict[str, str]]:
    """The one device's values and units of a single-device view."""
    readings = scalar_readings(view, topic, message)
    assert [d.device_id for d in readings.devices] == [topic]
    return dict(readings.devices[0].values), dict(readings.devices[0].units)


# ── definitions ──────────────────────────────────────────────────────────────────────────────


def test_the_probes_definitions_compile_with_bare_names_constants_and_comments() -> None:
    definitions = _trd_fixture_definitions()
    joint = definitions["sensor_msgs/msg/JointState"]
    diag = definitions["diagnostic_msgs/msg/DiagnosticArray"]
    assert len(joint) == 1956 and len(diag) == 1904
    assert (
        "byte OK=0" in diag and "# for timestamp" in diag and "\nDiagnosticStatus[] status" in diag
    )
    joint_plan = compile_definitions("sensor_msgs/msg/JointState", joint)
    diag_plan = compile_definitions("diagnostic_msgs/msg/DiagnosticArray", diag)
    assert joint_plan.type_name == "sensor_msgs/msg/JointState"
    assert [f.name for f in joint_plan.root.fields] == [
        "header",
        "name",
        "position",
        "velocity",
        "effort",
    ]
    assert [f.name for f in diag_plan.root.fields] == ["header", "status"]
    status = diag_plan.root.fields[1].child
    assert status is not None and status.name == "diagnostic_msgs/DiagnosticStatus"
    assert [f.name for f in status.fields] == ["level", "name", "message", "hardware_id", "values"]


def test_dependencies_compile_in_any_order_and_constants_with_spaces_are_skipped() -> None:
    text = definition_text("nav_msgs/msg/Odometry")
    blocks = text.split("\n" + "=" * 80 + "\n")
    shuffled = "\n" + "=" * 80 + "\n"
    reordered = shuffled.join([blocks[0], *reversed(blocks[1:])])
    assert compile_definitions("nav_msgs/msg/Odometry", reordered) == _trd_plan(
        "nav_msgs/msg/Odometry"
    )
    battery = _trd_plan("sensor_msgs/msg/BatteryState")
    assert "POWER_SUPPLY_STATUS_UNKNOWN" not in [f.name for f in battery.root.fields]
    assert [f.name for f in battery.root.fields][:2] == ["header", "voltage"]


def test_a_field_with_a_default_value_compiles_as_the_field() -> None:
    plan = _trd_plan("geometry_msgs/msg/Quaternion")
    assert [f.name for f in plan.root.fields] == ["x", "y", "z", "w"]


def test_every_fixture_definition_compiles_and_every_fixture_message_decodes() -> None:
    definitions = _trd_fixture_definitions()
    plans = {t: compile_definitions(t, text) for t, text in definitions.items()}
    sql = "SELECT t.name, t.type, m.data FROM messages m JOIN topics t ON t.id = m.topic_id"
    counts: dict[str, int] = {}
    with _trd_fixture() as conn:
        for topic, type_name, data in conn.execute(sql):
            decode_message(plans[type_name], bytes(data))
            counts[topic] = counts.get(topic, 0) + 1
    assert sum(counts.values()) == 2292
    assert counts["/imu/data"] == 1200 and counts["/joint_states"] == 600


# ── the probe's bytes (facts.md D) ───────────────────────────────────────────────────────────


def test_the_probes_joint_state_decodes_with_alignment_from_byte_four() -> None:
    raw = bytes.fromhex(TRD_JOINT_HEX)
    assert len(raw) == 172
    message = decode_message(_trd_plan("sensor_msgs/msg/JointState"), raw)
    assert message["header"] == {"stamp": {"sec": 1795350963, "nanosec": 25909022}, "frame_id": ""}
    assert message["name"] == ["wheel_left_joint", "wheel_right_joint", "arm"]
    assert plain(message["position"]) == [0.5, -0.25, 1.0]
    assert plain(message["velocity"]) == [0.1, -0.1, 0.0]
    assert plain(message["effort"]) == [1.5, 1.25, 0.75]
    # position[0] sits at absolute 84 (relative 80): 8-aligned only when counted from byte 4
    assert struct.unpack_from("<d", raw, 84)[0] == 0.5


def test_the_probes_float64_and_diagnostic_array_decode() -> None:
    assert decode_message(_trd_plan("std_msgs/msg/Float64"), bytes.fromhex(TRD_FLOAT64_HEX)) == {
        "data": 12.6
    }
    raw = bytes.fromhex(TRD_DIAG_HEX)
    assert len(raw) == 164
    message = decode_message(_trd_plan("diagnostic_msgs/msg/DiagnosticArray"), raw)
    first, second = message["status"]
    assert (first["level"], first["name"], first["message"], first["hardware_id"]) == (
        0,
        "battery",
        "ok",
        "bms0",
    )
    assert first["values"] == [{"key": "voltage", "value": "12.6"}, {"key": "tick", "value": "0"}]
    assert (second["level"], second["name"], second["message"]) == (1, "motor_left", "hot")
    assert second["values"] == [{"key": "temp_c", "value": "71"}]


def test_an_empty_string_is_length_one() -> None:
    plan = _trd_plan("std_msgs/msg/Header")
    raw = encode_message(plan, {"stamp": {"sec": 1, "nanosec": 2}, "frame_id": ""})
    assert raw[12:17] == b"\x01\x00\x00\x00\x00"
    assert decode_message(plan, raw)["frame_id"] == ""


def test_the_fixtures_scan_image_and_compressed_image_decode() -> None:
    scan = _trd_fixture_decoded("/scan")
    assert isinstance(scan["ranges"], np.ndarray) and len(scan["ranges"]) == 360
    assert not scan["ranges"].flags.writeable
    assert scan["ranges"][0] == pytest.approx(1.0) and scan["range_max"] == 12.0
    image = _trd_fixture_decoded("/camera/image_raw")
    assert (image["width"], image["height"], image["encoding"], image["step"]) == (
        48,
        36,
        "rgb8",
        144,
    )
    assert isinstance(image["data"], bytes) and len(image["data"]) == 5184
    compressed = _trd_fixture_decoded("/camera/image/compressed")
    assert compressed["format"] == "jpeg" and compressed["data"][:2] == b"\xff\xd8"


def test_a_big_endian_message_decodes() -> None:
    plan = _trd_plan("sensor_msgs/msg/JointState")
    value = sample_value(plan, seq_len=3)
    raw = encode_message(plan, value, big_endian=True)
    assert raw[:2] == b"\x00\x00"
    assert plain(decode_message(plan, raw)) == plain(value)


@pytest.mark.parametrize("type_key", sorted(FIELDS))
@pytest.mark.parametrize("seq_len", [0, 2, 70])
def test_every_type_round_trips_through_the_encoder(type_key: str, seq_len: int) -> None:
    pkg, name = type_key.split("/")
    plan = _trd_plan(f"{pkg}/msg/{name}")
    value = sample_value(plan, seq_len=seq_len)
    for big_endian in (False, True):
        raw = encode_message(plan, value, big_endian=big_endian)
        assert plain(decode_message(plan, raw)) == plain(value)


def test_numeric_arrays_past_64_items_are_read_only_arrays() -> None:
    plan = _trd_plan("sensor_msgs/msg/LaserScan")
    small = decode_message(plan, encode_message(plan, sample_value(plan, seq_len=64)))
    big = decode_message(plan, encode_message(plan, sample_value(plan, seq_len=65)))
    assert isinstance(small["ranges"], list)
    assert isinstance(big["ranges"], np.ndarray) and not big["ranges"].flags.writeable


# ── views (1.10) ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("type_name", "view"), sorted(TRD_VIEWS.items()))
def test_each_known_type_gets_its_view(type_name: str, view: str) -> None:
    assert channel_view(type_name, _trd_plan(type_name)) == view


def test_the_view_kinds_follow_the_table() -> None:
    assert VIEW_CHANNEL_KINDS["joint_state"] == "scalar"
    assert VIEW_CHANNEL_KINDS["laser_scan"] == VIEW_CHANNEL_KINDS["point_cloud"] == "lidar"
    assert VIEW_CHANNEL_KINDS["image"] == VIEW_CHANNEL_KINDS["compressed_image"] == "camera"
    assert VIEW_CHANNEL_KINDS["generic"] == "scalar" and VIEW_CHANNEL_KINDS["not_numeric"] == "raw"


def test_a_known_type_name_with_another_layout_is_read_generically() -> None:
    text = "float64 position\nfloat64 speed\n"
    plan = compile_definitions("sensor_msgs/msg/JointState", text)
    assert channel_view("sensor_msgs/msg/JointState", plan) == "generic"
    stringy = compile_definitions("sensor_msgs/msg/Imu", "string label\n")
    assert channel_view("sensor_msgs/msg/Imu", stringy) == "not_numeric"


def test_a_joint_state_is_split_per_joint_with_three_signals_and_no_unit() -> None:
    message = decode_message(_trd_plan("sensor_msgs/msg/JointState"), bytes.fromhex(TRD_JOINT_HEX))
    readings = scalar_readings("joint_state", "/joint_states", message)
    assert [d.device_id for d in readings.devices] == [
        "/joint_states/wheel_left_joint",
        "/joint_states/wheel_right_joint",
        "/joint_states/arm",
    ]
    assert dict(readings.devices[2].values) == {"position": 1.0, "velocity": 0.0, "effort": 0.75}
    assert all(dict(d.units) == {} for d in readings.devices)
    assert readings.names_refused == 0


def test_a_joint_state_with_short_arrays_and_nan_keeps_what_it_has() -> None:
    message = {"name": ["a", "b"], "position": [1.0, math.nan], "velocity": [2.0], "effort": []}
    readings = scalar_readings("joint_state", "/js", message)
    assert [(d.device_id, dict(d.values)) for d in readings.devices] == [
        ("/js/a", {"position": 1.0, "velocity": 2.0})
    ]


def test_an_imu_gives_orientation_rates_and_accelerations_with_units() -> None:
    values, units = _trd_one("imu", "/imu/data", _trd_fixture_decoded("/imu/data"))
    assert values["orientation.w"] == 1.0 and values["linear_acceleration.z"] == pytest.approx(9.81)
    assert set(values) == {
        *(f"orientation.{a}" for a in "xyzw"),
        *(f"angular_velocity.{a}" for a in "xyz"),
        *(f"linear_acceleration.{a}" for a in "xyz"),
    }
    assert units["angular_velocity.z"] == "rad/s" and units["linear_acceleration.x"] == "m/s^2"
    assert "orientation.x" not in units


def test_a_battery_state_scales_percentage_to_percent() -> None:
    message = {"voltage": 12.5, "current": math.nan, "percentage": 0.5}
    values, units = _trd_one("battery", "/battery", message)
    assert values == {"voltage": 12.5, "percentage": 50.0}
    assert units == {"voltage": "V", "current": "A", "percentage": "%"}


def test_a_range_gives_range_and_closest_range_in_metres() -> None:
    values, units = _trd_one("range", "/sonar", {"range": 1.5, "min_range": 0.1, "max_range": 4.0})
    assert values == {"range": 1.5, "closest_range": 1.5}
    assert units == {"range": "m", "closest_range": "m"}
    far, _ = _trd_one("range", "/sonar", {"range": 9.0, "min_range": 0.1, "max_range": 4.0})
    assert far == {"range": 9.0}


def test_an_odometry_gives_position_and_twist() -> None:
    plan = _trd_plan("nav_msgs/msg/Odometry")
    message = decode_message(plan, encode_message(plan, sample_value(plan, seq_len=1)))
    values, units = _trd_one("odometry", "/odom", message)
    pose = message["pose"]["pose"]["position"]
    assert values["pose.position.x"] == pose["x"]
    assert values["twist.angular.z"] == message["twist"]["twist"]["angular"]["z"]
    assert set(values) == {
        *(f"pose.position.{a}" for a in "xyz"),
        *(f"twist.linear.{a}" for a in "xyz"),
        "twist.angular.z",
    }
    assert units["pose.position.y"] == "m" and units["twist.linear.x"] == "m/s"
    assert units["twist.angular.z"] == "rad/s"


def test_a_number_gives_data() -> None:
    plan = _trd_plan("std_msgs/msg/Float32")
    message = decode_message(plan, encode_message(plan, {"data": 2.5}))
    assert _trd_one("number", "/level", message) == ({"data": 2.5}, {})


def test_a_scans_closest_range_ignores_ranges_outside_its_bounds_and_nan() -> None:
    ranges = np.array([0.05, math.nan, 3.0, 2.5, 20.0, math.inf], dtype=np.float32)
    message = {
        "angle_min": -1.0,
        "angle_increment": 0.5,
        "range_min": 0.12,
        "range_max": 12.0,
        "ranges": ranges,
    }
    scan = scan_of(message)
    assert scan.closest_range == pytest.approx(2.5) and scan.stride == 1
    assert len(scan.ranges) == 6 and scan.angle_increment == 0.5
    assert _trd_one("laser_scan", "/scan", message) == (
        {"closest_range": 2.5},
        {"closest_range": "m"},
    )


def test_the_fixtures_scan_reads_from_one_metre() -> None:
    scan = scan_of(_trd_fixture_decoded("/scan"))
    assert scan.closest_range == pytest.approx(1.0) and len(scan.ranges) == 360


def _trd_cloud(points: np.ndarray, dtype: str, *, height: int = 1, pad: int = 4) -> dict[str, Any]:
    """A PointCloud2 message of xyz fields of `dtype` ('<f4' or '<f8') and `pad` spare bytes."""
    size = np.dtype(dtype).itemsize
    datatype = 7 if size == 4 else 8
    step = 3 * size + pad
    rows = np.zeros((len(points), step), dtype=np.uint8)
    rows[:, : 3 * size] = (
        np.ascontiguousarray(points, dtype=dtype).view(np.uint8).reshape(-1, 3 * size)
    )
    width = len(points) // height
    fields = [
        {"name": a, "offset": i * size, "datatype": datatype, "count": 1}
        for i, a in enumerate("xyz")
    ]
    return {
        "height": height,
        "width": width,
        "fields": fields,
        "is_bigendian": 0,
        "point_step": step,
        "row_step": width * step,
        "data": rows.tobytes(),
    }


@pytest.mark.parametrize("dtype", ["<f4", "<f8"])
def test_a_point_cloud_of_float32_or_float64_fields_gives_its_points(dtype: str) -> None:
    points = np.array([[3.0, 0.0, 0.0], [0.0, 2.0, 0.0], [math.nan, 0.0, 0.0], [0.0, 0.0, 4.0]])
    cloud = cloud_of(_trd_cloud(points, dtype, height=2))
    assert cloud.points.shape == (4, 3) and cloud.stride == 1
    assert cloud.points[1].tolist() == [0.0, 2.0, 0.0]
    assert cloud.closest_range == pytest.approx(2.0)
    assert not cloud.points.flags.writeable
    message = _trd_cloud(points, dtype, height=2)
    assert _trd_one("point_cloud", "/points", message) == (
        {"closest_range": 2.0},
        {"closest_range": "m"},
    )


def test_a_point_cloud_past_its_bound_is_strided() -> None:
    points = np.ones((POINTS_MAX_POINTS + 1, 3))
    cloud = cloud_of(_trd_cloud(points, "<f4", pad=0))
    assert cloud.stride == 2 and len(cloud.points) <= POINTS_MAX_POINTS


def test_an_image_and_a_compressed_image_give_their_frames() -> None:
    frame = raw_frame_of(_trd_fixture_decoded("/camera/image_raw"))
    assert (frame.width, frame.height, frame.encoding, frame.step, frame.big_endian) == (
        48,
        36,
        "rgb8",
        144,
        False,
    )
    assert len(frame.data) == 5184
    compressed = compressed_frame_of(_trd_fixture_decoded("/camera/image/compressed"))
    assert compressed.codec == "jpeg" and compressed.data[:2] == b"\xff\xd8"


def test_a_compressed_format_names_its_codec_whatever_its_case_or_words() -> None:
    png = b"\x89PNG\r\n\x1a\n" + bytes(16)
    assert compressed_frame_of({"format": "rgb8; PNG compressed rgb8", "data": png}).codec == "png"
    jpeg = b"\xff\xd8\xff\xe0" + bytes(16)
    assert (
        compressed_frame_of({"format": "bgr8; jpeg compressed bgr8", "data": jpeg}).codec == "jpeg"
    )
    idr = b"\x00\x00\x00\x01\x67\x42\xe0\x1f\x8d\x00\x00\x01\x65\x88\x84\x00\x33\xff"
    unit = compressed_frame_of({"format": "h264", "data": idr})
    assert unit.codec == "h264" and unit.key
    slice_unit = compressed_frame_of(
        {"format": "H264", "data": b"\x00\x00\x00\x01\x41\x9a\x24\x6c\x42"}
    )
    assert not slice_unit.key


@pytest.mark.parametrize("encoding", ["yuv422", "bayer_rggb8", "16UC1", ""])
def test_an_image_of_another_encoding_is_refused(encoding: str) -> None:
    message = {
        "width": 1,
        "height": 1,
        "encoding": encoding,
        "is_bigendian": 0,
        "step": 3,
        "data": b"abc",
    }
    with pytest.raises(CdrError) as caught:
        raw_frame_of(message)
    assert caught.value.reason == "unsupported"


# ── the generic leaves ───────────────────────────────────────────────────────────────────────

TRD_THING = (
    "std_msgs/Header header\nfloat64 speed\nInner inner\nfloat32[3] gains\nfloat64[] small\n"
    "float64[] big\nInner[] inners\nstring label\nbool armed\nuint8[] blob\n"
    + "\n"
    + "=" * 80
    + "\nMSG: pkg_a/Inner\nint32 count\n"
    + "\n"
    + "=" * 80
    + "\nMSG: std_msgs/Header\nbuiltin_interfaces/Time stamp\nstring frame_id\n"
    + "\n"
    + "=" * 80
    + "\nMSG: builtin_interfaces/Time\nint32 sec\nuint32 nanosec\n"
)


def test_the_generic_leaves_are_dotted_names_and_short_numeric_arrays() -> None:
    plan = compile_definitions("pkg_a/msg/Thing", TRD_THING)
    assert channel_view("pkg_a/msg/Thing", plan) == "generic"
    value = {
        "header": {"stamp": {"sec": 5, "nanosec": 6}, "frame_id": "f"},
        "speed": 1.5,
        "inner": {"count": 7},
        "gains": [0.5, 1.0, 1.5],
        "small": [float(i) for i in range(MAX_LEAF_ARRAY)],
        "big": [1.0] * (MAX_LEAF_ARRAY + 1),
        "inners": [{"count": 1}],
        "label": "x",
        "armed": 1,
        "blob": b"\x01\x02",
    }
    message = decode_message(plan, encode_message(plan, value))
    leaves = flatten_numeric(message)
    expected = {"speed": 1.5, "inner.count": 7.0, "armed": 1.0, "blob[0]": 1.0, "blob[1]": 2.0}
    expected |= {f"gains[{i}]": v for i, v in enumerate([0.5, 1.0, 1.5])}
    expected |= {f"small[{i}]": float(i) for i in range(MAX_LEAF_ARRAY)}
    assert leaves == expected
    values, units = _trd_one("generic", "/thing", message)
    assert values == expected and units == {}


def test_the_generic_leaves_skip_values_that_are_not_finite() -> None:
    assert flatten_numeric({"a": math.nan, "b": math.inf, "c": [1.0, math.nan], "d": 2}) == {
        "c[0]": 1.0,
        "d": 2.0,
    }


def test_a_generic_message_gives_at_most_256_leaves_and_counts_the_rest() -> None:
    lines = "".join(f"float64[16] f{i}\n" for i in range(20))
    plan = compile_definitions("pkg_a/msg/Wide", lines)
    message = decode_message(plan, encode_message(plan, sample_value(plan, seq_len=0)))
    assert len(flatten_numeric(message)) == MAX_NUMERIC_LEAVES
    readings = scalar_readings("generic", "/wide", message)
    assert len(readings.devices[0].values) == MAX_NUMERIC_LEAVES
    assert readings.leaves_dropped == 20 * 16 - MAX_NUMERIC_LEAVES


def test_a_generic_leaf_name_past_128_characters_is_dropped_and_counted() -> None:
    long_a, long_b = "a" * 60, "b" * 60
    text = (
        f"Mid {long_a}\nfloat64 ok\n\n"
        + "=" * 80
        + f"\nMSG: pkg_a/Mid\nTail {long_b}\n\n"
        + "=" * 80
    ) + "\nMSG: pkg_a/Tail\nfloat64 cccccccccc\n"
    plan = compile_definitions("pkg_a/msg/Deep", text)
    message = decode_message(plan, encode_message(plan, sample_value(plan, seq_len=0)))
    name = f"{long_a}.{long_b}.cccccccccc"
    assert len(name) > SIGNAL_MAX_CHARS
    readings = scalar_readings("generic", "/deep", message)
    assert list(readings.devices[0].values) == ["ok"]
    assert readings.leaves_dropped == 1


def test_a_view_with_no_value_left_gives_no_device() -> None:
    readings = scalar_readings("number", "/level", {"data": math.nan})
    assert readings.devices == ()
    assert scalar_readings("image", "/cam", {}).devices == ()


# ── the jazzy layouts (when ROS is on this machine; CI has none) ─────────────────────────────


def _trd_field_lines(text: str) -> list[tuple[str, str]]:
    """The (type, name) pairs of a .msg text: comments, constants and defaults left out."""
    pairs = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        words = line.split()
        if len(words) < 2 or re.match(r"^[A-Z][A-Z0-9_]*\s*=", " ".join(words[1:])):
            continue
        pairs.append((words[0], words[1]))
    return pairs


@pytest.mark.skipif(not _TRD_JAZZY.is_dir(), reason="no ROS 2 jazzy here (CI has none)")
@pytest.mark.parametrize("type_key", sorted(FIELDS))
def test_the_compact_definitions_equal_the_jazzy_msg_files(type_key: str) -> None:
    pkg, name = type_key.split("/")
    path = _TRD_JAZZY / pkg / "msg" / f"{name}.msg"
    if not os.access(path, os.R_OK):
        pytest.skip(f"{pkg} is not installed here")
    assert _trd_field_lines(FIELDS[type_key]) == _trd_field_lines(path.read_text())


@pytest.mark.skipif(not _TRD_JAZZY.is_dir(), reason="no ROS 2 jazzy here (CI has none)")
@pytest.mark.parametrize(("type_name", "view"), sorted(TRD_VIEWS.items()))
def test_the_jazzy_msg_files_get_the_same_views(type_name: str, view: str) -> None:
    def read(key: str) -> str:
        pkg, name = key.split("/")
        return (_TRD_JAZZY / pkg / "msg" / f"{name}.msg").read_text()

    text = definition_text(type_name, source=read)
    assert channel_view(type_name, compile_definitions(type_name, text)) == view
