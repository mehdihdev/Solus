"""SOLUSDEV-330 P6-06: the ROS adapter against hostile definitions and payloads (P6 spec 1.9, 1.10).

A bag is untrusted input end to end: every definition and every payload below is a `CdrError`
with fixed words (or a bounded value), never another exception, never an allocation the bytes
cannot back, and never a name outside the grammars. No ROS, no database.
"""

from __future__ import annotations

import math
import random
import struct
import time
import tracemalloc
from pathlib import Path

import numpy as np
import pytest
from recording_cdr import FIELDS, SEPARATOR, definition_text, encode_message, sample_value
from solus_api.livebench.recordings.import_types import (
    MAX_ARRAY_ITEMS,
    MAX_DECODED_NODES,
    MAX_DEPTH,
    MAX_FIELDS,
    MAX_SCHEMA_TEXT_BYTES,
    MAX_STRING_BYTES,
    MAX_TYPES,
    SCAN_MAX_POINTS,
)
from solus_api.livebench.recordings.ros2.ros2_decode import (
    CdrError,
    MessagePlan,
    cloud_of,
    compile_definitions,
    compressed_frame_of,
    decode_message,
    flatten_numeric,
    scalar_readings,
    scan_of,
)
from test_ros2_decode import TRD_DIAG_HEX, TRD_FLOAT64_HEX, TRD_JOINT_HEX

_TRDF_SQLITE = Path(__file__).resolve().parent / "fixtures" / "recordings" / "bench_sqlite.db3"
_TRDF_LE = b"\x00\x01\x00\x00"
_TRDF_HEADER = "std_msgs/Header header\n"


def _trdf_plan(type_name: str) -> MessagePlan:
    return compile_definitions(type_name, definition_text(type_name))


def _trdf_refused(type_name: str, text: str) -> CdrError:
    with pytest.raises(CdrError) as caught:
        compile_definitions(type_name, text)
    return caught.value


def _trdf_undecodable(plan: MessagePlan, data: bytes) -> CdrError:
    with pytest.raises(CdrError) as caught:
        decode_message(plan, data)
    return caught.value


def _trdf_blocks(*blocks: tuple[str, str]) -> str:
    """A definition text of a root block and `MSG:` blocks, each (name, lines)."""
    root, *deps = blocks
    return SEPARATOR.join([root[1], *(f"MSG: {name}\n{lines}" for name, lines in deps)])


def _trdf_header_bytes(frame: bytes) -> bytes:
    """A Header (stamp 1 s 2 ns) followed by `frame`, which starts as a uint32 length."""
    return _TRDF_LE + struct.pack("<iI", 1, 2) + frame


# ── every truncation of the probe's messages ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("type_name", "hex_text", "pad"),
    [
        ("sensor_msgs/msg/JointState", TRD_JOINT_HEX, 0),
        ("std_msgs/msg/Float64", TRD_FLOAT64_HEX, 0),
        ("diagnostic_msgs/msg/DiagnosticArray", TRD_DIAG_HEX, 1),
    ],
    ids=["joint_state", "float64", "diagnostic_array"],
)
def test_every_truncation_of_a_probe_message_is_refused(
    type_name: str, hex_text: str, pad: int
) -> None:
    plan = _trdf_plan(type_name)
    raw = bytes.fromhex(hex_text)
    decode_message(plan, raw[: len(raw) - pad])
    for end in range(len(raw) - pad):
        _trdf_undecodable(plan, raw[:end])


def test_every_truncation_of_each_fixture_topics_first_message_is_refused() -> None:
    import sqlite3

    if not _TRDF_SQLITE.is_file():
        pytest.skip("the committed sqlite fixture (P6-10) is not in this checkout")
    sql = (
        "SELECT t.type, d.encoded_message_definition, m.data FROM topics t"
        " JOIN message_definitions d ON d.topic_type = t.type"
        " JOIN messages m ON m.id = (SELECT min(id) FROM messages WHERE topic_id = t.id)"
    )
    with sqlite3.connect(f"file:{_TRDF_SQLITE}?mode=ro&immutable=1", uri=True) as conn:
        rows = [(str(t), str(d), bytes(m)) for t, d, m in conn.execute(sql)]
    assert len(rows) == 8
    for type_name, text, raw in rows:
        plan = compile_definitions(type_name, text)
        decode_message(plan, raw)
        step = 1 if len(raw) < 1200 else 7
        for end in range(0, len(raw) - 4, step):
            _trdf_undecodable(plan, raw[:end])


