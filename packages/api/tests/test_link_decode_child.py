"""SOLUSDEV-330 P10-11 (P10 spec 1.11): the live decoder child, run as a real `-I` subprocess.

Never caged here: every cage is put on by a child process a test started (argv only, its own
timeout). The robot's raw messages are taken from P6's committed fixture bag, read with P6's own
reader (the definition text from the file's summary); what the child answers is compared with
what P6's adapter gives for the same bytes, in this process, where nothing is caged."""

from __future__ import annotations

import errno
import functools
import json
import math
import os
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from mcap.reader import make_reader
from solus_api.livebench import child_cage as cg
from solus_api.livebench.recordings import convert_media as cm
from solus_api.livebench.recordings.ros2 import open_bag
from solus_api.livebench.recordings.ros2 import ros2_decode as rd
from solus_api.livebench.robot_link import link_decode_child as ldc
from solus_api.livebench.robot_link import link_decoder as ld
from solus_api.livebench.robot_link.link_types import UNIT_MAX_BYTES

_TLC_BAG = Path(__file__).parent / "fixtures" / "recordings" / "bench_mcap_plain.mcap"
_TLC_TIMEOUT_S = 60
_TLC_AT = 1_700_000_000_000_000
_TLC_FOREIGN = ("solus_api.core.db", "solus_api.core.config", "asyncpg", "httpx", "anthropic")
_TLC_FOREIGN_ROS = "rclpy"


def _tlc_lsm() -> str:
    try:
        return Path("/sys/kernel/security/lsm").read_text()
    except OSError:
        return ""


def _tlc_has_seccomp() -> bool:
    try:
        return "Seccomp:" in Path("/proc/self/status").read_text()
    except OSError:
        return False


_TLC_CAGED = pytest.mark.skipif(
    sys.platform != "linux" or not _tlc_has_seccomp() or os.geteuid() == 0,
    reason="the cage needs Linux with seccomp and a user that is not root",
)
_TLC_LANDLOCK = pytest.mark.skipif("landlock" not in _tlc_lsm(), reason="no Landlock here")


@functools.cache
def _tlc_texts() -> dict[str, str]:
    """Each type's definition text as the file's summary stores it."""
    with _TLC_BAG.open("rb") as stream:
        summary = make_reader(stream).get_summary()
    return {schema.name: schema.data.decode() for schema in summary.schemas.values()}


@functools.cache
def _tlc_messages() -> dict[str, tuple[str, tuple[bytes, ...]]]:
    """Each topic's type and its first five raw messages, read with P6's reader."""
    channels, items = open_bag(_TLC_BAG, "mcap")
    found: dict[int, list[bytes]] = {channel.index: [] for channel in channels}
    for item in items:
        if len(found[item.channel]) < 5:
            found[item.channel].append(item.data)
    return {ch.topic: (ch.type, tuple(found[ch.index])) for ch in channels}


def _tlc_run(records: bytes, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # noqa: S603 - argv only, the parent's own command
        [*ld.DECODER_COMMAND, *args], input=records, capture_output=True,
        env=dict(ld.DECODER_ENV), cwd="/", timeout=_TLC_TIMEOUT_S, check=False,
    )  # fmt: skip


def _tlc_answers(out: bytes) -> list[tuple[int, bytes]]:
    answers, at = [], 0
    while at < len(out):
        kind, length = ld.DECODER_RECORD.unpack_from(out, at)
        at += ld.DECODER_RECORD.size
        answers.append((kind, out[at : at + length]))
        at += length
    return answers


def _tlc_define(c: int, topic: str, view: ld.DecoderView = "numbers") -> bytes:
    type_name = _tlc_messages()[topic][0]
    return ld.decoder_define_record(c, topic, type_name, view, _tlc_texts()[type_name])


def _tlc_expected(topic: str, data: bytes) -> list[dict[str, Any]]:
    """What P6's adapter gives for the message (a unit only for a value the device carries)."""
    type_name = _tlc_messages()[topic][0]
    plan = rd.compile_definitions(type_name, _tlc_texts()[type_name])
    view = rd.channel_view(type_name, plan)
    readings = rd.scalar_readings(view, topic, rd.decode_message(plan, data))
    return [
        {
            "device_id": device.device_id,
            "values": dict(device.values),
            "units": {k: v for k, v in device.units.items() if k in device.values},
        }
        for device in readings.devices
        if device.values
    ]


def _tlc_json(kind: int, body: bytes, expected_kind: int) -> dict[str, Any]:
    assert kind == expected_kind
    parsed: dict[str, Any] = json.loads(body)
    return parsed


