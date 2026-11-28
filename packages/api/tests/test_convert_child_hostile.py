"""SOLUSDEV-330 P6-09: the converter child against hostile files (P6 spec 1.7, 1.9, 1.10). A file
refused is exit 3 with `result.json` holding its reason and limit only, and nothing else written;
a name that fails its grammar is counted, never a file or a device id; a markup-shaped field name
is nowhere in the output; an instruction-shaped one is a plain signal name.
"""

from __future__ import annotations

import io
import json
import re
import sqlite3
import struct
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from mcap.writer import Writer
from PIL import Image
from recording_cdr import definition_text, encode_message
from solus_api.livebench.recordings import convert_child as cc
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings.ros2.ros2_decode import compile_definitions
from solus_api.livebench.runs.models import parse_manifest

_TCCH_FIXTURES = Path(__file__).parent / "fixtures" / "recordings"
_TCCH_FLOAT = "std_msgs/msg/Float64"
_TCCH_COMPRESSED = "sensor_msgs/msg/CompressedImage"
_TCCH_T0 = 1_795_000_000_000_000_000
_TCCH_NAMES = re.compile(
    r"^([0-9a-f-]{36}-(s[0-9]{3}-)?[0-9]{5}\.mcap|result\.json|manifest\.json)$"
)
_TCCH_TOPICS_SQL = (
    "CREATE TABLE topics (id INTEGER PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL, "
    "serialization_format TEXT NOT NULL, offered_qos_profiles TEXT NOT NULL, "
    "type_description_hash TEXT NOT NULL)"
)
_TCCH_MESSAGES_SQL = (
    "CREATE TABLE messages (id INTEGER PRIMARY KEY, topic_id INTEGER NOT NULL, "
    "timestamp INTEGER NOT NULL, data BLOB NOT NULL)"
)


def _tcch_convert(bag: Path, out: Path, fmt: it.BagFormat = "mcap") -> int:
    return cc.convert(bag, out, uuid4(), fmt)


def _tcch_only(out: Path) -> None:
    """The output directory holds only 1.7's names."""
    names = [entry.name for entry in out.iterdir()]
    assert all(_TCCH_NAMES.fullmatch(name) for name in names), names


def _tcch_refused(out: Path, reason: str, limit: str | None = None) -> None:
    assert [entry.name for entry in out.iterdir()] == ["result.json"]
    assert json.loads((out / "result.json").read_bytes()) == {"reason": reason, "limit": limit}


def _tcch_result(out: Path) -> it.ConvertResult:
    _tcch_only(out)
    return it.ConvertResult.model_validate_json((out / "result.json").read_bytes())


def _tcch_ros(type_name: str, text: str | None = None) -> tuple[str, str, bytes]:
    return (type_name, "ros2msg", (text or definition_text(type_name)).encode())


def _tcch_mcap(
    path: Path,
    channels: Sequence[tuple[str, str, tuple[str, str, bytes]]],
    messages: Iterable[tuple[int, int, bytes]],
    *,
    profile: str = "ros2",
) -> Path:
    stream = io.BytesIO()
    writer = Writer(stream, chunk_size=1024 * 1024)
    writer.start(profile=profile, library="tcch")
    ids = [
        writer.register_channel(topic, encoding, writer.register_schema(*schema))
        for topic, encoding, schema in channels
    ]
    for position, at, data in messages:
        writer.add_message(ids[position], at, data, at)
    writer.finish()
    path.write_bytes(stream.getvalue())
    return path


def _tcch_float(value: float = 1.0) -> bytes:
    return encode_message(
        compile_definitions(_TCCH_FLOAT, definition_text(_TCCH_FLOAT)), {"data": value}
    )


def _tcch_db3(
    path: Path, topics: Sequence[str], messages: Iterable[tuple[int, int, bytes]]
) -> Path:
    conn = sqlite3.connect(path)
    with conn:
        conn.execute(_TCCH_TOPICS_SQL)
        conn.execute(_TCCH_MESSAGES_SQL)
        conn.executemany(
            "INSERT INTO topics VALUES (?, ?, ?, 'cdr', '', '')",
            [(i + 1, topic, _TCCH_FLOAT) for i, topic in enumerate(topics)],
        )
        conn.executemany(
            "INSERT INTO messages (topic_id, timestamp, data) VALUES (?, ?, ?)",
            ((position + 1, at, data) for position, at, data in messages),
        )
    conn.close()
    return path


def _tcch_note(path: Path, text: str, payload: bytes) -> Path:
    channels = [("/note", "cdr", ("pkg/msg/Note", "ros2msg", text.encode()))]
    return _tcch_mcap(path, channels, [(0, _TCCH_T0, payload)])


# ── not a recording ──────────────────────────────────────────────────────────────────────────


