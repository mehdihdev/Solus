"""The streamer's encoders: the probe, the fixed pipelines, the splitters, the CPU (P10-05; 1.6).

No test opens a camera. `encoders.Popen` is a spy whose child is real pipes (stdin, stdout and
the stills descriptor the parent passes) with a pid and a scripted `wait`; `os.killpg` is a spy.
Each pipeline's argv is held against `fixtures/stream/encoder_argv.json`. The opt-in part
(`SOLUS_LIVE_STREAM_TOOLS=1`) runs the real pipelines on 60 raw or JPEG frames of a pattern.
"""

from __future__ import annotations

import ast
import errno
import json
import os
import re
import select
import signal
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from lb_stream_law_test import _law_violations
from lb_stream_streamer_test import _StLaptop
from livebench.definitions import stream_encoders as defs
from livebench.stream.robot import children, encoders, streamer, wire
from solus_api.livebench import media_units

FIXTURE = Path(__file__).parent / "fixtures" / "stream" / "encoder_argv.json"
ROBOT_DIR = Path(encoders.__file__).resolve().parent
STREAM_DIR = ROBOT_DIR.parent
RUN_HEX = "00112233445566ff"
TENC_PID = 4_194_303  # a pid no test process has
GST_X264 = encoders.EncoderChoice("x264", "gst", "x264enc", True)
LIVE = os.environ.get("SOLUS_LIVE_STREAM_TOOLS") == "1"

AUD, SPS, PPS = (
    b"\x00\x00\x00\x01\x09\xf0",
    b"\x00\x00\x00\x01\x67\x42\xc0\x1f",
    b"\x00\x00\x01\x68\xce",
)
IDR, SLICE = b"\x00\x00\x01\x65\x88\x84\x00\x10", b"\x00\x00\x01\x41\x9a\x02\x03"


# --- the spies ------------------------------------------------------------------------------
class _TencProc:
    """A spawned encoder or probe: real pipes, a pid and a `wait` the test scripts."""

    codes: dict[str, int] = {}  # a probe's exit code by its last argument
    output = b""  # what a probe of the encoder list writes
    hang = False

    def __init__(self, argv: list[str], **kwargs: Any) -> None:
        self.argv, self.kwargs = list(argv), kwargs
        in_r, in_w = os.pipe()
        out_r, out_w = os.pipe()
        os.set_blocking(in_r, False)
        self.stdin = os.fdopen(in_w, "wb", buffering=0)
        self.stdout: Any = os.fdopen(out_r, "rb", buffering=0)
        self.child_in, self.child_out = in_r, out_w
        self.still = os.dup(kwargs["pass_fds"][0]) if kwargs.get("pass_fds") else None
        self.pid, self.returncode = TENC_PID, cast(int | None, None)
        self.waits: list[float | None] = []
        if kwargs.get("stdout") != subprocess.PIPE:
            self.stdout.close()
            self.stdout = None
        elif type(self).output:  # a probe's list, whole, from a file (it may pass a pipe's size)
            self.stdout.close()
            self.stdout = tempfile.TemporaryFile()
            self.stdout.write(type(self).output)
            self.stdout.seek(0)

    def emit(self, data: bytes, still: bool = False) -> None:
        os.write(self.still if still and self.still is not None else self.child_out, data)

    def wait(self, timeout: float | None = None) -> int:
        self.waits.append(timeout)
        if type(self).hang and len(self.waits) == 1:
            raise subprocess.TimeoutExpired("x", timeout or 0)
        self.returncode = type(self).codes.get(self.argv[-1], 0)
        return self.returncode

    def poll(self) -> int | None:
        return self.returncode

    def heard(self) -> bytes:
        data = b""
        while True:
            try:
                chunk = os.read(self.child_in, 1 << 20)
            except BlockingIOError:
                return data
            if not chunk:
                return data
            data += chunk

    def close(self) -> None:
        for fd in (self.child_in, self.child_out, self.still):
            if fd is not None and fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    continue
        for stream in (self.stdin, self.stdout):
            if stream is not None and not stream.closed:
                stream.close()


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[_TencProc]]:
    made: list[_TencProc] = []

    def spy(argv: list[str], **kwargs: Any) -> _TencProc:
        made.append(_TencProc(argv, **kwargs))
        return made[-1]

    monkeypatch.setattr(encoders, "Popen", spy)
    monkeypatch.setattr(_TencProc, "codes", {})
    monkeypatch.setattr(_TencProc, "output", b"")
    monkeypatch.setattr(_TencProc, "hang", False)
    yield made
    for proc in made:
        proc.close()


