"""The robot's one ROS module: the reader child's template and code, and its records (P10-04).

All the streamer's ROS knowledge lives here (6.D12): the constant shell template, the constant
reader code (rclpy imported only inside its main), the Image encodings, the CompressedImage
packer and the recorder's words; and the parent's side of the reader's records. A record is
`kind u8 ‖ length u32 ‖ body`: `T` topics, `F` a definition, `M` a raw message (`index u16 ‖
receive µs i64 ‖ bytes`), `I` a raw frame (`index ‖ µs ‖ width u32 ‖ height u32 ‖ code u8 ‖
rows`), `C` a compressed frame (`index ‖ µs ‖ format u8 ‖ bytes`); `index` is the subscription;
`D` what the reader itself dropped since its last `D` (`count u32`, at most once a second: a
message or a frame over its bound, or a malformed frame), added to `drops.reader`.
"""

from __future__ import annotations

import json
import re
import struct
import zlib
from typing import Any, Callable

from . import link, wire

RECORD_TOPICS, RECORD_DEFINITION, RECORD_MESSAGE = 0x54, 0x46, 0x4D
RECORD_IMAGE, RECORD_PACKED, RECORD_DROPPED = 0x49, 0x43, 0x44
READER_RECORD_MAX = 1024 * 1024  # one record of a non-image topic (= UNIT_MAX_BYTES)
IMAGE_RAW_MAX = 1280 * 720 * 4 + 4096  # one raw frame: P5's largest, 4 bytes a pixel, a header
READER_DROPS_MAX = 1_000_000  # one `D` record's count at most (the reader caps it too)
RECORD_BOUNDS = {
    RECORD_TOPICS: (2, READER_RECORD_MAX), RECORD_DEFINITION: (2, READER_RECORD_MAX),
    RECORD_MESSAGE: (10, READER_RECORD_MAX), RECORD_IMAGE: (19, IMAGE_RAW_MAX),
    RECORD_PACKED: (11, READER_RECORD_MAX), RECORD_DROPPED: (4, 4),
}  # fmt: skip
# the five raw encodings an encoder takes: (the reader's code, bytes a pixel)
IMAGE_ENCODINGS = {
    "rgb8": (1, 3), "bgr8": (2, 3), "mono8": (3, 1), "rgba8": (4, 4), "bgra8": (5, 4),
}  # fmt: skip
PACKED_FORMATS = {1: "jpeg", 2: "h264"}
OFFERED_MAX, TOPICS_LISTED_MAX = 512, 2048  # an `offered` line's lists; a `T` record's rows
TOPIC_MAX, TYPE_MAX, DEFINITION_MAX_BYTES = 256, 128, 64 * 1024
_RR_NAME = re.compile(r"/?[A-Za-z0-9_][A-Za-z0-9_./:@+-]*")
_RR_COMPANIONS = ("/compressed", "/theora")  # image transport's companions of a base topic
_RR_CODES = {code: (word, size) for word, (code, size) in IMAGE_ENCODINGS.items()}
_RR_IMAGE_HEAD = struct.Struct(">HqIIB")

VIDEO_SCHEMA_NAME = "sensor_msgs/msg/CompressedImage"
VIDEO_SCHEMA_TEXT = ("\n" + "=" * 80 + "\n").join((
    "std_msgs/Header header\nstring format\nuint8[] data",
    "MSG: std_msgs/Header\nbuiltin_interfaces/Time stamp\nstring frame_id",
    "MSG: builtin_interfaces/Time\nint32 sec\nuint32 nanosec\n",
))  # fmt: skip
SCHEMA_ENCODING, MESSAGE_ENCODING = "ros2msg", "cdr"

