"""The robot's one ROS module: the reader's template and code, its tables, its packer (P10-04).

`READER_TEMPLATE` and `READER_CODE` are golden text (their digests are in
`fixtures/stream/reader_argv.json`). The reader code is executed here only as a namespace (its
`_rr_main` never runs: no ROS); its path rule, its definition source and its frame packers are
called directly. The CompressedImage packer is read back by P6's own decoder. The parent's side
of the records (the offer, the definitions, the route) is tested with fakes. One opt-in test
(`SOLUS_LIVE_ROS=jazzy`) runs the real reader against a real publisher on domain 231.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import signal
import struct
import subprocess
import sys
import time
import types
import zlib
from pathlib import Path
from typing import Any

import pytest
from lb_stream_children_test import FIXTURE, RUN_HEX, _ChLink
from lb_stream_law_test import _law_violations
from livebench.stream.robot import children, ros_reader
from solus_api.livebench.recordings.ros2.ros2_decode import compile_definitions, decode_message
from solus_api.livebench.robot_link.link_keys import LinkDirection, derive_link_keys
from solus_api.livebench.robot_link.link_offer import OfferPlan, OfferTopic, choose_channels
from solus_api.livebench.robot_link.link_receive import LinkReceiver, ReceiveChannel
from solus_api.livebench.robot_link.link_wire import (
    DatagramSender,
    DatagramType,
    InnerHeader,
    fragment_unit,
)

_RRT_LINK = bytes.fromhex("0011223344556677")

ROBOT_DIR = Path(ros_reader.__file__).resolve().parent
MIDDLEWARE = frozenset({"rclpy", "rosidl_runtime_py", "rosbag2_py"})


def _rrt_ns() -> dict[str, Any]:
    """The reader code's names, as a module that is not `__main__` (its main never runs)."""
    ns: dict[str, Any] = {"__name__": "lb_reader_probe"}
    exec(compile(ros_reader.READER_CODE, "<reader>", "exec"), ns)  # noqa: S102 - test only
    return ns


class _RrtClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


# --- the constants --------------------------------------------------------------------------


def test_the_template_and_the_code_are_constants_with_their_golden_digests() -> None:
    tree = ast.parse((ROBOT_DIR / "ros_reader.py").read_text())
    values = {
        t.id: node.value for node in tree.body if isinstance(node, ast.Assign)
        for t in node.targets if isinstance(t, ast.Name)
    }  # fmt: skip
    for name in ("READER_TEMPLATE", "READER_CODE"):
        value = values[name]
        assert isinstance(value, ast.Constant) and isinstance(value.value, str), name
    golden = json.loads(FIXTURE.read_text())
    template = hashlib.sha256(ros_reader.READER_TEMPLATE.encode()).hexdigest()
    assert template == golden["template_sha256"]
    assert hashlib.sha256(ros_reader.READER_CODE.encode()).hexdigest() == golden["code_sha256"]


def test_the_reader_code_is_python_38_and_imports_the_middleware_only_inside_main() -> None:
    tree = ast.parse(ros_reader.READER_CODE, feature_version=(3, 8))
    parents = {id(c): p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}

    def owner(node: ast.AST) -> str:
        while id(node) in parents:
            node = parents[id(node)]
            if isinstance(node, ast.FunctionDef):
                return node.name
        return ""

    seen = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Import | ast.ImportFrom):
            continue
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module]
        for top in {str(n).split(".")[0] for n in names}:
            seen.add(top)
            if top == "rclpy":
                assert owner(node) == "_rr_main"
            elif top in MIDDLEWARE:
                assert owner(node) != ""
            else:
                assert top in sys.stdlib_module_names, top
    assert "rclpy" in seen


def test_the_reader_keeps_only_the_distros_and_the_workspaces_python_paths() -> None:
    keep = _rrt_ns()["_rr_paths"]
    pythonpath = ":".join([
        "/opt/ros/jazzy/lib/python3.12/site-packages", "/home/u/ws/install/pkg/lib/python3",
        "/usr/lib/python3/dist-packages", "/opt/ros/humble/lib/python3.10/site-packages",
        "/opt/ros/jazzy/../../tmp/evil", "relative/path", "", "/home/u/ws/src/pkg",
        "/home/u/wsx/install/pkg", "/opt/ros/jazzyx/lib", "/home/u/.local/lib/python3.12",
        "/opt/ros/jazzy/lib/python3.12/site-packages",
    ])  # fmt: skip
    assert keep(pythonpath, "jazzy", "/home/u/ws") == [
        "/opt/ros/jazzy/lib/python3.12/site-packages", "/home/u/ws/install/pkg/lib/python3",
    ]  # fmt: skip
    assert keep(pythonpath, "jazzy", "-") == ["/opt/ros/jazzy/lib/python3.12/site-packages"]


