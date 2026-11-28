"""SOLUSDEV-330 P6-07: the ROS adapter's two containers (P6 spec 1.9, 1.10).

`open_bag` over the committed jazzy fixtures (`fixtures/recordings/README.md` states every
count) and over MCAP and SQLite files built here: the channels a file holds and the names it
refuses, the items in time order through the reorder window, the keyset paging of a `.db3`,
and the built-in definitions of a file recorded before definitions were stored.
"""

from __future__ import annotations

import io
import json
import logging
import re
import sqlite3
import time
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from mcap.writer import CompressionType, Writer
from recording_cdr import FIELDS, definition_text
from solus_api.core.logging import _ConsoleFormatter
from solus_api.livebench.recordings import bounded_sqlite, import_types
from solus_api.livebench.recordings.ros2 import ros2_bag
from solus_api.livebench.recordings.ros2.ros2_bag import (
    BagChannel,
    BagItem,
    BagItems,
    RosRefused,
    open_bag,
)
from solus_api.livebench.recordings.ros2.ros2_decode import compile_definitions
from solus_api.software import ros_reader

_TRB_FIXTURES = Path(__file__).parent / "fixtures" / "recordings"
_TRB_JAZZY = Path("/opt/ros/jazzy/share")
_TRB_COUNTS = {
    ("/battery/voltage", "std_msgs/msg/Float64"): 120,
    ("/camera/image/compressed", "sensor_msgs/msg/CompressedImage"): 60,
    ("/camera/image_raw", "sensor_msgs/msg/Image"): 60,
    ("/cmd_vel", "geometry_msgs/msg/Twist"): 120,
    ("/diagnostics", "diagnostic_msgs/msg/DiagnosticArray"): 12,
    ("/imu/data", "sensor_msgs/msg/Imu"): 1200,
    ("/joint_states", "sensor_msgs/msg/JointState"): 600,
    ("/scan", "sensor_msgs/msg/LaserScan"): 120,
}
_TRB_TOPICS_SQL = (
    "CREATE TABLE topics(id INTEGER PRIMARY KEY,name TEXT NOT NULL,type TEXT NOT NULL,"
    "serialization_format TEXT NOT NULL,offered_qos_profiles TEXT NOT NULL,"
    "type_description_hash TEXT NOT NULL)"
)
_TRB_MESSAGES_SQL = (
    "CREATE TABLE messages(id INTEGER PRIMARY KEY,topic_id INTEGER NOT NULL,"
    "timestamp INTEGER NOT NULL, data BLOB NOT NULL)"
)
_TRB_INDEX_SQL = "CREATE INDEX timestamp_idx ON messages (timestamp ASC)"
_TRB_META_SQL = (
    "CREATE TABLE schema(schema_version INTEGER PRIMARY KEY,ros_distro TEXT NOT NULL)",
    "CREATE TABLE metadata(id INTEGER PRIMARY KEY,metadata_version INTEGER NOT NULL,"
    "metadata TEXT NOT NULL)",
)
_TRB_DEFINITIONS_SQL = (
    "CREATE TABLE message_definitions(id INTEGER PRIMARY KEY,topic_type TEXT NOT NULL,"
    "encoding TEXT NOT NULL,encoded_message_definition TEXT NOT NULL,"
    "type_description_hash TEXT NOT NULL)"
)
_TRB_JOINTS = "sensor_msgs/msg/JointState"
_TRB_FLOAT = "std_msgs/msg/Float64"
_TRB_DIAG = "diagnostic_msgs/msg/DiagnosticArray"

# a topic, a channel's message encoding, and its schema (name, encoding, data) or None
_TrbChannel = tuple[str, str, tuple[str, str, bytes] | None]


def _trb_read(path: Path, fmt: import_types.BagFormat) -> tuple[list[BagChannel], list[BagItem]]:
    channels, items = open_bag(path, fmt)
    return channels, list(items)


def _trb_refused(path: Path, fmt: import_types.BagFormat) -> RosRefused:
    with pytest.raises(RosRefused) as caught:
        _trb_read(path, fmt)
    return caught.value