# `/bin/sh -c READER_TEMPLATE sh <distro> <domain|-> <rmw|-> <workspace|-> <run dir> READER_CODE`:
# each positional is checked again by a `case`, saved and cleared while ROS's scripts are
# sourced (a script cannot see or move them), and restored for the one `exec`.
READER_TEMPLATE = r"""case "$1" in humble|iron|jazzy|kilted|rolling) ;; *) exit 2 ;; esac
case "$2" in -|[0-9]|[1-9][0-9]|1[0-9][0-9]|2[0-2][0-9]|23[0-2]) ;; *) exit 2 ;; esac
case "$3" in
  -|rmw_fastrtps_cpp|rmw_cyclonedds_cpp|rmw_connextdds|rmw_zenoh_cpp) ;;
  *) exit 2 ;;
esac
case "$4" in -|/*) ;; *) exit 2 ;; esac
case "$5" in /*) ;; *) exit 2 ;; esac
[ "$2" = - ] || { ROS_DOMAIN_ID=$2; export ROS_DOMAIN_ID; }
[ "$3" = - ] || { RMW_IMPLEMENTATION=$3; export RMW_IMPLEMENTATION; }
ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST; export ROS_AUTOMATIC_DISCOVERY_RANGE
ROS_LOCALHOST_ONLY=1; export ROS_LOCALHOST_ONLY
ROS_LOG_DIR="$5/log"; export ROS_LOG_DIR
SOLUS_READER_DISTRO=$1; SOLUS_READER_WS=$4; SOLUS_READER_WS_USED=0
export SOLUS_READER_DISTRO SOLUS_READER_WS SOLUS_READER_WS_USED
[ -f "/opt/ros/$1/setup.sh" ] || exit 3
solus_rd_1=$1 solus_rd_2=$2 solus_rd_3=$3 solus_rd_4=$4 solus_rd_5=$5 solus_rd_6=$6
set --
. "/opt/ros/$solus_rd_1/setup.sh"
if [ "$solus_rd_4" != - ] && [ -f "$solus_rd_4/install/setup.sh" ]; then
  . "$solus_rd_4/install/setup.sh"
  SOLUS_READER_WS_USED=1
fi
set -- "$solus_rd_1" "$solus_rd_2" "$solus_rd_3" "$solus_rd_4" "$solus_rd_5" "$solus_rd_6"
exec /usr/bin/python3 -I -B -c "$6" "$PYTHONPATH"
"""

