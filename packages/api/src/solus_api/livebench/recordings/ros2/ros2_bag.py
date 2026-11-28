"""SOLUSDEV-330 P6: the two containers a ROS 2 bag comes in (P6 spec 1.9, 1.10).

`open_bag` takes one file the import spooled and the format its magic said, and answers the
channels the file holds and an iterator of its items in time order. An MCAP is read through
`bounded_mcap` (a `cdr` channel needs the `ros2` profile; its `ros2msg` schema is its type and
definition; a Solus export is handed on as it is; any other channel is kept raw with its type);
a `.db3` through `bounded_sqlite`, by this module's fixed statements only, its messages by
keyset paging on `(timestamp, id)` (never an offset). A file recorded before definitions were
stored gets the compact built-in definitions of the known types. Every name is held to its
grammar and bound: a channel that fails is dropped and counted, never named. Items go through
the reorder window; one older than the last item given out is dropped and counted. Every
refusal is a `RosRefused` of fixed words, never a byte of the file.
"""

from __future__ import annotations

import dataclasses
import heapq
import logging
import re
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Final

from solus_api.livebench.recordings import bounded_mcap, bounded_sqlite, import_types
from solus_api.livebench.recordings.import_types import (
    BagFormat,
    ImportLimit,
    ImportReason,
    RawReason,
)
from solus_api.livebench.recordings.ros2.ros2_decode import (
    CdrError,
    MessagePlan,
    compile_definitions,
)

logger = logging.getLogger(__name__)

#: = software/ros_reader.ROS_NAME (restated: the child does not import the reader's chain)
_RB_ROS_TOPIC: Final = re.compile(r"^/?[A-Za-z_][A-Za-z0-9_/]*$")
_RB_ROS_TYPE: Final = re.compile(r"^[a-z][a-z0-9_]*/msg/[A-Za-z][A-Za-z0-9_]*$")
_RB_CHANNEL_NAME: Final = re.compile(import_types.CHANNEL_NAME_PATTERN)
_RB_TOPIC_MAX: Final = import_types.TOPIC_MAX_CHARS
_RB_TYPE_MAX: Final = import_types.TYPE_MAX_CHARS
_RB_MAGIC: Final[Mapping[str, bytes]] = MappingProxyType(
    {"mcap": import_types.MCAP_MAGIC, "ros2_db3": import_types.SQLITE_MAGIC}
)
_RB_PROFILE: Final = "ros2"
_RB_CDR: Final = "cdr"
_RB_ROS2MSG: Final = "ros2msg"
_RB_JSON: Final = "json"
_RB_SOLUS_EXPORT: Final = "solus.TelemetryPacket"
_RB_SEPARATOR: Final = "\n" + "=" * 80 + "\n"
_RB_FIRST_KEY: Final = (-(2**63), -(2**63))

# the accepted `.db3` shapes: each table and the columns read from it
_RB_TOPIC_COLUMNS: Final = frozenset({"id", "name", "type", "serialization_format"})
_RB_MESSAGE_COLUMNS: Final = frozenset({"id", "topic_id", "timestamp", "data"})
_RB_DEFINITION_COLUMNS: Final = frozenset({"topic_type", "encoding", "encoded_message_definition"})
_RB_OLDER: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {"topics": _RB_TOPIC_COLUMNS, "messages": _RB_MESSAGE_COLUMNS}
)
_RB_OLDER_WITH_META: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {**_RB_OLDER, "schema": frozenset(), "metadata": frozenset()}
)
_RB_JAZZY: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {**_RB_OLDER_WITH_META, "message_definitions": _RB_DEFINITION_COLUMNS}
)
_RB_SHAPES: Final = (_RB_JAZZY, _RB_OLDER, _RB_OLDER_WITH_META)
_RB_DEFINITIONS_TABLE: Final = "message_definitions"

# the fixed statements (names and values reach them only as bound parameters)
_RB_HAS_TABLE: Final = "SELECT count(*) FROM sqlite_master WHERE type = 'table' AND name = ?"
_RB_TOPICS: Final = "SELECT id, name, type, serialization_format FROM topics ORDER BY id LIMIT ?"
_RB_DEFINITIONS: Final = (
    "SELECT topic_type, encoding, encoded_message_definition FROM message_definitions LIMIT ?"
)
_RB_MESSAGES: Final = (
    "SELECT id, topic_id, timestamp, data FROM messages WHERE (timestamp, id) > (?, ?) "
    "ORDER BY timestamp, id LIMIT ?"
)