def _trb_keys(
    channels: Sequence[BagChannel], items: Iterable[BagItem]
) -> list[tuple[str, int, bytes]]:
    topic = {channel.index: channel.topic for channel in channels}
    return [(topic[item.channel], item.log_time_ns, item.data) for item in items]


def _trb_ros(type_name: str) -> tuple[str, str, bytes]:
    return (type_name, "ros2msg", definition_text(type_name).encode())


def _trb_mcap(
    path: Path,
    channels: Sequence[_TrbChannel],
    messages: Iterable[tuple[int, int, bytes]],
    *,
    profile: str = "ros2",
    compression: CompressionType = CompressionType.NONE,
) -> Path:
    """An MCAP of `channels` (listed in order) and `messages` (channel position, time, data)."""
    stream = io.BytesIO()
    writer = Writer(stream, compression=compression, chunk_size=4096)
    writer.start(profile=profile, library="trb")
    ids = []
    for topic, encoding, schema in channels:
        schema_id = writer.register_schema(*schema) if schema else 0
        ids.append(writer.register_channel(topic, encoding, schema_id))
    for position, at, data in messages:
        writer.add_message(ids[position], at, data, at)
    writer.finish()
    path.write_bytes(stream.getvalue())
    return path


def _trb_db3(
    path: Path,
    topics: Sequence[tuple[str, str, str]],
    messages: Iterable[tuple[int, int, bytes]],
    *,
    definitions: bool = True,
    meta: bool = True,
) -> Path:
    """A `.db3` of `topics` (name, type, format; ids from 1) and `messages` (topic position,
    timestamp, data; ids in the order given); jazzy's five tables, or an older file's."""
    conn = sqlite3.connect(path)
    with conn:
        for sql in (_TRB_TOPICS_SQL, _TRB_MESSAGES_SQL, _TRB_INDEX_SQL):
            conn.execute(sql)
        for sql in _TRB_META_SQL if meta else ():
            conn.execute(sql)
        conn.executemany(
            "INSERT INTO topics VALUES (?, ?, ?, ?, '', '')",
            [(i + 1, *topic) for i, topic in enumerate(topics)],
        )
        conn.executemany(
            "INSERT INTO messages (topic_id, timestamp, data) VALUES (?, ?, ?)",
            ((position + 1, at, data) for position, at, data in messages),
        )
        if definitions:
            _trb_definitions(conn, {type_name for _, type_name, _ in topics})
    conn.close()
    return path


def _trb_definitions(conn: sqlite3.Connection, types: Iterable[str]) -> None:
    conn.execute(_TRB_DEFINITIONS_SQL)
    known = [t for t in sorted(types) if t.replace("/msg/", "/") in FIELDS]
    conn.executemany(
        "INSERT INTO message_definitions (topic_type, encoding, encoded_message_definition, "
        "type_description_hash) VALUES (?, 'ros2msg', ?, '')",
        [(t, definition_text(t)) for t in known],
    )


def _trb_shuffled(count: int) -> list[tuple[int, int, bytes]]:
    """Messages over two channels with backward steps, as a recorder writes them."""
    out = []
    for i in range(count):
        at = 1_795_000_000_000_000_000 + i * 1_000_000 + (-700_000 if i % 7 == 3 else 0)
        out.append((i % 2, at, bytes([i % 256]) * (4 + i % 5)))
    return out


# --- the committed fixtures -------------------------------------------------------------------


def _trb_fixture(name: str) -> Path:
    path = _TRB_FIXTURES / name
    if not path.is_file():
        pytest.skip(f"fixture {name} not committed yet (P6-10)")
    return path