@pytest.fixture
def killed(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    calls: list[tuple[int, int]] = []

    def spy(pgid: int, sig: int) -> None:
        calls.append((pgid, sig))
        if pgid != TENC_PID:
            raise OSError(errno.ESRCH, "no such group")

    monkeypatch.setattr(os, "killpg", spy)
    return calls


class _TencLink:
    """The link a stream sends on: it keeps every unit and counts drops as `RobotLink` does."""

    def __init__(self) -> None:
        self.drops = {"queue": 0, "budget": 0, "reader": 0}
        self.units: list[tuple[int, int, bytes, int]] = []
        self.refuse = 0  # the next this many units are dropped (a full SSH queue)

    def send_unit(
        self, channel: int, seq: int, producer_us: int, unit: bytes, flags: int = 0
    ) -> bool:
        if self.refuse:
            self.refuse -= 1
            return False
        self.units.append((channel, seq, unit, flags))
        return True


class _TencSources:
    """The sources part as the encoders see it: its image sinks and whether a reader routes."""

    def __init__(self, routed: bool = True) -> None:
        self.image_sinks: dict[int, Any] = {}
        self.route = object() if routed else None


class _TencHost:
    def __init__(self, home: Path, parts: list[Any]) -> None:
        self.home, self.parts = str(home), parts


class _TencClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _tenc_run(tmp_path: Path) -> str:
    folder = tmp_path / "home" / ".solus" / "stream" / "run" / RUN_HEX
    folder.mkdir(parents=True, mode=0o700)
    return str(folder)


def _tenc_part(tmp_path: Path, sources: _TencSources | None = None) -> encoders.EncodersPart:
    part = encoders.EncodersPart(_TencHost(tmp_path / "home", [sources or _TencSources()]))
    part.choice = GST_X264
    part.clock = _TencClock()
    return part


def _tenc_h264(units: int) -> bytes:
    """`units` access units, each opened by a delimiter; every fifth a key unit with SPS, PPS."""
    return b"".join(
        AUD + (SPS + PPS + IDR if i % 5 == 0 else SLICE) + bytes([i]) * 40 for i in range(units)
    )


def _tenc_ivf(frames: list[bytes]) -> bytes:
    head = b"DKIF" + (0).to_bytes(2, "little") + (32).to_bytes(2, "little") + b"VP80" + bytes(20)
    return head + b"".join(
        len(f).to_bytes(4, "little") + i.to_bytes(8, "little") + f for i, f in enumerate(frames)
    )


def _tenc_jpeg(n: int) -> bytes:
    return b"\xff\xd8\xff\xe0\x00\x10JFIF" + bytes([n]) * 30 + b"\xff\xd9"


def _tenc_chunks(data: bytes, size: int) -> list[bytes]:
    return [data[i : i + size] for i in range(0, len(data), size)]


# --- the probe ------------------------------------------------------------------------------

_TENC_ALL = frozenset(name for _, _, name in defs.PROBE_ORDER) | frozenset(
    defs.STILL_ENCODERS.values()
)
_TENC_BRANCHES = [
    ("hardware", sorted(_TENC_ALL), ("hardware", "gst"), True),
    ("x264_gst", sorted(_TENC_ALL - set(defs.HARDWARE_H264)), ("x264", "gst"), True),
    ("x264_ffmpeg", ["libx264", "libvpx", "mjpeg"], ("x264", "av"), True),
    ("vp8", ["libvpx", "mjpeg"], ("vp8", "av"), True),
    ("none", ["jpegenc", "mjpeg"], None, False),
]


@pytest.mark.parametrize(
    ("name", "present", "branch", "jpeg"), _TENC_BRANCHES, ids=[b[0] for b in _TENC_BRANCHES]
)
def test_the_probe_takes_the_first_present_branch_of_its_order(
    name: str, present: list[str], branch: tuple[str, str] | None, jpeg: bool
) -> None:
    choice, facts = encoders.probe_encoders(frozenset(present), works=lambda _c, _d: True)
    assert ((choice.word, choice.tool) if choice is not None else None) == branch
    h264 = branch[0] if branch is not None and branch[0] != "vp8" else None
    assert facts == {"h264": h264, "vp8": "libvpx" in present, "jpeg": jpeg}
    assert set(json.dumps(facts)) and not any(n in json.dumps(facts) for n in _TENC_ALL)


def test_the_probes_argv_environment_and_deadline(
    spawned: list[_TencProc], killed: list[tuple[int, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    codes = {"x264enc": 0, "jpegenc": 0, **{h: 1 for h in defs.HARDWARE_H264}}
    monkeypatch.setattr(_TencProc, "codes", codes)
    monkeypatch.setattr(_TencProc, "output", b" V....D libx264   H.264\n V....D libvpx   VP8\n")
    present = encoders.present_names()
    assert present >= {"x264enc", "jpegenc", "libx264", "libvpx"}
    assert not present & set(defs.HARDWARE_H264)
    inspects = sorted(p.argv for p in spawned if p.argv[0] == defs.GST_INSPECT)
    assert inspects == sorted([defs.GST_INSPECT, n] for n in codes)
    av = [p.argv for p in spawned if p.argv[0] == defs.AV_LAUNCH]
    assert av == [[defs.AV_LAUNCH, *defs.AV_LIST]]
    assert encoders.encoder_env(encoders.NOWHERE) == {  # nothing can be written under a device
        "PATH": "/usr/bin:/bin", "HOME": "/dev/null", "LC_ALL": "C",
        "GST_REGISTRY": "/dev/null/gst-registry.bin",
    }  # fmt: skip
    for proc in spawned:
        assert proc.kwargs["env"] == encoders.encoder_env(encoders.NOWHERE)
        assert proc.kwargs["close_fds"] is True and proc.kwargs["start_new_session"] is True
        assert proc.kwargs["stderr"] == subprocess.DEVNULL and "shell" not in proc.kwargs
        assert proc.waits and all(w is not None and 0 <= w <= encoders.PROBE_S for w in proc.waits)
    assert killed == []


def test_a_probe_past_its_deadline_is_killed_and_counts_as_absent(
    spawned: list[_TencProc], killed: list[tuple[int, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_TencProc, "hang", True)
    assert encoders.present_names() == frozenset()
    assert killed and all(k == (TENC_PID, signal.SIGKILL) for k in killed)


def test_a_probe_output_over_64_kib_is_cut(
    spawned: list[_TencProc], monkeypatch: pytest.MonkeyPatch
) -> None:
    filler = b" V....D filler    nothing\n" * (encoders.PROBE_OUT_MAX // 26 + 10)
    monkeypatch.setattr(_TencProc, "codes", {n: 1 for n in _TENC_ALL})
    head = b" V....D libx264   H.264\n"
    monkeypatch.setattr(_TencProc, "output", head + filler[:60000] + b" V....D libvpx  x\n")
    assert "libx264" in encoders.present_names()
    spawned.clear()
    monkeypatch.setattr(_TencProc, "output", filler + b" V....D libvpx  VP8\n")
    assert "libvpx" not in encoders.present_names()


def test_the_hello_carries_the_encoder_words_and_the_cameras(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / ".solus" / "stream").mkdir(parents=True, mode=0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SSH_CONNECTION", "127.0.0.1 40000 127.0.0.1 22")
    names = frozenset({"libx264", "libvpx", "mjpeg"})
    monkeypatch.setattr(encoders, "present_names", lambda *_a: names)
    monkeypatch.setattr(encoders, "video_nodes", lambda _dev: ["/dev/video0", "/dev/video2"])
    assert getattr(streamer, "encoders") is encoders  # noqa: B009 - the wiring point is private
    laptop = _StLaptop()
    try:
        hello = laptop.hello()
        laptop.send({"op": "bye"})
        assert laptop.wait() == 0
    finally:
        laptop.finish()
    assert hello["encoders"] == {"h264": "x264", "vp8": True, "jpeg": True}
    assert hello["cams"] == ["/dev/video0", "/dev/video2"]


def test_video_nodes_are_listed_in_number_order(tmp_path: Path) -> None:
    for name in ("video10", "video2", "video100", "videox", "sda", "video0"):
        (tmp_path / name).write_bytes(b"")
    assert encoders.video_nodes(str(tmp_path)) == ["/dev/video0", "/dev/video2", "/dev/video10"]
    assert encoders.video_nodes(str(tmp_path / "missing")) == []


# --- the pipelines --------------------------------------------------------------------------
def _tenc_golden() -> list[dict[str, Any]]:
    return list(json.loads(FIXTURE.read_text())["cases"])


@pytest.mark.parametrize("index", range(13))
def test_every_pipelines_argv_is_the_golden_one(
    index: int, spawned: list[_TencProc], killed: list[tuple[int, int]], tmp_path: Path
) -> None:
    case = _tenc_golden()[index]
    stream = encoders.EncoderStream(7, encoders.EncoderChoice(*case["choice"]), case["source"],
                                    _tenc_run(tmp_path), _TencLink(), _TencClock())  # fmt: skip
    stream.start(case.get("encoding"))
    still = spawned[0].kwargs.get("pass_fds", ())
    want = [a.replace("<STILL_FD>", str(still[0]) if still else "-") for a in case["argv"]]
    assert spawned[0].argv == want
    stream.stop()


def test_the_golden_file_covers_each_encoder_and_source() -> None:
    cases = _tenc_golden()
    assert len(cases) == 13
    kinds = {(c["choice"][2], c["source"]["kind"], c.get("encoding") == "jpeg") for c in cases}
    names = (defs.HARDWARE_H264[0], "x264enc", "libx264", "libvpx")
    sources = (("camera", False), ("image", False), ("image", True))  # a camera, raw, JPEG
    assert kinds == {(n, *s) for n in names for s in sources}
    assert tuple(n for w, _, n in defs.PROBE_ORDER if w == "hardware") == defs.HARDWARE_H264
    assert {c.get("encoding") for c in cases} >= {None, "jpeg", "bgr8", "mono8", "rgb8"}
    assert not any("h264parse" in " ".join(c["argv"]) for c in cases)


_TENC_CAM = {"kind": "camera", "dev": "/dev/video0", "width": 640, "height": 360, "fps": 30}
_TENC_TWO = {"cams": [{**_TENC_CAM, "c": 1}, {**_TENC_CAM, "c": 2, "dev": "/dev/video2"}]}
_TENC_REFUSED = [
    ("dev_semicolon", {"dev": "/dev/video0;x"}, None, 3, "camera"),
    ("dev_three_digits", {"dev": "/dev/video100"}, None, 3, "camera"),
    ("width_float", {"width": 1e9}, None, 3, "size"), ("width_zero", {"width": 0}, None, 3, "size"),
    ("width_1281", {"width": 1281}, None, 3, "size"),
    ("height_721", {"height": 721}, None, 3, "size"), ("fps_zero", {"fps": 0}, None, 3, "fps"),
    ("fps_61", {"fps": 61}, None, 3, "fps"), ("fps_bool", {"fps": True}, None, 3, "fps"),
    ("encoding", {"kind": "image"}, "yuv422", 3, "encoding"), ("fd_negative", {}, None, -1, "fd"),
]  # fmt: skip


@pytest.mark.parametrize(
    ("name", "change", "encoding", "fd", "word"), _TENC_REFUSED, ids=[r[0] for r in _TENC_REFUSED]
)
def test_a_bad_substitution_is_refused_before_anything_starts(
    name: str, change: dict[str, Any], encoding: str | None, fd: int, word: str,
    spawned: list[_TencProc],
) -> None:  # fmt: skip
    with pytest.raises(encoders.EncoderRefusedError) as refused:
        encoders.encoder_tail(GST_X264, {**_TENC_CAM, **change}, encoding, fd)
    assert refused.value.word == word and str(refused.value) == word
    assert spawned == []


def test_a_camera_refused_at_open_starts_nothing(spawned: list[_TencProc], tmp_path: Path) -> None:
    part = _tenc_part(tmp_path)
    got = part.opened(
        {"cams": [{**_TENC_CAM, "c": 4, "dev": "/dev/video100"}]}, _TencLink(), _tenc_run(tmp_path)
    )
    assert got == {"video": [], "taken": [], "refused": [{"c": 4, "reason": "camera"}]}
    assert spawned == []


def test_no_encoder_refuses_every_video_channel(spawned: list[_TencProc], tmp_path: Path) -> None:
    part = _tenc_part(tmp_path)
    part.choice = None
    req = {"cams": [{**_TENC_CAM, "c": 1}],
           "images": [{"c": 2, "topic": "/cam", "width": 64, "height": 48, "fps": 5}]}  # fmt: skip
    got = part.opened(req, _TencLink(), _tenc_run(tmp_path))
    assert got["refused"] == [{"c": 1, "reason": "no_encoder"}, {"c": 2, "reason": "no_encoder"}]
    assert spawned == [] and got["video"] == []


def test_the_still_size_fits_its_box_and_stays_even() -> None:
    assert encoders.still_size(1280, 720) == (640, 360)
    assert encoders.still_size(640, 480) == (480, 360)
    assert encoders.still_size(320, 240) == (320, 240)
    assert encoders.still_size(1279, 17) == (640, 16)


def test_the_codec_follows_the_word() -> None:
    assert encoders.video_codec("x264", 640, 360, 30) == "avc1.42E01F"
    assert encoders.video_codec("hardware", 1280, 720, 60) == "avc1.42E020"
    assert encoders.video_codec("vp8", 640, 360, 30) == "vp8"


# --- the splitters --------------------------------------------------------------------------
def _tenc_frame(unit: bytes, key: bool) -> bytes:
    flags = media_units.MEDIA_FLAG_KEY if key else 0
    return bytes([media_units.MEDIA_UNIT_VERSION, flags]) + (1_000).to_bytes(8, "big") + unit


def test_h264_splits_at_each_delimiter_into_units_the_laptop_accepts() -> None:
    data, splitter, units = _tenc_h264(12), encoders.H264Splitter(), []
    for chunk in _tenc_chunks(data, 7):
        units += splitter.feed(chunk)
    units += splitter.finish()
    assert len(units) == 12 and b"".join(u for u, _ in units) == data
    assert [k for _, k in units] == [i % 5 == 0 for i in range(12)]
    for unit, key in units:
        assert unit.startswith(AUD)
        parsed = media_units.parse_unit(_tenc_frame(unit, key))
        assert parsed.key is key and 9 in parsed.nal_types


@pytest.mark.parametrize(
    ("name", "data", "word"),
    [("no_delimiter_first", SPS + PPS + IDR + AUD + SLICE, "encoder_unusable"),
     ("key_without_headers", AUD + IDR + b"\x01" * 9 + AUD + SLICE, "encoder_unusable"),
     ("unit_too_large", AUD + SLICE + b"\x07" * (wire.UNIT_MAX_BYTES + 1), "unit_too_large")],
    ids=["no_delimiter_first", "key_without_headers", "unit_too_large"],
)  # fmt: skip
def test_h264_refuses_what_it_cannot_stream(name: str, data: bytes, word: str) -> None:
    splitter = encoders.H264Splitter()
    with pytest.raises(encoders.EncoderRefusedError) as refused:
        for chunk in _tenc_chunks(data, 65536):
            splitter.feed(chunk)
        splitter.finish()
    assert refused.value.word == word


def test_ivf_frames_split_by_their_headers() -> None:
    frames = [b"\x10" + b"\x9d\x01\x2a" + b"k" * 20, b"\x31" + b"d" * 9, b"\x11" + b"d" * 3000]
    splitter, units = encoders.IvfSplitter(), []
    for chunk in _tenc_chunks(_tenc_ivf(frames), 5):
        units += splitter.feed(chunk)
    assert units == [(frames[0], True), (frames[1], False), (frames[2], False)]


@pytest.mark.parametrize(
    ("name", "data", "word"),
    [("bad_signature", b"RIFF" + bytes(28), "encoder_unusable"),
     ("not_vp8", b"DKIF" + bytes(4) + b"VP90" + bytes(20), "encoder_unusable"),
     ("frame_too_large", _tenc_ivf([]) + (wire.UNIT_MAX_BYTES + 1).to_bytes(4, "little")
      + bytes(8), "unit_too_large")],
    ids=["bad_signature", "not_vp8", "frame_too_large"],
)  # fmt: skip
def test_ivf_refuses_a_bad_stream(name: str, data: bytes, word: str) -> None:
    with pytest.raises(encoders.EncoderRefusedError) as refused:
        encoders.IvfSplitter().feed(data)
    assert refused.value.word == word


def test_jpeg_stills_split_at_soi_and_eoi() -> None:
    stills = [_tenc_jpeg(1), _tenc_jpeg(2), _tenc_jpeg(3)]
    splitter, units = encoders.JpegSplitter(), []
    for chunk in _tenc_chunks(b"".join(stills), 3):
        units += splitter.feed(chunk)
    assert units == [(s, False) for s in stills]


@pytest.mark.parametrize(
    ("name", "data", "word"),
    [("not_soi", b"\x00\x01" + _tenc_jpeg(1), "encoder_unusable"),
     ("too_large", b"\xff\xd8" + b"\x00" * (wire.UNIT_MAX_BYTES + 1), "unit_too_large")],
    ids=["not_soi", "too_large"],
)  # fmt: skip
def test_jpeg_refuses_a_bad_stream(name: str, data: bytes, word: str) -> None:
    with pytest.raises(encoders.EncoderRefusedError) as refused:
        splitter = encoders.JpegSplitter()
        for chunk in _tenc_chunks(data, 65536):
            splitter.feed(chunk)
    assert refused.value.word == word


# --- the stream through the part ------------------------------------------------------------
def _tenc_ready(part: encoders.EncodersPart) -> None:
    for fd in select.select(part.fds(), [], [], 0.2)[0]:
        part.ready(fd)


def test_a_camera_streams_units_and_stills_on_its_channel(
    spawned: list[_TencProc], killed: list[tuple[int, int]], tmp_path: Path
) -> None:
    part, link, run = _tenc_part(tmp_path), _TencLink(), _tenc_run(tmp_path)
    got = part.opened({"cams": [{**_TENC_CAM, "c": 4}]}, link, run)
    assert got == {
        "video": [{"c": 4, "encoder": "x264", "codec": "avc1.42E01F", "width": 640, "height": 360,
                   "fps": 30}],
        "taken": [4], "refused": [],
    }  # fmt: skip
    proc = spawned[0]
    assert proc.argv[0] == defs.GST_LAUNCH and proc.kwargs["env"] == encoders.encoder_env(run)
    assert proc.kwargs["close_fds"] is True and proc.kwargs["start_new_session"] is True
    assert proc.kwargs["stderr"] == subprocess.DEVNULL and proc.kwargs["stdin"] == subprocess.PIPE
    assert len(proc.kwargs["pass_fds"]) == 1
    proc.emit(_tenc_h264(6))
    proc.emit(_tenc_jpeg(9), still=True)
    _tenc_ready(part)
    _tenc_ready(part)
    sent = link.units
    assert [u[1] for u in sent] == list(range(len(sent))) and {u[0] for u in sent} == {4}
    videos = [u for u in sent if not u[2].startswith(b"\xff\xd8")]
    assert len(videos) == 5 and [u[3] for u in videos] == [1, 0, 0, 0, 0]
    assert [u[2] for u in sent if u[2].startswith(b"\xff\xd8")] == [_tenc_jpeg(9)]
    loads = part.counters()["enc"]
    assert [e["c"] for e in loads] == [4] and all(type(e["cpu_pct"]) is float for e in loads)
    part.unlink()
    assert proc.stdin.closed and killed == [] and len(proc.waits) == 1
    assert 1.0 < (proc.waits[0] or 0) <= encoders.STOP_WAIT_S
    assert part.fds() == []


def test_a_dropped_unit_drops_the_deltas_until_the_next_key_unit(
    spawned: list[_TencProc], killed: list[tuple[int, int]], tmp_path: Path
) -> None:
    part, link = _tenc_part(tmp_path), _TencLink()
    part.opened({"cams": [{**_TENC_CAM, "c": 4}]}, link, _tenc_run(tmp_path))
    link.refuse = 1  # the first key unit (a full SSH queue)
    spawned[0].emit(_tenc_h264(11))
    _tenc_ready(part)
    flags = [u[3] for u in link.units]
    assert flags == [1, 0, 0, 0, 0]  # units 1 to 4 waited for unit 5, the next key unit
    assert [u[1] for u in link.units] == [1, 2, 3, 4, 5]  # the refused key unit spent seq 0
    assert link.drops["queue"] == 4
    part.unlink()


def test_a_still_sent_after_a_dropped_unit_leaves_the_deltas_waiting(
    spawned: list[_TencProc], killed: list[tuple[int, int]], tmp_path: Path
) -> None:
    part, link, key, delta = _tenc_part(tmp_path), _TencLink(), AUD + SPS + PPS + IDR, AUD + SLICE
    part.opened({"cams": [{**_TENC_CAM, "c": 4}]}, link, _tenc_run(tmp_path))
    link.refuse = 1  # the key unit (a full SSH queue)
    steps = ((key + delta, False), (_tenc_jpeg(1), True), (delta * 2 + key + delta, False))
    for data, still in steps:  # the key unit dropped, a still sent, three deltas, a key unit
        spawned[0].emit(data, still)
        _tenc_ready(part)
    assert [(u[1], u[3], u[2]) for u in link.units] == [(1, 0, _tenc_jpeg(1)), (2, 1, key)]
    assert link.drops["queue"] == 3  # the three deltas waited for the key unit, not the still
    part.unlink()


def test_a_burst_past_the_channels_rate_is_dropped_and_waits_for_a_key_unit(
    spawned: list[_TencProc], killed: list[tuple[int, int]], tmp_path: Path
) -> None:
    part, link = _tenc_part(tmp_path), _TencLink()
    part.opened({"cams": [{**_TENC_CAM, "c": 4, "fps": 2}]}, link, _tenc_run(tmp_path))
    spawned[0].emit(_tenc_h264(16))  # 15 whole units in one second; the rate is 2 x 2 + 5 = 9
    _tenc_ready(part)
    assert [u[3] for u in link.units] == [1, 0, 0, 0, 0, 1, 0, 0, 0]
    assert link.drops["budget"] == 2  # unit 9, and unit 10 (a key unit, still past the rate)
    assert link.drops["queue"] == 4  # units 11 to 14 waited for a key unit
    cast(_TencClock, part.clock).now += 1.0
    spawned[0].emit(AUD + SLICE)
    _tenc_ready(part)
    assert [u[3] for u in link.units][9:] == [1]  # unit 15, the next key unit, after a second
    part.unlink()


def test_a_unit_over_1_mib_ends_the_child(
    spawned: list[_TencProc], killed: list[tuple[int, int]], tmp_path: Path
) -> None:
    part, link = _tenc_part(tmp_path), _TencLink()
    part.opened({"cams": [{**_TENC_CAM, "c": 4}]}, link, _tenc_run(tmp_path))
    proc, stream = spawned[0], part.streams[4]
    proc.emit(AUD + SLICE)
    for _ in range(20):
        if stream.ended:
            break
        proc.emit(b"\x07" * 60000)
        _tenc_ready(part)
    assert stream.ended == "unit_too_large"
    assert killed == [(TENC_PID, signal.SIGKILL)] and proc.stdin.closed
    assert part.fds() == []
    part.unlink()


def test_an_image_topic_starts_its_encoder_on_the_first_frame(
    spawned: list[_TencProc], killed: list[tuple[int, int]], tmp_path: Path
) -> None:
    sources = _TencSources()
    part, link = _tenc_part(tmp_path, sources), _TencLink()
    image = {"c": 6, "topic": "/cam/image_raw", "width": 16, "height": 16, "fps": 5}
    got = part.opened({"images": [image]}, link, _tenc_run(tmp_path))
    assert got["taken"] == [6] and got["video"][0]["encoder"] == "x264" and spawned == []
    sink, clock = sources.image_sinks[6], cast(_TencClock, part.clock)
    frame = bytes(16 * 16 * 3)
    sink(1, "bgr8", frame)
    assert len(spawned) == 1 and "rawvideoparse" in spawned[0].argv
    sink(2, "bgr8", frame)  # within the same fifth of a second: decimated
    clock.now += 0.2
    sink(3, "rgb8", frame)  # another encoding than the encoder started with: dropped
    clock.now += 0.2
    sink(4, "bgr8", frame)
    assert spawned[0].heard() == frame * 2 and link.drops["reader"] == 1
    part.unlink()
    assert 6 not in sources.image_sinks


def test_an_h264_image_topic_is_passed_through_with_no_encoder(
    spawned: list[_TencProc], tmp_path: Path
) -> None:
    sources = _TencSources()
    part, link = _tenc_part(tmp_path, sources), _TencLink()
    images = [{"c": 6, "topic": "/cam/h264", "width": 64, "height": 48, "fps": 30}]
    part.opened({"images": images}, link, _tenc_run(tmp_path))
    sources.image_sinks[6](1, "h264", _tenc_h264(3))
    sources.image_sinks[6](2, "h264", _tenc_h264(1))
    assert spawned == [] and [u[3] for u in link.units] == [1, 0, 0]
    part.unlink()


def test_an_image_topic_with_no_reader_is_refused(spawned: list[_TencProc], tmp_path: Path) -> None:
    part = _tenc_part(tmp_path, _TencSources(routed=False))
    images = [{"c": 6, "topic": "/cam", "width": 64, "height": 48, "fps": 30}]
    got = part.opened({"images": images}, _TencLink(), _tenc_run(tmp_path))
    assert got == {"video": [], "taken": [], "refused": [{"c": 6, "reason": "no_reader"}]}


def test_stop_closes_stdin_waits_two_seconds_then_kills_the_group(
    spawned: list[_TencProc], killed: list[tuple[int, int]], monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:  # fmt: skip
    monkeypatch.setattr(_TencProc, "hang", True)
    part = _tenc_part(tmp_path)
    part.opened(_TENC_TWO, _TencLink(), _tenc_run(tmp_path))
    started = time.monotonic()
    part.close()
    assert time.monotonic() - started < 1.0  # the spies do not sleep: one shared deadline
    assert all(p.stdin.closed for p in spawned)
    assert killed == [(TENC_PID, signal.SIGKILL)] * 2
    assert all(p.waits[0] is not None and p.waits[0] <= encoders.STOP_WAIT_S for p in spawned)


def test_a_child_that_dies_ends_its_stream_only(
    spawned: list[_TencProc], killed: list[tuple[int, int]], tmp_path: Path
) -> None:
    part, link = _tenc_part(tmp_path), _TencLink()
    part.opened(_TENC_TWO, link, _tenc_run(tmp_path))
    os.close(spawned[0].child_out)
    spawned[0].child_out = -1
    _tenc_ready(part)
    assert part.streams[1].ended == "died" and part.streams[2].ended is None
    part.unlink()


def test_the_last_stills_are_sent_and_a_closed_stills_pipe_leaves_the_loop(
    spawned: list[_TencProc], killed: list[tuple[int, int]], tmp_path: Path
) -> None:
    part, link = _tenc_part(tmp_path), _TencLink()
    part.opened(_TENC_TWO, link, _tenc_run(tmp_path))
    one, two = spawned
    os.close(cast(int, two.still))  # camera 2's stills end, its video goes on
    two.still = None
    _tenc_ready(part)
    assert part.streams[2].still_fd is None and part.streams[2].ended is None
    one.emit(_tenc_jpeg(7), still=True)  # camera 1 writes a last still, then ends
    os.close(one.child_out)
    one.child_out = -1
    _tenc_ready(part)
    assert part.streams[1].ended == "died" and [u[2] for u in link.units] == [_tenc_jpeg(7)]
    part.unlink()


# --- the CPU figure -------------------------------------------------------------------------
def _tenc_stat(utime: int, stime: int) -> bytes:
    return f"4242 (gst (a) b) S 1 2 2 0 -1 4194560 10 0 0 0 {utime} {stime} 0 0".encode()


def test_the_cpu_figure_comes_from_a_pair_of_stat_lines() -> None:
    assert encoders.cpu_percent_of(_tenc_stat(100, 50), _tenc_stat(140, 60), 1.0, 100) == 50.0
    assert encoders.cpu_percent_of(_tenc_stat(100, 50), _tenc_stat(500, 50), 2.0, 100) == 200.0
    assert encoders.cpu_percent_of(_tenc_stat(100, 50), _tenc_stat(100, 50), 0.0, 100) == 0.0
    assert encoders.cpu_percent_of(b"garbage", _tenc_stat(1, 1), 1.0, 100) == 0.0
    most = encoders.cpu_percent_of(_tenc_stat(0, 0), _tenc_stat(10**9, 0), 1.0, 100)  # capped
    assert most == encoders.CPU_PCT_MAX


# --- the laws -------------------------------------------------------------------------------

_TENC_WORDS = ("x264enc", "libx264", "libvpx", "gst-launch", "gst-inspect", "ffmpeg")
_TENC_NAMES = re.compile("|".join(map(re.escape, _TENC_WORDS + defs.HARDWARE_H264)), re.I)


def test_no_file_under_the_stream_trees_names_an_encoder() -> None:
    files = [p for p in STREAM_DIR.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    assert any(p.name == "encoders.py" for p in files)
    named = [p.name for p in files if _TENC_NAMES.search(p.read_text(errors="replace"))]
    assert named == []
    assert _TENC_NAMES.search(Path(defs.__file__).read_text())


def test_the_definitions_are_literals_that_import_on_python_38() -> None:
    tree = ast.parse(Path(defs.__file__).read_text(), feature_version=(3, 8))
    assert all(isinstance(node, ast.Assign) for node in tree.body[1:])
    for node in tree.body[1:]:
        ast.literal_eval(cast(ast.Assign, node).value)


def test_encoders_keeps_its_row_of_the_law() -> None:
    text = (ROBOT_DIR / "encoders.py").read_text()
    assert _law_violations("encoders.py", text) == []
    assert "argv" in " ".join(_law_violations("encoders.py", text + "\nPopen(['/usr/bin/x'])\n"))


# --- opt-in: the real pipelines -------------------------------------------------------------

_TENC_TOOLS = [("x264_gst", "x264", "gst", "x264enc"), ("x264_ffmpeg", "x264", "av", "libx264"),
               ("vp8_ffmpeg", "vp8", "av", "libvpx")]  # fmt: skip
_TENC_LIVE = [(f"{n}_{e}", w, t, el, e) for n, w, t, el in _TENC_TOOLS for e in ("bgr8", "jpeg")]
_TENC_TO_JPEG = ("-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-video_size",
                 "640x360", "-i", "pipe:0", "-c:v", "mjpeg", "-f", "image2pipe",
                 "pipe:1")  # fmt: skip


def _tenc_frames(encoding: str, tmp_path: Path) -> list[bytes]:
    """60 frames of a moving pattern: raw BGR, or each made a JPEG by the ffmpeg binary."""
    raw = [bytes(((x // 3 + 8 * i) & 0xFF) for x in range(640 * 3)) * 360 for i in range(60)]
    if encoding == "bgr8":
        return raw
    if not os.path.exists(defs.AV_LAUNCH):
        pytest.skip("no tool on this computer makes the JPEG frames")
    made = subprocess.run(  # noqa: S603 - a fixed argv, its binary pinned
        [defs.AV_LAUNCH, *_TENC_TO_JPEG], input=b"".join(raw), capture_output=True, timeout=60,
        check=True, env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "jpeg")},
    ).stdout  # fmt: skip
    frames = [unit for unit, _ in encoders.JpegSplitter().feed(made)]
    return frames if len(frames) == 60 else pytest.fail("ffmpeg made no 60 JPEG frames")


def _tenc_real_cache() -> dict[str, int]:
    """The real home's GStreamer cache, each path with its mtime (a child must not touch it)."""
    root = Path.home() / ".cache" / "gstreamer-1.0"
    return {str(p): p.stat().st_mtime_ns for p in [root, *root.rglob("*")] if p.exists()}


def _tenc_drain(stream: encoders.EncoderStream, clock: _TencClock, seconds: float) -> None:
    """One wake of the loop; the fake clock moves on as the encoder's real output arrives."""
    fds = stream.fds()
    if fds:
        for fd in select.select(fds, [], [], seconds)[0]:
            stream.ready(fd)
    stream.flush(0.0)
    clock.now += seconds


@pytest.mark.skipif(not LIVE, reason="SOLUS_LIVE_STREAM_TOOLS=1 runs the real encoders")
@pytest.mark.parametrize(
    ("name", "word", "tool", "element", "encoding"), _TENC_LIVE, ids=[c[0] for c in _TENC_LIVE]
)
def test_live_each_pipeline_encodes_60_frames(
    name: str, word: str, tool: str, element: str, encoding: str, tmp_path: Path
) -> None:
    binary = defs.GST_LAUNCH if tool == "gst" else defs.AV_LAUNCH
    if not os.path.exists(binary) or element not in encoders.present_names():
        pytest.skip("this encoder is not on this computer")
    frames, real_cache = _tenc_frames(encoding, tmp_path), _tenc_real_cache()
    link, clock, run = _TencLink(), _TencClock(), _tenc_run(tmp_path)
    choice = encoders.EncoderChoice(word, tool, element, True)
    stream = encoders.EncoderStream(
        3, choice, {"kind": "image", "width": 640, "height": 360, "fps": 30}, run, link, clock
    )
    stream.window = children.RateWindow(10_000, 1 << 40, clock)  # the encoder, not the budget
    deadline = time.monotonic() + 60
    try:
        for i, frame in enumerate(frames):
            clock.now += 1 / 30
            stream.feed_frame(i, encoding, frame)
            while stream.pending and time.monotonic() < deadline:
                _tenc_drain(stream, clock, 0.02)
        stream.close_input()
        while stream.fds() and time.monotonic() < deadline:
            _tenc_drain(stream, clock, 0.2)
    finally:
        stream.stop()
    stills = [u for u in link.units if u[2].startswith(b"\xff\xd8")]
    video = [u for u in link.units if not u[2].startswith(b"\xff\xd8")]
    assert len(video) >= 55 and video[0][3] == wire.FLAG_KEY_UNIT
    if word == "x264":
        for unit in video:
            types = media_units.parse_unit(_tenc_frame(unit[2], bool(unit[3]))).nal_types
            assert 5 not in types or (7 in types and 8 in types and types.index(7) < types.index(5))
        assert {7, 8, 5} <= set(media_units.parse_unit(_tenc_frame(video[0][2], True)).nal_types)
    else:
        assert not video[0][2][0] & 1
    assert 7 <= len(stills) <= 13 and stream.ended == "stopped"  # 2 s at about 5 stills a second
    wrote = {p.relative_to(run) for p in (tmp_path / "home").rglob("*") if p.is_file()}
    assert wrote <= {Path("gst-registry.bin")}  # the child's HOME is its run folder: no cache
    assert _tenc_real_cache() == real_cache  # nor did it write in the real home's cache