# the built-in definitions (Q9(a)): the field lines of the jazzy .msg files, compact: parts split
# on ";", each a field type and the names of that type; nested types always with their package
_RB_HEADER: Final = "std_msgs/Header header"
_RB_NUMBER_TYPES: Final = "Float32 Float64 Int8 Int16 Int32 Int64 UInt8 UInt16 UInt32 UInt64"
_RB_COMPACT: Final[Mapping[str, str]] = MappingProxyType(
    {
        "builtin_interfaces/Time": "int32 sec; uint32 nanosec",
        "std_msgs/Header": "builtin_interfaces/Time stamp; string frame_id",
        "geometry_msgs/Vector3": "float64 x y z",
        "geometry_msgs/Point": "float64 x y z",
        "geometry_msgs/Quaternion": "float64 x y z w",
        "geometry_msgs/Pose": "geometry_msgs/Point position; geometry_msgs/Quaternion orientation",
        "geometry_msgs/PoseWithCovariance": "geometry_msgs/Pose pose; float64[36] covariance",
        "geometry_msgs/Twist": "geometry_msgs/Vector3 linear angular",
        "geometry_msgs/TwistWithCovariance": "geometry_msgs/Twist twist; float64[36] covariance",
        "nav_msgs/Odometry": f"{_RB_HEADER}; string child_frame_id; "
        "geometry_msgs/PoseWithCovariance pose; geometry_msgs/TwistWithCovariance twist",
        "sensor_msgs/JointState": f"{_RB_HEADER}; string[] name; "
        "float64[] position velocity effort",
        "sensor_msgs/Imu": f"{_RB_HEADER}; geometry_msgs/Quaternion orientation; "
        "float64[9] orientation_covariance; geometry_msgs/Vector3 angular_velocity; "
        "float64[9] angular_velocity_covariance; geometry_msgs/Vector3 linear_acceleration; "
        "float64[9] linear_acceleration_covariance",
        "sensor_msgs/BatteryState": f"{_RB_HEADER}; float32 voltage temperature current "
        "charge capacity design_capacity percentage; uint8 power_supply_status "
        "power_supply_health power_supply_technology; bool present; "
        "float32[] cell_voltage cell_temperature; string location serial_number",
        "sensor_msgs/Range": f"{_RB_HEADER}; uint8 radiation_type; "
        "float32 field_of_view min_range max_range range variance",
        "sensor_msgs/LaserScan": f"{_RB_HEADER}; float32 angle_min angle_max angle_increment "
        "time_increment scan_time range_min range_max; float32[] ranges intensities",
        "sensor_msgs/PointField": "string name; uint32 offset; uint8 datatype; uint32 count",
        "sensor_msgs/PointCloud2": f"{_RB_HEADER}; uint32 height width; "
        "sensor_msgs/PointField[] fields; bool is_bigendian; uint32 point_step row_step; "
        "uint8[] data; bool is_dense",
        "sensor_msgs/Image": f"{_RB_HEADER}; uint32 height width; string encoding; "
        "uint8 is_bigendian; uint32 step; uint8[] data",
        "sensor_msgs/CompressedImage": f"{_RB_HEADER}; string format; uint8[] data",
        **{f"std_msgs/{name}": f"{name.lower()} data" for name in _RB_NUMBER_TYPES.split()},
    }
)
#: every type a file without stored definitions may use, as "pkg/msg/Type"
_RB_BUILTIN_TYPES: Final = tuple(key.replace("/", "/msg/", 1) for key in _RB_COMPACT)


class RosRefused(Exception):  # noqa: N818 — name fixed by the P6 spec 1.9 (a refusal, not a bug)
    """A bag refused. Its words are fixed: a reason, and the bound for `limit_exceeded`."""

    def __init__(self, reason: ImportReason, limit: ImportLimit | None = None) -> None:
        super().__init__(reason if limit is None else f"{reason}:{limit}")
        self.reason: ImportReason = reason
        self.limit: ImportLimit | None = limit


@dataclass(frozen=True)
class BagChannel:
    """One channel kept: its position in the list, its names, and its compiled definition or
    why it stays raw (both None: a Solus export, which the child reads itself)."""

    index: int
    topic: str
    type: str
    plan: MessagePlan | None
    raw_reason: RawReason | None


@dataclass(frozen=True, slots=True)
class BagItem:
    """One message of a kept channel: the channel's `index`, its receive time, its bytes."""

    channel: int
    log_time_ns: int
    data: bytes


@dataclass(frozen=True)
class _RbFound:
    """A channel as its container lists it, before its names are checked: `key` is the
    container's own id; a ROS channel carries its definition text when the file has one."""

    key: int
    topic: str
    type: str
    ros: bool
    definition: str | None = None
    raw_reason: RawReason | None = None


