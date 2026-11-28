"""SOLUSDEV-330 P6 review round 2 (findings 3, 4): the child's output is consistent by construction
with the parent's `sensor_kind` check. A device that keeps camera or lidar sensor rows is listed
as that kind; a device listed raw has no sensor row. A real MCAP bag goes through the child's
`convert()` and its output through the parent's own validation (`_cv_checked`).
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from mcap.writer import Writer
from PIL import Image
from recording_cdr import definition_text, encode_message
from solus_api.livebench.recordings import convert_child as cc
from solus_api.livebench.recordings import converter as cv
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings.ros2.ros2_decode import compile_definitions

_TCCK_T0 = 1_795_000_000_000_000_000  # ns, 2026
_TCCK_MS = 1_000_000
_TCCK_STATUS = "pkg/msg/Status"
_TCCK_LEAVES = 256
_TCCK_FULL = it.MAX_SIGNALS_RUN // _TCCK_LEAVES  # status topics that fill the run's pairs
_TCCK_IMAGE = "sensor_msgs/msg/CompressedImage"
_TCCK_SCAN = "sensor_msgs/msg/LaserScan"
_TCCK_HEADER = {"stamp": {"sec": 0, "nanosec": 0}, "frame_id": "f"}

_Schema = tuple[str, str, bytes]
_Message = tuple[int, int, bytes]


def _tcck_status_text(_key: str) -> str:
    return "".join(f"float64 f{i}\n" for i in range(_TCCK_LEAVES))


def _tcck_schema(type_name: str) -> tuple[_Schema, Any]:
    source = _tcck_status_text if type_name == _TCCK_STATUS else None
    text = definition_text(type_name, source=source)
    return (type_name, "ros2msg", text.encode()), compile_definitions(type_name, text)


def _tcck_jpeg() -> bytes:
    picture = io.BytesIO()
    Image.new("RGB", (32, 24), (90, 90, 90)).save(picture, "JPEG")
    return picture.getvalue()


def _tcck_bag(
    path: Path, topics: Sequence[tuple[str, str]], messages: Sequence[tuple[int, dict[str, Any]]]
) -> Path:
    """An MCAP of `topics` (topic, type) and `messages` (position, value), 300 ms apart."""
    stream = io.BytesIO()
    writer = Writer(stream, chunk_size=1024 * 1024)
    writer.start(profile="ros2", library="tcck")
    ids, plans = [], []
    for topic, type_name in topics:
        schema, plan = _tcck_schema(type_name)
        ids.append(writer.register_channel(topic, "cdr", writer.register_schema(*schema)))
        plans.append(plan)
    for step, (position, value) in enumerate(messages):
        at = _TCCK_T0 + step * 300 * _TCCK_MS
        writer.add_message(ids[position], at, encode_message(plans[position], value), at)
    writer.finish()
    path.write_bytes(stream.getvalue())
    return path


def _tcck_statuses(count: int) -> tuple[list[tuple[str, str]], list[tuple[int, dict[str, Any]]]]:
    """`count` status topics of 256 numeric leaves each, one message each."""
    topics = [(f"/s{i:02d}", _TCCK_STATUS) for i in range(count)]
    values = {f"f{k}": float(k) for k in range(_TCCK_LEAVES)}
    return topics, [(i, values) for i in range(count)]


def _tcck_picture(fmt: str, data: bytes) -> dict[str, Any]:
    return {"header": _TCCK_HEADER, "format": fmt, "data": data}


def _tcck_scan() -> dict[str, Any]:
    return {
        "header": _TCCK_HEADER, "angle_min": -1.0, "angle_max": 1.0, "angle_increment": 0.25,
        "time_increment": 0.0, "scan_time": 0.1, "range_min": 0.1, "range_max": 10.0,
        "ranges": [1.0 + i / 10 for i in range(9)], "intensities": [],
    }  # fmt: skip


def _tcck_convert(tmp_path: Path, bag: Path) -> tuple[cv.Converted, UUID]:
    """The child's output of `bag`, as the parent accepts it (None fails the test)."""
    out, run_id = tmp_path / "out", uuid4()
    assert cc.convert(bag, out, run_id, "mcap") == cc.EXIT_CONVERTED
    try:
        answer = cv._cv_validated(cv._cv_place(out), run_id)
    except cv._CvRefusedError as exc:
        pytest.fail(f"the parent refused the child's own output: check {exc.args[0]}")
    return answer, run_id


def _tcck_channel(answer: cv.Converted, device_id: str) -> it.RecordingChannel:
    return next(c for c in answer.result.channels if c.device_id == device_id)