def _trb_check_fixture(path: Path, fmt: import_types.BagFormat) -> None:
    channels, items = open_bag(path, fmt)
    listed = list(items)
    assert {(c.topic, c.type) for c in channels} == set(_TRB_COUNTS)
    assert all(c.plan is not None and c.raw_reason is None for c in channels)
    assert [c.index for c in channels] == list(range(len(channels)))
    by_index = {c.index: (c.topic, c.type) for c in channels}
    assert Counter(by_index[item.channel] for item in listed) == _TRB_COUNTS
    times = [item.log_time_ns for item in listed]
    assert times == sorted(times)
    assert isinstance(items, BagItems)
    assert items.names_refused == 0 and items.messages_late == 0


@pytest.mark.parametrize("name", ["bench_mcap_plain.mcap", "bench_mcap_zstd.mcap"])
def test_mcap_fixtures_give_the_eight_channels_and_counts(name: str) -> None:
    _trb_check_fixture(_trb_fixture(name), "mcap")


def test_sqlite_fixture_gives_the_same_channels_and_counts() -> None:
    _trb_check_fixture(_trb_fixture("bench_sqlite.db3"), "ros2_db3")


def test_file_zstd_fixture_is_refused_at_the_magic() -> None:
    refused = _trb_refused(_trb_fixture("bench_sqlite_filezstd.db3.zstd"), "ros2_db3")
    assert (refused.reason, refused.limit) == ("not_a_recording", None)


def test_a_format_that_disagrees_with_the_magic_is_refused() -> None:
    assert _trb_refused(_trb_fixture("bench_sqlite.db3"), "mcap").reason == "not_a_recording"
    assert _trb_refused(_trb_fixture("bench_mcap_plain.mcap"), "ros2_db3").reason == (
        "not_a_recording"
    )


# --- MCAP files built here --------------------------------------------------------------------


def test_a_summary_only_channel_is_listed(tmp_path: Path) -> None:
    channels_in = [
        ("/joint_states", "cdr", _trb_ros(_TRB_JOINTS)),
        ("/parameter_events", "cdr", _trb_ros(_TRB_FLOAT)),
    ]
    path = _trb_mcap(tmp_path / "a.mcap", channels_in, [(0, 10, b"\x00\x01\x00\x00")])
    channels, items = _trb_read(path, "mcap")
    assert [(c.topic, c.type) for c in channels] == [
        ("/joint_states", _TRB_JOINTS),
        ("/parameter_events", _TRB_FLOAT),
    ]
    assert all(c.plan is not None for c in channels)
    assert [item.channel for item in items] == [0]


def test_mcap_and_sqlite_agree_item_by_item(tmp_path: Path) -> None:
    messages = _trb_shuffled(400)
    mcap_path = _trb_mcap(
        tmp_path / "a.mcap",
        [("/a", "cdr", _trb_ros(_TRB_FLOAT)), ("/b", "cdr", _trb_ros(_TRB_JOINTS))],
        messages,
        compression=CompressionType.ZSTD,
    )
    db3 = _trb_db3(
        tmp_path / "a.db3", [("/a", _TRB_FLOAT, "cdr"), ("/b", _TRB_JOINTS, "cdr")], messages
    )
    from_mcap = _trb_keys(*_trb_read(mcap_path, "mcap"))
    from_db3 = _trb_keys(*_trb_read(db3, "ros2_db3"))
    assert from_mcap == from_db3
    assert len(from_mcap) == 400
    assert [at for _, at, _ in from_mcap] == sorted(at for _, at, _ in from_mcap)


def test_non_ros_mcap_channels_are_kept_raw_with_their_types(tmp_path: Path) -> None:
    channels_in: list[_TrbChannel] = [
        ("/camera.front", "protobuf", ("pkg.Type", "protobuf", b"\x0a\x00")),
        ("/plain", "cdr", None),
        ("/spaced", "protobuf", ("pkg Type", "protobuf", b"")),
        ("/a b", "cdr", _trb_ros(_TRB_FLOAT)),
        ("arm-1:left.motor", "json", ("solus.TelemetryPacket", "jsonschema", b"{}")),
    ]
    messages = [(i, 100 + i, b"x") for i in range(5)]
    path = _trb_mcap(tmp_path / "a.mcap", channels_in, messages)
    channels, items = open_bag(path, "mcap")
    got = [(c.topic, c.type, c.plan, c.raw_reason) for c in channels]
    assert got == [
        ("/camera.front", "pkg.Type", None, "no_definition"),
        ("/plain", "cdr", None, "no_definition"),
        ("arm-1:left.motor", "solus.TelemetryPacket", None, None),
    ]
    assert [item.channel for item in items] == [0, 1, 2]
    assert isinstance(items, BagItems) and items.names_refused == 2