def _rb_lines(key: str) -> list[str]:
    lines = []
    for part in _RB_COMPACT[key].split(";"):
        kind, *names = part.split()
        lines += [f"{kind} {name}" for name in names]
    return lines


def _rb_dependencies(key: str) -> list[str]:
    kinds = (line.split()[0].split("[")[0] for line in _rb_lines(key))
    return [kind for kind in kinds if "/" in kind]


def _rb_builtin_text(type_name: str) -> str | None:
    """The built-in definition of "pkg/msg/Type" as rosbag2 stores one (its block, then each
    dependency once with a `MSG:` line), or None for a type it does not know."""
    root = type_name.replace("/msg/", "/", 1)
    if root not in _RB_COMPACT:
        return None
    order = [root]
    walked = 0
    while walked < len(order):
        order += [dep for dep in dict.fromkeys(_rb_dependencies(order[walked])) if dep not in order]
        walked += 1
    blocks = [
        ("" if key == root else f"MSG: {key}\n") + "\n".join(_rb_lines(key)) + "\n" for key in order
    ]
    return _RB_SEPARATOR.join(blocks)


# --- names and plans --------------------------------------------------------------------------


def _rb_fits(pattern: re.Pattern[str], name: str, most: int) -> bool:
    return len(name) <= most and pattern.fullmatch(name) is not None


def _rb_named(found: _RbFound) -> bool:
    topic_rule, type_rule = (
        (_RB_ROS_TOPIC, _RB_ROS_TYPE) if found.ros else (_RB_CHANNEL_NAME, _RB_CHANNEL_NAME)
    )
    return _rb_fits(topic_rule, found.topic, _RB_TOPIC_MAX) and _rb_fits(
        type_rule, found.type, _RB_TYPE_MAX
    )


def _rb_plan(found: _RbFound) -> tuple[MessagePlan | None, RawReason | None]:
    """The channel's compiled definition; a definition that breaks a bound refuses the file, one
    that breaks the grammar leaves the channel raw."""
    if found.definition is None:
        return None, found.raw_reason
    try:
        return compile_definitions(found.type, found.definition), None
    except CdrError as exc:
        if exc.reason == "limit_exceeded":
            raise RosRefused(exc.reason, exc.limit) from None
        return None, "undecodable"


class _RbPlans:
    """One file's compiled definitions: each distinct (type, text) compiled once and shared by
    its channels, their texts summed within `MAX_TOTAL_SCHEMA_TEXT_BYTES` BEFORE compiling."""

    def __init__(self) -> None:
        self._plans: dict[tuple[str, str], tuple[MessagePlan | None, RawReason | None]] = {}
        self._bytes = 0

    def plan(self, found: _RbFound) -> tuple[MessagePlan | None, RawReason | None]:
        if found.definition is None:
            return _rb_plan(found)
        key = (found.type, found.definition)
        known = self._plans.get(key)
        if known is None:
            self._bytes += len(found.definition.encode("utf-8", "surrogatepass"))
            if self._bytes > import_types.MAX_TOTAL_SCHEMA_TEXT_BYTES:
                raise RosRefused("limit_exceeded", "schema_text")
            known = self._plans[key] = _rb_plan(found)
        return known


def _rb_channels(found: Sequence[_RbFound]) -> tuple[list[BagChannel], dict[int, int], int]:
    """The channels kept (a name that fails, or a topic listed twice, is dropped and counted),
    the container's ids mapped to their positions, and the count dropped."""
    channels: list[BagChannel] = []
    positions: dict[int, int] = {}
    topics: set[str] = set()
    plans = _RbPlans()
    for one in found:
        if one.topic in topics or not _rb_named(one):
            continue
        topics.add(one.topic)
        plan, raw_reason = plans.plan(one)
        positions[one.key] = len(channels)
        channels.append(BagChannel(len(channels), one.topic, one.type, plan, raw_reason))
    return channels, positions, len(found) - len(channels)


# --- the reorder window -----------------------------------------------------------------------


