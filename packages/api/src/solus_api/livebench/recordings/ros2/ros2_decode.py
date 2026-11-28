"""SOLUSDEV-330 P6-06: ROS 2 message definitions, CDR payloads and the views (P6 spec 1.9, 1.10).

A bag is untrusted input. `compile_definitions` turns stored `ros2msg` text into an immutable
`MessagePlan` (ROS 2's name grammar, the bounds of 1.2); `decode_message` walks it over a plain CDR
payload (aligned from byte 4, each count checked against the bytes left and the node budget before
any allocation), on an explicit stack; a failure is one `CdrError`. The views read a plan only in
its jazzy `.msg` layout and give devices, signals and units, or the media code's arrays. Pure.
"""

from __future__ import annotations

import dataclasses
import functools
import math
import re
import struct
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final, Literal, cast, get_args

import numpy as np
import numpy.typing as npt

from solus_api.livebench import media_units
from solus_api.livebench.recordings import import_types
from solus_api.livebench.recordings.import_types import ImportLimit, ImportReason
from solus_api.livebench.recordings.import_types import RecordingChannelKind as _Kind

ArrayKind = Literal["", "seq", "fixed"]
_ScalarView = Literal["joint_state", "imu", "battery", "range", "odometry", "number", "generic"]
_OtherView = Literal["laser_scan", "point_cloud", "image", "compressed_image", "not_numeric"]
ViewKind = Literal[_ScalarView, _OtherView]
CompressedCodec = Literal["jpeg", "png", "h264"]

_RD_OTHER_KINDS: Final = ("lidar", "lidar", "camera", "camera", "raw")
#: what each view makes of a channel (1.10)
VIEW_CHANNEL_KINDS: Final[Mapping[ViewKind, _Kind]] = MappingProxyType(
    cast("dict[ViewKind, _Kind]", dict.fromkeys(get_args(_ScalarView), "scalar"))
    | dict(zip(get_args(_OtherView), _RD_OTHER_KINDS, strict=True))
)
JOINT_NAME_PATTERN: Final = r"^[A-Za-z_][A-Za-z0-9_]{0,63}$"
IMAGE_ENCODINGS: Final = frozenset({"mono8", "mono16", "rgb8", "bgr8", "rgba8", "bgra8"})

_RD_SEPARATOR: Final = "\n" + "=" * 80 + "\n"
_RD_FIELD_NAME: Final = re.compile(r"[a-z][a-z0-9_]{0,63}")  # a package name too
_RD_CONSTANT_NAME: Final = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
_RD_TYPE: Final = re.compile(r"[A-Z][A-Za-z0-9]{0,63}")
_RD_JOINT: Final = re.compile(JOINT_NAME_PATTERN[1:-1])
_RD_CONSTANT: Final = re.compile(r"(\S+)\s+([^\s=]+)\s*=")
_RD_IDL: Final = re.compile(r"^\s*(?:module\s|struct\s|#include\b|IDL:)", re.MULTILINE)
_RD_FIELD_TYPE: Final = re.compile(
    r"(?:(?P<pkg>[^/\[\]<]+)/)?(?P<base>[^/\[\]<]+)(?:<=(?P<sbound>[0-9]+))?"
    r"(?:\[(?P<le><=)?(?P<n>[0-9]*)\])?"
)
_RD_PRIM_NAMES: Final = "bool byte char uint8 int8 uint16 int16 uint32 int32 float32 uint64"
#: a primitive: its struct format and its size
_RD_PRIMS: Final[Mapping[str, tuple[str, int]]] = MappingProxyType(
    {n: (f, struct.calcsize(f)) for n, f in zip(_RD_PRIM_NAMES.split(), "BBBBbHhIifQ", strict=True)}
    | {"int64": ("q", 8), "float64": ("d", 8)}
)
_RD_PACKERS: Final = {(p, o): struct.Struct(o + f) for p, (f, _) in _RD_PRIMS.items() for o in "<>"}
_RD_BYTE_PRIMS: Final = frozenset({"uint8", "byte", "char"})
_RD_STRING_LEAST: Final = 5  # a uint32 length and the NUL
_RD_NUMPY_FROM: Final = 64  # numeric arrays longer than this are read by numpy
_RD_MAX_TRAILING: Final = 3  # the pad a middleware leaves after the last value
_RD_MAX_BOUND_DIGITS: Final = 9
_RD_CLOUD_TYPES: Final = MappingProxyType({7: "f4", 8: "f8"})  # PointField FLOAT32, FLOAT64
_RD_CLOUD_LIMIT: Final = 2**63