def _rrt_fake_source(encoding: str, text: str) -> types.SimpleNamespace:
    found = types.SimpleNamespace(encoding=encoding, encoded_message_definition=text)

    class _Source:
        def get_full_text(self, _name: str) -> types.SimpleNamespace:
            return found

    return types.SimpleNamespace(LocalMessageDefinitionSource=_Source)


def test_definitions_come_from_the_local_source_when_it_imports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    definition = _rrt_ns()["_rr_definition"]
    monkeypatch.setitem(sys.modules, "rosbag2_py", _rrt_fake_source("ros2msg", "int32 a\n"))
    assert definition("pkg/msg/A") == "int32 a\n"
    big = "#" * (64 * 1024 + 1)
    monkeypatch.setitem(sys.modules, "rosbag2_py", _rrt_fake_source("ros2msg", big))
    assert definition("pkg/msg/A") is None
    monkeypatch.setitem(sys.modules, "rosbag2_py", _rrt_fake_source("ros2idl", "struct A {};"))
    assert definition("pkg/msg/A") is None
    monkeypatch.setitem(sys.modules, "rosbag2_py", None)  # absent (before Iron): null
    assert definition("pkg/msg/A") is None


def test_the_image_table_holds_exactly_five_encodings_and_the_code_agrees() -> None:
    assert set(ros_reader.IMAGE_ENCODINGS) == {"rgb8", "bgr8", "mono8", "rgba8", "bgra8"}
    ns = _rrt_ns()
    assert ns["ENCODINGS"] == ros_reader.IMAGE_ENCODINGS
    assert ns["RECORD_MAX"] == ros_reader.READER_RECORD_MAX
    assert ns["IMAGE_MAX"] == ros_reader.IMAGE_RAW_MAX
    kinds = (ns["TOPICS"], ns["DEFINITION"], ns["MESSAGE"], ns["IMAGE"], ns["PACKED"])
    assert kinds == (
        ros_reader.RECORD_TOPICS, ros_reader.RECORD_DEFINITION, ros_reader.RECORD_MESSAGE,
        ros_reader.RECORD_IMAGE, ros_reader.RECORD_PACKED,
    )  # fmt: skip
    assert {code for _, code in ns["FORMATS"]} == set(ros_reader.PACKED_FORMATS)


def test_the_compressed_image_packer_is_read_back_by_p6s_decoder() -> None:
    plan = compile_definitions(ros_reader.VIDEO_SCHEMA_NAME, ros_reader.VIDEO_SCHEMA_TEXT)
    for fmt, data in (("h264", b"\x00\x00\x00\x01\x09\xf0" * 7), ("jpeg", b""), ("h264", b"x")):
        packed = ros_reader.pack_compressed_image(1_700_000_123_456_789, fmt, data, "cam")
        message = decode_message(plan, packed)
        assert message["format"] == fmt and bytes(message["data"]) == data
        assert message["header"]["stamp"] == {"sec": 1_700_000_123, "nanosec": 456_789_000}
        assert message["header"]["frame_id"] == "cam"


def test_the_recorders_words_are_exported() -> None:
    assert ros_reader.VIDEO_SCHEMA_NAME == "sensor_msgs/msg/CompressedImage"
    assert ros_reader.SCHEMA_ENCODING == "ros2msg"
    assert ros_reader.MESSAGE_ENCODING == "cdr"
    assert "MSG: std_msgs/Header" in ros_reader.VIDEO_SCHEMA_TEXT


# --- the reader code's frames ---------------------------------------------------------------


def _rrt_put_spy(ns: dict[str, Any]) -> list[tuple[int, bytes]]:
    put: list[tuple[int, bytes]] = []
    ns["_rr_put"] = lambda kind, body: put.append((kind, body))
    return put


