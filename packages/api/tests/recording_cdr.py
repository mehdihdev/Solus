"""SOLUSDEV-330 P6-06: a test-only CDR encoder from a compiled plan, and compact definitions.

`encode_message` writes the plain CDR (XCDR1) a ROS 2 middleware writes, from a plan of
`ros2_decode.compile_definitions`: the 4-byte encapsulation header, each primitive aligned to its
size counted from byte 4, strings with their NUL counted in the length, sequences with a uint32
count, fixed arrays without one, nested types inlined, an empty type as its one byte. The tests
of the adapter (and of the readers and the child after it) build their messages with it.

`FIELDS` holds the field lines of the jazzy `.msg` files of the types 1.10 knows and their
dependencies (comments left out; a few constants and defaults kept, as the files have them), and
`definition_text` assembles one type's text as rosbag2 stores it. `test_ros2_decode.py` checks
the lines against `/opt/ros/jazzy/share` when ROS is on the machine.
"""

from __future__ import annotations

import re
import struct
from collections.abc import Callable, Mapping
from itertools import count
from typing import Any

import numpy as np
from solus_api.livebench.recordings.ros2.ros2_decode import MessagePlan, PlanField, PlanStruct

SEPARATOR = "\n" + "=" * 80 + "\n"

_RC_FORMATS: dict[str, str] = {
    "bool": "B",
    "byte": "B",
    "char": "B",
    "uint8": "B",
    "int8": "b",
    "uint16": "H",
    "int16": "h",
    "uint32": "I",
    "int32": "i",
    "float32": "f",
    "uint64": "Q",
    "int64": "q",
    "float64": "d",
}
_RC_BYTES = frozenset({"uint8", "byte", "char"})
_RC_FLOATS = frozenset({"float32", "float64"})

_RC_NUMBERS = {
    f"std_msgs/{name}": f"{prim} data\n"
    for name, prim in {
        "Float32": "float32",
        "Float64": "float64",
        "Int8": "int8",
        "Int16": "int16",
        "Int32": "int32",
        "Int64": "int64",
        "UInt8": "uint8",
        "UInt16": "uint16",
        "UInt32": "uint32",
        "UInt64": "uint64",
    }.items()
}

