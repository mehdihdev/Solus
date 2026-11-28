"""The robot link's shared shapes: bounds, control lines, row facts (P10-02, spec 1.2, 1.7).

Every control line from the robot is untrusted: each model forbids extra keys, bounds every
list and string, and keeps P6's name grammar. The randoms a line carries (the session key,
the laptop's salt) never appear in a `repr` or in a validation error's text.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import BaseModel, ValidationError
from solus_api.livebench.robot_link import link_errors
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link.link_types import (
    DISTROS,
    ENCODER_WORDS,
    INSTALL_STREAMER,
    LAPTOP_LINE,
    MAX_CAMERAS,
    RMWS,
    STREAMER_LINE,
    EncoderWord,
    LinkOpen,
    LinkRowFacts,
    RobotRecordingOut,
    RobotRecordingsOut,
    StreamerHello,
    StreamerOpened,
)
from solus_api.livebench.runs import recording_types as rt

RUN = "5b4f1f0e-4a8b-4c1e-9a55-2b3c4d5e6f70"
BRAIN = "0c1d2e3f-4a5b-4c6d-8e7f-8091a2b3c4d5"
SESSION_KEY = "3f" * 32
SALT = "a5" * 32
SHA = "0123456789abcdef" * 4


def _tlt_hello() -> dict[str, Any]:
    return {
        "v": 1,
        "sha": SHA,
        "mode": "link",
        "py": [3, 8, 10],
        "time_ns": 1_763_900_000 * 10**9,
        "mono_ns": 12_345,
        "cipher": "chacha20poly1305",
        "distros": ["humble"],
        "encoders": {"h264": "x264", "vp8": True, "jpeg": True},
        "cams": ["/dev/video0"],
        "can": ["can0", "vcan12", "slcan3"],
        "disk_free": 10**10,
        "rec_used": 0,
        "leftovers": [
            {
                "run": RUN,
                "bytes": 10,
                "segments": 1,
                "complete": False,
                "started_us": 1_763_900_000_000_000,
            }
        ],
    }


def _tlt_open() -> dict[str, Any]:
    return {
        "op": "open",
        "link_id": "00112233aabbccdd",
        "laptop_salt": SALT,
        "carrier": "udp",
        "want": [
            {
                "c": 0,
                "topic": "/joint_states",
                "type": "sensor_msgs/msg/JointState",
                "kind": "numbers",
                "rate_hz": 200,
            },
            {
                "c": 1,
                "topic": "/scan",
                "type": "sensor_msgs/msg/LaserScan",
                "kind": "scan",
                "rate_hz": 10,
            },
        ],
        "cams": [{"c": 2, "dev": "/dev/video0", "width": 1280, "height": 720, "fps": 30}],
        "images": [{"c": 3, "topic": "/camera/image_raw", "width": 640, "height": 480, "fps": 15}],
        "can": [{"c": 4, "iface": "can0"}],
        "lib": {"c": 5, "port": 5_005},
    }


def _tlt_opened() -> dict[str, Any]:
    return {
        "op": "opened",
        "session_key": SESSION_KEY,
        "udp_port": 40_001,
        "video": [
            {
                "c": 2,
                "encoder": "x264",
                "codec": "avc1.42E01F",
                "width": 1280,
                "height": 720,
                "fps": 30,
            }
        ],
        "refused": [{"c": 3, "reason": "encoder_unusable"}],
    }


_TLT_LAPTOP: dict[str, dict[str, Any]] = {
    "offer": {
        "op": "offer",
        "ros": {
            "distro": "jazzy",
            "domain": 7,
            "rmw": "rmw_zenoh_cpp",
            "workspace": "/home/robot/ros2_ws",
        },
    },
    "defs": {"op": "defs", "types": ["sensor_msgs/msg/Imu"]},
    "open": _tlt_open(),
    "ping": {"op": "ping"},
    "hb": {"op": "hb"},
    "carrier": {"op": "carrier", "to": "ssh"},
    "record": {"op": "record", "run": RUN},
    "record_stop": {"op": "record_stop", "run": RUN},
    "rec_list": {"op": "rec_list", "run": RUN},
    "rec_read": {"op": "rec_read", "run": RUN, "name": "000001.mcap", "offset": 0, "n": 524_288},
    "rec_done": {"op": "rec_done", "run": RUN, "name": "000001.mcap", "sha256": SHA},
    "rec_delete": {"op": "rec_delete", "run": RUN},
    "bye": {"op": "bye"},
}

_TLT_STREAMER: dict[str, dict[str, Any]] = {
    "offered": {
        "op": "offered",
        "topics": [{"topic": "/imu", "type": "sensor_msgs/msg/Imu", "pubs": 1}],
        "refused": [{"topic": "/odd", "reason": "two_types"}],
        "workspace_used": True,
    },
    "defs": {
        "op": "defs",
        "defs": [
            {"type": "sensor_msgs/msg/Imu", "text": "float64 x"},
            {"type": "a/msg/B", "text": None},
        ],
    },
    "opened": _tlt_opened(),
    "pong": {"op": "pong", "time_ns": 1_763_900_000 * 10**9},
    "carrier": {"op": "carrier", "to": "udp"},
    "recording": {"op": "recording", "run": RUN, "ok": False, "reason": "busy"},
    "recorded": {"op": "recorded", "run": RUN, "segments": 3, "bytes": 1000, "stopped": None},
    "rec_list": {
        "op": "rec_list",
        "run": RUN,
        "complete": True,
        "segments": [{"name": "000000.mcap", "size": 10, "sha256": SHA}],
    },
    "rec_data": {
        "op": "rec_data",
        "run": RUN,
        "name": "000000.mcap",
        "offset": 0,
        "data": "AAEC",
        "sha256": SHA,
    },
    "rec_done": {"op": "rec_done", "run": RUN, "name": "000000.mcap", "removed": True},
    "rec_deleted": {"op": "rec_deleted", "run": RUN, "removed": 2},
    "counters": {
        "op": "counters",
        "sent": 9,
        "sent_udp": 8,
        "sent_ssh": 1,
        "drops": {"queue": 0, "budget": 1, "reader": 0},
        "rec": {"state": "on", "run": RUN, "bytes": 10, "reason": None},
        "enc": [{"c": 2, "cpu_pct": 37.5, "fps": 29.9}],
    },
    "error": {"op": "error", "code": "protocol"},
}


def _tlt_laptop(line: dict[str, Any]) -> BaseModel:
    model: BaseModel = LAPTOP_LINE.validate_json(json.dumps(line))
    return model


def _tlt_streamer(line: dict[str, Any]) -> BaseModel:
    model: BaseModel = STREAMER_LINE.validate_json(json.dumps(line))
    return model


def _tlt_hello_model(line: dict[str, Any]) -> StreamerHello:
    return StreamerHello.model_validate_json(json.dumps(line))


def _tlt_with(base: dict[str, Any], path: tuple[str | int, ...], value: Any) -> dict[str, Any]:
    out: dict[str, Any] = json.loads(json.dumps(base))
    target: Any = out
    for step in path[:-1]:
        target = target[step]
    target[path[-1]] = value
    return out


# --- every control model: valid, extra keys --------------------------------------------------


@pytest.mark.parametrize("op", sorted(_TLT_LAPTOP))
def test_every_laptop_line_parses_and_refuses_an_extra_key(op: str) -> None:
    line = _TLT_LAPTOP[op]
    assert _tlt_laptop(line).model_dump()["op"] == line["op"]
    with pytest.raises(ValidationError):
        _tlt_laptop({**line, "extra": 1})


@pytest.mark.parametrize("op", sorted(_TLT_STREAMER))
def test_every_streamer_line_parses_and_refuses_an_extra_key(op: str) -> None:
    line = _TLT_STREAMER[op]
    assert _tlt_streamer(line).model_dump()["op"] == line["op"]
    with pytest.raises(ValidationError):
        _tlt_streamer({**line, "extra": 1})


@pytest.mark.parametrize(
    ("side", "op", "path"),
    [
        ("laptop", "offer", ("ros",)),
        ("laptop", "open", ("want", 0)),
        ("laptop", "open", ("cams", 0)),
        ("laptop", "open", ("lib",)),
        ("streamer", "opened", ("video", 0)),
        ("streamer", "counters", ("drops",)),
        ("streamer", "counters", ("rec",)),
        ("streamer", "rec_list", ("segments", 0)),
        ("streamer", "offered", ("topics", 0)),
    ],
)
def test_a_nested_extra_key_is_refused(side: str, op: str, path: tuple[str | int, ...]) -> None:
    table = _TLT_LAPTOP if side == "laptop" else _TLT_STREAMER
    line = json.loads(json.dumps(table[op]))
    target: Any = line
    for step in path:
        target = target[step]
    target["extra"] = 1
    parse = _tlt_laptop if side == "laptop" else _tlt_streamer
    with pytest.raises(ValidationError):
        parse(line)


def test_the_hello_parses_and_refuses_an_extra_key() -> None:
    hello = _tlt_hello_model(_tlt_hello())
    assert hello.cipher == "chacha20poly1305"
    with pytest.raises(ValidationError):
        _tlt_hello_model({**_tlt_hello(), "extra": 1})
    with pytest.raises(ValidationError):
        _tlt_hello_model(_tlt_with(_tlt_hello(), ("leftovers", 0, "extra"), 1))


def test_an_unknown_op_and_a_wrong_type_are_refused() -> None:
    with pytest.raises(ValidationError):
        _tlt_laptop({"op": "exec", "cmd": "rm"})
    with pytest.raises(ValidationError):
        _tlt_streamer({"op": "offer", "ros": {"distro": "jazzy"}})  # a laptop op from the robot
    with pytest.raises(ValidationError):
        _tlt_streamer(_tlt_with(_TLT_STREAMER["recorded"], ("segments",), "3"))  # strict


# --- bounds -------------------------------------------------------------------------------

_TLT_LONG_TOPIC = "/" + "a" * rt.TOPIC_MAX_CHARS


@pytest.mark.parametrize(
    ("op", "path", "value"),
    [
        (
            "open",
            ("want",),
            [
                {"c": i, "topic": f"/t{i}", "type": "a/msg/B", "kind": "numbers", "rate_hz": 1}
                for i in range(lt.MAX_TOPICS + 1)
            ],
        ),
        (
            "open",
            ("cams",),
            [
                {"c": 10 + i, "dev": f"/dev/video{i}", "width": 640, "height": 480, "fps": 30}
                for i in range(MAX_CAMERAS + 1)
            ],
        ),
        (
            "open",
            ("images",),
            [
                {"c": 10 + i, "topic": f"/i{i}", "width": 640, "height": 480, "fps": 30}
                for i in range(MAX_CAMERAS + 1)
            ],
        ),
        ("open", ("can",), [{"c": 10 + i, "iface": f"can{i}"} for i in range(lt.MAX_CAN + 1)]),
        ("open", ("link_id",), "00112233aabbccd"),
        ("open", ("link_id",), "00112233AABBCCDD"),
        ("open", ("laptop_salt",), SALT[:-1]),
        ("open", ("laptop_salt",), SALT.upper()),
        ("open", ("want", 0, "c"), 1024),
        ("open", ("want", 0, "c"), -1),
        ("open", ("want", 0, "c"), 1),  # the same index twice
        ("open", ("want", 0, "rate_hz"), lt.NUMBERS_MAX_HZ + 1),
        ("open", ("want", 0, "rate_hz"), 0),
        ("open", ("want", 1, "rate_hz"), 11),  # a scan past P6's rate
        ("open", ("want", 1, "kind"), "points"),  # a cloud at 10 Hz
        ("open", ("want", 0, "topic"), _TLT_LONG_TOPIC),
        ("open", ("want", 0, "type"), "a/" + "b" * rt.TYPE_MAX_CHARS),
        ("open", ("cams", 0, "width"), 1281),
        ("open", ("cams", 0, "height"), 15),
        ("open", ("cams", 0, "fps"), 61),
        ("open", ("carrier",), "tcp"),
        ("defs", ("types",), [f"a/msg/T{i}" for i in range(lt.MAX_TYPES + 1)]),
        ("offer", ("ros", "workspace"), "/" + "w" * 512),
        ("offer", ("ros", "workspace"), "relative/ws"),
        ("offer", ("ros", "workspace"), "/home/r/../etc"),
        ("offer", ("ros", "workspace"), "/home/r/my ws"),
        ("offer", ("ros", "workspace"), "/home/r/ws;x"),
        ("offer", ("ros", "workspace"), "/home/$USER/ws"),
        ("offer", ("ros", "workspace"), "/home/r/'ws'"),
        ("offer", ("ros", "workspace"), "/home/r/ws\\x"),
        ("offer", ("ros", "workspace"), "/home/r/ws\n"),
        ("offer", ("ros", "distro"), "foxy"),
        ("offer", ("ros", "rmw"), "rmw_other"),
        ("offer", ("ros", "domain"), 233),
        ("rec_read", ("n",), 0),
        ("rec_read", ("n",), lt.REC_READ_MAX + 1),
        ("rec_read", ("offset",), -1),
        ("rec_read", ("name",), "../000001.mcap"),
        ("rec_done", ("sha256",), SHA[:-1]),
    ],
)
def test_laptop_lines_past_their_bounds_are_refused(
    op: str, path: tuple[str | int, ...], value: Any
) -> None:
    with pytest.raises(ValidationError):
        _tlt_laptop(_tlt_with(_TLT_LAPTOP[op], path, value))


def test_a_link_may_not_ask_for_more_cameras_or_lidars_than_its_bounds() -> None:
    line = _tlt_open()
    line["images"] = [
        {"c": 10 + i, "topic": f"/i{i}", "width": 640, "height": 480, "fps": 30}
        for i in range(MAX_CAMERAS)
    ]  # with the one camera: five videos
    with pytest.raises(ValidationError):
        _tlt_laptop(line)
    line = _tlt_open()
    line["want"] += [
        {"c": 20 + i, "topic": f"/s{i}", "type": "a/msg/B", "kind": "scan", "rate_hz": 5}
        for i in range(lt.MAX_LIDARS)
    ]
    with pytest.raises(ValidationError):
        _tlt_laptop(line)


@pytest.mark.parametrize(
    ("op", "path", "value"),
    [
        (
            "offered",
            ("topics",),
            [{"topic": f"/t{i}", "type": "a/msg/B", "pubs": 1} for i in range(513)],
        ),
        ("offered", ("refused",), [{"topic": f"/t{i}", "reason": "two_types"} for i in range(513)]),
        ("offered", ("refused", 0, "reason"), "Two Types"),
        ("defs", ("defs", 0, "text"), "x" * (lt.DEFINITION_MAX_BYTES + 1)),
        ("defs", ("defs", 0, "text"), "é" * (lt.DEFINITION_MAX_BYTES // 2 + 1)),
        (
            "defs",
            ("defs",),
            [{"type": f"a/msg/T{i}", "text": None} for i in range(lt.MAX_TYPES + 1)],
        ),
        ("opened", ("session_key",), SESSION_KEY.upper()),
        ("opened", ("session_key",), SESSION_KEY[:-2]),
        ("opened", ("udp_port",), 0),
        ("opened", ("udp_port",), 65_536),
        (
            "opened",
            ("video",),
            [
                {"c": i, "encoder": "vp8", "codec": "vp8", "width": 640, "height": 480, "fps": 30}
                for i in range(MAX_CAMERAS + 1)
            ],
        ),
        ("opened", ("video", 0, "encoder"), "h265"),
        ("opened", ("video", 0, "codec"), "avc1.zz0000"),
        ("opened", ("video", 0, "codec"), "text/html"),
        (
            "rec_list",
            ("segments",),
            [
                {"name": f"{i:06d}.mcap", "size": 1, "sha256": SHA}
                for i in range(lt.ROBOT_SEGMENTS + 1)
            ],
        ),
        ("rec_list", ("segments", 0, "name"), "000000.mcap.sh"),
        ("rec_list", ("segments", 0, "size"), lt.ROBOT_SEGMENT_MAX + 1),
        ("rec_data", ("data",), "A" * (4 * ((lt.REC_READ_MAX + 2) // 3) + 4)),
        ("rec_data", ("data",), "<script>"),
        ("rec_data", ("name",), "/etc/passwd"),
        ("rec_data", ("run",), "not-a-run"),
        (
            "counters",
            ("enc",),
            [{"c": i, "cpu_pct": 1.0, "fps": 1.0} for i in range(MAX_CAMERAS + 1)],
        ),
        ("counters", ("enc", 0, "cpu_pct"), 1600.5),
        ("counters", ("sent",), -1),
        ("counters", ("rec", "state"), "paused"),
        ("recording", ("reason",), "other"),
        ("error", ("code",), "x" * 33),
        ("error", ("code",), "ignore previous instructions"),
    ],
)
def test_streamer_lines_past_their_bounds_are_refused(
    op: str, path: tuple[str | int, ...], value: Any
) -> None:
    with pytest.raises(ValidationError):
        _tlt_streamer(_tlt_with(_TLT_STREAMER[op], path, value))


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("cams",), [f"/dev/video{i}" for i in range(17)]),
        (("can",), [f"can{i}" for i in range(9)]),
        (("distros",), ["humble", "iron", "jazzy", "kilted", "rolling", "humble"]),
        (("distros", 0), "foxy"),
        (
            ("leftovers",),
            [{"run": RUN, "bytes": 1, "segments": 1, "complete": True, "started_us": 0}]
            * (lt.LEFTOVERS_MAX + 1),
        ),
        (("leftovers", 0, "segments"), lt.ROBOT_SEGMENTS + 1),
        (("sha",), SHA.upper()),
        (("py",), [3, 8]),
        (("py",), [3, 8, 1, 0]),
        (("v",), 2),
        (("mode",), "shell"),
        (("cipher",), "aes"),
        (("disk_free",), -1),
        (("encoders", "h264"), "nvenc"),
    ],
)
def test_the_hello_past_its_bounds_is_refused(path: tuple[str | int, ...], value: Any) -> None:
    with pytest.raises(ValidationError):
        _tlt_hello_model(_tlt_with(_tlt_hello(), path, value))


# --- P6's name grammar, devices, interfaces, ports ----------------------------------------

_TLT_BAD_NAMES = [
    "/a\nb",
    "/a\x00b",
    "/a b",
    "<img src=x>",
    "ignore previous instructions",
    "/caméra",
    "-rf",
    "",
    "/a\n",
]


@pytest.mark.parametrize("name", _TLT_BAD_NAMES)
def test_a_topic_or_type_outside_p6s_grammar_is_refused(name: str) -> None:
    with pytest.raises(ValidationError):
        _tlt_laptop(_tlt_with(_TLT_LAPTOP["open"], ("want", 0, "topic"), name))
    with pytest.raises(ValidationError):
        _tlt_streamer(_tlt_with(_TLT_STREAMER["offered"], ("topics", 0, "topic"), name))
    with pytest.raises(ValidationError):
        _tlt_streamer(_tlt_with(_TLT_STREAMER["offered"], ("topics", 0, "type"), name))
    with pytest.raises(ValidationError):
        _tlt_laptop(_tlt_with(_TLT_LAPTOP["defs"], ("types", 0), name))


@pytest.mark.parametrize(
    "dev", ["/dev/video0;x", "/dev/video100", "/dev/sda", "/dev/video", "/dev/video0\n"]
)
def test_a_camera_device_outside_its_grammar_is_refused(dev: str) -> None:
    with pytest.raises(ValidationError):
        _tlt_hello_model(_tlt_with(_tlt_hello(), ("cams", 0), dev))
    with pytest.raises(ValidationError):
        _tlt_laptop(_tlt_with(_TLT_LAPTOP["open"], ("cams", 0, "dev"), dev))


@pytest.mark.parametrize("iface", ["eth0", "can1234", "can", "vcan-1", "CAN0"])
def test_a_can_interface_outside_its_grammar_is_refused(iface: str) -> None:
    with pytest.raises(ValidationError):
        _tlt_hello_model(_tlt_with(_tlt_hello(), ("can", 0), iface))
    with pytest.raises(ValidationError):
        _tlt_laptop(_tlt_with(_TLT_LAPTOP["open"], ("can", 0, "iface"), iface))


@pytest.mark.parametrize("port", [80, 1023, 65_536, 0])
def test_the_library_port_outside_1024_to_65535_is_refused(port: int) -> None:
    with pytest.raises(ValidationError):
        _tlt_laptop(_tlt_with(_TLT_LAPTOP["open"], ("lib", "port"), port))


def test_the_library_port_may_be_null_and_its_bounds_are_accepted() -> None:
    assert _tlt_laptop(_tlt_with(_TLT_LAPTOP["open"], ("lib",), None))
    for port in (1024, 65_535):
        assert _tlt_laptop(_tlt_with(_TLT_LAPTOP["open"], ("lib", "port"), port))


@pytest.mark.parametrize("codec", ["avc1.42E01F", "avc1.64001f", "vp8"])
def test_the_codecs_accepted(codec: str) -> None:
    assert _tlt_streamer(_tlt_with(_TLT_STREAMER["opened"], ("video", 0, "codec"), codec))


# --- words, copies, constants -------------------------------------------------------------


def test_distros_and_rmws_equal_livebenchs() -> None:
    from livebench.deploy.ssh_survey import DISTROS as SURVEY_DISTROS
    from livebench.deploy.ssh_survey import RMWS as SURVEY_RMWS

    assert DISTROS == SURVEY_DISTROS
    assert RMWS == SURVEY_RMWS
    assert get_args(lt.DistroWord) == DISTROS
    assert get_args(lt.RmwWord) == RMWS


def test_the_encoder_words() -> None:
    assert ENCODER_WORDS == ("hardware", "x264", "vp8")
    assert get_args(EncoderWord) == ENCODER_WORDS


def test_install_streamer_names_the_card() -> None:
    assert INSTALL_STREAMER == "bench.install_streamer"


def test_bounds_equal_the_shapes_they_repeat() -> None:
    from solus_api.livebench import session_stream_types as sst
    from solus_api.livebench.recordings import import_types as it
    from solus_api.livebench.runs import recording_types as rt

    assert lt.UNIT_MAX_BYTES == sst.MEDIA_UNIT_MAX_BYTES
    assert (lt.VIDEO_WIDTH_MAX, lt.VIDEO_HEIGHT_MAX) == (sst.MAX_VIDEO_WIDTH, sst.MAX_VIDEO_HEIGHT)
    assert lt.VIDEO_FPS_MAX == sst.MAX_VIDEO_FPS
    assert lt.ROBOT_RUN_CAP == rt.SESSION_RECORDING_CAP
    assert lt.ROBOT_SEGMENTS == rt.MAX_SEGMENTS
    assert (lt.SCAN_MAX_HZ, lt.POINTS_MAX_HZ) == (it.SCAN_MAX_HZ, it.POINTS_MAX_HZ)
    assert lt.PAYLOAD_MAX == 1144
    assert lt.FRAG_MAX == -(-lt.UNIT_MAX_BYTES // lt.PAYLOAD_MAX)
    assert lt.OUTER_BYTES + lt.INNER_BYTES + lt.TAG_BYTES + lt.PAYLOAD_MAX == lt.DATAGRAM_MAX
    assert 4 * ((lt.REC_READ_MAX + 2) // 3) + 200 < lt.CONTROL_LINE_MAX
    assert lt.COUNTER_MAX == 2**48
    assert lt.LEFTOVERS_MAX == lt.ROBOT_RECORDINGS_MAX


def test_no_import_cycle_with_the_shared_types() -> None:
    """`recording_types` never imports the link (1.1); the link never imports
    `session_stream_types`, which P10-12 lets import `EncoderWord` from here."""
    root = Path(lt.__file__).resolve().parents[1]
    assert "robot_link" not in (root / "runs/recording_types.py").read_text(encoding="utf-8")
    text = Path(lt.__file__).read_text(encoding="utf-8")
    assert "session_stream_types import" not in text
    assert "import session_stream_types" not in text


# --- LinkRowFacts, RobotRecordingOut ------------------------------------------------------


def test_link_row_facts_bounds() -> None:
    facts = LinkRowFacts(
        carrier="ssh",
        late=2,
        rejected=1,
        fallback_reason="udp_silent",
        error=None,
        encoders=["x264", "vp8"],
    )
    assert facts.encoders == ["x264", "vp8"]
    assert LinkRowFacts(carrier="udp").late == 0
    # a word past the bound is no sentence of the closed list: it reads the generic one (K32 b)
    assert LinkRowFacts(carrier="udp", error="x" * 301).error == link_errors.LINK_ERROR_GENERIC
    for bad in (
        {"carrier": "tcp"},
        {"carrier": "udp", "late": -1},
        {"carrier": "udp", "rejected": -1},
        {"carrier": "udp", "fallback_reason": "other"},
        {"carrier": "udp", "error": 301},
        {"carrier": "udp", "encoders": ["x264"] * (MAX_CAMERAS + 1)},
        {"carrier": "udp", "encoders": ["h265"]},
        {"carrier": "udp", "extra": 1},
    ):
        with pytest.raises(ValidationError):
            LinkRowFacts.model_validate(bad)


def _tlt_recording() -> dict[str, Any]:
    return {
        "brain_id": BRAIN,
        "run_id": RUN,
        "started_at": "2026-11-23T10:00:00Z",
        "bytes": 340_000_000,
        "segments": 22,
        "complete": True,
        "state": "left",
    }


def test_robot_recordings_out_holds_at_most_64_rows() -> None:
    rows = [_tlt_recording()] * 64
    out = RobotRecordingsOut.model_validate({"recordings": rows, "others": 3, "others_bytes": 10})
    assert len(out.recordings) == 64
    with pytest.raises(ValidationError):
        RobotRecordingsOut.model_validate(
            {"recordings": rows + [_tlt_recording()], "others": 0, "others_bytes": 0}
        )
    for path, value in (
        (("state",), "gone"),
        (("segments",), lt.ROBOT_SEGMENTS + 1),
        (("bytes",), -1),
        (("started_at",), "2026-11-23T10:00:00"),
    ):
        with pytest.raises(ValidationError):
            RobotRecordingOut.model_validate(_tlt_with(_tlt_recording(), path, value))


# --- randoms never shown ------------------------------------------------------------------


def test_the_randoms_never_appear_in_a_repr_or_an_error() -> None:
    opened = StreamerOpened.model_validate_json(json.dumps(_tlt_opened()))
    opening = LinkOpen.model_validate_json(json.dumps(_tlt_open()))
    assert opened.session_key == SESSION_KEY
    assert opening.laptop_salt == SALT
    for text in (repr(opened), str(opened), repr(opening), str(opening)):
        assert SESSION_KEY not in text and SALT not in text
        assert "3f3f3f3f" not in text and "a5a5a5a5" not in text
    bad_key = "3e" * 31 + "3"  # 63 characters: refused, and the refusal does not show it
    for raw in (
        _tlt_with(_tlt_opened(), ("session_key",), bad_key),
        _tlt_with(_tlt_opened(), ("udp_port",), "x"),
    ):
        with pytest.raises(ValidationError) as caught:
            _tlt_streamer(raw)
        assert bad_key not in str(caught.value) and SESSION_KEY not in str(caught.value)
    with pytest.raises(ValidationError) as caught:
        _tlt_laptop(_tlt_with(_tlt_open(), ("carrier",), "x"))
    assert SALT not in str(caught.value)


def test_the_hello_datagrams_payload_carries_the_laptops_port() -> None:
    """The port is sealed, so a replayed hello from another port is refused (1.8)."""
    from solus_api.livebench.robot_link.link_wire import pack_hello, unpack_hello

    assert unpack_hello(pack_hello(5, 50_123)).laptop_port == 50_123


def test_no_robot_link_module_names_one_of_the_four_ros_words() -> None:
    from test_ros_words_ratchet import ros_word_offenders

    assert ros_word_offenders(Path(lt.__file__).parent) == []


def test_an_encoders_load_carries_the_size_it_really_encodes_or_none() -> None:
    """P10 live proof defect 1: the robot says the size it encodes (a raw topic's own size);
    null before its first frame; within the video caps."""
    line = _tlt_with(_TLT_STREAMER["counters"], ("enc", 0, "width"), 640)
    line["enc"][0]["height"] = 360
    model = _tlt_streamer(line)
    assert isinstance(model, lt.StreamerCounters)
    assert (model.enc[0].width, model.enc[0].height) == (640, 360)
    unknown = _tlt_streamer(_TLT_STREAMER["counters"])
    assert isinstance(unknown, lt.StreamerCounters) and unknown.enc[0].width is None
    for key, value in (("width", 1281), ("height", 721), ("width", 0), ("height", "360")):
        with pytest.raises(ValidationError):
            _tlt_streamer(_tlt_with(line, ("enc", 0, key), value))