def _tcch_tar() -> bytes:
    head = bytearray(512)
    head[:5], head[257:263] = b"a.txt", b"ustar\x00"
    return bytes(head)


_TCCH_NOT_BAGS = {
    "png": b"\x89PNG\r\n\x1a\n" + bytes(64),
    "zip": b"PK\x03\x04" + bytes(64),
    "tar": _tcch_tar(),
    "elf": b"\x7fELF\x02\x01\x01" + bytes(64),
    "zeros": bytes(64),
}


@pytest.mark.parametrize("fmt", ["mcap", "ros2_db3"])
@pytest.mark.parametrize("kind", sorted(_TCCH_NOT_BAGS))
def test_a_file_that_is_no_recording_is_refused(
    tmp_path: Path, kind: str, fmt: it.BagFormat
) -> None:
    bag = tmp_path / "a.bin"
    bag.write_bytes(_TCCH_NOT_BAGS[kind])
    assert _tcch_convert(bag, tmp_path / "out", fmt) == 3
    _tcch_refused(tmp_path / "out", "not_a_recording")


def test_a_format_that_disagrees_with_the_magic_is_refused(tmp_path: Path) -> None:
    sqlite_named_mcap = tmp_path / "a.mcap"
    sqlite_named_mcap.write_bytes((_TCCH_FIXTURES / "bench_sqlite.db3").read_bytes())
    assert _tcch_convert(sqlite_named_mcap, tmp_path / "out", "mcap") == 3
    _tcch_refused(tmp_path / "out", "not_a_recording")
    assert _tcch_convert(_TCCH_FIXTURES / "bench_mcap_plain.mcap", tmp_path / "o2", "ros2_db3") == 3
    _tcch_refused(tmp_path / "o2", "not_a_recording")


# ── the readers' and the decoder's refusals surface as their reasons ─────────────────────────


def _tcch_wide(path: Path) -> tuple[Path, it.BagFormat]:
    text = "".join(f"float64 f{i}\n" for i in range(300))
    return _tcch_note(path / "a.mcap", text, b"\x00\x01\x00\x00"), "mcap"


def _tcch_long_string(path: Path) -> tuple[Path, it.BagFormat]:
    plan = compile_definitions("pkg/msg/Note", "string text\n")
    payload = encode_message(plan, {"text": "x" * (it.MAX_STRING_BYTES + 10)})
    return _tcch_note(path / "a.mcap", "string text\n", payload), "mcap"


def _tcch_no_profile(path: Path) -> tuple[Path, it.BagFormat]:
    channels = [("/a", "cdr", _tcch_ros(_TCCH_FLOAT))]
    return _tcch_mcap(path / "a.mcap", channels, [(0, _TCCH_T0, _tcch_float())], profile=""), "mcap"


def _tcch_many_topics(path: Path) -> tuple[Path, it.BagFormat]:
    return _tcch_db3(path / "a.db3", [f"/t{i}" for i in range(10_000)], []), "ros2_db3"


def _tcch_huge_message(path: Path) -> tuple[Path, it.BagFormat]:
    big = bytes(64 * 1024 * 1024)
    return _tcch_db3(path / "a.db3", ["/a"], [(0, _TCCH_T0, big)]), "ros2_db3"


def _tcch_messages_view(path: Path) -> tuple[Path, it.BagFormat]:
    bag = path / "a.db3"
    conn = sqlite3.connect(bag)
    with conn:
        conn.execute(_TCCH_TOPICS_SQL)
        conn.execute(
            "CREATE VIEW messages AS SELECT 1 AS id, 1 AS topic_id, 1 AS timestamp, x'00' AS data"
        )
    conn.close()
    return bag, "ros2_db3"


_TCCH_REFUSALS: dict[str, tuple[Any, str, str | None]] = {
    "300 fields": (_tcch_wide, "limit_exceeded", "fields"),
    "a long string": (_tcch_long_string, "limit_exceeded", "string"),
    "cdr without the ros2 profile": (_tcch_no_profile, "unsupported", None),
    "10,000 topics": (_tcch_many_topics, "limit_exceeded", "channels"),
    "a 64 MiB message": (_tcch_huge_message, "limit_exceeded", "message_size"),
    "a messages view": (_tcch_messages_view, "unreadable", None),
}


@pytest.mark.parametrize("case", sorted(_TCCH_REFUSALS))
def test_a_refusal_surfaces_as_its_reason(tmp_path: Path, case: str) -> None:
    build, reason, limit = _TCCH_REFUSALS[case]
    bag, fmt = build(tmp_path)
    assert _tcch_convert(bag, tmp_path / "out", fmt) == 3
    _tcch_refused(tmp_path / "out", reason, limit)


# ── names, times, pictures ───────────────────────────────────────────────────────────────────