def test_a_ros_definition_that_fails_to_compile_is_raw_undecodable(tmp_path: Path) -> None:
    bad = ("pkg/msg/Bad", "ros2msg", b"float64 <img src=x>\n")
    path = _trb_mcap(tmp_path / "a.mcap", [("/bad", "cdr", bad)], [(0, 1, b"x")])
    channels, items = _trb_read(path, "mcap")
    assert [(c.topic, c.type, c.plan, c.raw_reason) for c in channels] == [
        ("/bad", "pkg/msg/Bad", None, "undecodable")
    ]
    assert len(items) == 1


def test_a_definition_past_a_bound_refuses_the_file(tmp_path: Path) -> None:
    text = "".join(f"float64 f{i}\n" for i in range(import_types.MAX_FIELDS + 1)).encode()
    path = _trb_mcap(
        tmp_path / "a.mcap", [("/wide", "cdr", ("pkg/msg/Wide", "ros2msg", text))], [(0, 1, b"x")]
    )
    refused = _trb_refused(path, "mcap")
    assert (refused.reason, refused.limit) == ("limit_exceeded", "fields")


def test_a_ros_type_that_fails_the_grammar_is_dropped(tmp_path: Path) -> None:
    schema = ("pkg/Type", "ros2msg", b"float64 data\n")  # no /msg/
    path = _trb_mcap(tmp_path / "a.mcap", [("/x", "cdr", schema)], [(0, 1, b"x")])
    channels, items = open_bag(path, "mcap")
    assert channels == [] and list(items) == []
    assert isinstance(items, BagItems) and items.names_refused == 1


def test_a_repeated_topic_is_dropped_and_counted(tmp_path: Path) -> None:
    channels_in = [("/a", "cdr", _trb_ros(_TRB_FLOAT)), ("/a", "cdr", _trb_ros(_TRB_FLOAT))]
    path = _trb_mcap(tmp_path / "a.mcap", channels_in, [(0, 1, b"x"), (1, 2, b"y")])
    channels, items = open_bag(path, "mcap")
    assert [c.topic for c in channels] == ["/a"]
    assert [item.data for item in items] == [b"x"]
    assert isinstance(items, BagItems) and items.names_refused == 1


@pytest.mark.parametrize("profile", ["ros1", ""])
def test_cdr_channels_outside_the_ros2_profile_are_refused(tmp_path: Path, profile: str) -> None:
    path = _trb_mcap(
        tmp_path / "a.mcap", [("/a", "cdr", _trb_ros(_TRB_FLOAT))], [(0, 1, b"x")], profile=profile
    )
    assert (_trb_refused(path, "mcap").reason, _trb_refused(path, "mcap").limit) == (
        "unsupported",
        None,
    )


def test_a_solus_export_needs_no_ros2_profile(tmp_path: Path) -> None:
    schema = ("solus.TelemetryPacket", "jsonschema", b"{}")
    path = _trb_mcap(tmp_path / "a.mcap", [("dev-1", "json", schema)], [(0, 1, b"{}")], profile="")
    channels, items = _trb_read(path, "mcap")
    assert [(c.topic, c.type, c.raw_reason) for c in channels] == [
        ("dev-1", "solus.TelemetryPacket", None)
    ]
    assert len(items) == 1


def test_an_mcap_refusal_surfaces_as_a_ros_refusal(tmp_path: Path) -> None:
    path = tmp_path / "a.mcap"
    path.write_bytes(import_types.MCAP_MAGIC + b"\x00" * 64 + import_types.MCAP_MAGIC)
    refused = _trb_refused(path, "mcap")
    assert refused.reason == "unreadable"