# ── payloads ─────────────────────────────────────────────────────────────────────────────────


def test_a_sequence_count_of_all_ones_is_refused() -> None:
    raw = _trdf_header_bytes(
        struct.pack("<I", 1) + b"\x00\x00\x00\x00" + struct.pack("<I", 0xFFFFFFFF)
    )
    assert _trdf_undecodable(_trdf_plan("sensor_msgs/msg/JointState"), raw).reason == "unreadable"


@pytest.mark.parametrize(
    "frame",
    [
        struct.pack("<I", 100) + b"abc",  # a length past the end
        struct.pack("<I", 2) + b"ab",  # no NUL
        struct.pack("<I", 0),  # a length of 0: an empty string is length 1
    ],
)
def test_a_bad_string_is_refused(frame: bytes) -> None:
    assert _trdf_undecodable(_trdf_plan("std_msgs/msg/Header"), _trdf_header_bytes(frame))


def test_a_string_past_its_bound_is_refused() -> None:
    plan = compile_definitions("pkg_a/msg/Text", "string label\n")
    long = b"x" * (MAX_STRING_BYTES + 1) + b"\x00"
    error = _trdf_undecodable(plan, _TRDF_LE + struct.pack("<I", len(long)) + long)
    assert (error.reason, error.limit) == ("limit_exceeded", "string")
    bounded = compile_definitions("pkg_a/msg/Text", "string<=3 label\n")
    _trdf_undecodable(bounded, _TRDF_LE + struct.pack("<I", 5) + b"abcd\x00")
    assert decode_message(bounded, _TRDF_LE + struct.pack("<I", 4) + b"abc\x00") == {"label": "abc"}


def test_a_bounded_sequence_past_its_bound_is_refused() -> None:
    plan = compile_definitions("pkg_a/msg/Few", "float32[<=2] values\n")
    raw = _TRDF_LE + struct.pack("<I3f", 3, 1.0, 2.0, 3.0)
    _trdf_undecodable(plan, raw)
    assert decode_message(plan, _TRDF_LE + struct.pack("<I2f", 2, 1.0, 2.0)) == {
        "values": [1.0, 2.0]
    }


def test_invalid_utf8_is_replaced_not_refused() -> None:
    plan = compile_definitions("pkg_a/msg/Text", "string label\n")
    raw = _TRDF_LE + struct.pack("<I", 3) + b"\xff\xfe\x00"
    assert decode_message(plan, raw) == {"label": "��"}


@pytest.mark.parametrize(
    "header", [b"\x00\x07\x00\x00", b"\x00\x06\x00\x00", b"\x00\x0a\x00\x00", b"\x00\x02\x00\x00"]
)
def test_an_encapsulation_other_than_plain_cdr_is_unsupported(header: bytes) -> None:
    error = _trdf_undecodable(_trdf_plan("std_msgs/msg/Float64"), header + bytes(8))
    assert error.reason == "unsupported"


@pytest.mark.parametrize("raw", [b"", b"\x00", b"\x00\x01\x00"])
def test_a_payload_shorter_than_its_header_is_refused(raw: bytes) -> None:
    assert _trdf_undecodable(_trdf_plan("std_msgs/msg/Empty"), raw).reason == "unreadable"


def test_more_than_three_trailing_bytes_are_refused() -> None:
    plan = _trdf_plan("std_msgs/msg/Float64")
    raw = bytes.fromhex(TRD_FLOAT64_HEX)
    assert decode_message(plan, raw + bytes(3)) == {"data": 12.6}
    _trdf_undecodable(plan, raw + bytes(4))


def test_an_empty_type_decodes_from_its_one_byte() -> None:
    plan = _trdf_plan("std_msgs/msg/Empty")
    assert plan.root.least == 1
    assert decode_message(plan, _TRDF_LE + b"\x00") == {}
    assert decode_message(plan, _TRDF_LE + bytes(4)) == {}
    _trdf_undecodable(plan, _TRDF_LE)


_TRDF_HOLDER = _trdf_blocks(("", "std_msgs/Empty[] items\n"), ("std_msgs/Empty", ""))
_TRDF_FIXED_HOLDER = _trdf_blocks(("", "std_msgs/Empty[1000000] items\n"), ("std_msgs/Empty", ""))


@pytest.mark.parametrize("items", [0xFFFFFFFF, 2**24])
def test_a_sequence_of_empty_types_past_the_bytes_is_refused_before_allocation(items: int) -> None:
    plan = compile_definitions("pkg_a/msg/Holder", _TRDF_HOLDER)
    raw = _TRDF_LE + struct.pack("<I", items) + bytes(64)
    tracemalloc.start()
    started = time.perf_counter()
    try:
        _trdf_undecodable(plan, raw)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert time.perf_counter() - started < 0.05
    assert peak < 1024 * 1024