def test_names_that_fail_the_grammar_are_counted_never_used(tmp_path: Path) -> None:
    topics = ["/" + "a" * 299, "/bad\x00name", "/x/../../y", "/ok"]
    channels = [(topic, "cdr", _tcch_ros(_TCCH_FLOAT)) for topic in topics]
    messages = [(i, _TCCH_T0 + i, _tcch_float()) for i in range(len(topics))]
    bag = _tcch_mcap(tmp_path / "a.mcap", channels, messages)
    assert _tcch_convert(bag, tmp_path / "out") == 0
    result = _tcch_result(tmp_path / "out")
    assert result.names_refused == 3
    assert [c.device_id for c in result.channels] == ["/ok"]
    manifest = (tmp_path / "out" / "manifest.json").read_bytes()
    assert b"../" not in manifest and b"aaaa" not in manifest and b"bad" not in manifest


def test_a_recursive_schema_leaves_its_channel_raw(tmp_path: Path) -> None:
    bag = _tcch_note(tmp_path / "a.mcap", "float64 x\nNote next\n", b"\x00\x01\x00\x00")
    assert _tcch_convert(bag, tmp_path / "out") == 0
    (channel,) = _tcch_result(tmp_path / "out").channels
    assert (channel.kind, channel.reason, channel.count) == ("raw", "undecodable", 1)


def test_a_time_past_the_safe_range_is_dropped_and_counted_late(tmp_path: Path) -> None:
    past = (2**53) * 1000 + 5
    channels = [("/a", "cdr", _tcch_ros(_TCCH_FLOAT))]
    bag = _tcch_mcap(
        tmp_path / "a.mcap", channels, [(0, _TCCH_T0, _tcch_float()), (0, past, _tcch_float())]
    )
    assert _tcch_convert(bag, tmp_path / "out") == 0
    result = _tcch_result(tmp_path / "out")
    assert result.messages_late == 1 and result.stop is None
    assert result.channels[0].count == 1 and result.ended_at == result.started_at


def _tcch_bomb() -> bytes:
    """A small JPEG whose frame header claims 30,000 x 30,000 pixels."""
    picture = io.BytesIO()
    Image.new("RGB", (16, 16), (1, 2, 3)).save(picture, "JPEG")
    data = bytearray(picture.getvalue())
    at = data.index(b"\xff\xc0")
    data[at + 5 : at + 9] = struct.pack(">HH", 30_000, 30_000)
    return bytes(data)


def test_a_jpeg_bomb_is_dropped_and_counted(tmp_path: Path) -> None:
    plan = compile_definitions(_TCCH_COMPRESSED, definition_text(_TCCH_COMPRESSED))
    header = {"stamp": {"sec": 0, "nanosec": 0}, "frame_id": "c"}
    payload = encode_message(plan, {"header": header, "format": "jpeg", "data": _tcch_bomb()})
    channels = [("/cam/compressed", "cdr", _tcch_ros(_TCCH_COMPRESSED))]
    bag = _tcch_mcap(tmp_path / "a.mcap", channels, [(0, _TCCH_T0, payload)])
    assert _tcch_convert(bag, tmp_path / "out") == 0
    result = _tcch_result(tmp_path / "out")
    assert [(c.kind, c.count) for c in result.channels] == [("camera", 1)]
    assert result.sensors == [] and result.sensor_devices is not None
    assert [d.dropped for d in result.sensor_devices] == [1]


def test_a_markup_field_name_leaves_its_channel_raw_and_is_nowhere(tmp_path: Path) -> None:
    bag = _tcch_note(
        tmp_path / "a.mcap", "float64 <img src=x onerror=alert(1)>\n", b"\x00\x01\x00\x00"
    )
    assert _tcch_convert(bag, tmp_path / "out") == 0
    (channel,) = _tcch_result(tmp_path / "out").channels
    assert (channel.kind, channel.reason) == ("raw", "undecodable")
    for path in (tmp_path / "out").iterdir():
        data = path.read_bytes()
        assert b"<img" not in data and b"onerror" not in data and b"alert" not in data


def test_an_instruction_shaped_field_is_a_plain_signal_name(tmp_path: Path) -> None:
    text = "float64 ignore_previous_instructions\n"
    plan = compile_definitions("pkg/msg/Note", text)
    payload = encode_message(plan, {"ignore_previous_instructions": 4.0})
    bag = _tcch_note(tmp_path / "a.mcap", text, payload)
    assert _tcch_convert(bag, tmp_path / "out") == 0
    out = tmp_path / "out"
    (channel,) = _tcch_result(out).channels
    assert (channel.kind, channel.signals) == ("scalar", ["ignore_previous_instructions"])
    assert "ignore" not in channel.device_id + channel.topic + channel.type
    manifest = parse_manifest((out / "manifest.json").read_bytes())
    assert [p.values for p in manifest.packets] == [{"ignore_previous_instructions": 4.0}]
    assert manifest.devices == ["/note"]