def test_a_raw_frame_is_packed_without_its_row_padding() -> None:
    ns = _rrt_ns()
    put = _rrt_put_spy(ns)
    rows = bytes(range(6)) + b"\xee\xee" + bytes(range(6, 12)) + b"\xee\xee"
    msg = types.SimpleNamespace(encoding="rgb8", width=2, height=2, step=8, data=rows)
    ns["_rr_raw_frame"](4, msg)
    ((kind, body),) = put
    index, _us, width, height, code = struct.unpack_from(">HqIIB", body)
    assert (kind, index, width, height, code) == (ros_reader.RECORD_IMAGE, 4, 2, 2, 1)
    assert body[19:] == bytes(range(12))
    ns["_rr_raw_frame"](4, types.SimpleNamespace(**{**vars(msg), "encoding": "yuv422"}))
    ns["_rr_raw_frame"](4, types.SimpleNamespace(**{**vars(msg), "step": 4}))
    assert len(put) == 1  # an unknown encoding or a short step is not sent


def test_a_packed_frame_names_jpeg_or_h264_and_nothing_else() -> None:
    ns = _rrt_ns()
    put = _rrt_put_spy(ns)
    for fmt in ("rgb8; jpeg compressed bgr8", "h264", "png"):
        ns["_rr_packed_frame"](2, types.SimpleNamespace(format=fmt, data=b"\xff\xd8"))
    assert [body[10] for _, body in put] == [1, 2]


class _RrtNode:
    """The middleware node as `_RrReader._raw` uses it: the subscription's callback is kept."""

    def __init__(self) -> None:
        self.callbacks: list[Any] = []

    def create_subscription(self, _cls: Any, _topic: str, got: Any, _qos: Any, **_kw: Any) -> int:
        self.callbacks.append(got)
        return len(self.callbacks)


def test_the_reader_counts_what_it_drops_and_puts_nothing_for_it() -> None:
    ns = _rrt_ns()
    put = _rrt_put_spy(ns)
    node = _RrtNode()
    reader = ns["_RrReader"](node, None, lambda _name: object)
    reader._raw(0, "/big", "pkg/msg/Big")
    node.callbacks[0](bytes(ns["RECORD_MAX"]))  # a message over the record bound
    huge = types.SimpleNamespace(encoding="rgba8", width=1300, height=720, step=5200,
                                 data=bytes(5200 * 720))  # fmt: skip
    ns["_rr_raw_frame"](1, huge)  # a raw frame over IMAGE_MAX
    ns["_rr_packed_frame"](2, types.SimpleNamespace(format="jpeg", data=bytes(ns["RECORD_MAX"])))
    ns["_rr_raw_frame"](1, types.SimpleNamespace(encoding="rgb8", width=2, height=2, step=1,
                                                 data=b""))  # fmt: skip # a malformed frame
    assert put == [] and ns["_RR_DROPS"][0] == 4


def test_the_reader_reports_its_drops_at_most_once_a_second() -> None:
    ns = _rrt_ns()
    put = _rrt_put_spy(ns)
    ns["_rr_flush_drops"](10.0)
    assert put == []  # nothing dropped: no record
    ns["_RR_DROPS"][0] = 3
    ns["_rr_flush_drops"](10.0)
    ns["_RR_DROPS"][0] += 2
    ns["_rr_flush_drops"](10.5)  # within the second: held
    ns["_rr_flush_drops"](11.0)
    assert put == [(ros_reader.RECORD_DROPPED, struct.pack(">I", n)) for n in (3, 2)]
    assert ns["_RR_DROPS"][0] == 0


def test_the_parent_adds_the_readers_drop_count_to_drops_reader() -> None:
    link = _ChLink()
    route = _rrt_route(_RrtClock(), link)
    assert ros_reader.RECORD_BOUNDS[ros_reader.RECORD_DROPPED] == (4, 4)
    assert route.on_record(ros_reader.RECORD_DROPPED, struct.pack(">I", 3))
    assert route.on_record(ros_reader.RECORD_DROPPED, struct.pack(">I", 0))
    assert link.drops["reader"] == 3
    absurd = struct.pack(">I", ros_reader.READER_DROPS_MAX + 1)
    assert not route.on_record(ros_reader.RECORD_DROPPED, absurd)  # malformed: the reader ends
    assert link.drops["reader"] == 3