class CdrError(ValueError):
    """A refusal: `reason`, `limit` are the import's words (1.3); never a byte of the input."""

    def __init__(
        self, check: str, reason: ImportReason = "unreadable", limit: ImportLimit | None = None
    ) -> None:
        super().__init__(check)
        self.check, self.reason, self.limit = check, reason, limit


@dataclass(frozen=True, slots=True)
class PlanField:
    """A primitive or a `child` type, alone, `seq` or `fixed`; `pad`: an empty type's byte."""

    name: str
    prim: str | None
    child: PlanStruct | None
    array: ArrayKind = ""
    bound: int = 0
    string_bound: int = 0
    pad: bool = False
    ref: str | None = None


@dataclass(frozen=True, slots=True)
class PlanStruct:
    """One compiled type ("pkg/Type") and its least encoded size (at least 1 byte)."""

    name: str
    fields: tuple[PlanField, ...]
    least: int


@dataclass(frozen=True, slots=True)
class MessagePlan:
    """A compiled definition: the channel's type ("pkg/msg/Type") and its tree."""

    type_name: str
    root: PlanStruct
    type_count: int


def _rd_guarded[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    """Every exception of `fn` but a `CdrError` becomes one `CdrError` of fixed words."""

    @functools.wraps(fn)
    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return fn(*args, **kwargs)
        except CdrError:
            raise
        except Exception:  # a hostile input may break any step: one fixed refusal for all
            raise CdrError(f"{fn.__name__} failed") from None

    return run


def _rd_type_key(pkg: str, name: str) -> str:
    if _RD_FIELD_NAME.fullmatch(pkg) is None or _RD_TYPE.fullmatch(name) is None:
        raise CdrError("type name")
    return f"{pkg}/{name}"


def _rd_bound(digits: str | None) -> int:
    if not digits:
        raise CdrError("array bound")
    if len(digits) > _RD_MAX_BOUND_DIGITS or int(digits) > import_types.MAX_ARRAY_ITEMS:
        raise CdrError("array bound", "limit_exceeded", "array")
    return int(digits)


def _rd_array(match: re.Match[str]) -> tuple[ArrayKind, int]:
    if match["n"] is None:
        return "", 0
    if match["le"] or match["n"] == "":
        return "seq", _rd_bound(match["n"]) if match["le"] else 0
    return "fixed", _rd_bound(match["n"])


def _rd_field_of(word: str, name: str, pkg: str) -> PlanField:
    """A field as parsed: a nested type is named by `ref`, its `child` built later."""
    match = _RD_FIELD_TYPE.fullmatch(word)
    if match is None:
        raise CdrError("field type")
    array, bound = _rd_array(match)
    base, ref_pkg, sbound = match["base"], match["pkg"], match["sbound"]
    if ref_pkg is None and base == "wstring":
        raise CdrError("wstring", "unsupported")
    if sbound is not None and (ref_pkg is not None or base != "string"):
        raise CdrError("field type")
    if ref_pkg is None and (base in _RD_PRIMS or base == "string"):
        return PlanField(name, base, None, array, bound, _rd_bound(sbound) if sbound else 0)
    return PlanField(name, None, None, array, bound, ref=_rd_type_key(ref_pkg or pkg, base))


def _rd_line(raw: str, pkg: str) -> PlanField | None:
    """A field, or None for a blank line, a comment or a constant (`T NAME=value`, checked)."""
    line = raw.strip()
    if not line or line.startswith("#"):
        return None
    constant = _RD_CONSTANT.match(line)
    if constant is not None:
        field = _rd_field_of(constant.group(1), "constant", pkg)
        if field.prim is None or field.array or not _RD_CONSTANT_NAME.fullmatch(constant[2]):
            raise CdrError("constant")
        return None
    words = line.split("#", 1)[0].split()
    if len(words) < 2 or _RD_FIELD_NAME.fullmatch(words[1]) is None:
        raise CdrError("field name")
    return _rd_field_of(words[0], words[1], pkg)


def _rd_block(lines: Sequence[str], pkg: str) -> tuple[PlanField, ...]:
    fields: list[PlanField] = []
    for field in filter(None, (_rd_line(raw, pkg) for raw in lines)):
        if any(f.name == field.name for f in fields):
            raise CdrError("field named twice")
        fields.append(field)
        if len(fields) > import_types.MAX_FIELDS:
            raise CdrError("fields", "limit_exceeded", "fields")
    return tuple(fields)


def _rd_blocks(root: str, text: str) -> dict[str, tuple[PlanField, ...]]:
    """Each block's fields by "pkg/Type": the first is `root`'s, the others say `MSG: pkg/Type`."""
    blocks = text.split(_RD_SEPARATOR)
    if len(blocks) > import_types.MAX_TYPES:
        raise CdrError("types", "limit_exceeded", "types")
    parsed: dict[str, tuple[PlanField, ...]] = {}
    for index, block in enumerate(blocks):
        head, _, rest = block.partition("\n")
        parts = head.strip().removeprefix("MSG: ").split("/")
        if index and (not head.startswith("MSG: ") or len(parts) != 2):
            raise CdrError("block header")
        key, body = (_rd_type_key(*parts), rest) if index else (root, block)
        if key in parsed:
            raise CdrError("type defined twice")
        parsed[key] = _rd_block(body.split("\n"), key.split("/")[0])
    return parsed


_RdBuilt = dict[str, tuple[PlanStruct, int]]  # a built type and its depth, by "pkg/Type"


def _rd_least(field: PlanField) -> int:
    """The least bytes one item of `field` encodes into."""
    if field.child is not None:
        return field.child.least
    return _RD_STRING_LEAST if field.prim == "string" else _RD_PRIMS[str(field.prim)][1]


def _rd_struct(key: str, parsed: tuple[PlanField, ...], built: _RdBuilt) -> tuple[PlanStruct, int]:
    """One type from its parsed fields, its nested types already built; and its depth."""
    if not parsed:
        return PlanStruct(key, (PlanField("", "uint8", None, pad=True),), 1), 1
    fields, depth, least = [], 1, 0
    for raw in parsed:
        child, child_depth = built[raw.ref] if raw.ref is not None else (None, 0)
        depth = max(depth, child_depth + 1)
        field = dataclasses.replace(raw, child=child)
        least += 4 if raw.array == "seq" else _rd_least(field) * (raw.bound if raw.array else 1)
        fields.append(field)
    if depth > import_types.MAX_DEPTH:
        raise CdrError("nesting", "limit_exceeded", "depth")
    return PlanStruct(key, tuple(fields), max(least, 1)), depth


def _rd_build(blocks: Mapping[str, tuple[PlanField, ...]], root: str) -> PlanStruct:
    """The root type, dependencies first; a type found nowhere or in its own path is refused."""
    built: _RdBuilt = {}
    open_keys: set[str] = set()
    stack: list[tuple[str, bool]] = [(root, False)]
    while stack:
        key, ready = stack.pop()
        if ready:
            built[key] = _rd_struct(key, blocks[key], built)
            open_keys.discard(key)
        elif key not in built:
            if key in open_keys or key not in blocks:
                raise CdrError("type refers to itself" if key in open_keys else "type not found")
            refs = [raw.ref for raw in blocks[key] if raw.ref is not None]
            if open_keys.intersection(refs) or key in refs:
                raise CdrError("type refers to itself")
            open_keys.add(key)
            stack += [(key, True), *((ref, False) for ref in refs)]
    return built[root][0]


def compile_definitions(type_name: str, text: str) -> MessagePlan:
    """The plan of `type_name` ("pkg/msg/Type") from its stored `ros2msg` text, or `CdrError`."""
    if len(text.encode("utf-8", "surrogatepass")) > import_types.MAX_SCHEMA_TEXT_BYTES:
        raise CdrError("definition size", "limit_exceeded", "schema_text")
    if _RD_IDL.search(text) is not None:
        raise CdrError("idl definition", "unsupported")
    parts = type_name.split("/")
    if len(parts) != 3 or parts[1] != "msg":
        raise CdrError("type name")
    root = _rd_type_key(parts[0], parts[2])
    blocks = _rd_blocks(root, text)
    return MessagePlan(type_name, _rd_build(blocks, root), len(blocks))


class _RdCursor:
    """The decoder's place in one payload and how many values it has made."""

    __slots__ = ("at", "data", "nodes", "order")

    def __init__(self, data: bytes, order: str) -> None:
        self.data, self.order, self.at, self.nodes = data, order, 4, 0

    def count(self, nodes: int) -> None:
        self.nodes += nodes
        if self.nodes > import_types.MAX_DECODED_NODES:
            raise CdrError("decoded values", "limit_exceeded", "array")

    def take(self, size: int, align: int = 1) -> int:
        """The offset of the next `size` bytes (aligned from byte 4), which must be there."""
        self.at += -(self.at - 4) % align
        if size > len(self.data) - self.at:
            raise CdrError("payload ends early")
        self.at += size
        return self.at - size

    def prim(self, prim: str) -> Any:
        packer = _RD_PACKERS[(prim, self.order)]
        return packer.unpack_from(self.data, self.take(packer.size, packer.size))[0]

    def string(self, bound: int) -> str:
        size = int(self.prim("uint32"))
        if size - 1 > import_types.MAX_STRING_BYTES:
            raise CdrError("string length", "limit_exceeded", "string")
        if size == 0 or (bound and size - 1 > bound):
            raise CdrError("string length")
        at = self.take(size)
        if self.data[at + size - 1] != 0:
            raise CdrError("string terminator")
        return self.data[at : at + size - 1].decode("utf-8", "replace").split("\x00", 1)[0]

    def items(self, field: PlanField) -> int:
        """How many items an array holds, checked before any of them is read."""
        n = field.bound if field.array == "fixed" else int(self.prim("uint32"))
        if field.array == "seq" and field.bound and n > field.bound:
            raise CdrError("sequence bound")
        if n > import_types.MAX_ARRAY_ITEMS or n > (len(self.data) - self.at) // _rd_least(field):
            raise CdrError("array count")
        return n


@dataclass(slots=True)
class _RdStructFrame:
    fields: tuple[PlanField, ...]
    out: dict[str, Any]
    index: int = 0


@dataclass(slots=True)
class _RdListFrame:
    child: PlanStruct
    items: list[dict[str, Any]]
    left: int


_RdFrame = _RdStructFrame | _RdListFrame


def _rd_numbers(cur: _RdCursor, prim: str, n: int) -> bytes | list[Any] | npt.NDArray[Any]:
    """`n` numbers of one primitive: bytes for uint8, numpy past 64 items, else a list."""
    fmt, size = _RD_PRIMS[prim]
    at = cur.take(n * size, size if n else 1)
    cur.count(1 if prim in _RD_BYTE_PRIMS or n > _RD_NUMPY_FROM else n)
    if prim in _RD_BYTE_PRIMS:
        return cur.data[at : at + n]
    if n > _RD_NUMPY_FROM:
        dtype = np.dtype(f"{cur.order}{np.dtype(fmt).str[1:]}")
        return _rd_frozen(np.frombuffer(cur.data, dtype=dtype, count=n, offset=at), n)[0]
    return list(struct.unpack_from(f"{cur.order}{n}{fmt}", cur.data, at))


def _rd_array_value(cur: _RdCursor, field: PlanField, out: dict[str, Any]) -> _RdListFrame | None:
    n = cur.items(field)
    cur.count(1 if field.child is None and field.prim != "string" else n + 1)
    if field.child is not None:
        out[field.name] = []
        return _RdListFrame(field.child, out[field.name], n)
    if field.prim == "string":
        out[field.name] = [cur.string(field.string_bound) for _ in range(n)]
    else:
        out[field.name] = _rd_numbers(cur, str(field.prim), n)
    return None


def _rd_field(cur: _RdCursor, field: PlanField, out: dict[str, Any]) -> _RdFrame | None:
    """Reads one field into `out`; a nested value is answered as the frame that fills it."""
    if field.pad:
        cur.prim("uint8")
        return None
    if field.array:
        return _rd_array_value(cur, field, out)
    cur.count(1)
    if field.child is not None:
        out[field.name] = {}
        return _RdStructFrame(field.child.fields, out[field.name])
    is_string = field.prim == "string"
    out[field.name] = cur.string(field.string_bound) if is_string else cur.prim(str(field.prim))
    return None


def _rd_order(data: bytes) -> str:
    """The byte order of a payload's encapsulation: plain CDR only (XCDR2 is refused)."""
    if len(data) < 4:
        raise CdrError("encapsulation header")
    if data[0] != 0 or data[1] not in (0, 1):
        raise CdrError("encapsulation", "unsupported")
    return "<" if data[1] == 1 else ">"


@_rd_guarded
def decode_message(plan: MessagePlan, data: bytes) -> dict[str, Any]:
    """One payload as values (numbers, str, bytes, lists, read-only arrays, dicts), or CdrError."""
    cur = _RdCursor(bytes(data), _rd_order(data))
    root: dict[str, Any] = {}
    cur.count(1)
    stack: list[_RdFrame] = [_RdStructFrame(plan.root.fields, root)]
    while stack:
        top = stack[-1]
        frame: _RdFrame | None = None
        if isinstance(top, _RdListFrame) and top.left:
            top.left -= 1
            top.items.append({})
            frame = _RdStructFrame(top.child.fields, top.items[-1])
        elif isinstance(top, _RdStructFrame) and top.index < len(top.fields):
            top.index += 1
            frame = _rd_field(cur, top.fields[top.index - 1], top.out)
        else:
            stack.pop()
        stack += [frame] if frame is not None else []
    if len(cur.data) - cur.at > _RD_MAX_TRAILING:
        raise CdrError("trailing bytes")
    return root


def _rd_expand(word: str) -> list[str]:
    """A word holding `{xyz}` stands for one word an axis."""
    axes = re.search(r"\{(\w+)\}", word)
    return [word.replace(axes.group(0), axis) for axis in axes.group(1)] if axes else [word]


def _rd_table(text: str) -> dict[str, list[str]]:
    """Rows of words keyed by their first word; an indented line goes on the row before."""
    rows: dict[str, list[str]] = {}
    key = ""
    for line in text.strip().splitlines():
        words = [expanded for word in line.split() for expanded in _rd_expand(word)]
        key, words = (key, words) if line.startswith(" ") else (words[0], words[1:])
        rows[key] = rows.get(key, []) + words
    return rows


#: a known type, its view, and its jazzy layout as the view reads it ("path:type"; "[]" a sequence)
_RD_LAYOUT_TEXT: Final = """
sensor_msgs/msg/JointState joint_state name:string[] position:float64[] velocity:float64[]
  effort:float64[]
sensor_msgs/msg/Imu imu orientation.{xyzw}:float64 angular_velocity.{xyz}:float64
  linear_acceleration.{xyz}:float64
sensor_msgs/msg/BatteryState battery voltage:float32 current:float32 percentage:float32
sensor_msgs/msg/Range range range:float32 min_range:float32 max_range:float32
nav_msgs/msg/Odometry odometry pose.pose.position.{xyz}:float64 twist.twist.linear.{xyz}:float64
  twist.twist.angular.z:float64
sensor_msgs/msg/LaserScan laser_scan angle_min:float32 angle_increment:float32 range_min:float32
  range_max:float32 ranges:float32[]
sensor_msgs/msg/PointCloud2 point_cloud height:uint32 width:uint32 point_step:uint32
  row_step:uint32 is_bigendian:bool fields:sensor_msgs/PointField[] fields.name:string
  fields.offset:uint32 fields.datatype:uint8 fields.count:uint32 data:uint8[]
sensor_msgs/msg/Image image height:uint32 width:uint32 step:uint32 encoding:string
  is_bigendian:uint8 data:uint8[]
sensor_msgs/msg/CompressedImage compressed_image format:string data:uint8[]
"""
#: a single-device view's signals: "name[=path][@unit][*scale]", the path is the name by default
_RD_SIGNAL_TEXT: Final = """
imu orientation.{xyzw} angular_velocity.{xyz}@rad/s linear_acceleration.{xyz}@m/s^2
battery voltage@V current@A percentage@%*100
range range@m
odometry pose.position.{xyz}=pose.pose.position.{xyz}@m
  twist.linear.{xyz}=twist.twist.linear.{xyz}@m/s twist.angular.z=twist.twist.angular.z@rad/s
number data
"""
_RD_NUMBERS: Final = "Float32 Float64 Int8 Int16 Int32 Int64 UInt8 UInt16 UInt32 UInt64".split()
_RD_LAYOUTS: Final[Mapping[str, list[str]]] = MappingProxyType(
    _rd_table(_RD_LAYOUT_TEXT)
    | {f"std_msgs/msg/{t}": ["number", f"data:{t.lower()}"] for t in _RD_NUMBERS}
)
_RdSignal = tuple[str, tuple[str, ...], str | None, float]  # name, path, unit, scale


def _rd_signal(item: str) -> _RdSignal:
    head, _, scale = item.partition("*")
    head, _, unit = head.partition("@")
    name, _, path = head.partition("=")
    return name, tuple((path or name).split(".")), unit or None, float(scale or 1)


_RD_SIGNALS: Final[Mapping[str, tuple[_RdSignal, ...]]] = MappingProxyType(
    {view: tuple(map(_rd_signal, items)) for view, items in _rd_table(_RD_SIGNAL_TEXT).items()}
)
_RD_CLOSEST: Final = {"closest_range": "m"}
_RD_UNITS: Final[Mapping[str, Mapping[str, str]]] = MappingProxyType(
    {view: {n: u for n, _, u, _ in signals if u} for view, signals in _RD_SIGNALS.items()}
    | {"range": {"range": "m"} | _RD_CLOSEST, "laser_scan": _RD_CLOSEST}
    | {"point_cloud": _RD_CLOSEST}
)
_RD_JOINT_SIGNALS: Final = ("position", "velocity", "effort")


@dataclass(frozen=True, slots=True)
class DeviceReading:
    """One device's finite values from one message, and the units its view states."""

    device_id: str
    values: Mapping[str, float]
    units: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class ViewReadings:
    """A message's devices, and the joints refused and leaves dropped (counted, never named)."""

    devices: tuple[DeviceReading, ...]
    names_refused: int = 0
    leaves_dropped: int = 0


@dataclass(frozen=True, slots=True)
class RecordedScan:
    """A polar scan strided to SCAN_MAX_POINTS (`angle_increment` is the strided one)."""

    angle_min: float
    angle_increment: float
    range_min: float
    range_max: float
    ranges: npt.NDArray[np.float32]
    closest_range: float | None
    stride: int


@dataclass(frozen=True, slots=True)
class RecordedCloud:
    """A cloud's x, y, z (float64, a row a point) strided to POINTS_MAX_POINTS."""

    points: npt.NDArray[np.float64]
    closest_range: float | None
    stride: int


@dataclass(frozen=True, slots=True)
class RawFrame:
    """An uncompressed picture as its message holds it, of one of IMAGE_ENCODINGS."""

    width: int
    height: int
    encoding: str
    step: int
    big_endian: bool
    data: bytes


@dataclass(frozen=True, slots=True)
class CompressedFrame:
    """A JPEG or PNG picture, or an H.264 access unit, whose bytes agree with its format."""

    codec: CompressedCodec
    data: bytes
    key: bool


def _rd_lookup(node: PlanStruct, path: str) -> tuple[str, ArrayKind] | None:
    """The type ("float64", "pkg/Type") and array kind at a dotted path, if the plan has it."""
    head, _, rest = path.partition(".")
    found = next((f for f in node.fields if f.name == head and not f.pad), None)
    if found is None or (rest and found.child is None):
        return None
    if rest and found.child is not None:
        return _rd_lookup(found.child, rest)
    return (found.prim or (found.child.name if found.child else "")), found.array


def _rd_fits(root: PlanStruct, layout: Sequence[str]) -> bool:
    pairs = (item.rsplit(":", 1) for item in layout)
    return all(_rd_lookup(root, p) == (k.strip("[]"), "seq" if "[" in k else "") for p, k in pairs)


def _rd_has_leaves(root: PlanStruct) -> bool:
    """Whether a type can give a numeric leaf (arrays of messages and header.stamp skipped)."""
    stack, seen = [(root, False)], set()
    while stack:
        node, in_header = stack.pop()
        seen.add((node.name, in_header))
        for field in node.fields:
            if field.pad or field.prim == "string" or (in_header and field.name == "stamp"):
                continue
            if field.child is None:
                if not (field.array == "fixed" and field.bound > import_types.MAX_LEAF_ARRAY):
                    return True
            elif not field.array and (field.child.name, field.name == "header") not in seen:
                stack.append((field.child, field.name == "header"))
    return False


def channel_view(type_name: str, plan: MessagePlan) -> ViewKind:
    """A known type's view if its layout is the jazzy file's, else `generic` or `not_numeric`."""
    layout = _RD_LAYOUTS.get(type_name)
    if layout is not None and _rd_fits(plan.root, layout[1:]):
        return cast("ViewKind", layout[0])
    return "generic" if _rd_has_leaves(plan.root) else "not_numeric"


def _rd_number(value: Any) -> float | None:
    """A finite number, else None."""
    if isinstance(value, bool | str) or not isinstance(value, int | float | np.number):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _rd_at(message: Any, path: Sequence[str | int]) -> float | None:
    """The finite number at a path of keys and indexes, else None."""
    for part in path:
        if isinstance(part, int) and (message is None or part >= len(message)):
            return None
        if isinstance(part, str) and not isinstance(message, Mapping):
            return None
        message = message[part] if isinstance(part, int) else message.get(part)
    return _rd_number(message)


def _rd_leaf_items(value: Any) -> list[tuple[str, Any]] | None:
    """The `[i]` items of a short numeric array, else None."""
    if not isinstance(value, bytes | list) or len(value) > import_types.MAX_LEAF_ARRAY:
        return None
    if isinstance(value, list) and not all(isinstance(v, int | float) for v in value):
        return None
    return [(f"[{i}]", v) for i, v in enumerate(value)]


def _rd_flatten(value: Mapping[str, Any]) -> tuple[dict[str, float], int]:
    """The numeric leaves of a decoded message in field order, and how many were dropped."""
    leaves: dict[str, float] = {}
    dropped = 0
    stack: list[tuple[str, Any, bool]] = [("", value, False)]
    while stack:
        path, node, in_header = stack.pop()
        if isinstance(node, Mapping):
            kept = [
                (k, v) for k, v in reversed(list(node.items())) if not in_header or k != "stamp"
            ]
            stack += [(f"{path}.{k}" if path else k, v, k == "header") for k, v in kept]
            continue
        for suffix, leaf in _rd_leaf_items(node) or [("", node)]:
            number, name = _rd_number(leaf), path + suffix
            if number is None:
                continue
            full = len(leaves) >= import_types.MAX_NUMERIC_LEAVES
            if full or len(name) > import_types.SIGNAL_MAX_CHARS:
                dropped += 1
            else:
                leaves[name] = number
    return leaves, dropped


def flatten_numeric(value: Mapping[str, Any]) -> dict[str, float]:
    """The generic leaves of 1.10: dotted names, `name[i]` of short numeric arrays, no arrays of
    messages or strings, no `header.stamp`, finite values only, at most MAX_NUMERIC_LEAVES."""
    return _rd_flatten(value)[0]


def _rd_device(topic: str, values: Mapping[str, float], units: Mapping[str, str]) -> DeviceReading:
    return DeviceReading(topic, MappingProxyType(dict(values)), MappingProxyType(dict(units)))


def _rd_joint_readings(topic: str, message: Mapping[str, Any]) -> ViewReadings:
    """One device a joint (`<topic>/<joint>`); a bad or repeated name is dropped and counted."""
    devices: list[DeviceReading] = []
    seen: set[str] = set()
    names = message.get("name") or ()
    for index, name in enumerate(names):
        if not isinstance(name, str) or _RD_JOINT.fullmatch(name) is None or name in seen:
            continue
        seen.add(name)
        values = {s: _rd_at(message, (s, index)) for s in _RD_JOINT_SIGNALS}
        kept = {s: v for s, v in values.items() if v is not None}
        devices += [_rd_device(f"{topic}/{name}", kept, {})] if kept else []
    return ViewReadings(tuple(devices), names_refused=len(names) - len(seen))


def _rd_values(view: ViewKind, message: Mapping[str, Any]) -> dict[str, float]:
    found = [(n, _rd_at(message, path), scale) for n, path, _, scale in _RD_SIGNALS.get(view, ())]
    values = {name: value * scale for name, value, scale in found if value is not None}
    closest: float | None = None
    if view == "range" and "range" in values:
        low, high = _rd_at(message, ("min_range",)), _rd_at(message, ("max_range",))
        inside = low is not None and high is not None and low <= values["range"] <= high
        closest = values["range"] if inside else None
    elif view in ("laser_scan", "point_cloud"):
        closest = (scan_of if view == "laser_scan" else cloud_of)(message).closest_range
    return values | ({"closest_range": closest} if closest is not None else {})


@_rd_guarded
def scalar_readings(view: ViewKind, topic: str, message: Mapping[str, Any]) -> ViewReadings:
    """The devices, signals and units of a scalar or lidar view's decoded message, or CdrError."""
    if view == "joint_state":
        return _rd_joint_readings(topic, message)
    if view == "generic":
        leaves, dropped = _rd_flatten(message)
        return ViewReadings((_rd_device(topic, leaves, {}),) if leaves else (), 0, dropped)
    values = _rd_values(view, message)
    units = _RD_UNITS.get(view, {})
    return ViewReadings((_rd_device(topic, values, units),) if values else ())


def _rd_frozen[T: np.generic](values: npt.NDArray[T], most: int) -> tuple[npt.NDArray[T], int]:
    """A read-only copy of every `stride`-th value, so that at most `most` stay; the stride."""
    stride = max(1, -(-len(values) // most))
    copied = values[::stride].copy()
    copied.setflags(write=False)
    return copied, stride


@_rd_guarded
def scan_of(message: Mapping[str, Any]) -> RecordedScan:
    """A LaserScan's scan; `closest_range`: the least finite range in [range_min, range_max]."""
    ranges = np.asarray(message["ranges"], dtype=np.float32)
    low, high = float(message["range_min"]), float(message["range_max"])
    valid = ranges[np.isfinite(ranges) & (ranges >= low) & (ranges <= high)]
    strided, stride = _rd_frozen(ranges, import_types.SCAN_MAX_POINTS)
    increment = float(message["angle_increment"]) * stride
    closest = float(valid.min()) if valid.size else None
    return RecordedScan(float(message["angle_min"]), increment, low, high, strided, closest, stride)


def _rd_cloud_axes(fields: Sequence[Mapping[str, Any]], step: int) -> list[tuple[int, str]]:
    """Each axis's offset and numpy type code (float32 or float64), within `point_step`."""
    by_name = {str(field["name"]): field for field in reversed(fields)}  # the first of a name
    axes = []
    for axis in "xyz":
        field = by_name.get(axis, {"datatype": 0, "offset": 0})
        code = _RD_CLOUD_TYPES.get(int(field["datatype"]))
        offset = int(field["offset"])
        if code is None or offset < 0 or offset + np.dtype(code).itemsize > step:
            raise CdrError("cloud fields")
        axes.append((offset, code))
    return axes


@_rd_guarded
def cloud_of(message: Mapping[str, Any]) -> RecordedCloud:
    """A PointCloud2's x, y, z; `closest_range`: the least finite distance above 0."""
    height, width, step = int(message["height"]), int(message["width"]), int(message["point_step"])
    row_step, data = int(message["row_step"]), bytes(message["data"])
    if height * width >= _RD_CLOUD_LIMIT or step <= 0:
        raise CdrError("cloud size")
    axes = _rd_cloud_axes(message["fields"], step)
    end = (height - 1) * row_step + width * step
    if height * width and (row_step < width * step or end > len(data)):
        raise CdrError("cloud size")
    order, strides = ">" if message["is_bigendian"] else "<", (row_step, step)
    columns = [np.ndarray((height, width), order + c, data, at, strides).ravel() for at, c in axes]
    points = np.stack(columns, axis=1).astype(np.float64)
    norms = np.sqrt((points**2).sum(axis=1))
    near = norms[np.isfinite(norms) & (norms > 0)]
    kept, stride = _rd_frozen(points, import_types.POINTS_MAX_POINTS)
    return RecordedCloud(kept, float(near.min()) if near.size else None, stride)


@_rd_guarded
def raw_frame_of(message: Mapping[str, Any]) -> RawFrame:
    """An Image message's picture. Raises `CdrError` (`unsupported`) on another encoding."""
    encoding = message["encoding"]
    if not isinstance(encoding, str) or encoding not in IMAGE_ENCODINGS:
        raise CdrError("image encoding", "unsupported")
    width, height, step = int(message["width"]), int(message["height"]), int(message["step"])
    return RawFrame(width, height, encoding, step, bool(message["is_bigendian"]), message["data"])


def _rd_h264_key(data: bytes) -> bool:
    """Whether an Annex-B unit is a key unit, by the media socket's own checks."""
    for flags in (media_units.MEDIA_FLAG_KEY, 0):
        try:
            frame = bytes([media_units.MEDIA_UNIT_VERSION, flags]) + bytes(8) + data
            return media_units.parse_unit(frame).key
        except media_units.UnitError:
            continue
    raise CdrError("h264 unit")


_RD_CODECS: dict[CompressedCodec, bytes] = {"h264": b"", "png": b"\x89PNG", "jpeg": b"\xff\xd8"}


@_rd_guarded
def compressed_frame_of(message: Mapping[str, Any]) -> CompressedFrame:
    """A CompressedImage whose format names jpeg, png or h264 (any case) and its bytes agree."""
    fmt, data = str(message["format"]).lower(), bytes(message["data"])
    codec, magic = next(((c, m) for c, m in _RD_CODECS.items() if c in fmt), (None, b""))
    if codec is None:
        raise CdrError("compressed format", "unsupported")
    if codec == "h264":
        return CompressedFrame(codec, data, _rd_h264_key(data))
    if not data.startswith(magic):
        raise CdrError("compressed bytes")
    return CompressedFrame(codec, data, True)