def _tcck_rows(answer: cv.Converted, device_id: str) -> list[str]:
    rows: list[str] = [s.kind for s in answer.result.sensors if s.device_id == device_id]
    return rows + [s.kind for s in answer.manifest.sensors if s.device_id == device_id]


def _tcck_consistent(answer: cv.Converted) -> None:
    """No device listed raw or scalar has a sensor row; every row names a device of its kind."""
    kinds = {c.device_id: c.kind for c in answer.result.channels}
    stated = [(s.device_id, s.kind) for s in answer.result.sensors]
    stated += [(s.device_id, s.kind) for s in answer.manifest.sensors]
    assert all(kinds[device] == kind for device, kind in stated)


@pytest.mark.parametrize(
    ("type_name", "value", "kind"),
    [
        (_TCCK_IMAGE, _tcck_picture("jpeg", _tcck_jpeg()), "camera"),
        (_TCCK_SCAN, _tcck_scan(), "lidar"),
    ],
)
def test_a_media_device_past_the_runs_pairs_keeps_its_kind_and_the_parent_files_it(
    tmp_path: Path, type_name: str, value: dict[str, Any], kind: str
) -> None:
    """4,096 pairs held by 16 status topics: the camera's (lidar's) new measure pairs find no
    room and are dropped; the device stays a camera (lidar) with its rows, and the parent accepts
    the result (before: the device turned raw `too_many_signals`, refused `sensor_kind`)."""
    topics, messages = _tcck_statuses(_TCCK_FULL)
    media = len(topics)
    bag = _tcck_bag(
        tmp_path / "a.mcap", [*topics, ("/media", type_name)], [*messages, *[(media, value)] * 3]
    )
    answer, _run = _tcck_convert(tmp_path, bag)
    channel = _tcck_channel(answer, "/media")
    assert (channel.kind, channel.reason, channel.count) == (kind, None, 3)
    assert _tcck_rows(answer, "/media") and set(_tcck_rows(answer, "/media")) == {kind}
    assert all(_tcck_channel(answer, t).kind == "scalar" for t, _type in topics)
    _tcck_consistent(answer)


def test_a_scalar_device_past_the_runs_pairs_still_turns_raw(tmp_path: Path) -> None:
    """The 17th status topic's pairs find no room: it turns raw `too_many_signals`, as before,
    with no sensor row, and the parent accepts the result."""
    topics, messages = _tcck_statuses(_TCCK_FULL + 1)
    answer, _run = _tcck_convert(tmp_path, _tcck_bag(tmp_path / "a.mcap", topics, messages))
    last = _tcck_channel(answer, topics[-1][0])
    assert (last.kind, last.reason, last.signals) == ("raw", "too_many_signals", [])
    assert _tcck_channel(answer, topics[0][0]).kind == "scalar"
    assert not answer.result.sensors
    _tcck_consistent(answer)


def test_a_camera_mixing_jpeg_and_an_h264_unit_with_no_sps_is_raw_with_no_row(
    tmp_path: Path,
) -> None:
    """A CompressedImage channel of JPEG pictures and one H.264 key unit with no SPS turns raw
    `no_key_unit`: its picture rows and their files are left out, so the parent's kind, file
    and byte checks all agree; another camera keeps its rows (before: refused `sensor_kind`)."""
    jpeg, h264 = _tcck_jpeg(), b"\x00\x00\x00\x01\x65\x88\x84\x00\x33\xff"
    topics = [("/cam", _TCCK_IMAGE), ("/cam2", _TCCK_IMAGE)]
    messages = [(0, _tcck_picture("jpeg", jpeg)), (1, _tcck_picture("jpeg", jpeg))]
    messages += [(0, _tcck_picture("jpeg", jpeg)), (0, _tcck_picture("h264", h264))]
    messages += [(0, _tcck_picture("jpeg", jpeg)), (1, _tcck_picture("jpeg", jpeg))]
    answer, run_id = _tcck_convert(tmp_path, _tcck_bag(tmp_path / "a.mcap", topics, messages))
    cam, cam2 = _tcck_channel(answer, "/cam"), _tcck_channel(answer, "/cam2")
    assert (cam.kind, cam.reason) == ("raw", "no_key_unit")
    assert _tcck_rows(answer, "/cam") == []
    assert (cam2.kind, cam2.reason) == ("camera", None)
    assert set(_tcck_rows(answer, "/cam2")) == {"camera"}
    totals = answer.result.sensor_devices
    assert totals is not None and [t.device_id for t in totals] == ["/cam2"]
    files = {p.name for p in answer.out_dir.iterdir()} - {"result.json", "manifest.json"}
    listed = {s.file for s in answer.result.segments}
    assert files == listed | {s.segment.file for s in answer.result.sensors}
    assert all(str(run_id) in name for name in files)
    _tcck_consistent(answer)
