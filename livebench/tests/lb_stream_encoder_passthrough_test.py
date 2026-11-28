"""H.264 pass-through of a ROS `CompressedImage` as built (P10 review, round 1, finding E).

The documented outcomes, held: pass-through needs an H.264 encoder word (`x264` or `hardware`) on
the computer; with no encoder an image topic is refused at `open` (`no_encoder`); with only VP8
every H.264 frame is dropped and counted in `drops.reader`, and nothing is started. The label of
a pass-through stream (`opened` names the probe's encoder although none ran) cannot change
without a word outside the closed `EncoderWord` set: that part is stopped, held by a strict xfail.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from livebench.stream.robot import encoders

AUD, SPS, PPS = (
    b"\x00\x00\x00\x01\x09\xf0",
    b"\x00\x00\x00\x01\x67\x42\xc0\x1f",
    b"\x00\x00\x01\x68",
)
KEY_UNIT = AUD + SPS + PPS + b"\x00\x00\x01\x65\x88\x84" + b"\x11" * 40
IMAGES = [{"c": 6, "topic": "/cam/h264", "width": 64, "height": 48, "fps": 30}]


class _PtLink:
    def __init__(self) -> None:
        self.drops = {"queue": 0, "budget": 0, "reader": 0}
        self.units: list[bytes] = []

    def send_unit(self, _c: int, _seq: int, _us: int, unit: bytes, _flags: int = 0) -> bool:
        self.units.append(unit)
        return True


def _pt_part(tmp_path: Path, choice: encoders.EncoderChoice | None) -> tuple[Any, Any]:
    sources = SimpleNamespace(image_sinks={}, route=object())
    part = encoders.EncodersPart(SimpleNamespace(home=str(tmp_path), parts=[sources]))
    part.choice = choice
    return part, sources


@pytest.fixture
def pt_no_spawn(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    spawned: list[Any] = []

    def spawn(*args: Any, **_kwargs: Any) -> None:
        spawned.append(args)  # no child is wanted here: any spawn is recorded and fails the test

    monkeypatch.setattr(encoders, "Popen", spawn)
    return spawned


def test_with_no_encoder_an_h264_image_topic_is_refused_at_open(
    tmp_path: Path, pt_no_spawn: list[Any]
) -> None:
    part, sources = _pt_part(tmp_path, None)
    got = part.opened({"images": IMAGES}, _PtLink(), str(tmp_path))
    assert got == {"video": [], "taken": [], "refused": [{"c": 6, "reason": "no_encoder"}]}
    assert sources.image_sinks == {} and pt_no_spawn == []


def test_with_only_vp8_h264_frames_are_dropped_and_counted(
    tmp_path: Path, pt_no_spawn: list[Any]
) -> None:
    part, sources = _pt_part(tmp_path, encoders.EncoderChoice("vp8", "av", "libvpx", True))
    link = _PtLink()
    part.opened({"images": IMAGES}, link, str(tmp_path))
    for at in range(3):
        sources.image_sinks[6](at, "h264", KEY_UNIT)
    assert link.units == [] and link.drops["reader"] == 3 and pt_no_spawn == []
    part.unlink()


@pytest.mark.xfail(
    strict=True, reason="stopped: a word for 'no encoder ran' is outside the closed EncoderWord"
)
def test_a_pass_through_stream_is_not_labelled_with_an_encoder_that_never_ran(
    tmp_path: Path, pt_no_spawn: list[Any]
) -> None:
    part, _sources = _pt_part(tmp_path, encoders.EncoderChoice("x264", "gst", "x264enc", True))
    got = part.opened({"images": IMAGES}, _PtLink(), str(tmp_path))
    assert got["video"][0]["encoder"] != "x264"