def test_mcap_channels_past_the_bound_are_refused(tmp_path: Path) -> None:
    channels_in = [(f"/t{i}", "cdr", None) for i in range(import_types.MAX_CHANNELS + 1)]
    path = _trb_mcap(tmp_path / "a.mcap", channels_in, [])
    refused = _trb_refused(path, "mcap")
    assert (refused.reason, refused.limit) == ("limit_exceeded", "channels")


def _trb_counted(monkeypatch: pytest.MonkeyPatch, name: str) -> list[int]:
    """Calls of `ros2_bag.<name>` counted (each still made)."""
    calls: list[int] = []
    real = getattr(ros2_bag, name)

    def counted(*args: Any) -> Any:
        calls.append(1)
        return real(*args)

    monkeypatch.setattr(ros2_bag, name, counted)
    return calls


def _trb_shared_schema(path: Path, schema: tuple[str, str, bytes], topics: int) -> Path:
    """An MCAP whose `topics` cdr channels all name ONE schema record."""
    stream = io.BytesIO()
    writer = Writer(stream, chunk_size=4096)
    writer.start(profile="ros2", library="trb")
    schema_id = writer.register_schema(*schema)
    ids = [writer.register_channel(f"/t{i}", "cdr", schema_id) for i in range(topics)]
    writer.add_message(ids[0], 1, b"x", 1)  # one chunk, so the file has a chunk index
    writer.finish()
    path.write_bytes(stream.getvalue())
    return path


def test_channels_of_one_schema_compile_it_once_and_share_its_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    compiled = _trb_counted(monkeypatch, "compile_definitions")
    decoded = _trb_counted(monkeypatch, "_rb_text")
    path = _trb_shared_schema(tmp_path / "a.mcap", _trb_ros(_TRB_JOINTS), import_types.MAX_CHANNELS)
    channels, _ = _trb_read(path, "mcap")
    assert len(channels) == import_types.MAX_CHANNELS
    assert (len(compiled), len(decoded)) == (1, 1)
    assert all(c.plan is channels[0].plan for c in channels) and channels[0].plan is not None


def test_sqlite_topics_of_one_type_compile_it_once_and_share_its_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    compiled = _trb_counted(monkeypatch, "compile_definitions")
    topics = [(f"/t{i}", _TRB_JOINTS, "cdr") for i in range(import_types.MAX_CHANNELS)]
    channels, _ = _trb_read(_trb_db3(tmp_path / "a.db3", topics, []), "ros2_db3")
    assert len(channels) == import_types.MAX_CHANNELS and len(compiled) == 1
    assert all(c.plan is channels[0].plan for c in channels) and channels[0].plan is not None