_TLC_NUMBERS = ("/joint_states", "/imu/data", "/battery/voltage", "/cmd_vel", "/scan")


@pytest.mark.parametrize("topic", _TLC_NUMBERS)
def test_numbers_decode_to_the_devices_signals_and_units_p6_gives(topic: str) -> None:
    messages = _tlc_messages()[topic][1][:3]
    records = _tlc_define(7, topic) + b"".join(
        ld.decoder_unit_record(ld.DECODER_IN_MESSAGE, 7, _TLC_AT + i, data)
        for i, data in enumerate(messages)
    )
    done = _tlc_run(records)
    assert done.returncode == 0
    answers = _tlc_answers(done.stdout)
    assert _tlc_json(*answers[0], ld.DECODER_OUT_READINGS) == {"c": 7, "at_us": 0, "devices": []}
    for i, (data, answer) in enumerate(zip(messages, answers[1:], strict=True)):
        readings = _tlc_json(*answer, ld.DECODER_OUT_READINGS)
        assert readings == {"c": 7, "at_us": _TLC_AT + i, "devices": _tlc_expected(topic, data)}
        assert readings["devices"]


def test_a_joint_state_gives_one_device_a_joint_named_topic_slash_joint() -> None:
    data = _tlc_messages()["/joint_states"][1][0]
    records = _tlc_define(1, "/joint_states") + ld.decoder_unit_record(
        ld.DECODER_IN_MESSAGE, 1, _TLC_AT, data
    )
    readings = _tlc_json(*_tlc_answers(_tlc_run(records).stdout)[1], ld.DECODER_OUT_READINGS)
    names = sorted(device["device_id"] for device in readings["devices"])
    joints = ("arm", "wheel_left_joint", "wheel_right_joint")
    assert names == [f"/joint_states/{joint}" for joint in joints]
    assert set(readings["devices"][0]["values"]) <= {"position", "velocity", "effort"}


def test_a_laser_scan_gives_p6_scan_bytes_then_its_closest_range() -> None:
    data = _tlc_messages()["/scan"][1][0]
    records = _tlc_define(2, "/scan", "scan") + ld.decoder_unit_record(
        ld.DECODER_IN_MESSAGE, 2, _TLC_AT, data
    )
    answers = _tlc_answers(_tlc_run(records).stdout)
    type_name = _tlc_messages()["/scan"][0]
    plan = rd.compile_definitions(type_name, _tlc_texts()[type_name])
    scan = rd.scan_of(rd.decode_message(plan, data))
    packed = cm.pack_scan(scan.angle_min, scan.angle_increment, scan.ranges,
                          range_min=scan.range_min, range_max=scan.range_max)  # fmt: skip
    assert answers[1] == (ld.DECODER_OUT_SCAN, packed)
    readings = _tlc_json(*answers[2], ld.DECODER_OUT_READINGS)
    assert readings["devices"] == _tlc_expected("/scan", data)
    assert readings["devices"][0]["values"]["closest_range"] == pytest.approx(1.0)
    assert len(answers) == 3


def _tlc_jpegs() -> list[bytes]:
    topic = "/camera/image/compressed"
    type_name, messages = _tlc_messages()[topic]
    plan = rd.compile_definitions(type_name, _tlc_texts()[type_name])
    return [rd.compressed_frame_of(rd.decode_message(plan, data)).data for data in messages[:2]]


def test_a_jpeg_still_gives_frame_measures_numbers() -> None:
    first, second = _tlc_jpegs()
    records = ld.decoder_unit_record(ld.DECODER_IN_STILL, 9, _TLC_AT, first)
    records += ld.decoder_unit_record(ld.DECODER_IN_STILL, 9, _TLC_AT + 1, second)
    answers = _tlc_answers(_tlc_run(records).stdout)
    one, two = cm.normalise_picture(first), cm.normalise_picture(second)
    for at, answer, values in (
        (_TLC_AT, answers[0], cm.frame_measures(one, previous=None, frame_rate=None)),
        (_TLC_AT + 1, answers[1], cm.frame_measures(two, previous=one, frame_rate=None)),
    ):
        measures = _tlc_json(*answer, ld.DECODER_OUT_MEASURES)
        units = {name: cm.MEASURE_UNITS[name] for name in values}
        assert measures == {"c": 9, "at_us": at, "values": values, "units": units}
        assert "frame_rate" not in measures["values"]