#: "pkg/Type" -> the field lines of its jazzy .msg file
FIELDS: dict[str, str] = {
    "builtin_interfaces/Time": "int32 sec\nuint32 nanosec\n",
    "std_msgs/Header": "builtin_interfaces/Time stamp\nstring frame_id\n",
    "std_msgs/Empty": "",
    **_RC_NUMBERS,
    "geometry_msgs/Vector3": "float64 x\nfloat64 y\nfloat64 z\n",
    "geometry_msgs/Point": "float64 x\nfloat64 y\nfloat64 z\n",
    "geometry_msgs/Quaternion": "float64 x 0\nfloat64 y 0\nfloat64 z 0\nfloat64 w 1\n",
    "geometry_msgs/Pose": "Point position\nQuaternion orientation\n",
    "geometry_msgs/PoseWithCovariance": "Pose pose\nfloat64[36] covariance\n",
    "geometry_msgs/Twist": "Vector3  linear\nVector3  angular\n",
    "geometry_msgs/TwistWithCovariance": "Twist twist\nfloat64[36] covariance\n",
    "nav_msgs/Odometry": (
        "std_msgs/Header header\nstring child_frame_id\n"
        "geometry_msgs/PoseWithCovariance pose\ngeometry_msgs/TwistWithCovariance twist\n"
    ),
    "sensor_msgs/JointState": (
        "std_msgs/Header header\n\nstring[] name\nfloat64[] position\nfloat64[] velocity\n"
        "float64[] effort\n"
    ),
    "sensor_msgs/Imu": (
        "std_msgs/Header header\ngeometry_msgs/Quaternion orientation\n"
        "float64[9] orientation_covariance\ngeometry_msgs/Vector3 angular_velocity\n"
        "float64[9] angular_velocity_covariance\ngeometry_msgs/Vector3 linear_acceleration\n"
        "float64[9] linear_acceleration_covariance\n"
    ),
    "sensor_msgs/BatteryState": (
        "uint8 POWER_SUPPLY_STATUS_UNKNOWN = 0\nuint8 POWER_SUPPLY_STATUS_CHARGING = 1\n"
        "std_msgs/Header  header\nfloat32 voltage\nfloat32 temperature\nfloat32 current\n"
        "float32 charge\nfloat32 capacity\nfloat32 design_capacity\nfloat32 percentage\n"
        "uint8   power_supply_status\nuint8   power_supply_health\n"
        "uint8   power_supply_technology\nbool    present\nfloat32[] cell_voltage\n"
        "float32[] cell_temperature\nstring location\nstring serial_number\n"
    ),
    "sensor_msgs/Range": (
        "std_msgs/Header header\nuint8 ULTRASOUND=0\nuint8 INFRARED=1\nuint8 radiation_type\n"
        "float32 field_of_view\nfloat32 min_range\nfloat32 max_range\nfloat32 range\n"
        "float32 variance\n"
    ),
    "sensor_msgs/LaserScan": (
        "std_msgs/Header header\nfloat32 angle_min\nfloat32 angle_max\nfloat32 angle_increment\n"
        "float32 time_increment\nfloat32 scan_time\nfloat32 range_min\nfloat32 range_max\n"
        "float32[] ranges\nfloat32[] intensities\n"
    ),
    "sensor_msgs/PointField": (
        "uint8 INT8    = 1\nuint8 FLOAT32 = 7\nuint8 FLOAT64 = 8\n"
        "string name\nuint32 offset\nuint8  datatype\nuint32 count\n"
    ),
    "sensor_msgs/PointCloud2": (
        "std_msgs/Header header\nuint32 height\nuint32 width\nPointField[] fields\n"
        "bool    is_bigendian\nuint32  point_step\nuint32  row_step\nuint8[] data\nbool is_dense\n"
    ),
    "sensor_msgs/Image": (
        "std_msgs/Header header\nuint32 height\nuint32 width\nstring encoding\n"
        "uint8 is_bigendian\nuint32 step\nuint8[] data\n"
    ),
    "sensor_msgs/CompressedImage": "std_msgs/Header header\nstring format\nuint8[] data\n",
    "diagnostic_msgs/DiagnosticArray": "std_msgs/Header header\nDiagnosticStatus[] status\n",
    "diagnostic_msgs/DiagnosticStatus": (
        "byte OK=0\nbyte WARN=1\nbyte level\nstring name\nstring message\nstring hardware_id\n"
        "KeyValue[] values\n"
    ),
    "diagnostic_msgs/KeyValue": "string key\nstring value\n",
}

_RC_PRIMS = frozenset({*_RC_FORMATS, "string"})
_RC_TYPE_WORD = re.compile(r"^([A-Za-z0-9_/]+)")


def _rc_dependencies(key: str, text: str) -> list[str]:
    """The nested types a block names, as "pkg/Type", in order."""
    pkg = key.split("/")[0]
    found = []
    for raw in text.splitlines():
        words = raw.split("#", 1)[0].split()
        if len(words) < 2 or "=" in words[1]:
            continue
        match = _RC_TYPE_WORD.match(words[0])
        base = match.group(1) if match else words[0]
        if base in _RC_PRIMS:
            continue
        found.append(base if "/" in base else f"{pkg}/{base}")
    return found