def test_a_fixed_array_of_empty_types_past_the_bytes_is_refused_when_decoded() -> None:
    plan = compile_definitions("pkg_a/msg/Holder", _TRDF_FIXED_HOLDER)
    _trdf_undecodable(plan, _TRDF_LE + bytes(1000))
    assert len(decode_message(plan, _TRDF_LE + bytes(1_000_000))["items"]) == 1_000_000


def test_a_fixed_array_past_the_item_bound_is_refused_at_compile_time() -> None:
    error = _trdf_refused("pkg_a/msg/Big", f"uint8[{MAX_ARRAY_ITEMS + 1}] data\n")
    assert (error.reason, error.limit) == ("limit_exceeded", "array")
    _trdf_refused("pkg_a/msg/Big", f"uint8[<={MAX_ARRAY_ITEMS + 1}] data\n")
    _trdf_refused("pkg_a/msg/Big", "uint8[99999999999999999999999] data\n")
    assert compile_definitions("pkg_a/msg/Big", f"uint8[{MAX_ARRAY_ITEMS}] data\n")


def test_a_message_of_more_values_than_the_node_bound_is_refused() -> None:
    plan = compile_definitions("pkg_a/msg/Names", "string[] names\n")
    n = MAX_DECODED_NODES + 1
    one = b"\x01\x00\x00\x00\x00\x00\x00\x00"
    raw = _TRDF_LE + struct.pack("<I", n) + one * (n - 1) + one[:5]
    started = time.perf_counter()
    error = _trdf_undecodable(plan, raw)
    assert error.reason == "limit_exceeded"
    assert time.perf_counter() - started < 0.5
    fewer = MAX_DECODED_NODES - 2
    ok = _TRDF_LE + struct.pack("<I", fewer) + one * (fewer - 1) + one[:5]
    assert len(decode_message(plan, ok)["names"]) == fewer


# ── definitions ──────────────────────────────────────────────────────────────────────────────


def test_a_type_that_refers_to_itself_is_refused() -> None:
    assert _trdf_refused("pkg_a/msg/Loop", "float64 x\nLoop next\n").reason == "unreadable"
    text = _trdf_blocks(("", "B b\n"), ("pkg_a/B", "C c\n"), ("pkg_a/C", "pkg_a/A a\n"))
    assert _trdf_refused("pkg_a/msg/A", text).reason == "unreadable"
    sequence = _trdf_blocks(("", "B[] b\n"), ("pkg_a/B", "A[] a\n"))
    _trdf_refused("pkg_a/msg/A", sequence)


def _trdf_chain(depth: int) -> str:
    """A root type nesting `depth` types deep in all (the root counted)."""
    blocks = [("", "T1 next\n" if depth > 1 else "float64 x\n")]
    for i in range(1, depth):
        lines = f"T{i + 1} next\n" if i + 1 < depth else "float64 x\n"
        blocks.append((f"pkg_a/T{i}", lines))
    return _trdf_blocks(*blocks)


def test_nesting_past_the_depth_bound_is_refused() -> None:
    assert compile_definitions("pkg_a/msg/Root", _trdf_chain(MAX_DEPTH))
    error = _trdf_refused("pkg_a/msg/Root", _trdf_chain(MAX_DEPTH + 1))
    assert (error.reason, error.limit) == ("limit_exceeded", "depth")


def test_more_types_than_the_bound_are_refused() -> None:
    def text(n: int) -> str:
        return _trdf_blocks(
            ("", "float64 x\n"), *((f"pkg_a/Spare{i}", "float64 x\n") for i in range(n - 1))
        )

    assert compile_definitions("pkg_a/msg/Root", text(MAX_TYPES))
    error = _trdf_refused("pkg_a/msg/Root", text(MAX_TYPES + 1))
    assert (error.reason, error.limit) == ("limit_exceeded", "types")


def test_more_fields_than_the_bound_are_refused() -> None:
    def text(n: int) -> str:
        return "".join(f"float64 f{i}\n" for i in range(n))

    assert compile_definitions("pkg_a/msg/Wide", text(MAX_FIELDS))
    error = _trdf_refused("pkg_a/msg/Wide", text(MAX_FIELDS + 1))
    assert (error.reason, error.limit) == ("limit_exceeded", "fields")