def _tlc_refusal_case(case: str) -> bytes:
    unit = ld.decoder_unit_record
    if case == "too_large":
        return unit(ld.DECODER_IN_MESSAGE, 4, _TLC_AT, bytes(UNIT_MAX_BYTES + 1))
    if case == "definition":
        return ld.decoder_define_record(4, "/odd", "pkg/msg/Odd", "numbers", "not { a definition")
    if case == "no_text":
        return ld.decoder_define_record(4, "/odd", "pkg/msg/Odd", "numbers", None)
    if case == "undefined":
        return unit(ld.DECODER_IN_MESSAGE, 4, _TLC_AT, b"\x00\x01\x00\x00" + bytes(8))
    if case == "name":
        type_name = _tlc_messages()["/battery/voltage"][0]
        text = _tlc_texts()[type_name]
        return ld.decoder_define_record(4, "/battery volts!", type_name, "numbers", text)
    if case == "view":
        return _tlc_define(4, "/battery/voltage", "scan")
    if case == "time":
        return _tlc_define(4, "/battery/voltage") + unit(
            ld.DECODER_IN_MESSAGE, 4, -1, _tlc_messages()["/battery/voltage"][1][0]
        )
    return unit(ld.DECODER_IN_STILL, 4, _TLC_AT, b"\xff\xd8\xff" + b"not a picture")


_TLC_REFUSALS = (
    ("too_large", "too_large"), ("definition", "definition"), ("no_text", "definition"),
    ("undefined", "undefined"), ("name", "name"), ("view", "view"), ("time", "time"),
    ("picture", "picture"),
)  # fmt: skip


@pytest.mark.parametrize(("case", "word"), _TLC_REFUSALS)
def test_a_bad_record_is_refused_alone_and_the_child_goes_on(case: str, word: str) -> None:
    after = _tlc_define(5, "/battery/voltage")
    done = _tlc_run(_tlc_refusal_case(case) + after)
    assert done.returncode == 0
    answers = _tlc_answers(done.stdout)
    assert _tlc_json(*answers[-2], ld.DECODER_OUT_REFUSED) == {"c": 4, "reason": word}
    assert _tlc_json(*answers[-1], ld.DECODER_OUT_READINGS) == {"c": 5, "at_us": 0, "devices": []}


def test_a_message_whose_value_is_nan_gives_no_packet_carrying_it() -> None:
    nan = b"\x00\x01\x00\x00" + struct.pack("<d", math.nan)
    records = _tlc_define(3, "/battery/voltage") + ld.decoder_unit_record(
        ld.DECODER_IN_MESSAGE, 3, _TLC_AT, nan
    )
    answers = _tlc_answers(_tlc_run(records).stdout)
    assert _tlc_json(*answers[1], ld.DECODER_OUT_READINGS)["devices"] == []


def _tlc_reading(device_id: str, values: dict[str, float]) -> rd.DeviceReading:
    return rd.DeviceReading(device_id, values, {})


@pytest.mark.parametrize(
    ("case", "word"),
    [("nan", "not_finite"), ("signals", "too_many_signals"), ("device", "name"),
     ("devices", "too_many_devices"), ("signal_name", "name"), ("fine", None)],
)  # fmt: skip
def test_the_child_refuses_readings_past_the_parents_bounds(case: str, word: str | None) -> None:
    """The bounds P6's views already keep, held again before a record leaves the child."""
    one = _tlc_reading("/imu", {"x": 1.0})
    devices = {
        "nan": [_tlc_reading("/imu", {"x": math.nan})],
        "signals": [_tlc_reading("/imu", {f"s{i}": 1.0 for i in range(257)})],
        "device": [_tlc_reading("/imu data", {"x": 1.0})],
        "devices": [one] * 65,
        "signal_name": [_tlc_reading("/imu", {"9x": 1.0})],
        "fine": [one] * 64,
    }[case]
    assert ldc.refusal_of_readings(rd.ViewReadings(tuple(devices))) == word


def test_the_childs_imports_leave_the_api_and_ros_out() -> None:
    probe = (
        "import json, sys\n"
        "import solus_api.livebench.robot_link.link_decode_child\n"
        "print(json.dumps(sorted(sys.modules)))\n"
    )
    done = subprocess.run(  # noqa: S603 - argv only
        [sys.executable, "-I", "-c", probe], capture_output=True, env=dict(ld.DECODER_ENV),
        cwd="/", timeout=_TLC_TIMEOUT_S, check=True,
    )  # fmt: skip
    loaded = set(json.loads(done.stdout))
    assert "solus_api.livebench.recordings.ros2.ros2_decode" in loaded
    assert not loaded & {*_TLC_FOREIGN, _TLC_FOREIGN_ROS}


