"""SOLUSDEV-326 P7-T4: the LeRobot calibration file codec and its vendor-free facade."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest
from livebench.plugins.lerobot.lerobot_calibration import LerobotCalibrationFile as Codec
from livebench.plugins.lerobot.lerobot_parser import LerobotConfigParser

from livebench import local

FIXTURES = Path(__file__).parent / "fixtures" / "lerobot_calibration"
FOLLOWER = FIXTURES / "robots/so_follower/my_awesome_follower_arm.json"
LEADER = FIXTURES / "teleoperators/so_leader/bee_leader_arm.json"
ENTRY = {"id": 1, "drive_mode": 0, "homing_offset": 5, "range_min": 10, "range_max": 20}


def _doc(**motors: object) -> str:
    return json.dumps(motors, indent=4)


@pytest.mark.parametrize("path", [FOLLOWER, LEADER])
def test_round_trip_of_real_files(path: Path) -> None:
    parsed = Codec.parse(path.read_text())
    motors = [(name, entry["id"]) for name, entry in parsed.items()]
    values = {
        e["id"]: {k: e[k] for k in ("homing_offset", "range_min", "range_max")}
        for e in parsed.values()
    }
    composed = Codec.compose(values, motors)
    assert json.loads(composed) == json.loads(path.read_text())
    assert composed == path.read_text()  # draccus json: indent 4, no trailing newline


def test_compose_keeps_declaration_order_and_drive_mode_zero() -> None:
    values = {2: ENTRY | {"id": 2}, 1: ENTRY}
    composed = Codec.compose(values, [("b", 2), ("a", 1)])
    assert list(json.loads(composed)) == ["b", "a"]
    assert json.loads(composed)["a"]["drive_mode"] == 0


def test_compose_refuses_a_motor_without_values() -> None:
    with pytest.raises(ValueError, match="no calibration"):
        Codec.compose({}, [("a", 1)])


@pytest.mark.parametrize(
    ("raw", "words"),
    [
        ("[]", "JSON object"),
        ("not json", "JSON object"),
        (" " * 65537, "64 KiB"),
        (_doc(a={k: v for k, v in ENTRY.items() if k != "range_max"}), "missing"),
        (_doc(a=ENTRY | {"extra": 1}), "unknown"),
        (_doc(a=ENTRY | {"range_min": 1.5}), "integer"),
        (_doc(a=ENTRY | {"range_min": True}), "integer"),
        (_doc(a=ENTRY | {"drive_mode": 1}), "reversed drive mode"),
        (_doc(a=ENTRY | {"id": 0}), "1..253"),
        (_doc(a=ENTRY | {"id": 254}), "1..253"),
        (_doc(a=ENTRY, b=ENTRY), "repeated"),
        (_doc(a=ENTRY | {"homing_offset": 2048}), "2047"),
        (_doc(a=ENTRY | {"homing_offset": -2048}), "2047"),
        (_doc(a=ENTRY | {"range_max": 4096}), "0..4095"),
        (_doc(a=ENTRY | {"range_min": -1}), "0..4095"),
        (_doc(a=ENTRY | {"range_min": 20}), "below"),
        (_doc(a="x"), "object"),
        (json.dumps({f"m{i}": ENTRY | {"id": i + 1} for i in range(33)}), "32"),
    ],
)
def test_parse_refusals_speak_solus(raw: str, words: str) -> None:
    with pytest.raises(ValueError, match=words):
        Codec.parse(raw)


def test_parse_accepts_the_boundaries() -> None:
    edge = {"id": 253, "drive_mode": 0, "homing_offset": -2047, "range_min": 0, "range_max": 4095}
    assert Codec.parse(_doc(a=edge)) == {"a": edge}


def test_suggested_path() -> None:
    assert (
        Codec.suggested_path("robots", "so_follower", "my arm")
        == "calibration/robots/so_follower/my_arm.json"
    )
    assert (
        Codec.suggested_path("teleoperators", "so_leader", "bee")
        == "calibration/teleoperators/so_leader/bee.json"
    )
    assert Codec.suggested_path("robots", "../x", "..") == "calibration/robots/_x/unnamed.json"
    with pytest.raises(ValueError, match="robots"):
        Codec.suggested_path("elsewhere", "a", "b")


def test_facade_compose_and_parse() -> None:
    params = {"lerobot_name": "so_leader", "lerobot_kind": "teleoperators"}
    values = {1: {"homing_offset": 5, "range_min": 10, "range_max": 20, "full_turn": 1}}
    out = local.compose_calibration_file("lerobot", params, [{"name": "a", "id": 1}], values, "bee")
    assert out is not None
    assert out["path"] == "calibration/teleoperators/so_leader/bee.json"
    assert out["sha256"] == hashlib.sha256(out["content"].encode()).hexdigest()
    assert local.parse_calibration_file("lerobot", out["content"]) == {"motors": {"a": ENTRY}}


def test_facade_without_codec_or_with_bad_input() -> None:
    assert local.compose_calibration_file("generic", {}, [], {}, "x") is None
    assert local.parse_calibration_file("generic", "{}") is None
    with pytest.raises(ValueError, match="JSON object"):
        local.parse_calibration_file("lerobot", "[]")
    with pytest.raises(ValueError, match="LeRobot"):
        local.compose_calibration_file("lerobot", {}, [], {}, "x")


def test_parser_declares_the_codec() -> None:
    assert LerobotConfigParser.calibration_file is Codec


_LOADER = (
    "import sys, draccus\n"
    "from lerobot.motors import MotorCalibration\n"
    "with draccus.config_type('json'):\n"
    "    out = draccus.load(dict[str, MotorCalibration], open(sys.argv[1]))\n"
    "print(len(out))\n"
)


@pytest.mark.skipif(
    not os.environ.get("SOLUS_TEST_LEROBOT_PYTHON"), reason="SOLUS_TEST_LEROBOT_PYTHON unset"
)
def test_lerobots_own_loader_reads_the_composed_file(tmp_path: Path) -> None:
    parsed = Codec.parse(FOLLOWER.read_text())
    values = {e["id"]: e for e in parsed.values()}
    target = tmp_path / "composed.json"
    target.write_text(Codec.compose(values, [(n, e["id"]) for n, e in parsed.items()]))
    done = subprocess.run(  # noqa: S603 - argv only, interpreter named by the test operator
        [os.environ["SOLUS_TEST_LEROBOT_PYTHON"], "-I", "-c", _LOADER, str(target)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={"HF_HOME": str(tmp_path / "hf"), "PATH": os.environ.get("PATH", "")},
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == str(len(parsed))