# `$6`: Python 3.8 in the distro's own Python. JSON lines on stdin (`topics`, `defs`,
# `subscribe`, `stop`); the records above on stdout.
READER_CODE = r'''import json, os, select, struct, sys, time

TOPICS, DEFINITION, MESSAGE, IMAGE, PACKED, DROPPED = 0x54, 0x46, 0x4D, 0x49, 0x43, 0x44
RECORD_MAX, IMAGE_MAX, LINE_MAX, DEFINITION_MAX = 1048576, 3690496, 1048576, 65536
DROPS_MAX = 1000000  # one D record's count at most
_RR_DROPS = [0, 0.0]  # what was dropped since the last D record, and when that record went
RAW_TYPE, PACKED_TYPE = "sensor_msgs/msg/Image", "sensor_msgs/msg/CompressedImage"
ENCODINGS = {"rgb8": (1, 3), "bgr8": (2, 3), "mono8": (3, 1), "rgba8": (4, 4), "bgra8": (5, 4)}
FORMATS = (("jpeg", 1), ("jpg", 1), ("h264", 2))


def _rr_paths(pythonpath, distro, workspace):
    """The PYTHONPATH entries under /opt/ros/<distro>/ or <workspace>/install/, normalised."""
    roots = ["/opt/ros/" + distro + "/"]
    roots += [] if workspace == "-" else [os.path.normpath(workspace) + "/install/"]
    kept = []
    for entry in pythonpath.split(":"):
        path = os.path.normpath(entry) if entry.startswith("/") else ""
        if path and path not in kept and any((path + "/").startswith(r) for r in roots):
            kept.append(path)
    return kept


def _rr_put(kind, body):
    sys.stdout.buffer.write(struct.pack(">BI", kind, len(body)) + body)
    sys.stdout.buffer.flush()


def _rr_drop():
    _RR_DROPS[0] += 1


def _rr_flush_drops(now):
    """At most one D record a second, and only when something was dropped."""
    if _RR_DROPS[0] and now >= _RR_DROPS[1] + 1.0:
        _rr_put(DROPPED, struct.pack(">I", min(_RR_DROPS[0], DROPS_MAX)))
        _RR_DROPS[0], _RR_DROPS[1] = 0, now


def _rr_definition(name):
    try:
        from rosbag2_py import LocalMessageDefinitionSource
        found = LocalMessageDefinitionSource().get_full_text(name)
        text = found.encoded_message_definition
        if found.encoding == "ros2msg" and len(text.encode("utf-8")) <= DEFINITION_MAX:
            return text
    except Exception:
        return None
    return None


def _rr_raw_frame(index, msg):
    known = ENCODINGS.get(msg.encoding)
    width, height, step, data = int(msg.width), int(msg.height), int(msg.step), bytes(msg.data)
    row = width * known[1] if known else 0
    if not row or height < 1 or step < row or len(data) < step * (height - 1) + row:
        return _rr_drop()
    if 19 + row * height > IMAGE_MAX:
        return _rr_drop()
    rows = [data[r * step : r * step + row] for r in range(height)] if step != row else [data]
    pixels = b"".join(rows)[: row * height]
    _rr_put(IMAGE, struct.pack(">HqIIB", index, time.time_ns() // 1000, width, height,
                               known[0]) + pixels)


def _rr_packed_frame(index, msg):
    word, data = str(msg.format).lower(), bytes(msg.data)
    code = next((c for w, c in FORMATS if w in word), 0)
    if not code or 11 + len(data) > RECORD_MAX:
        return _rr_drop()
    _rr_put(PACKED, struct.pack(">HqB", index, time.time_ns() // 1000, code) + data)


def _rr_image_topic(graph, base):
    if RAW_TYPE in graph.get(base, ()):
        return base, RAW_TYPE
    for topic in (base, base + "/compressed"):
        if PACKED_TYPE in graph.get(topic, ()):
            return topic, PACKED_TYPE
    return None


class _RrReader(object):
    STABLE_S = 5.0  # every publisher offers reliable this long before a read turns reliable

    def __init__(self, node, qos, get_message, reliable=None):
        self.node, self.qos, self.get_message = node, qos, get_message
        self.reliable = reliable
        self.reads, self.pending = [], []

    def offers(self, topic):
        """The publishers' reliabilities; None when the graph cannot be read."""
        try:
            return [i.qos_profile.reliability
                    for i in self.node.get_publishers_info_by_topic(topic)]
        except Exception:
            return None

    def all_reliable(self, offers):
        want = getattr(self.reliable, "reliability", None)
        return want is not None and bool(offers) and all(r == want for r in offers)

    def qos_of(self, topic):
        """Reliable when every publisher offers it: a best-effort reader loses a large message
        whole when one of its fragments is lost. Best effort otherwise (it matches any)."""
        return self.reliable if self.all_reliable(self.offers(topic)) else self.qos

    def _read(self, topic, cls, got, kw):
        read = {"topic": topic, "cls": cls, "got": got, "kw": kw, "since": None}
        self._make(read, self.qos_of(topic))
        self.reads.append(read)

    def _make(self, read, qos):
        read["qos"] = qos
        read["sub"] = self.node.create_subscription(read["cls"], read["topic"], read["got"],
                                                    qos, **read["kw"])

    def _move(self, read, qos):
        self.node.destroy_subscription(read["sub"])
        read["since"] = None
        self._make(read, qos)

    def requalify(self, now):
        """A reliable read never hears a best-effort publisher: it turns best effort the moment
        one is offered; a best-effort read turns reliable only after `STABLE_S` of reliable."""
        for read in self.reads if self.reliable is not None else ():
            offers = self.offers(read["topic"])
            sure = self.all_reliable(offers)
            if read["qos"] is self.reliable:
                if offers and not sure:
                    self._move(read, self.qos)
            elif not sure:
                read["since"] = None
            elif read["since"] is None:
                read["since"] = now
            elif now - read["since"] >= self.STABLE_S:
                self._move(read, self.reliable)

    def topics(self, spin):
        end = time.monotonic() + 1.0  # a second of discovery
        while time.monotonic() < end:
            spin(0.05)
        rows = [[name, list(types)[:8], self.node.count_publishers(name)]
                for name, types in self.node.get_topic_names_and_types()[:2048]]
        used = os.environ.get("SOLUS_READER_WS_USED") == "1"
        while len(json.dumps(rows)) > RECORD_MAX - 32:
            rows = rows[: len(rows) // 2]
        _rr_put(TOPICS, json.dumps({"topics": rows, "ws": used}).encode("ascii"))

    def defs(self, names):
        for name in names[:64]:
            text = _rr_definition(name) if isinstance(name, str) else None
            _rr_put(DEFINITION, json.dumps({"type": name, "text": text}).encode("ascii"))

    def subscribe(self, items):
        for item in items[:40]:
            try:
                if item.get("image"):
                    self.pending.append(item)
                else:
                    self._raw(int(item["i"]), item["topic"], item["type"])
            except Exception:
                continue
        self.resolve()

    def _raw(self, index, topic, name):
        def got(data):
            if len(data) + 10 > RECORD_MAX:
                return _rr_drop()
            _rr_put(MESSAGE, struct.pack(">Hq", index, time.time_ns() // 1000) + bytes(data))
        self._read(topic, self.get_message(name), got, {"raw": True})

    def resolve(self):
        graph = dict(self.node.get_topic_names_and_types()) if self.pending else {}
        left = []
        for item in self.pending:
            found = _rr_image_topic(graph, item["topic"])
            try:
                if found is None:
                    left.append(item)
                else:
                    self._image(int(item["i"]), found[0], found[1])
            except Exception:
                continue
        self.pending = left

    def _image(self, index, topic, name):
        frame = _rr_raw_frame if name == RAW_TYPE else _rr_packed_frame
        self._read(topic, self.get_message(name), lambda msg: frame(index, msg), {})


def _rr_do(reader, spin, line):
    req = json.loads(line.decode("ascii"))
    op = req.get("op") if isinstance(req, dict) else None
    if op == "topics":
        reader.topics(spin)
    elif op == "defs":
        reader.defs(list(req.get("types") or []))
    elif op == "subscribe":
        reader.subscribe(list(req.get("topics") or []))
    return op != "stop"


def _rr_loop(reader, spin):
    buf, resolve_at = b"", 0.0
    while True:
        spin(0.02)
        _rr_flush_drops(time.monotonic())
        if time.monotonic() >= resolve_at:
            reader.resolve()
            reader.requalify(time.monotonic())
            resolve_at = time.monotonic() + 0.5
        if not select.select([0], [], [], 0)[0]:
            continue
        chunk = os.read(0, 65536)
        if not chunk or len(buf) + len(chunk) > LINE_MAX:
            return
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            try:
                if not _rr_do(reader, spin, line):
                    return
            except BrokenPipeError:
                raise
            except Exception:
                continue


def _rr_main():
    env = os.environ
    distro, workspace = env.get("SOLUS_READER_DISTRO", ""), env.get("SOLUS_READER_WS", "-")
    sys.path[:0] = _rr_paths(sys.argv[1] if len(sys.argv) > 1 else "", distro, workspace)
    import rclpy
    from rclpy.qos import DurabilityPolicy, HistoryPolicy, QoSProfile, ReliabilityPolicy
    from rosidl_runtime_py.utilities import get_message
    rclpy.init(args=["--ros-args", "--disable-rosout-logs", "--disable-stdout-logs"])
    node = rclpy.create_node("_solus_bench_" + os.urandom(4).hex())
    qos = QoSProfile(history=HistoryPolicy.KEEP_LAST, depth=5,
                     reliability=ReliabilityPolicy.BEST_EFFORT,
                     durability=DurabilityPolicy.VOLATILE)
    reliable = QoSProfile(history=HistoryPolicy.KEEP_LAST, depth=5,
                          reliability=ReliabilityPolicy.RELIABLE,
                          durability=DurabilityPolicy.VOLATILE)
    reader = _RrReader(node, qos, get_message, reliable)
    try:
        _rr_loop(reader, lambda s: rclpy.spin_once(node, timeout_sec=s))
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    _rr_main()
'''