def test_the_end_of_input_ends_the_child_and_arguments_not_the_parents_are_refused() -> None:
    assert _tlc_run(b"").returncode == 0
    assert _tlc_run(b"", "anything").returncode == 2
    assert _tlc_run(b"\x09\x00\x00\x00\x00").returncode == 2  # a kind the parent never sends


def _tlc_selftest(tmp_path: Path, mode: str) -> subprocess.CompletedProcess[bytes]:
    outside = tmp_path / "outside.txt"
    outside.write_text("not for the child")
    (tmp_path / "made").mkdir()
    return _tlc_run(b"", "--selftest", mode, str(outside), str(tmp_path / "made"))


@_TLC_CAGED
def test_caged_the_filter_refuses_a_socket_and_an_exec(tmp_path: Path) -> None:
    done = _tlc_selftest(tmp_path, "full")
    assert done.returncode == 0
    report = json.loads(done.stdout)
    assert report["seccomp_mode"] == 2
    assert report["dumpable"] == 0
    assert report["socket"] == errno.EPERM
    assert report["execve"] == errno.EPERM
    assert report["limits"] == {
        "RLIMIT_AS": [ld.DECODER_ADDRESS_BYTES] * 2, "RLIMIT_FSIZE": [0, 0],
        "RLIMIT_NOFILE": [32, 32], "RLIMIT_NPROC": [0, 0], "RLIMIT_CORE": [0, 0],
    }  # fmt: skip


@_TLC_CAGED
@_TLC_LANDLOCK
def test_caged_landlock_reads_the_import_roots_only_and_writes_nowhere(tmp_path: Path) -> None:
    """It has no file to write: no rule gives a write right, so a file is made nowhere."""
    report = json.loads(_tlc_selftest(tmp_path, "full").stdout)
    assert report["landlock_abi"] >= 1
    assert report["read_root"] == 0
    assert report["read_outside"] == errno.EACCES
    assert report["make_file"] == errno.EACCES
    assert list((tmp_path / "made").iterdir()) == []


@_TLC_CAGED
@pytest.mark.parametrize("mode", ["no-prctl", "no-landlock"])
def test_a_cage_step_that_does_not_apply_ends_the_child_before_any_byte(
    mode: str, tmp_path: Path
) -> None:
    """`no-prctl` stands for a filter the kernel refused: exit 4, nothing answered. Without a
    Landlock ruleset applied the cage is not whole, on every kernel (K23): exit 4 too."""
    done = _tlc_selftest(tmp_path, mode)
    assert done.returncode == ld.DECODER_UNCONFINED_EXIT
    assert done.stdout == b""


def _tl11b_fake_cage(monkeypatch: pytest.MonkeyPatch, landlock: int, seccomp: bool) -> list[object]:
    """Every step that would touch this process is a fake; the list records each filter asked."""
    asked: list[object] = []

    def _tl11b_seccomp(*args: object, **kwargs: object) -> bool:
        asked.append((args, kwargs))
        return seccomp

    monkeypatch.setattr(sys, "dont_write_bytecode", sys.dont_write_bytecode)  # restored after
    monkeypatch.setattr(cg, "cage_status", lambda *_: None)
    monkeypatch.setattr(cg, "cage_privileged", lambda *_: False)
    monkeypatch.setattr(ldc, "_ldc_limits", lambda: None)
    monkeypatch.setattr(ldc, "_ldc_set", lambda *_: True)
    monkeypatch.setattr(cg, "cage_landlock", lambda *_: landlock)
    monkeypatch.setattr(cg, "cage_landlock_abi", lambda: 0)
    monkeypatch.setattr(cg, "cage_seccomp", _tl11b_seccomp)
    return asked


def test_no_landlock_applied_is_unconfined_even_where_the_kernel_has_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """K23: a kernel without Landlock leaves the import roots writable; no filter is put on."""
    asked = _tl11b_fake_cage(monkeypatch, landlock=0, seccomp=True)
    assert ldc._ldc_cage(None) == (ld.DECODER_UNCONFINED_EXIT, 0)
    assert asked == []


@pytest.mark.parametrize(
    ("seccomp", "expected"), [(True, (None, 3)), (False, (ld.DECODER_UNCONFINED_EXIT, 3))]
)
def test_with_landlock_applied_the_filter_decides(
    monkeypatch: pytest.MonkeyPatch, seccomp: bool, expected: tuple[int | None, int]
) -> None:
    asked = _tl11b_fake_cage(monkeypatch, landlock=3, seccomp=seccomp)
    assert ldc._ldc_cage(None) == expected
    assert len(asked) == 1
