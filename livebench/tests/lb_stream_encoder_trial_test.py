"""The encoder probe chooses an encoder because it WORKS, within one deadline (P10 review, round 1).

A present encoder is chosen only after a bounded trial: a few frames of a constant test pattern
through the same pinned binary and the same fixed branch, read back by the stream's own splitter.
A hardware element that is registered but fails its trial is skipped, so software x264 is the
fallback; when nothing passes there is no encoder and every video channel is refused at `open`.
The whole probe (inspects, the encoder list, the trials) has one deadline inside the laptop's
hello wait. No real binary runs here: `encoders.Popen` is a fake, the clock is a fake.
"""

from __future__ import annotations

import os
import signal
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from livebench.definitions import stream_encoders as defs
from livebench.stream.robot import encoders
from solus_api.livebench.robot_link.link_types import HANDSHAKE_S

TT_PID = 4_194_302  # a pid no test process has
AUD, SPS, PPS = (
    b"\x00\x00\x00\x01\x09\xf0",
    b"\x00\x00\x00\x01\x67\x42\xc0\x1f",
    b"\x00\x00\x01\x68",
)
IDR, SLICE = b"\x00\x00\x01\x65\x88\x84", b"\x00\x00\x01\x41\x9a\x02"
GOOD_H264 = AUD + SPS + PPS + IDR + b"\x11" * 40 + AUD + SLICE + b"\x22" * 20
NO_DELIMITER = SPS + PPS + IDR + b"\x11" * 40
GOOD_IVF = (
    b"DKIF" + bytes(4) + b"VP80" + bytes(20) + (8).to_bytes(4, "little") + bytes(8) + b"\x00" * 8
)
HARDWARE = defs.HARDWARE_H264[0]
_TT_NAMES = [name for _, _, name in defs.PROBE_ORDER]


class _TtClock:
    def __init__(self) -> None:
        self.now = 500.0

    def __call__(self) -> float:
        return self.now


class _TtProc:
    """A probe child: what it writes on stdout, its exit code, whether it outlives its wait."""

    def __init__(self, argv: list[str], kwargs: dict[str, Any], rig: _TtRig) -> None:
        self.argv, self.kwargs, self.rig = argv, kwargs, rig
        self.pid = TT_PID
        self.waits: list[float | None] = []
        self.name = rig.name_of(argv)
        self.stdout: Any = None
        if kwargs.get("stdout") == subprocess.PIPE:
            self.stdout = tempfile.TemporaryFile()
            self.stdout.write(rig.outputs.get(self.name, b""))
            self.stdout.seek(0)

    def wait(self, timeout: float | None = None) -> int:
        self.waits.append(timeout)
        if self.name in self.rig.hangs and len(self.waits) == 1:
            self.rig.clock.now += timeout or 0.0
            raise subprocess.TimeoutExpired("x", timeout or 0)
        return self.rig.codes.get(self.name, 0)


class _TtRig:
    """Scripted children by the name they test: an inspected element, `list`, or a trial."""

    def __init__(self) -> None:
        self.clock = _TtClock()
        self.made: list[_TtProc] = []
        self.codes: dict[str, int] = {}
        self.outputs: dict[str, bytes] = {}
        self.hangs: set[str] = set()
        self.killed: list[tuple[int, int]] = []

    def name_of(self, argv: list[str]) -> str:
        if argv[0] == defs.GST_INSPECT:
            return "inspect:" + argv[-1]
        if argv[1:] == list(defs.AV_LIST):
            return "list"
        return "trial:" + next(n for n in _TT_NAMES if n in argv)

    def spawn(self, argv: list[str], **kwargs: Any) -> _TtProc:
        self.made.append(_TtProc(list(argv), kwargs, self))
        return self.made[-1]

    def trials(self) -> list[str]:
        return [p.name for p in self.made if p.name.startswith("trial:")]

    def close(self) -> None:
        for proc in self.made:
            if proc.stdout is not None and not proc.stdout.closed:
                proc.stdout.close()