def definition_text(type_name: str, *, source: Callable[[str], str] | None = None) -> str:
    """The definition of "pkg/msg/Type" as rosbag2 stores it: its block, then each dependency
    once after the 80-`=` separator with a `MSG: pkg/Type` line. `source` gives a "pkg/Type"'s
    lines (default: `FIELDS`)."""
    read = source or FIELDS.__getitem__
    root = type_name.replace("/msg/", "/")
    order, queue = [root], [root]
    texts = {root: read(root)}
    while queue:
        key = queue.pop(0)
        for dep in _rc_dependencies(key, texts[key]):
            if dep not in texts:
                texts[dep] = read(dep)
                order.append(dep)
                queue.append(dep)
    blocks = [texts[root]] + [f"MSG: {key}\n{texts[key]}" for key in order[1:]]
    return SEPARATOR.join(block if block.endswith("\n") else block + "\n" for block in blocks)


class _RcWriter:
    def __init__(self, big_endian: bool) -> None:
        self.order = ">" if big_endian else "<"
        self.out = bytearray(b"\x00\x00\x00\x00" if big_endian else b"\x00\x01\x00\x00")

    def align(self, size: int) -> None:
        self.out += bytes(-(len(self.out) - 4) % size)

    def prim(self, prim: str, value: Any) -> None:
        fmt = _RC_FORMATS[prim]
        self.align(struct.calcsize(fmt))
        self.out += struct.pack(self.order + fmt, value)

    def string(self, value: str) -> None:
        raw = value.encode() + b"\x00"
        self.prim("uint32", len(raw))
        self.out += raw


def _rc_one(writer: _RcWriter, field: PlanField, value: Any) -> None:
    if field.prim == "string":
        writer.string(value)
    elif field.prim is not None:
        writer.prim(field.prim, value)
    else:
        assert field.child is not None
        _rc_struct(writer, field.child, value)


def _rc_field(writer: _RcWriter, field: PlanField, value: Any) -> None:
    if field.array == "":
        _rc_one(writer, field, value)
        return
    items = value.tolist() if isinstance(value, np.ndarray) else value
    if field.array == "seq":
        writer.prim("uint32", len(items))
    if field.prim in _RC_BYTES:
        writer.out += bytes(items)
        return
    for item in items:
        _rc_one(writer, field, item)


def _rc_struct(writer: _RcWriter, struct_type: PlanStruct, value: Mapping[str, Any]) -> None:
    for field in struct_type.fields:
        if field.pad:
            writer.prim("uint8", 0)
        else:
            _rc_field(writer, field, value[field.name])


def encode_message(
    plan: MessagePlan, value: Mapping[str, Any], *, big_endian: bool = False
) -> bytes:
    """`value` (as `decode_message` answers it) as one CDR payload with its header."""
    writer = _RcWriter(big_endian)
    _rc_struct(writer, plan.root, value)
    return bytes(writer.out)


def _rc_sample_one(field: PlanField, ticks: count[int]) -> Any:
    k = next(ticks)
    if field.prim == "string":
        text = f"s{k}"
        return text[: field.string_bound] if field.string_bound else text
    if field.prim in _RC_FLOATS:
        return k * 0.25
    if field.prim == "bool":
        return k % 2
    if field.prim is not None:
        return k % 100
    assert field.child is not None
    return _rc_sample_struct(field.child, ticks, 0)


def _rc_sample_struct(struct_type: PlanStruct, ticks: count[int], seq_len: int) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for field in struct_type.fields:
        if field.pad:
            continue
        if field.array == "":
            out[field.name] = _rc_sample_one(field, ticks)
            continue
        n = field.bound if field.array == "fixed" else seq_len
        if field.array == "seq" and field.bound:
            n = min(n, field.bound)
        items = [_rc_sample_one(field, ticks) for _ in range(n)]
        out[field.name] = bytes(i % 256 for i in items) if field.prim in _RC_BYTES else items
    return out


def sample_value(plan: MessagePlan, *, seq_len: int) -> dict[str, Any]:
    """A value of every field of `plan`, each sequence of the root type `seq_len` long (the
    sequences of nested types are empty); floats exact in float32."""
    return _rc_sample_struct(plan.root, count(1), seq_len)


def plain(value: Any) -> Any:
    """`value` with arrays as lists, to compare a decoded message with what was encoded."""
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, Mapping):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [plain(v) for v in value]
    return value