def test_a_definition_past_its_byte_bound_is_refused() -> None:
    text = "float64 x\n# " + "a" * (300 * 1024) + "\n"
    assert len(text) > MAX_SCHEMA_TEXT_BYTES
    error = _trdf_refused("pkg_a/msg/Long", text)
    assert (error.reason, error.limit) == ("limit_exceeded", "schema_text")


def test_wstring_and_idl_are_unsupported() -> None:
    assert _trdf_refused("pkg_a/msg/Wide", "wstring label\n").reason == "unsupported"
    assert _trdf_refused("pkg_a/msg/Wide", "wstring<=4 label\n").reason == "unsupported"
    idl = "module pkg_a {\n  module msg {\n    struct Thing {\n      double x;\n    };\n  };\n};\n"
    assert _trdf_refused("pkg_a/msg/Thing", idl).reason == "unsupported"


def test_a_field_type_not_found_is_refused() -> None:
    assert _trdf_refused("pkg_a/msg/Thing", "Missing part\n").reason == "unreadable"
    assert _trdf_refused("pkg_a/msg/Thing", "other_pkg/Missing part\n").reason == "unreadable"


@pytest.mark.parametrize(
    "name",
    ["<img src=x>", "a;b", '"x"', "Position", "pösition", "a" * 65, "_lead", "9lives", "a-b"],
)
def test_a_field_name_outside_the_grammar_is_refused(name: str) -> None:
    error = _trdf_refused("pkg_a/msg/Thing", f"float64 {name}\n")
    assert error.reason == "unreadable"
    assert name not in str(error)


@pytest.mark.parametrize(
    ("type_name", "text"),
    [
        ("pkg_a/msg/Thing", "byte ok=0\n"),  # a constant name must be upper case
        ("pkg_a/msg/Thing", "Bad_pkg/Thing x\n"),
        ("pkg_a/msg/Thing", "pkg_a/thing x\n"),
        ("pkg_a/msg/Thing", "float64[x] x\n"),
        ("pkg_a/msg/Thing", "float64\n"),
        ("Pkg/msg/Thing", "float64 x\n"),
        ("pkg_a/msg/thing", "float64 x\n"),
        ("pkg_a/Thing", "float64 x\n"),
        ("pkg_a/msg/Thing", "float64 x\nfloat64 x\n"),
        ("pkg_a/msg/Thing", _trdf_blocks(("", "float64 x\n"), ("pkg_a/<b>", "float64 y\n"))),
        ("pkg_a/msg/Thing", _trdf_blocks(("", "float64 x\n"), ("", "float64 y\n"))),
        ("pkg_a/msg/Thing", _trdf_blocks(("", "float64 x\n"), ("pkg_a/Thing", "float64 y\n"))),
    ],
)
def test_names_and_shapes_outside_the_grammar_are_refused(type_name: str, text: str) -> None:
    assert _trdf_refused(type_name, text).reason == "unreadable"


def test_an_instruction_shaped_field_name_is_a_plain_signal_name() -> None:
    plan = compile_definitions("pkg_a/msg/Thing", "float64 ignore_previous_instructions\n")
    message = decode_message(plan, _TRDF_LE + struct.pack("<d", 1.0))
    assert flatten_numeric(message) == {"ignore_previous_instructions": 1.0}


# ── views ────────────────────────────────────────────────────────────────────────────────────


def _trdf_cloud(**changes: object) -> dict[str, object]:
    fields = [{"name": a, "offset": 4 * i, "datatype": 7, "count": 1} for i, a in enumerate("xyz")]
    cloud: dict[str, object] = {
        "height": 1,
        "width": 2,
        "fields": fields,
        "is_bigendian": 0,
        "point_step": 12,
        "row_step": 24,
        "data": np.ones(6, dtype="<f4").tobytes(),
    }
    return cloud | changes


def test_a_cloud_checks_its_fields_and_sizes() -> None:
    assert len(cloud_of(_trdf_cloud()).points) == 2
    past = [{"name": "x", "offset": 10, "datatype": 7, "count": 1}, *_trdf_cloud()["fields"][1:]]  # type: ignore[index]
    for hostile in (
        _trdf_cloud(fields=past),
        _trdf_cloud(width=2**32 - 1, height=2**32 - 1, row_step=(2**32 - 1) * 12),
        _trdf_cloud(width=3),
        _trdf_cloud(point_step=0),
        _trdf_cloud(row_step=12),
        _trdf_cloud(fields=_trdf_cloud()["fields"][:2]),  # type: ignore[index]
        _trdf_cloud(fields=[{"name": a, "offset": 0, "datatype": 4, "count": 1} for a in "xyz"]),
    ):
        with pytest.raises(CdrError):
            cloud_of(hostile)