@pytest.fixture
def tt_rig(monkeypatch: pytest.MonkeyPatch) -> Iterator[_TtRig]:
    rig = _TtRig()
    monkeypatch.setattr(encoders, "Popen", rig.spawn)
    monkeypatch.setattr(
        encoders, "time", SimpleNamespace(monotonic=rig.clock, time_ns=time.time_ns)
    )

    def killpg(pgid: int, sig: int) -> None:
        rig.killed.append((pgid, sig))

    monkeypatch.setattr(os, "killpg", killpg)
    yield rig
    rig.close()


def _tt_present(monkeypatch: pytest.MonkeyPatch, names: set[str]) -> None:
    monkeypatch.setattr(encoders, "present_names", lambda *_a, **_k: frozenset(names))


# --- the trial chooses -------------------------------------------------------------------------


def test_a_hardware_encoder_that_fails_its_trial_falls_back_to_software_x264(
    tt_rig: _TtRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tt_present(monkeypatch, {HARDWARE, "x264enc", "jpegenc"})
    tt_rig.codes["trial:" + HARDWARE] = 1  # registered, but no encoder block on this board
    tt_rig.outputs["trial:x264enc"] = GOOD_H264
    choice, said = encoders.probe_encoders()
    assert choice is not None and (choice.word, choice.name) == ("x264", "x264enc")
    assert said["h264"] == "x264"
    assert tt_rig.trials() == ["trial:" + HARDWARE, "trial:x264enc"]


def test_a_trial_whose_output_the_splitter_refuses_is_skipped(
    tt_rig: _TtRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tt_present(monkeypatch, {HARDWARE, "x264enc", "jpegenc"})
    tt_rig.outputs["trial:" + HARDWARE] = NO_DELIMITER  # exits 0, but no access-unit delimiter
    tt_rig.outputs["trial:x264enc"] = GOOD_H264
    choice, said = encoders.probe_encoders()
    assert choice is not None and choice.word == "x264" and said["h264"] == "x264"


def test_a_hardware_encoder_that_passes_is_chosen_through_its_pinned_binary(
    tt_rig: _TtRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tt_present(monkeypatch, {HARDWARE, "x264enc", "jpegenc"})
    tt_rig.outputs["trial:" + HARDWARE] = GOOD_H264
    choice, said = encoders.probe_encoders()
    assert choice is not None and choice.word == "hardware" and said["h264"] == "hardware"
    (trial,) = tt_rig.made
    values = defs.TRIAL_VALUES
    tail = defs.HEADS["gst"] + defs.TRIAL_SOURCES["gst"] + defs.ENCODE[HARDWARE]
    assert trial.argv == [defs.GST_LAUNCH] + [t.format(**values) for t in tail]
    assert trial.kwargs["env"] == encoders.encoder_env(encoders.NOWHERE)
    assert trial.kwargs["start_new_session"] is True and trial.kwargs["close_fds"] is True
    assert trial.kwargs["stdin"] == subprocess.DEVNULL and "shell" not in trial.kwargs
    assert all(w is not None and 0 <= w <= encoders.TRIAL_S for w in trial.waits)


def test_vp8_by_ffmpeg_is_tried_through_its_own_branch(
    tt_rig: _TtRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tt_present(monkeypatch, {"libvpx", "mjpeg"})
    tt_rig.outputs["trial:libvpx"] = GOOD_IVF
    choice, said = encoders.probe_encoders()
    assert choice is not None and choice.word == "vp8" and said == {
        "h264": None, "vp8": True, "jpeg": True,
    }  # fmt: skip
    tail = defs.HEADS["av"] + defs.TRIAL_SOURCES["av"] + defs.ENCODE["libvpx"]
    assert tt_rig.made[0].argv == [defs.AV_LAUNCH] + [t.format(**defs.TRIAL_VALUES) for t in tail]


def test_when_nothing_passes_there_is_no_encoder_and_a_camera_is_refused_at_open(
    tt_rig: _TtRig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _tt_present(monkeypatch, {HARDWARE, "x264enc", "libx264", "jpegenc"})
    tt_rig.codes.update({"trial:" + n: 1 for n in (HARDWARE, "x264enc", "libx264")})
    choice, said = encoders.probe_encoders()
    assert choice is None and said["h264"] is None
    part = encoders.EncodersPart(SimpleNamespace(home=str(tmp_path), parts=[]))
    monkeypatch.setattr(encoders, "probe_encoders", lambda: (choice, said))
    monkeypatch.setattr(encoders, "video_nodes", lambda _dev: [])
    part.facts()
    cam = {"c": 1, "dev": "/dev/video0", "width": 640, "height": 360, "fps": 30}
    got = part.opened({"cams": [cam]}, object(), str(tmp_path))
    assert got == {"video": [], "taken": [], "refused": [{"c": 1, "reason": "no_encoder"}]}


def test_the_hello_says_no_vp8_when_every_trial_failed_though_libvpx_is_installed(
    tt_rig: _TtRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The install card's probe already says false then: the hello agrees (P10 follow-up)."""
    _tt_present(monkeypatch, {"x264enc", "libvpx", "mjpeg"})
    tt_rig.codes.update({"trial:x264enc": 1, "trial:libvpx": 1})
    choice, said = encoders.probe_encoders()
    assert choice is None and said == {"h264": None, "vp8": False, "jpeg": False}


def test_a_trial_past_its_deadline_is_killed_and_fails(
    tt_rig: _TtRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tt_present(monkeypatch, {HARDWARE, "x264enc", "jpegenc"})
    tt_rig.hangs.add("trial:" + HARDWARE)
    tt_rig.outputs.update({"trial:" + HARDWARE: GOOD_H264, "trial:x264enc": GOOD_H264})
    choice, _said = encoders.probe_encoders()
    assert choice is not None and choice.word == "x264"
    assert tt_rig.killed == [(TT_PID, signal.SIGKILL)]
    assert tt_rig.made[0].waits[0] == pytest.approx(encoders.TRIAL_S)


# --- one deadline for the whole probe ----------------------------------------------------------


def test_the_whole_probe_has_one_deadline_inside_the_laptops_hello_wait(tt_rig: _TtRig) -> None:
    """Every check hangs to its own kill: the probe still ends by its one total deadline."""
    assert encoders.PROBE_TOTAL_S + encoders.PROBE_S < HANDSHAKE_S
    tt_rig.hangs |= {"inspect:" + n for n in _TT_NAMES} | {"inspect:jpegenc", "list"}
    start = tt_rig.clock.now
    choice, _said = encoders.probe_encoders()
    assert choice is None
    assert tt_rig.clock.now - start <= encoders.PROBE_TOTAL_S
    assert len(tt_rig.made) < 4  # the checks left once the total has passed are not started


def test_trials_stop_at_the_probes_total_deadline(
    tt_rig: _TtRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tt_present(monkeypatch, {HARDWARE, "x264enc", "libx264", "libvpx", "jpegenc", "mjpeg"})
    tt_rig.hangs |= {"trial:" + n for n in _TT_NAMES}
    start = tt_rig.clock.now
    assert encoders.probe_encoders()[0] is None
    assert tt_rig.clock.now - start <= encoders.PROBE_TOTAL_S


# --- opt-in: the real binaries of this computer -----------------------------------------------

LIVE = os.environ.get("SOLUS_LIVE_STREAM_TOOLS") == "1"
_TT_REAL = [("x264", "gst", "x264enc"), ("x264", "av", "libx264"), ("vp8", "av", "libvpx")]


@pytest.mark.skipif(not LIVE, reason="SOLUS_LIVE_STREAM_TOOLS=1 runs the real encoders")
@pytest.mark.parametrize(("word", "tool", "name"), _TT_REAL, ids=[r[2] for r in _TT_REAL])
def test_live_each_software_encoder_passes_its_trial(word: str, tool: str, name: str) -> None:
    choice = encoders.EncoderChoice(word, tool, name, True)
    assert encoders.trial_encoder(choice, time.monotonic() + encoders.PROBE_TOTAL_S)


@pytest.mark.skipif(not LIVE, reason="SOLUS_LIVE_STREAM_TOOLS=1 runs the real encoders")
def test_live_the_probe_here_answers_x264_and_skips_the_absent_hardware() -> None:
    choice, said = encoders.probe_encoders()
    assert choice is not None and said["h264"] == "x264"