def _trb_padded(index: int, size: int) -> tuple[str, str, bytes]:
    """A distinct definition of about `size` bytes: one field and comment lines (cheap to
    compile, so the test spends its time on the budget and not on plans)."""
    line = "#" + "p" * 998 + "\n"
    text = f"float64 v{index}\n" + line * (size // len(line))
    return (f"pkg/msg/T{index}", "ros2msg", text.encode())


def _trb_distinct(path: Path, count: int) -> Path:
    size = import_types.MAX_SCHEMA_TEXT_BYTES - 6_000
    channels_in = [(f"/t{i}", "cdr", _trb_padded(i, size)) for i in range(count)]
    return _trb_mcap(path, channels_in, [(0, 1, b"x")])  # one chunk, so a chunk index


def test_distinct_definitions_past_the_files_budget_refuse_it_before_compiling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fit = import_types.MAX_TOTAL_SCHEMA_TEXT_BYTES // import_types.MAX_SCHEMA_TEXT_BYTES
    channels, _ = _trb_read(_trb_distinct(tmp_path / "fits.mcap", fit), "mcap")
    assert len(channels) == fit and all(c.plan is not None for c in channels)
    compiled = _trb_counted(monkeypatch, "compile_definitions")
    refused = _trb_refused(_trb_distinct(tmp_path / "over.mcap", fit + 1), "mcap")
    assert (refused.reason, refused.limit) == ("limit_exceeded", "schema_text")
    assert len(compiled) == fit  # the one past the budget is never compiled


# --- the reorder window -----------------------------------------------------------------------


def test_the_reorder_window_orders_and_drops_one_too_late(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(import_types, "REORDER_WINDOW", 3)
    times = [10, 30, 20, 40, 50, 60, 15, 55, 70]
    path = _trb_mcap(
        tmp_path / "a.mcap", [("/a", "cdr", _trb_ros(_TRB_FLOAT))], [(0, t, b"x") for t in times]
    )
    _, items = open_bag(path, "mcap")
    assert [item.log_time_ns for item in items] == [10, 20, 30, 40, 50, 55, 60, 70]
    assert isinstance(items, BagItems) and items.messages_late == 1


def test_the_reorder_window_is_bounded_by_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(import_types, "REORDER_WINDOW_BYTES", 10)
    times = [10, 30, 20, 5]
    path = _trb_mcap(
        tmp_path / "a.mcap", [("/a", "cdr", _trb_ros(_TRB_FLOAT))], [(0, t, b"abcd") for t in times]
    )
    _, items = open_bag(path, "mcap")
    assert [item.log_time_ns for item in items] == [10, 20, 30]
    assert isinstance(items, BagItems) and items.messages_late == 1


def test_equal_times_keep_their_file_order(tmp_path: Path) -> None:
    path = _trb_mcap(
        tmp_path / "a.mcap",
        [("/a", "cdr", _trb_ros(_TRB_FLOAT))],
        [(0, 5, bytes([i])) for i in range(6)],
    )
    assert [item.data for item in _trb_read(path, "mcap")[1]] == [bytes([i]) for i in range(6)]


# --- SQLite files built here ------------------------------------------------------------------


def test_an_older_file_uses_the_built_in_definitions(tmp_path: Path) -> None:
    for meta in (False, True):
        topics = [("/joint_states", _TRB_JOINTS, "cdr"), ("/diagnostics", _TRB_DIAG, "cdr")]
        path = _trb_db3(
            tmp_path / f"old{meta}.db3",
            topics,
            [(0, 1, b"x"), (1, 2, b"y")],
            definitions=False,
            meta=meta,
        )
        channels, items = _trb_read(path, "ros2_db3")
        joints, diag = channels
        assert joints.plan == compile_definitions(_TRB_JOINTS, definition_text(_TRB_JOINTS))
        assert joints.raw_reason is None
        assert (diag.topic, diag.type, diag.plan, diag.raw_reason) == (
            "/diagnostics",
            _TRB_DIAG,
            None,
            "no_definition",
        )
        assert [item.channel for item in items] == [0, 1]


def test_a_jazzy_file_uses_its_stored_definitions(tmp_path: Path) -> None:
    path = _trb_db3(tmp_path / "a.db3", [("/diagnostics", _TRB_DIAG, "cdr")], [(0, 1, b"x")])
    (diag,), _ = _trb_read(path, "ros2_db3")
    assert diag.plan == compile_definitions(_TRB_DIAG, definition_text(_TRB_DIAG))


def test_a_jazzy_file_without_a_types_definition_leaves_it_raw(tmp_path: Path) -> None:
    path = _trb_db3(tmp_path / "a.db3", [("/x", "pkg/msg/Unknown", "cdr")], [(0, 1, b"x")])
    (channel,), _ = _trb_read(path, "ros2_db3")
    assert (channel.plan, channel.raw_reason) == (None, "no_definition")


def test_a_serialization_other_than_cdr_is_raw(tmp_path: Path) -> None:
    path = _trb_db3(tmp_path / "a.db3", [("/a", _TRB_FLOAT, "json")], [(0, 1, b"{}")])
    channels, items = _trb_read(path, "ros2_db3")
    assert [(c.topic, c.type, c.plan, c.raw_reason) for c in channels] == [
        ("/a", _TRB_FLOAT, None, "undecodable")
    ]
    assert len(items) == 1


def test_a_topic_that_fails_the_grammar_is_dropped_and_counted(tmp_path: Path) -> None:
    topics = [("/a b", _TRB_FLOAT, "cdr"), ("/ok", _TRB_FLOAT, "cdr"), ("/t", "pkg.Type", "cdr")]
    path = _trb_db3(tmp_path / "a.db3", topics, [(0, 1, b"x"), (1, 2, b"y"), (2, 3, b"z")])
    channels, items = open_bag(path, "ros2_db3")
    assert [(c.index, c.topic) for c in channels] == [(0, "/ok")]
    assert [item.data for item in items] == [b"y"]
    assert isinstance(items, BagItems) and items.names_refused == 2


def test_topics_past_the_bound_are_refused(tmp_path: Path) -> None:
    topics = [(f"/t{i}", _TRB_FLOAT, "cdr") for i in range(import_types.MAX_CHANNELS + 1)]
    refused = _trb_refused(_trb_db3(tmp_path / "a.db3", topics, []), "ros2_db3")
    assert (refused.reason, refused.limit) == ("limit_exceeded", "channels")


def test_a_message_past_the_bound_is_refused(tmp_path: Path) -> None:
    big = b"\x00" * (import_types.MAX_MESSAGE_BYTES + 1)
    path = _trb_db3(tmp_path / "a.db3", [("/a", _TRB_FLOAT, "cdr")], [(0, 1, big)])
    refused = _trb_refused(path, "ros2_db3")
    assert (refused.reason, refused.limit) == ("limit_exceeded", "message_size")


def test_a_row_of_the_wrong_kind_is_unreadable(tmp_path: Path) -> None:
    path = _trb_db3(tmp_path / "a.db3", [("/a", _TRB_FLOAT, "cdr")], [(0, 1, b"x")])
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("UPDATE messages SET data = 'text'")
    conn.close()
    assert _trb_refused(path, "ros2_db3").reason == "unreadable"


def test_a_view_named_messages_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "a.db3"
    conn = sqlite3.connect(path)
    with conn:
        conn.execute(_TRB_TOPICS_SQL)
        conn.execute(
            "CREATE VIEW messages AS SELECT 1 AS id, 1 AS topic_id, 1 AS timestamp, x'00' AS data"
        )
    conn.close()
    assert _trb_refused(path, "ros2_db3").reason == "unreadable"


class _TrbSpy:
    """The statements and their bound values a connection ran, by wrapping `open_bounded`."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.statements: list[str] = []
        real = bounded_sqlite.open_bounded

        def spied(path: Path, tables: Any) -> sqlite3.Connection:
            conn = real(path, tables)
            conn.set_trace_callback(self.statements.append)
            return conn

        monkeypatch.setattr(bounded_sqlite, "open_bounded", spied)

    def pages(self) -> list[tuple[int, int]]:
        found = []
        for text in self.statements:
            match = re.search(r"\(timestamp, id\) > \((-?\d+), (-?\d+)\)", text)
            if match and "FROM messages" in text:
                found.append((int(match.group(1)), int(match.group(2))))
        return found


def test_messages_are_read_by_keyset_with_ties(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(import_types, "SQLITE_PAGE_ROWS", 3)
    spy = _TrbSpy(monkeypatch)
    stamps = [7, 5, 5, 5, 5, 9, 5, 7, 1, 5]  # ids 1..10, ties across every page
    path = _trb_db3(
        tmp_path / "a.db3",
        [("/a", _TRB_FLOAT, "cdr")],
        [(0, t, bytes([i + 1])) for i, t in enumerate(stamps)],
    )
    _, items = _trb_read(path, "ros2_db3")
    expected = sorted((t, i + 1) for i, t in enumerate(stamps))
    assert [(item.log_time_ns, item.data[0]) for item in items] == expected
    assert not any("OFFSET" in text.upper() for text in spy.statements)
    first = -(2**63)
    assert spy.pages() == [
        (first, first),
        *(expected[k - 1] for k in range(3, len(expected) + 1, 3)),
    ]


def _trb_many(count: int) -> Iterator[tuple[int, int, bytes]]:
    for i in range(count):
        yield (0, 1_795_000_000_000_000_000 + (i // 3) * 1000, b"\x00\x01\x00\x00\x00\x00\x00\x00")


def test_two_million_messages_read_to_the_end_in_time(tmp_path: Path) -> None:
    count = 2_000_000
    path = _trb_db3(tmp_path / "big.db3", [("/a", _TRB_FLOAT, "cdr")], _trb_many(count))
    started = time.monotonic()
    _, items = open_bag(path, "ros2_db3")
    seen = sum(1 for _ in items)
    assert seen == count
    assert time.monotonic() - started < 60


# --- the built-in definitions -----------------------------------------------------------------


def test_the_ros_topic_grammar_is_the_readers() -> None:
    assert ros2_bag._RB_ROS_TOPIC.pattern == ros_reader.ROS_NAME
    assert ros2_bag._RB_TOPIC_MAX == ros_reader.MAX_NAME_CHARS == import_types.TOPIC_MAX_CHARS


def test_built_in_definitions_compile_and_equal_the_field_lists() -> None:
    assert ros2_bag._RB_BUILTIN_TYPES
    for type_name in ros2_bag._RB_BUILTIN_TYPES:
        text = ros2_bag._rb_builtin_text(type_name)
        assert text is not None and "#" not in text and "=" not in text.replace("=" * 80, "")
        assert compile_definitions(type_name, text) == compile_definitions(
            type_name, definition_text(type_name)
        )
    assert ros2_bag._rb_builtin_text(_TRB_DIAG) is None


@pytest.mark.skipif(not _TRB_JAZZY.is_dir(), reason="no ROS 2 jazzy share here (CI has no ROS)")
def test_built_in_definitions_equal_the_jazzy_msg_files() -> None:
    def jazzy(key: str) -> str:
        pkg, name = key.split("/")
        return (_TRB_JAZZY / pkg / "msg" / f"{name}.msg").read_text()

    for type_name in ros2_bag._RB_BUILTIN_TYPES:
        text = ros2_bag._rb_builtin_text(type_name)
        assert text is not None
        assert compile_definitions(type_name, text) == compile_definitions(
            type_name, definition_text(type_name, source=jazzy)
        )


def test_the_package_re_exports_exactly_the_four_names() -> None:
    from solus_api.livebench.recordings import ros2

    assert sorted(ros2.__all__) == ["BagChannel", "BagItem", "RosRefused", "open_bag"]
    assert ros2.open_bag is open_bag and ros2.RosRefused is RosRefused


def _trb_said(caplog: pytest.LogCaptureFixture) -> list[str]:
    sink = _ConsoleFormatter()
    return [str(json.loads(sink.format(r))["message"]) for r in caplog.records]


def test_the_opened_line_carries_its_counts_never_a_topic_through_the_sink(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=ros2_bag.__name__)
    topics = [("/secret_topic_name", _TRB_FLOAT, "cdr")]
    path = _trb_db3(tmp_path / "a.db3", topics, [(0, 1, b"x")])

    _trb_read(path, "ros2_db3")

    said = "recording bag opened: format=ros2_db3 channels=1 names_refused=0"
    assert _trb_said(caplog) == [said]
    assert "secret_topic_name" not in caplog.text


def test_the_unreadable_line_carries_the_error_type_never_its_text_through_the_sink(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=ros2_bag.__name__)

    refused = ros2_bag._rb_sqlite_refused(sqlite3.OperationalError("near 'secret-text'"))

    assert refused.reason == "unreadable"
    assert _trb_said(caplog) == ["recording bag unreadable: error=OperationalError"]
    assert "secret-text" not in caplog.text