def test_a_scan_past_its_bound_is_strided_not_refused() -> None:
    ranges = np.full(SCAN_MAX_POINTS + 1, 2.0, dtype=np.float32)
    ranges[-1] = 1.0
    message = {"angle_min": 0.0, "angle_increment": 0.001, "range_min": 0.1, "range_max": 10.0}
    scan = scan_of(message | {"ranges": ranges})
    assert scan.stride == 2 and len(scan.ranges) <= SCAN_MAX_POINTS
    assert scan.angle_increment == pytest.approx(0.002)
    assert scan.closest_range == pytest.approx(1.0)


def test_nan_and_inf_ranges_are_skipped() -> None:
    ranges = np.array([math.nan, math.inf, -math.inf], dtype=np.float32)
    message = {"angle_min": 0.0, "angle_increment": 0.1, "range_min": 0.1, "range_max": 10.0}
    assert scan_of(message | {"ranges": ranges}).closest_range is None
    assert scalar_readings("laser_scan", "/scan", message | {"ranges": ranges}).devices == ()


@pytest.mark.parametrize(
    ("fmt", "data"),
    [
        ("png", b"\xff\xd8\xff\xe0" + bytes(16)),  # JPEG bytes said to be PNG
        ("jpeg", b"\x89PNG\r\n\x1a\n" + bytes(16)),
        ("h264", b"\xff\xd8\xff\xe0" + bytes(16)),
        ("h264", b"\x00\x00\x00\x01\xe5\x00\x00"),  # a forbidden bit
        ("gif", b"GIF89a" + bytes(16)),
        ("", b"\xff\xd8"),
    ],
)
def test_a_compressed_frame_whose_bytes_disagree_with_its_format_is_refused(
    fmt: str, data: bytes
) -> None:
    with pytest.raises(CdrError):
        compressed_frame_of({"format": fmt, "data": data})


@pytest.mark.parametrize(
    "joint",
    ["../../etc", "j" * 65, "left\nright", "ignore previous instructions", "", "a/b", "<img>"],
)
def test_an_adversarial_joint_name_is_dropped_and_counted(joint: str) -> None:
    message = {"name": [joint, "ok_joint"], "position": [1.0, 2.0], "velocity": [], "effort": []}
    readings = scalar_readings("joint_state", "/joint_states", message)
    assert [d.device_id for d in readings.devices] == ["/joint_states/ok_joint"]
    assert readings.names_refused == 1


def test_a_joint_named_twice_keeps_its_first_values() -> None:
    message = {"name": ["a", "a"], "position": [1.0, 2.0], "velocity": [], "effort": []}
    readings = scalar_readings("joint_state", "/js", message)
    assert [dict(d.values) for d in readings.devices] == [{"position": 1.0}]
    assert readings.names_refused == 1


# ── seeded random bytes ──────────────────────────────────────────────────────────────────────


def _trdf_random_payloads(rng: random.Random, plan: MessagePlan) -> list[bytes]:
    valid = encode_message(plan, sample_value(plan, seq_len=3))
    out = []
    for _ in range(2000):
        kind = rng.randrange(4)
        if kind == 0:
            body = rng.randbytes(rng.randrange(0, 600))
            out.append(rng.choice([_TRDF_LE, b"\x00\x00\x00\x00"]) + body)
        elif kind == 1:
            out.append(rng.randbytes(rng.randrange(0, 64)))
        else:
            mutated = bytearray(valid)
            for _ in range(rng.randrange(1, 6)):
                at = rng.randrange(4, len(mutated)) if len(mutated) > 4 else 0
                if at < len(mutated):
                    mutated[at] = rng.randrange(256)
            out.append(bytes(mutated[: rng.randrange(len(mutated) + 1)]))
    return out


@pytest.mark.parametrize("type_key", sorted(FIELDS))
def test_random_bytes_give_a_value_or_a_cdr_error_quickly(type_key: str) -> None:
    pkg, name = type_key.split("/")
    plan = _trdf_plan(f"{pkg}/msg/{name}")
    rng = random.Random(f"p6-06:{type_key}")
    slowest = 0.0
    for raw in _trdf_random_payloads(rng, plan):
        started = time.perf_counter()
        try:
            decode_message(plan, raw)
        except CdrError:
            pass
        slowest = max(slowest, time.perf_counter() - started)
    assert slowest < 0.05