def _rr_align(out: bytearray, size: int) -> None:
    out.extend(b"\x00" * (-len(out) % size))


def _rr_string(out: bytearray, text: bytes) -> None:
    _rr_align(out, 4)
    out.extend(struct.pack("<I", len(text) + 1) + text + b"\x00")


def pack_compressed_image(stamp_us: int, fmt: str, data: bytes, frame_id: str = "") -> bytes:
    """One `sensor_msgs/msg/CompressedImage` as little-endian CDR (the recorder's video)."""
    sec, micros = divmod(stamp_us, 1_000_000)
    out = bytearray(struct.pack("<iI", sec, micros * 1000))
    _rr_string(out, frame_id.encode("utf-8"))
    _rr_string(out, fmt.encode("ascii"))
    _rr_align(out, 4)
    out.extend(struct.pack("<I", len(data)) + data)
    return b"\x00\x01\x00\x00" + bytes(out)


# --- the parent's side of the reader's records ----------------------------------------------


def _rr_json(body: bytes) -> Any:
    try:
        return json.loads(body.decode("ascii"))
    except (ValueError, RecursionError):
        return None


def _rr_row(row: Any) -> tuple[str, list[str], int] | None:
    fits = type(row) is list and len(row) == 3 and type(row[0]) is str
    fits = fits and type(row[1]) is list and type(row[2]) is int and row[2] >= 0
    return (row[0], row[1], row[2]) if fits and all(type(t) is str for t in row[1]) else None