def test_an_image_topic_resolves_to_its_raw_topic_or_its_compressed_companion() -> None:
    resolve = _rrt_ns()["_rr_image_topic"]
    raw, packed = "sensor_msgs/msg/Image", "sensor_msgs/msg/CompressedImage"
    assert resolve({"/cam": [raw], "/cam/compressed": [packed]}, "/cam") == ("/cam", raw)
    assert resolve({"/cam/compressed": [packed]}, "/cam") == ("/cam/compressed", packed)
    assert resolve({"/cam": ["pkg/msg/Other"]}, "/cam") is None


# --- the parent's side of the records -------------------------------------------------------


def _rrt_topics(rows: list[Any], ws: bool = False) -> bytes:
    return json.dumps({"topics": rows, "ws": ws}).encode()


def test_the_offer_folds_companions_refuses_two_types_and_skips_bad_names() -> None:
    offered = ros_reader.offered_of(_rrt_topics([
        ["/cam/image", ["sensor_msgs/msg/Image"], 1],
        ["/cam/image/compressed", ["sensor_msgs/msg/CompressedImage"], 1],
        ["/cam/image/theora", ["theora_image_transport/msg/Packet"], 1],
        ["/front/compressed", ["sensor_msgs/msg/CompressedImage"], 2],
        ["/joint_states", ["sensor_msgs/msg/JointState"], 3],
        ["/both", ["pkg/msg/A", "pkg/msg/B"], 1],
        ["/bad name", ["pkg/msg/A"], 1], ["/x" + "y" * 300, ["pkg/msg/A"], 1],
    ], ws=True))  # fmt: skip
    assert offered == {
        "op": "offered",
        "topics": [
            {"topic": "/cam/image", "type": "sensor_msgs/msg/Image", "pubs": 1},
            {"topic": "/front", "type": "sensor_msgs/msg/CompressedImage", "pubs": 2},
            {"topic": "/joint_states", "type": "sensor_msgs/msg/JointState", "pubs": 3},
        ],
        "refused": [{"topic": "/both", "reason": "two_types"}],
        "workspace_used": True,
    }


def test_the_offer_is_bounded_and_a_malformed_list_is_none() -> None:
    many = [[f"/t{i:04d}", ["pkg/msg/A"], 1] for i in range(700)]
    offered = ros_reader.offered_of(_rrt_topics(many))
    assert offered is not None and len(offered["topics"]) == 512
    for body in (b"[]", b"{", _rrt_topics([["/a", "pkg/msg/A", 1]]), b'{"topics": 3, "ws": 1}'):
        assert ros_reader.offered_of(body) is None


def test_a_definition_record_is_checked_against_what_was_asked() -> None:
    asked = {"pkg/msg/A"}
    good = json.dumps({"type": "pkg/msg/A", "text": "int32 a\n"}).encode()
    assert ros_reader.definition_of(good, asked) == ("pkg/msg/A", "int32 a\n")
    null = json.dumps({"type": "pkg/msg/A", "text": None}).encode()
    assert ros_reader.definition_of(null, asked) == ("pkg/msg/A", None)
    for body in (
        json.dumps({"type": "pkg/msg/B", "text": None}).encode(),
        json.dumps({"type": "pkg/msg/A", "text": "#" * (64 * 1024 + 1)}).encode(),
        b"[1]",
    ):
        assert ros_reader.definition_of(body, asked) is None


def _rrt_route(clock: _RrtClock, link: _ChLink) -> ros_reader.ReaderRoute:
    want = [
        {"c": 1, "topic": "/num", "type": "pkg/msg/N", "kind": "numbers", "rate_hz": 10},
        {"c": 2, "topic": "/scan", "type": "pkg/msg/S", "kind": "scan", "rate_hz": 10},
    ]
    return ros_reader.ReaderRoute(want, [], link, {}, [], clock)