class _RbWindow:
    """Items held (at most `REORDER_WINDOW` of them and `REORDER_WINDOW_BYTES`), oldest given
    out first, equal times in file order; one older than the last given out is late."""

    def __init__(self) -> None:
        self._held: list[tuple[int, int, BagItem]] = []
        self._bytes = 0
        self._seq = 0
        self._last: int | None = None
        self.late = 0

    def push(self, item: BagItem) -> list[BagItem]:
        if self._last is not None and item.log_time_ns < self._last:
            self.late += 1
            return []
        heapq.heappush(self._held, (item.log_time_ns, self._seq, item))
        self._seq += 1
        self._bytes += len(item.data)
        out = []
        while (
            len(self._held) > import_types.REORDER_WINDOW
            or self._bytes > import_types.REORDER_WINDOW_BYTES
        ):
            out.append(self._pop())
        return out

    def drain(self) -> Iterator[BagItem]:
        while self._held:
            yield self._pop()

    def _pop(self) -> BagItem:
        _, _, item = heapq.heappop(self._held)
        self._bytes -= len(item.data)
        self._last = item.log_time_ns
        return item


def _rb_sqlite_refused(exc: sqlite3.Error) -> RosRefused:
    if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_TOOBIG:
        return RosRefused("limit_exceeded", "message_size")
    logger.info("recording bag unreadable: error=%s", type(exc).__name__)
    return RosRefused("unreadable")


class BagItems(Iterator[BagItem]):
    """A bag's items in time order. `names_refused`: channels dropped by name when the file was
    opened; `messages_late`: items the reorder window dropped so far. A refusal met while
    reading is a `RosRefused`."""

    def __init__(self, source: Iterator[BagItem], names_refused: int) -> None:
        self.names_refused = names_refused
        self._window = _RbWindow()
        self._items = self._ordered(source)

    @property
    def messages_late(self) -> int:
        return self._window.late

    def __next__(self) -> BagItem:
        try:
            return next(self._items)
        except (bounded_mcap.McapRefused, bounded_sqlite.SqliteRefused) as exc:
            raise RosRefused(exc.reason, exc.limit) from None
        except sqlite3.Error as exc:
            raise _rb_sqlite_refused(exc) from None

    def _ordered(self, source: Iterator[BagItem]) -> Iterator[BagItem]:
        for item in source:
            yield from self._window.push(item)
        yield from self._window.drain()


# --- MCAP -------------------------------------------------------------------------------------


def _rb_text(data: bytes) -> str | None:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _rb_mcap_found(
    channel: bounded_mcap.McapChannel,
    schema: bounded_mcap.McapSchema | None,
    profile: str,
    texts: dict[int, str | None],
) -> _RbFound:
    """One channel as the file lists it; `texts` holds each schema's text decoded once, so the
    channels of one schema share one string."""
    encoding = channel.message_encoding
    if encoding == _RB_CDR and profile != _RB_PROFILE:
        raise RosRefused("unsupported")
    if encoding == _RB_CDR and schema is not None and schema.encoding == _RB_ROS2MSG:
        if schema.id not in texts:
            texts[schema.id] = _rb_text(schema.data)
        text = texts[schema.id]
        raw_reason: RawReason | None = None if text is not None else "undecodable"
        return _RbFound(channel.id, channel.topic, schema.name, True, text, raw_reason)
    if encoding == _RB_JSON and schema is not None and schema.name == _RB_SOLUS_EXPORT:
        return _RbFound(channel.id, channel.topic, schema.name, False)
    type_name = schema.name if schema is not None else encoding
    return _RbFound(channel.id, channel.topic, type_name, False, raw_reason="no_definition")


def _rb_mcap_items(
    bag: bounded_mcap.BoundedMcap, positions: Mapping[int, int]
) -> Iterator[BagItem]:
    for message in bag.messages():
        position = positions.get(message.channel_id)
        if position is not None:
            yield BagItem(position, message.log_time, message.data)


def _rb_open_mcap(path: Path) -> tuple[list[BagChannel], BagItems]:
    bag = bounded_mcap.BoundedMcap(path)
    texts: dict[int, str | None] = {}
    found = [
        _rb_mcap_found(channel, bag.schemas.get(channel.schema_id), bag.profile, texts)
        for _, channel in sorted(bag.channels.items())
    ]
    channels, positions, refused = _rb_channels(found)
    return channels, BagItems(_rb_mcap_items(bag, positions), refused)


# --- SQLite -----------------------------------------------------------------------------------


def _rb_short(value: object, most: int) -> str:
    """A name as stored, or "" (which no grammar takes) when it is not text within its bound."""
    return value if isinstance(value, str) and len(value) <= most else ""


def _rb_topics(conn: sqlite3.Connection) -> list[_RbFound]:
    found = []
    for ident, name, type_name, serialization in conn.execute(
        _RB_TOPICS, (import_types.MAX_CHANNELS + 1,)
    ):
        if not isinstance(ident, int):
            raise RosRefused("unreadable")
        raw_reason: RawReason | None = None if serialization == _RB_CDR else "undecodable"
        topic, kind = _rb_short(name, _RB_TOPIC_MAX), _rb_short(type_name, _RB_TYPE_MAX)
        found.append(_RbFound(ident, topic, kind, True, raw_reason=raw_reason))
    if len(found) > import_types.MAX_CHANNELS:
        raise RosRefused("limit_exceeded", "channels")
    return found