def _rr_fold(name: str, graph: dict[str, list[str]]) -> str | None:
    """A companion of a listed base topic is not listed; a lone `/compressed` is its base."""
    for suffix in _RR_COMPANIONS:
        if name.endswith(suffix) and len(name) > len(suffix):
            base = name[: -len(suffix)]
            return None if base in graph or suffix == "/theora" else base
    return name


def _rr_offer(rows: list[tuple[str, list[str], int]], used: bool) -> dict[str, Any]:
    names = {n: (types, pubs) for n, types, pubs in rows if len(n) <= TOPIC_MAX}
    graph = {n: types for n, (types, _) in names.items() if _RR_NAME.fullmatch(n)}
    topics: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    for name in sorted(graph):
        shown, types = _rr_fold(name, graph), sorted(set(graph[name]))
        if shown is not None and len(types) > 1:
            refused.append({"topic": shown, "reason": "two_types"})
        elif shown is not None and types and len(types[0]) <= TYPE_MAX:
            if _RR_NAME.fullmatch(types[0]):
                topics.append({"topic": shown, "type": types[0], "pubs": names[name][1]})
    lists = {"topics": topics[:OFFERED_MAX], "refused": refused[:OFFERED_MAX]}
    return {"op": "offered", **lists, "workspace_used": used}


def offered_of(body: bytes) -> dict[str, Any] | None:
    """The `offered` line of a `T` record; None when the record is malformed."""
    data = _rr_json(body)
    if type(data) is not dict or set(data) != {"topics", "ws"} or type(data["ws"]) is not bool:
        return None
    rows = data["topics"] if type(data["topics"]) is list else [None]
    parsed = [_rr_row(row) for row in rows[: TOPICS_LISTED_MAX + 1]]
    kept = [row for row in parsed if row is not None]
    fits = len(kept) == len(parsed) <= TOPICS_LISTED_MAX
    return _rr_offer(kept, data["ws"]) if fits else None


def definition_of(body: bytes, asked: set[str]) -> tuple[str, str | None] | None:
    """`(type, text or None)` of an `F` record for a type that was asked; None when malformed."""
    data = _rr_json(body)
    if type(data) is not dict or set(data) != {"type", "text"}:
        return None
    name, text = data["type"], data["text"]
    if type(name) is not str or name not in asked or not (text is None or type(text) is str):
        return None
    if text is not None and len(text.encode("utf-8", "replace")) > DEFINITION_MAX_BYTES:
        return None
    return name, text


#: (receive µs, encoding or format word, bytes, a raw frame's (width, height) or None)
ImageSink = Callable[[int, str, bytes, "tuple[int, int] | None"], None]
MessageTap = Callable[[str, str, int, bytes], None]  # (topic, type, receive µs, raw message)


class _RrSub:
    """One subscription of a link: its channel, what it carries, its decimation and sequence."""

    def __init__(self, item: dict[str, Any], kind: str, clock: Callable[[], float]) -> None:
        self.c, self.topic, self.kind, self.type = item["c"], item["topic"], kind, item.get("type")
        self.period, self.next, self.seq = 1.0 / item.get("rate_hz", 1), 0.0, 0
        units, size = item.get("units_per_s"), item.get("bytes_per_s")  # `open`'s budget (17.7)
        self.budget = link.AgreedBucket(units, size, clock) if units and size else None