def test_a_numbers_topic_is_decimated_to_its_agreed_rate_and_the_taps_see_everything() -> None:
    clock, link = _RrtClock(), _ChLink()
    route = _rrt_route(clock, link)
    tapped: list[Any] = []
    route.taps.append(lambda *a: tapped.append(a))
    for i in range(1100):  # 1 kHz for 1.1 s
        clock.now = 100.0 + i * 0.001
        assert route.on_record(ros_reader.RECORD_MESSAGE, struct.pack(">Hq", 0, i) + b"n")
    sent = [u for u in link.units if u[0] == 1]
    assert 11 <= len(sent) <= 12
    assert [u[1] for u in sent] == list(range(len(sent)))  # channel_seq from 0
    assert sent[0][2] == 0  # producer_us is the reader's receive time
    assert len(tapped) == 1100 and tapped[0][:2] == ("/num", "pkg/msg/N")


def test_a_scan_is_sent_compressed_with_its_flag() -> None:
    clock, link = _RrtClock(), _ChLink()
    route = _rrt_route(clock, link)
    raw = bytes(4000)
    assert route.on_record(ros_reader.RECORD_MESSAGE, struct.pack(">Hq", 1, 7) + raw)
    ((channel, _seq, _us, unit, flags),) = link.units
    assert channel == 2 and flags == 2 and zlib.decompress(unit) == raw


class _RrtTimedLink(_ChLink):
    """`_ChLink` that also keeps when each unit was sent (the fake clock's time)."""

    def __init__(self, clock: _RrtClock) -> None:
        super().__init__()
        self.clock = clock
        self.at: list[float] = []

    def send_unit(
        self, channel: int, seq: int, producer_us: int, unit: bytes, flags: int = 0
    ) -> bool:
        self.at.append(self.clock.now)
        return super().send_unit(channel, seq, producer_us, unit, flags)


def _rrt_unmapped_topic() -> tuple[dict[str, Any], dict[int, ReceiveChannel]]:
    """An unmapped numbers topic's `open` item and its receive channel, as the laptop makes them."""
    topic = OfferTopic("/big", "demo_msgs/msg/Blob", "numbers")
    choice = choose_channels(OfferPlan("ssh:" + "A" * 43, 64, (topic,)), {0: None})
    (want,) = choice.ask.want
    return want.model_dump(), dict(choice.receive)


def _rrt_feed_30kb(clock: _RrtClock, route: ros_reader.ReaderRoute, seconds: int) -> None:
    """A topic publishing 30 KB messages at its agreed 20 Hz for `seconds`."""
    for i in range(20 * seconds):
        clock.now = 100.0 + i / 20
        assert route.on_record(ros_reader.RECORD_MESSAGE, struct.pack(">Hq", 0, i) + bytes(30_000))


def test_a_topic_past_its_agreed_bytes_is_dropped_on_the_robot_and_counted() -> None:
    """K34 (a): the robot keeps the agreed bytes a second (one second of burst) and counts the
    rest in `drops.budget`; with no agreed bytes it keeps only the rate."""
    want, _ = _rrt_unmapped_topic()
    clock = _RrtClock()
    link = _RrtTimedLink(clock)
    _rrt_feed_30kb(clock, ros_reader.ReaderRoute([want], [], link, {}, [], clock), 12)
    budget, sent = want["bytes_per_s"], [len(u[3]) for u in link.units]
    assert link.drops["budget"] == 240 - len(sent) > 0
    assert sum(sent) <= budget * (12 + 1)
    for start in range(12):  # any second holds at most its rate and the burst
        window = [
            n for n, at in zip(sent, link.at, strict=True) if 100.0 + start <= at < 101.0 + start
        ]  # fmt: skip
        assert sum(window) <= 2 * budget
    plain = _ChLink()
    bare = {k: v for k, v in want.items() if k not in ("units_per_s", "bytes_per_s")}
    _rrt_feed_30kb(clock, ros_reader.ReaderRoute([bare], [], plain, {}, [], clock), 1)
    assert plain.drops["budget"] == 0 and len(plain.units) == 20


def test_an_unmapped_topic_at_its_rate_with_30_kb_messages_never_ends_the_link() -> None:
    """K34 (a), end to end: what the robot lets go of a 20 Hz x 30 KB topic, fed to the laptop's
    receiver built as the offer builds it, is all released and never ends the link."""
    want, channels = _rrt_unmapped_topic()
    clock = _RrtClock()
    link = _RrtTimedLink(clock)
    _rrt_feed_30kb(clock, ros_reader.ReaderRoute([want], [], link, {}, [], clock), 12)
    keys = derive_link_keys(bytes(32), _RRT_LINK, bytes(32))
    receiver = LinkReceiver(_RRT_LINK, keys, channels, 99.0)
    robot, released = DatagramSender(LinkDirection.R2L, _RRT_LINK, keys), 0
    for (channel, seq, us, unit, flags), at in zip(link.units, link.at, strict=True):
        parts = fragment_unit(unit)
        for index, part in enumerate(parts):
            inner = InnerHeader(channel, seq, us, index, len(parts), flags)
            released += len(
                receiver.feed(robot.datagram(DatagramType.DATA, inner, part), "udp", at)
            )
    assert receiver.ended is None and receiver.counters.dropped == 0
    assert released == len(link.units) > 0 and link.drops["budget"] > 0


