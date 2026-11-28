"""SOLUSDEV-330 P7-22 (spec 1.19, decision 43): the decoder's argv is a fixed template.

No process is started here. The only substitutions are validated integers (frame indices, the
still's bounds, the count) and one absolute binary path; any text (a part name, a topic, a model's
words) is refused before an argv exists."""

import json
import random
import string
from pathlib import Path
from uuid import uuid4

import pytest
from solus_api.livebench.looks import decode_argv as da
from solus_api.livebench.looks.look_types import DecodeRefusal, DecodeRequest, DecodeScope
from solus_api.livebench.media_units import AccessUnit

_TDA_BINARY = "/opt/x/ffmpeg"
_TDA_DECODE = [
    "/opt/x/ffmpeg",
    "-nostdin",
    "-hide_banner",
    "-loglevel",
    "error",
    "-threads",
    "1",
    "-filter_threads",
    "1",
    "-protocol_whitelist",
    "file",
    "-f",
    "h264",
    "-i",
    "input.h264",
    "-vf",
    "select='eq(n\\,3)+eq(n\\,17)',scale=w=640:h=360:force_original_aspect_ratio=decrease",
    "-fps_mode",
    "passthrough",
    "-frames:v",
    "2",
    "-q:v",
    "5",
    "-f",
    "image2",
    "out_%02d.jpg",
]
_TDA_SOLUS_LINE = "ffmpeg version 7.1.3-solus-look Copyright (c) 2000-2025 the FFmpeg developers"
_TDA_UBUNTU_LINE = "ffmpeg version 6.1.1-3ubuntu5 Copyright (c) 2000-2023 the FFmpeg developers"
_TDA_SEED = 7022
_TDA_ROUNDS = 400
_TDA_HOSTILE = ";', "


def _tda_argv(**changes: object) -> list[str]:
    args: dict[str, object] = {"indices": (3, 17), "width": 640, "height": 360, "count": 2}
    args.update(changes)
    return da.decode_argv(_TDA_BINARY, **args)  # type: ignore[arg-type]


def _tda_text(rng: random.Random) -> str:
    alphabet = string.printable + _TDA_HOSTILE * 4
    return "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 24)))


def test_the_decode_argv_is_the_fixed_template() -> None:
    assert _tda_argv() == _TDA_DECODE


def test_a_path_object_is_the_same_binary() -> None:
    assert da.decode_argv(Path(_TDA_BINARY), (3, 17), width=640, height=360, count=2) == (
        _TDA_DECODE
    )


def test_the_version_argv_is_its_literal() -> None:
    assert da.version_argv(_TDA_BINARY) == ["/opt/x/ffmpeg", "-hide_banner", "-version"]


def test_one_index_makes_one_select_term() -> None:
    argv = _tda_argv(indices=(0,), count=1, width=16, height=16)
    assert argv[16] == "select='eq(n\\,0)',scale=w=16:h=16:force_original_aspect_ratio=decrease"
    assert argv[20] == "1"


@pytest.mark.parametrize(
    "indices",
    [(-1,), (True,), (3.0,), ("3",), (17, 3), (3, 3), (), (1, 2, 3, 4), (600,)],
    ids=["negative", "bool", "float", "text", "unsorted", "repeated", "none", "four", "past"],
)
def test_an_index_that_is_not_a_small_increasing_int_is_refused(indices: tuple[object]) -> None:
    with pytest.raises(da.DecodeArgvError):
        _tda_argv(indices=indices, count=max(1, min(len(indices), 3)))


@pytest.mark.parametrize(
    ("width", "height"),
    [(15, 360), (641, 360), (640, 15), (640, 361), (640.0, 360), ("640", 360), (False, 360)],
    ids=["narrow", "wide", "short", "tall", "float", "text", "bool"],
)
def test_a_size_outside_its_bounds_is_refused(width: object, height: object) -> None:
    with pytest.raises(da.DecodeArgvError):
        _tda_argv(width=width, height=height)