class ReaderRoute:
    """One link's reader records: numbers decimated, lidar compressed, images to their sinks.

    A record for no subscription, of the wrong kind for its subscription or with a bad frame is
    malformed (`on_record` answers False; the parent ends the reader). The taps (the robot's
    recorder) see every raw message before decimation; images never reach them.
    """

    def __init__(
        self, want: list[dict[str, Any]], images: list[dict[str, Any]], link: Any,
        sinks: dict[int, ImageSink], taps: list[MessageTap], clock: Callable[[], float],
    ) -> None:  # fmt: skip
        self.link, self.sinks, self.taps, self.clock = link, sinks, taps, clock
        subs = [(w, w["kind"]) for w in want] + [(i, "image") for i in images]
        self.subs = [_RrSub(item, kind, clock) for item, kind in subs]

    def subscriptions(self) -> list[dict[str, Any]]:
        """The `subscribe` line's topics: topic names travel only on the reader's stdin."""
        return [
            {"i": i, "topic": s.topic, "type": s.type, "image": s.kind == "image"}
            for i, s in enumerate(self.subs)
        ]

    def on_record(self, kind: int, body: bytes) -> bool:
        if kind in (RECORD_TOPICS, RECORD_DEFINITION):
            return True  # an answer that came after its wait: nothing to do
        if kind == RECORD_DROPPED:  # what the reader itself dropped (oversize, malformed)
            count = struct.unpack(">I", body)[0] if len(body) == 4 else READER_DROPS_MAX + 1
            self.link.drops["reader"] += count if count <= READER_DROPS_MAX else 0
            return count <= READER_DROPS_MAX
        bounds = RECORD_BOUNDS.get(kind)
        if bounds is None or len(body) < bounds[0]:
            return False
        index = struct.unpack_from(">H", body)[0]
        sub = self.subs[index] if index < len(self.subs) else None
        if sub is None or (kind == RECORD_MESSAGE) == (sub.kind == "image"):
            return False
        if kind == RECORD_MESSAGE:
            return self._message(sub, body)
        return self._image(sub, body) if kind == RECORD_IMAGE else self._packed(sub, body)

    def _message(self, sub: _RrSub, body: bytes) -> bool:
        recv_us, raw = struct.unpack_from(">q", body, 2)[0], body[10:]
        for tap in self.taps:
            tap(sub.topic, sub.type or "", recv_us, raw)
        now = self.clock()
        if now < sub.next:
            return True
        sub.next = sub.next + sub.period if now < sub.next + sub.period else now + sub.period
        packed = sub.kind in ("scan", "points")
        unit = zlib.compress(raw, 1) if packed else raw
        if len(unit) > wire.UNIT_MAX_BYTES:
            self.link.drops["reader"] += 1
        elif sub.budget is not None and not sub.budget.take(len(unit)):
            self.link.drops["budget"] += 1  # past the agreed units or bytes a second
        else:
            self.link.send_unit(sub.c, sub.seq, recv_us, unit, wire.FLAG_ZLIB if packed else 0)
            sub.seq += 1
        return True

    def _deliver(
        self, sub: _RrSub, recv_us: int, word: str, data: bytes, size: tuple[int, int] | None
    ) -> bool:
        """To the channel's encoder; a raw frame with its own size, whatever size was asked
        (the encoder starts at it, P10 live proof defect 1)."""
        sink = self.sinks.get(sub.c)
        if sink is None:
            self.link.drops["reader"] += 1
        else:
            sink(recv_us, word, data, size)
        return True

    def _image(self, sub: _RrSub, body: bytes) -> bool:
        _index, recv_us, width, height, code = _RR_IMAGE_HEAD.unpack_from(body)
        known, pixels = _RR_CODES.get(code), body[_RR_IMAGE_HEAD.size :]
        if known is None or len(pixels) != width * height * known[1]:
            return False
        return self._deliver(sub, recv_us, known[0], pixels, (width, height))

    def _packed(self, sub: _RrSub, body: bytes) -> bool:
        word = PACKED_FORMATS.get(body[10])
        recv_us = struct.unpack_from(">q", body, 2)[0]
        return word is not None and self._deliver(sub, recv_us, word, body[11:], None)