def test_a_record_for_no_subscription_is_malformed() -> None:
    route = _rrt_route(_RrtClock(), _ChLink())
    assert not route.on_record(ros_reader.RECORD_MESSAGE, struct.pack(">Hq", 9, 0) + b"x")
    assert not route.on_record(ros_reader.RECORD_PACKED, struct.pack(">HqB", 0, 0, 1) + b"x")
    assert route.subscriptions() == [
        {"i": 0, "topic": "/num", "type": "pkg/msg/N", "image": False},
        {"i": 1, "topic": "/scan", "type": "pkg/msg/S", "image": False},
    ]


def test_ros_reader_keeps_its_row_of_the_law() -> None:
    text = (ROBOT_DIR / "ros_reader.py").read_text()
    assert _law_violations("ros_reader.py", text) == []
    assert "encoder_name" in _law_violations("ros_reader.py", text + "\nX = 'ffmpeg'\n")


# --- opt-in: a real reader on this computer -------------------------------------------------

_RRT_LIVE = os.environ.get("SOLUS_LIVE_ROS") == "jazzy"
_RRT_ENV = ". /opt/ros/jazzy/setup.sh; ROS_DOMAIN_ID=231; ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST"
_RRT_ENV += "; export ROS_DOMAIN_ID ROS_AUTOMATIC_DISCOVERY_RANGE; "


def _rrt_offered_until(child: children.ReaderChild, topic: str, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        child.say({"op": "topics"})
        body = child.wait_record(ros_reader.RECORD_TOPICS, 10.0)
        offered = ros_reader.offered_of(body) if body is not None else None
        if offered and topic in [t["topic"] for t in offered["topics"]]:
            return True
    return False


@pytest.mark.skipif(not _RRT_LIVE, reason="opt-in: SOLUS_LIVE_ROS=jazzy")
def test_live_the_reader_offers_a_joint_state_and_streams_its_raw_message(tmp_path: Path) -> None:
    home = tmp_path / "home"
    run = home / ".solus" / "stream" / "run" / RUN_HEX
    run.mkdir(parents=True, mode=0o700)
    publish = _RRT_ENV + "exec ros2 topic pub -r 20 /lb_live_joints sensor_msgs/msg/JointState "
    publish += '"{name: [j1], position: [0.5]}"'
    pub = subprocess.Popen(  # noqa: S603 - a constant argv, opt-in only
        ["/bin/sh", "-c", publish], start_new_session=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    ros = {"distro": "jazzy", "domain": 231, "rmw": None, "workspace": None}
    child = children.ReaderChild(str(home), ros, str(run))
    try:
        assert _rrt_offered_until(child, "/lb_live_joints", 20.0)
        link = _ChLink()
        want = [{"c": 0, "topic": "/lb_live_joints", "type": "sensor_msgs/msg/JointState",
                 "kind": "numbers", "rate_hz": 200}]  # fmt: skip
        route = ros_reader.ReaderRoute(want, [], link, {}, [], time.monotonic)
        child.say({"op": "subscribe", "topics": route.subscriptions()})
        body = child.wait_record(ros_reader.RECORD_MESSAGE, 5.0)
        assert body is not None and route.on_record(ros_reader.RECORD_MESSAGE, body)
        names = subprocess.run(  # noqa: S603 - a constant argv, opt-in only
            ["/bin/sh", "-c", _RRT_ENV + "exec ros2 node list --no-daemon -a"],
            capture_output=True, text=True, timeout=60,
        )  # fmt: skip
        assert "/_solus_bench_" in names.stdout
    finally:
        child.end("done")
        os.killpg(pub.pid, signal.SIGTERM)
        pub.wait(10)