def _rb_stored_definitions(conn: sqlite3.Connection, wanted: set[str]) -> dict[str, str] | None:
    """The stored `ros2msg` texts of the types `wanted` (a text past the schema bound is cut
    just past it, so compiling it refuses), or None for a file that stores none."""
    (tables,) = conn.execute(_RB_HAS_TABLE, (_RB_DEFINITIONS_TABLE,)).fetchone()
    if tables == 0:
        return None
    texts: dict[str, str] = {}
    rows = 0
    for topic_type, encoding, text in conn.execute(
        _RB_DEFINITIONS, (import_types.MAX_SCHEMAS + 1,)
    ):
        rows += 1
        if topic_type in wanted and encoding == _RB_ROS2MSG and isinstance(text, str):
            texts.setdefault(topic_type, text[: import_types.MAX_SCHEMA_TEXT_BYTES + 1])
    if rows > import_types.MAX_SCHEMAS:
        raise RosRefused("limit_exceeded", "schemas")
    return texts


def _rb_with_definition(found: _RbFound, stored: Mapping[str, str] | None) -> _RbFound:
    if found.raw_reason is not None:
        return found
    text = stored.get(found.type) if stored is not None else _rb_builtin_text(found.type)
    if text is None:
        return dataclasses.replace(found, raw_reason="no_definition")
    return dataclasses.replace(found, definition=text)


def _rb_message_row(row: Sequence[object]) -> tuple[int, int, int, bytes]:
    ident, topic_id, stamp, data = row
    if (
        isinstance(ident, int)
        and isinstance(topic_id, int)
        and isinstance(stamp, int)
        and isinstance(data, bytes)
    ):
        return ident, topic_id, stamp, data
    raise RosRefused("unreadable")


def _rb_sqlite_items(conn: sqlite3.Connection, positions: Mapping[int, int]) -> Iterator[BagItem]:
    """Every message in `(timestamp, id)` order, a page at a time, each page starting just past
    the last row of the one before (keyset paging); the connection closes at the end."""
    try:
        after = _RB_FIRST_KEY
        while True:
            taken = 0
            page = import_types.SQLITE_PAGE_ROWS
            for row in conn.execute(_RB_MESSAGES, (*after, page)):
                ident, topic_id, stamp, data = _rb_message_row(row)
                taken, after = taken + 1, (stamp, ident)
                position = positions.get(topic_id)
                if position is not None:
                    yield BagItem(position, stamp, data)
            if taken < page:
                return
    finally:
        conn.close()


def _rb_open_sqlite(path: Path) -> tuple[list[BagChannel], BagItems]:
    conn = bounded_sqlite.open_bounded(path, _RB_SHAPES)
    try:
        found = _rb_topics(conn)
        stored = _rb_stored_definitions(conn, {one.type for one in found})
        channels, positions, refused = _rb_channels(
            [_rb_with_definition(one, stored) for one in found]
        )
    except BaseException:
        conn.close()
        raise
    return channels, BagItems(_rb_sqlite_items(conn, positions), refused)


# --- the entry point --------------------------------------------------------------------------


def _rb_magic(path: Path, format: BagFormat) -> None:  # noqa: A002 — the spec's name (1.9)
    want = _RB_MAGIC.get(format)
    with path.open("rb") as f:
        head = f.read(len(want)) if want is not None else b""
    if want is None or head != want:
        raise RosRefused("not_a_recording")


def open_bag(path: Path, format: BagFormat) -> tuple[list[BagChannel], BagItems]:  # noqa: A002
    """The channels of the bag at `path` (its magic must say `format`) and its items in time
    order (a `BagItems`, an iterator of `BagItem` that counts what it drops); else
    `RosRefused`. Only `path` is opened."""
    _rb_magic(path, format)
    try:
        channels, items = _rb_open_mcap(path) if format == "mcap" else _rb_open_sqlite(path)
    except (bounded_mcap.McapRefused, bounded_sqlite.SqliteRefused) as exc:
        raise RosRefused(exc.reason, exc.limit) from None
    except sqlite3.Error as exc:
        raise _rb_sqlite_refused(exc) from None
    logger.info(
        "recording bag opened: format=%s channels=%s names_refused=%s",
        format, len(channels), items.names_refused,
    )  # fmt: skip
    return channels, items