@pytest.mark.parametrize("count", [0, 4, 1, "2", True], ids=["zero", "four", "one", "text", "bool"])
def test_a_count_outside_one_to_three_or_unlike_the_indices_is_refused(count: object) -> None:
    with pytest.raises(da.DecodeArgvError):
        _tda_argv(count=count)


@pytest.mark.parametrize(
    "binary",
    ["ffmpeg", "bin/ffmpeg", "", "/opt/x/ff\x00mpeg", 3, None],
    ids=["bare", "relative", "empty", "nul", "int", "none"],
)
def test_a_binary_that_is_not_an_absolute_path_is_refused(binary: object) -> None:
    with pytest.raises(da.DecodeArgvError):
        da.decode_argv(binary, (3,), width=640, height=360, count=1)  # type: ignore[arg-type]
    with pytest.raises(da.DecodeArgvError):
        da.version_argv(binary)  # type: ignore[arg-type]


def test_no_text_ever_reaches_the_argv() -> None:
    rng = random.Random(_TDA_SEED)
    for _ in range(_TDA_ROUNDS):
        text = _tda_text(rng)
        slot = rng.choice(["indices", "width", "height", "count"])
        value: object = (text,) if slot == "indices" else text
        with pytest.raises(da.DecodeArgvError):
            _tda_argv(**{slot: value})


def test_every_argv_word_is_the_template_or_a_digit_string() -> None:
    template = set(_TDA_DECODE) - {_TDA_DECODE[16], "2"}
    for word in _tda_argv(indices=(1, 5, 9), count=3, width=320, height=180):
        assert word in template or word.isdigit() or word.startswith("select='eq(n\\,1)")
        assert not set(word) & set(' ;"')


def test_solus_s_build_is_recognised() -> None:
    assert da.is_solus_build(_TDA_SOLUS_LINE)


@pytest.mark.parametrize(
    "line",
    [
        _TDA_UBUNTU_LINE,
        "",
        "x" * 4096,
        "ffmpeg version",
        "ffprobe version 7.1.3-solus-look Copyright",
        "ffmpeg release 7.1.3-solus-look",
    ],
    ids=["ubuntu", "empty", "noise", "short", "other-program", "other-word"],
)
def test_any_other_first_line_is_not_solus_s_build(line: str) -> None:
    assert not da.is_solus_build(line)


def test_the_noise_of_a_long_tagged_line_is_refused() -> None:
    assert not da.is_solus_build(_TDA_SOLUS_LINE + " " + "y" * 4096)


# --- the parent's half of the substitutions -----------------------------------------------------


def _tda_units(count: int) -> tuple[AccessUnit, ...]:
    return tuple(
        AccessUnit(i == 0, 1_000 + i * 100, b"\x00\x00\x00\x01\x65", ()) for i in range(count)
    )


def test_each_wanted_time_takes_the_unit_at_or_before_it() -> None:
    units = _tda_units(10)
    want = (999, 1_300, 1_301, 1_000 + 9 * 100 + 99)
    assert da.wanted_frames(units, want) == (0, 3, 3, 9)


def test_the_request_json_holds_integers_and_the_mode_word_only() -> None:
    assert json.loads(da.request_json("decode", (3, 17), 640, 360)) == {
        "mode": "decode", "indices": [3, 17], "max_width": 640, "max_height": 360, "count": 2,
    }  # fmt: skip
    assert json.loads(da.request_json("version", (), 0, 0))["count"] == 0


def test_a_request_s_bounds_are_checked_before_any_child() -> None:
    scope = DecodeScope(uuid4(), uuid4(), uuid4())
    units = _tda_units(3)
    assert da.request_refusal(DecodeRequest(scope, units, (1_000, 1_200), 640, 360)) is None
    assert da.request_refusal(DecodeRequest(scope, (), (1_000,), 640, 360)) == DecodeRefusal(
        "failed"
    )


def test_only_an_absolute_executable_regular_file_is_runnable(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.write_bytes(b"")
    plain.chmod(0o644)
    assert da.runnable_binary(Path("/bin/true"))
    for path in (plain, tmp_path, tmp_path / "missing", Path("bin/true")):
        assert not da.runnable_binary(path), path
