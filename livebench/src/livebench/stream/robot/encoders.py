"""The streamer's video: the encoder probe, one encoder child per camera, the splitters (P10-05).

The probe (1.6) takes the first present branch of the definitions' order (a hardware H.264 encoder,
else software x264 by either tool, else VP8, else none) that passes its trial (`trial_encoder`,
within `TRIAL_S`); the whole probe ends by `PROBE_TOTAL_S`. At start it also ends the encoder
children a killed streamer left behind (`sweep_orphans`). Only the words `hardware`, `x264` and
`vp8` leave this module, every name comes from `stream_encoders`. Each camera or image topic gets
one child: a fixed pipeline of validated values, argv-only, its own session, closed descriptors,
stderr discarded, its home and registry in the link's run folder. Its output is untrusted: H.264 is
cut at each access-unit delimiter, VP8 at each IVF header, stills at SOI/EOI; a unit past 1 MiB or
a stream the laptop could not take ends that child alone. Video and stills share the camera's
channel and sequence (a still starts with a JPEG SOI, which no H.264 or VP8 unit does); after a
dropped video unit the deltas wait for the next key unit.
"""

from __future__ import annotations

import fcntl
import os
import re
import select
import signal
import time
from contextlib import suppress
from subprocess import DEVNULL, PIPE, Popen, TimeoutExpired
from typing import Any, Callable, NamedTuple

from . import children, wire
from . import link as link_bucket

try:  # the zipapp packs the definitions beside this module; the repo keeps them in its vendor tree
    from . import stream_encoders  # type: ignore[attr-defined, unused-ignore]
except ImportError:
    from livebench.definitions import stream_encoders  # type: ignore[no-redef, unused-ignore]

PROBE_S, PROBE_OUT_MAX = 5.0, 64 * 1024  # one probe's deadline and the most of its output read
PROBE_TOTAL_S = 12.0  # the whole probe and its trials: well inside the laptop's 20 s hello wait
TRIAL_S = 2.0  # one encoder's trial: a few frames of a test pattern
STOP_WAIT_S, FRAME_WRITE_S = 2.0, 0.02  # a child's grace after its stdin closes; a frame's write
PACE_BURST = 2.0  # frames in hand after a pause: a late frame and the next on time both go
READ_CHUNK, STILL_HZ, STILL_MAX_SIDE = 256 * 1024, 5, (640, 360)
STILL_BYTES = 64 * 1024  # a still's share of its stream's agreed bytes (STILL_HZ of them a second)
VIDEO_KBPS_MIN = 100  # the least a capped stream is given
_EN_CAPS = {  # the bitrate cap, after the encoder's own name in its branch, per (tool, word)
    ("gst", "hardware"): ("bitrate={bps}",),
    ("gst", "x264"): ("bitrate={kbps}", "vbv-buf-capacity=500"),
    ("av", "x264"): ("-maxrate", "{kbps}k", "-bufsize", "{half}k"),
    ("av", "vp8"): ("-maxrate", "{kbps}k", "-bufsize", "{half}k"),
}  # fmt: skip
CPU_PCT_MAX, FPS_MAX, CAMERAS_MAX, DEV_DIR, VIDEO_MAX = 1600.0, 120.0, 16, "/dev", (1280, 720)
NOWHERE = "/dev/null"  # the probe's home and registry: nothing can be written under a device
UNIT_MAX, H264_WORDS = wire.UNIT_MAX_BYTES, ("hardware", "x264")
_EN_CAMERA, _EN_NODE = re.compile(r"/dev/video[0-9]{1,2}"), re.compile(r"video([0-9]{1,2})")
_EN_SIDES = (("width", 16, 1280, "size"), ("height", 16, 720, "size"), ("fps", 1, 60, "fps"))
_EN_AUDS, _EN_START = (b"\x00\x00\x01\x09", b"\x00\x00\x00\x01\x09"), b"\x00\x00\x01"
_EN_KILLS = ("unit_too_large", "encoder_unusable", "encoder_failed")  # ends that kill at once
PROC_DIR, PROC_SCAN_MAX, ENVIRON_MAX = "/proc", 65536, 4096  # the orphan sweep's bounds
_EN_LINK = re.compile(r"[0-9a-f]{16}")  # a run folder's name: the link id


class EncoderRefusedError(ValueError):
    """A value outside its grammar or a stream the laptop could not take; `word` says which."""

    def __init__(self, word: str) -> None:
        super().__init__(word)
        self.word = word


class EncoderChoice(NamedTuple):
    word: str  # hardware, x264 or vp8
    tool: str  # the definitions' tool word: gst or av
    name: str  # the definitions' element or library
    stills: bool  # the tool's JPEG still encoder is present


def encoder_env(folder: str) -> dict[str, str]:
    """A child's whole environment: its home and GStreamer registry in `folder`."""
    return {"PATH": "/usr/bin:/bin", "HOME": folder, "LC_ALL": "C",
            "GST_REGISTRY": folder + "/gst-registry.bin"}  # fmt: skip


def _en_wall_us() -> int:
    return time.time_ns() // 1000


def _en_kill(proc: Any) -> None:
    with suppress(OSError):
        os.killpg(proc.pid, signal.SIGKILL)
    with suppress(TimeoutExpired):
        proc.wait(timeout=STOP_WAIT_S)


def _en_finish(proc: Any, deadline: float) -> int | None:
    """The child's exit code by `deadline`; past it its session is killed (None)."""
    try:
        return int(proc.wait(timeout=max(0.0, deadline - time.monotonic())))
    except TimeoutExpired:
        _en_kill(proc)
        return None


# --- the probe ------------------------------------------------------------------------------


def _en_end(deadline: float) -> float | None:
    """One check's own deadline within the probe's total; None once the total has passed."""
    now = time.monotonic()
    return None if now >= deadline else min(deadline, now + PROBE_S)


def _en_inspect(name: str, deadline: float) -> bool:
    end, argv = _en_end(deadline), [stream_encoders.GST_INSPECT, name]
    if end is None:
        return False
    try:
        proc = Popen(  # noqa: S603 - a definitions binary and a definitions name
            argv, stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL, close_fds=True,
            start_new_session=True, env=encoder_env(NOWHERE),
        )  # fmt: skip
    except OSError:
        return False
    return _en_finish(proc, end) == 0


def _en_read(fd: int, deadline: float, most: int = PROBE_OUT_MAX) -> bytes:
    out = bytearray()
    while len(out) < most:
        left = deadline - time.monotonic()
        chunk = os.read(fd, most - len(out)) if (
            left > 0 and select.select([fd], [], [], left)[0]) else b""  # fmt: skip
        if not chunk:
            break
        out += chunk
    return bytes(out)


def _en_output(proc: Any, deadline: float, most: int) -> tuple[bytes, int | None]:
    """At most `most` bytes of a probe child's stdout and its exit code (None: it was killed)."""
    with proc.stdout:
        out = _en_read(proc.stdout.fileno(), deadline, most)
    if len(out) >= most:
        _en_kill(proc)
        return out, None
    return out, _en_finish(proc, deadline)


def _en_listed(deadline: float) -> frozenset[str]:
    """The `av` tool's encoder names, from at most `PROBE_OUT_MAX` bytes of its list."""
    end, argv = _en_end(deadline), [stream_encoders.AV_LAUNCH] + list(stream_encoders.AV_LIST)
    if end is None:
        return frozenset()
    try:
        proc = Popen(  # noqa: S603 - a definitions binary and its constant arguments
            argv, stdin=DEVNULL, stdout=PIPE, stderr=DEVNULL, close_fds=True,
            start_new_session=True, env=encoder_env(NOWHERE),
        )  # fmt: skip
    except OSError:
        return frozenset()
    out = _en_output(proc, end, PROBE_OUT_MAX)[0]
    rows = (line.split() for line in out.decode("ascii", "replace").splitlines())
    return frozenset(row[1] for row in rows if len(row) > 1)


def present_names(deadline: float | None = None) -> frozenset[str]:
    """The probe order's elements and libraries, and the still encoders, present here; the
    checks left when `deadline` (the probe's total) has passed count as absent."""
    total = time.monotonic() + PROBE_TOTAL_S if deadline is None else deadline
    order, stills = stream_encoders.PROBE_ORDER, stream_encoders.STILL_ENCODERS
    elements = [name for _, tool, name in order if tool == "gst"] + [stills["gst"]]
    libraries = {name for _, tool, name in order if tool == "av"} | {stills["av"]}
    found = frozenset(n for n in elements if _en_inspect(n, total))
    return found | (_en_listed(total) & libraries)


def _en_trial_ok(word: str, out: bytes) -> bool:
    """The trial's output, read by the stream's own splitter, opens with a whole key unit."""
    splitter: Any = IvfSplitter() if word == "vp8" else H264Splitter()
    try:
        units = splitter.feed(out) + splitter.finish()
    except EncoderRefusedError:
        return False
    return bool(units) and bool(units[0][1])


def trial_encoder(choice: EncoderChoice, deadline: float) -> bool:
    """True when `choice` encodes the definitions' test pattern through its own fixed branch,
    by the same pinned binary, within `TRIAL_S` and the probe's `deadline` (1.6)."""
    end = min(deadline, time.monotonic() + TRIAL_S)
    if end <= time.monotonic():
        return False
    parts = (stream_encoders.HEADS[choice.tool] + stream_encoders.TRIAL_SOURCES[choice.tool]
             + stream_encoders.ENCODE[choice.name])  # fmt: skip
    tail = [token.format(**stream_encoders.TRIAL_VALUES) for token in parts]
    argv = [stream_encoders.AV_LAUNCH] + tail
    if choice.tool == "gst":
        argv = [stream_encoders.GST_LAUNCH] + tail
    try:
        proc = Popen(  # noqa: S603 - a definitions binary and a fixed pipeline of constants
            argv, stdin=DEVNULL, stdout=PIPE, stderr=DEVNULL, close_fds=True,
            start_new_session=True, env=encoder_env(NOWHERE),
        )  # fmt: skip
    except OSError:
        return False
    out, code = _en_output(proc, end, UNIT_MAX)
    return code == 0 and _en_trial_ok(choice.word, out)


Works = Callable[[EncoderChoice, float], bool]


def _en_first_working(have: frozenset[str], works: Works, deadline: float) -> EncoderChoice | None:
    """The first present branch of the probe order that passes its trial."""
    for word, tool, name in stream_encoders.PROBE_ORDER:
        stills = stream_encoders.STILL_ENCODERS[tool] in have
        if name in have and works(EncoderChoice(word, tool, name, stills), deadline):
            return EncoderChoice(word, tool, name, stills)
    return None


def probe_encoders(
    present: frozenset[str] | None = None, works: Works | None = None
) -> tuple[EncoderChoice | None, dict[str, Any]]:
    """The first present branch of the probe order that WORKS (its trial passed), and the
    hello's `encoders` (words only); the whole probe ends by `PROBE_TOTAL_S`."""
    deadline = time.monotonic() + PROBE_TOTAL_S
    have = present_names(deadline) if present is None else present
    choice = _en_first_working(have, trial_encoder if works is None else works, deadline)
    order = stream_encoders.PROBE_ORDER
    h264 = choice.word if choice is not None and choice.word in H264_WORDS else None
    vp8 = choice is not None and any(word == "vp8" and name in have for word, _, name in order)
    return choice, {"h264": h264, "vp8": vp8, "jpeg": bool(choice and choice.stills)}


def video_nodes(dev_dir: str) -> list[str]:
    """This computer's video nodes (the hello's `cams`), in number order."""
    try:
        names = os.listdir(dev_dir)
    except OSError:
        return []
    found = sorted((int(m.group(1)), n) for n in names for m in [_EN_NODE.fullmatch(n)] if m)
    return ["/dev/" + name for _, name in found][:CAMERAS_MAX]


# --- the pipelines --------------------------------------------------------------------------


def still_size(width: int, height: int) -> tuple[int, int]:
    """Within `STILL_MAX_SIDE`, the aspect kept, even sides of at least 16."""
    box_w, box_h = STILL_MAX_SIDE
    wide = width * box_h >= height * box_w
    sw = min(width, box_w) if wide else width * min(height, box_h) // height
    sh = height * sw // width if wide else min(height, box_h)
    return max(16, sw // 2 * 2), max(16, sh // 2 * 2)


def video_codec(word: str, width: int, height: int, fps: int) -> str:
    if word == "vp8":
        return "vp8"
    return "avc1.42E01F" if width * height * fps <= 1280 * 720 * 30 else "avc1.42E020"


def _en_values(source: dict[str, Any], encoding: str | None, still_fd: Any) -> dict[str, Any]:
    if source.get("kind") == "camera":
        dev = source.get("dev")
        if type(dev) is not str or not _EN_CAMERA.fullmatch(dev):
            raise EncoderRefusedError("camera")
    elif encoding != "jpeg" and encoding not in stream_encoders.RAW_FORMATS:
        raise EncoderRefusedError("encoding")
    for key, low, high, word in _EN_SIDES:
        if type(source.get(key)) is not int or not low <= source[key] <= high:
            raise EncoderRefusedError(word)
    if type(still_fd) is not int or still_fd < 0:
        raise EncoderRefusedError("fd")
    w, h, fps = source["width"], source["height"], source["fps"]
    sw, sh = still_size(w, h)
    return {"dev": source.get("dev"), "w": w, "h": h, "fps": fps, "sw": sw, "sh": sh,
            "still_hz": min(STILL_HZ, fps), "still_fd": still_fd, "fmt": ""}  # fmt: skip


def encoder_tail(
    choice: EncoderChoice, source: dict[str, Any], encoding: str | None, still_fd: int | None
) -> list[str]:
    """The pipeline's argv after its binary, every substitution checked before it runs."""
    values = _en_values(source, encoding, still_fd if choice.stills else 0)
    if choice.word in H264_WORDS and (values["w"] | values["h"]) & 1:
        raise EncoderRefusedError("size")  # a 4:2:0 H.264 encoder takes no odd side
    kind = "camera" if source.get("kind") == "camera" else "jpeg" if encoding == "jpeg" else "raw"
    if kind == "raw":
        values["fmt"] = stream_encoders.RAW_FORMATS[encoding][0 if choice.tool == "gst" else 1]
    stills = stream_encoders.STILLS[choice.tool] if choice.stills else ()
    encode = list(stream_encoders.ENCODE[choice.name])
    at = encode.index(choice.name) + 1
    encode[at:at] = _en_cap(choice, source.get("bytes_per_s"))
    parts = (*stream_encoders.HEADS[choice.tool], *stream_encoders.SOURCES[choice.tool][kind],
             *encode, *stills)  # fmt: skip
    return [token.format(**values) for token in parts]


def _en_cap(choice: EncoderChoice, agreed: Any) -> list[str]:
    """The bitrate cap (K34): the stream at 3/4 of the agreed bytes left after its stills, so
    both fit with a quarter spare; none when `open` agreed no bytes."""
    if agreed is None:
        return []
    if type(agreed) is not int or not 1 <= agreed <= wire.CHANNEL_BYTES_MAX:
        raise EncoderRefusedError("bytes")
    kbps = max(VIDEO_KBPS_MIN, (agreed - STILL_HZ * STILL_BYTES) * 6 // 1000)
    caps = _EN_CAPS[(choice.tool, choice.word)]
    return [token.format(bps=kbps * 1000, kbps=kbps, half=kbps // 2) for token in caps]


def _en_spawn(tool: str, tail: list[str], folder: str, keep: tuple[int, ...]) -> Popen[bytes]:
    argv = [stream_encoders.AV_LAUNCH] + tail
    if tool == "gst":
        argv = [stream_encoders.GST_LAUNCH] + tail
    return Popen(  # noqa: S603 - a definitions binary and a fixed pipeline of checked values
        argv, stdin=PIPE, stdout=PIPE, stderr=DEVNULL, close_fds=True, pass_fds=keep,
        start_new_session=True, env=encoder_env(folder),
    )  # fmt: skip


# --- the splitters: `feed` answers whole units as (bytes, key) ------------------------------


def _en_unit(unit: bytes) -> tuple[bytes, bool]:
    """An access unit and its key flag; a key unit must carry SPS and PPS before its IDR."""
    if len(unit) > UNIT_MAX:
        raise EncoderRefusedError("unit_too_large")
    types, at = [], unit.find(_EN_START)
    while 0 <= at < len(unit) - 3:
        types.append(unit[at + 3] & 0x1F)
        at = unit.find(_EN_START, at + 3)
    if 5 not in types:
        return unit, False
    if not {7, 8} <= set(types[: types.index(5)]):
        raise EncoderRefusedError("encoder_unusable")
    return unit, True


class H264Splitter:
    """Annex B cut at each access-unit delimiter; the stream must open with one."""

    def __init__(self) -> None:
        self.buf, self.scan = bytearray(), 3

    def feed(self, data: bytes) -> list[tuple[bytes, bool]]:
        self.buf += data
        if len(self.buf) >= 5 and not self.buf.startswith(_EN_AUDS):
            raise EncoderRefusedError("encoder_unusable")
        out, cut = [], self.buf.find(_EN_AUDS[0], self.scan)
        while cut >= 0:
            start = cut - 1 if self.buf[cut - 1] == 0 else cut
            out.append(_en_unit(bytes(self.buf[:start])))
            del self.buf[:start]
            cut = self.buf.find(_EN_AUDS[0], 3)
        self.scan = max(3, len(self.buf) - 3)
        if len(self.buf) > UNIT_MAX + 5:
            raise EncoderRefusedError("unit_too_large")
        return out

    def finish(self) -> list[tuple[bytes, bool]]:
        """The last unit, once its encoder has ended."""
        rest, self.buf = bytes(self.buf), bytearray()
        return [_en_unit(rest)] if rest.startswith(_EN_AUDS) else []


class IvfSplitter:
    """VP8 in IVF: a 32-byte file header, then a 12-byte header before each frame."""

    def __init__(self) -> None:
        self.buf, self.head = bytearray(), False

    def feed(self, data: bytes) -> list[tuple[bytes, bool]]:
        self.buf += data
        if not self.head and len(self.buf) >= 32:
            if self.buf[:4] != b"DKIF" or self.buf[8:12] != b"VP80":
                raise EncoderRefusedError("encoder_unusable")
            del self.buf[:32]
            self.head = True
        out = []
        while self.head and len(self.buf) >= 12:
            size = int.from_bytes(self.buf[:4], "little")
            if not 0 < size <= UNIT_MAX:
                raise EncoderRefusedError("unit_too_large" if size else "encoder_unusable")
            if len(self.buf) < 12 + size:
                break
            out.append((bytes(self.buf[12 : 12 + size]), not self.buf[12] & 1))
            del self.buf[: 12 + size]
        return out

    def finish(self) -> list[tuple[bytes, bool]]:
        return []


class JpegSplitter:
    """JPEG stills, each from its SOI to its EOI."""

    def __init__(self) -> None:
        self.buf, self.scan = bytearray(), 2

    def feed(self, data: bytes) -> list[tuple[bytes, bool]]:
        self.buf += data
        out = []
        while len(self.buf) >= 2:
            if not self.buf.startswith(b"\xff\xd8"):
                raise EncoderRefusedError("encoder_unusable")
            end = self.buf.find(b"\xff\xd9", self.scan)
            if end < 0:
                self.scan = max(2, len(self.buf) - 1)
                break
            out.append((bytes(self.buf[: end + 2]), False))
            del self.buf[: end + 2]
            self.scan = 2
        if len(self.buf) > UNIT_MAX or any(len(u) > UNIT_MAX for u, _ in out):
            raise EncoderRefusedError("unit_too_large")
        return out


def cpu_percent_of(before: bytes, after: bytes, seconds: float, ticks: int) -> float:
    """A child's CPU over `seconds` from two `/proc/<pid>/stat` lines; one core is 100."""
    used = [_en_ticks(line) for line in (before, after)]
    if used[0] is None or used[1] is None or seconds <= 0 or ticks <= 0:
        return 0.0
    return min(CPU_PCT_MAX, max(0.0, (used[1] - used[0]) / ticks / seconds * 100.0))


def _en_ticks(line: bytes) -> int | None:
    fields = line.rpartition(b")")[2].split()  # the name may hold spaces and parentheses
    try:
        return int(fields[11]) + int(fields[12])  # utime and stime, the stat's 14th and 15th
    except (IndexError, ValueError):
        return None


def _en_stat(pid: int) -> bytes:
    try:
        with open(f"/proc/{pid}/stat", "rb") as stat:
            return stat.read(4096)
    except OSError:
        return b""


def _en_chunk(fd: int) -> bytes | None:
    """What a child wrote (b"" when nothing waits); None at its end."""
    try:
        return os.read(fd, READ_CHUNK) or None
    except BlockingIOError:
        return b""
    except OSError:
        return None


# --- one encoder child ----------------------------------------------------------------------


class EncoderStream:
    """One camera or image topic on channel `c`: its child, units, stills, load and stop. An
    image topic's child starts with its first frame (its encoding); `h264` passes through."""

    def __init__(
        self, c: int, choice: EncoderChoice, source: dict[str, Any], folder: str, link: Any,
        clock: Callable[[], float], wall_us: Callable[[], int] = _en_wall_us,
    ) -> None:  # fmt: skip
        self.c, self.choice, self.source, self.folder, self.link = c, choice, source, folder, link
        self.clock, self.wall_us = clock, wall_us
        self.proc: Popen[bytes] | None = None
        self.out_fd = self.still_fd = self.in_fd = None  # type: int | None
        self.encoding: str | None = None
        self.video: Any = IvfSplitter() if choice.word == "vp8" else H264Splitter()
        self.stills, self.pending = JpegSplitter(), memoryview(b"")
        self.seq = self.sent = 0  # `sent`: video units only, never stills (the counters' fps)
        self.need_key, self.ended = False, None  # type: bool, str | None
        self.size: tuple[int, int] | None = None  # what the child encodes, once it runs
        self.credit, self.paced_at = 1.0, clock()  # the asked rate's frames in hand (`_paced`)
        rate = 2 * source["fps"] + STILL_HZ  # the agreed rate, room for a burst after a stall
        units, size = source.get("units_per_s"), source.get("bytes_per_s")  # `open`'s (K34)
        self.window: Any = children.RateWindow(rate, rate * UNIT_MAX, clock)
        if units and size:  # a unit, or a stream, past the agreed budget drops, counted
            self.window = link_bucket.AgreedBucket(units, size, clock)
        self.mark: tuple[float, bytes, int] = (clock(), b"", 0)

    def start(self, encoding: str | None) -> None:
        """The child, refused before it runs when a value is outside its grammar."""
        still_r, still_w = os.pipe() if self.choice.stills else (-1, -1)
        try:
            tail = encoder_tail(self.choice, self.source, encoding, still_w)
            keep = (still_w,) if self.choice.stills else ()
            self.proc = _en_spawn(self.choice.tool, tail, self.folder, keep)
        except BaseException:
            for fd in (still_r, still_w):
                os.close(fd) if fd >= 0 else None
            raise
        os.close(still_w) if still_w >= 0 else None
        self.encoding, self.still_fd = encoding, still_r if still_r >= 0 else None
        self.size = (self.source["width"], self.source["height"])
        self.in_fd, self.out_fd = self.proc.stdin.fileno(), self.proc.stdout.fileno()  # type: ignore[union-attr]
        for fd in self.fds() + [self.in_fd]:
            os.set_blocking(fd, False)

    def fds(self) -> list[int]:
        return [] if self.ended else [fd for fd in (self.out_fd, self.still_fd) if fd is not None]

    def feed_frame(
        self, recv_us: int, word: str, data: bytes, size: tuple[int, int] | None = None
    ) -> None:
        """The reader's image sink: never raises; a frame it cannot take is dropped. A raw
        frame's `size` is what its encoder starts at (within the caps, else it ends `size`)."""
        try:
            self._frame(word, data, size)
        except EncoderRefusedError as refusal:
            self.end(refusal.word)
        except OSError:
            self.end("encoder_failed")

    def _frame(self, word: str, data: bytes, size: tuple[int, int] | None) -> None:
        if self.ended:
            return
        if self.encoding is None:
            self.encoding = word
            if size is not None and word in stream_encoders.RAW_FORMATS:
                self.source = {**self.source, "width": size[0], "height": size[1]}
            if word != "h264":
                self.start(word)
        other = size is not None and self.size is not None and size != self.size
        passes = word != "h264" or self.choice.word in H264_WORDS  # h264 only to an h264 word
        if word != self.encoding or other or not passes:
            self.link.drops["reader"] += 1
        elif word == "h264":
            for unit, key in self.video.feed(data):
                self._send(unit, key, True)
        elif self._paced():
            self.flush(FRAME_WRITE_S)
            if self.pending:
                self.link.drops["queue"] += 1
                return
            self.pending = memoryview(data)
            self.flush(FRAME_WRITE_S)

    def _paced(self) -> bool:
        """At most the asked fps, a second's frames counted as credit (at most `PACE_BURST` in
        hand): a source at the asked rate with jitter loses none, a faster one is decimated."""
        now = self.clock()
        gained = max(0.0, now - self.paced_at) * self.source["fps"]
        self.credit, self.paced_at = min(PACE_BURST, self.credit + gained), now
        took = self.credit >= 1.0
        self.credit -= took
        return took

    def flush(self, seconds: float) -> None:
        """Writes the waiting frame for at most `seconds`, never more than its pipe takes."""
        deadline = time.monotonic() + seconds
        while self.pending and self.in_fd is not None:
            try:
                self.pending = self.pending[os.write(self.in_fd, self.pending) :]
            except BlockingIOError:
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([], [self.in_fd], [], left)[1]:
                    return
            except OSError:
                return self.end("died")

    def ready(self, fd: int) -> None:
        try:
            if fd == self.out_fd:
                self._video(_en_chunk(fd))
            elif fd == self.still_fd:
                self._stills(_en_chunk(fd))
            self.flush(0.0)
        except EncoderRefusedError as refusal:
            self.end(refusal.word)

    def _stills(self, data: bytes | None) -> bool:
        """Sends the whole stills in `data`; at their end the pipe leaves the loop."""
        if data is None and self.still_fd is not None:
            os.close(self.still_fd)
            self.still_fd = None
        for unit, key in self.stills.feed(data or b""):
            self._send(unit, key, False)
        return bool(data)

    def _video(self, data: bytes | None) -> None:
        for unit, key in self.video.feed(data) if data is not None else self.video.finish():
            self._send(unit, key, True)
        if data is None:  # its end: the stills it wrote last, then the stream
            while self.still_fd is not None and self._stills(_en_chunk(self.still_fd)):
                pass
            self.end("stopped" if self.in_fd is None else "died")

    def _send(self, unit: bytes, key: bool, video: bool) -> None:
        if video and self.need_key and not key:
            self.link.drops["queue"] += 1
            return
        if not self.window.take(len(unit)):
            self.link.drops["budget"] += 1
            self.need_key = self.need_key or video
            return
        seq, self.seq = self.seq, self.seq + 1  # a dropped unit's sequence is spent
        if self.link.send_unit(self.c, seq, self.wall_us(), unit, wire.FLAG_KEY_UNIT * key):
            self.sent += video
            self.need_key = self.need_key and not (video and key)  # a still clears nothing
        elif video:
            self.need_key = True

    def close_input(self) -> None:
        if self.proc is not None and self.proc.stdin is not None:
            with suppress(OSError):
                self.proc.stdin.close()
        self.in_fd, self.pending = None, memoryview(b"")

    def stop(self, deadline: float | None = None) -> None:
        """Stdin closed, the child given until `deadline` (2 s), then its session killed."""
        self.close_input()
        if self.proc is not None:
            _en_finish(self.proc, time.monotonic() + STOP_WAIT_S if deadline is None else deadline)
        self._release("stopped")

    def end(self, word: str) -> None:
        """One stream ends with a word; a refused or failed child is killed at once."""
        if self.ended:
            return
        self.close_input()
        if self.proc is not None:
            _en_kill(self.proc) if word in _EN_KILLS else _en_finish(self.proc, time.monotonic())
        self._release(word)

    def _release(self, word: str) -> None:
        self.ended = self.ended or word
        if self.still_fd is not None:
            os.close(self.still_fd)
        if self.proc is not None and self.proc.stdout is not None:
            self.proc.stdout.close()
        self.proc, self.out_fd, self.still_fd = None, None, None

    def load(self) -> dict[str, Any]:
        """The counters line's `enc` entry: CPU of one core and units a second since the last."""
        now, stat = self.clock(), _en_stat(self.proc.pid) if self.proc else b""
        then, before, sent = self.mark
        seconds, self.mark = now - then, (now, stat, self.sent)
        cpu = cpu_percent_of(before, stat, seconds, os.sysconf("SC_CLK_TCK"))
        fps = min(FPS_MAX, (self.sent - sent) / seconds) if seconds > 0 else 0.0
        width, height = self.size or (None, None)
        return {"c": self.c, "cpu_pct": round(cpu, 1), "fps": round(fps, 1), "width": width,
                "height": height}  # fmt: skip


# --- the orphans a killed streamer left -----------------------------------------------------


def _en_environ(pid: str) -> dict[str, str] | None:
    """A process's whole environment, when this user may read it and it is short."""
    try:
        with open(f"{PROC_DIR}/{pid}/environ", "rb") as environ:
            raw = environ.read(ENVIRON_MAX + 1)
    except OSError:
        return None
    if len(raw) > ENVIRON_MAX:
        return None
    pairs = (item.partition(b"=") for item in raw.split(b"\0") if item)
    return {k.decode("utf-8", "replace"): v.decode("utf-8", "replace") for k, _, v in pairs}


def _en_folder_free(folder: str) -> bool:
    """No live streamer holds this run folder: its `.lock` is free, or it is gone."""
    try:
        fd = os.open(os.path.join(folder, ".lock"), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def _en_orphan(name: str, run: str) -> int | None:
    """The pid of an encoder child (its WHOLE environment is one) of a dead streamer's run."""
    env = _en_environ(name) if name.isdigit() else None
    folder = env.get("HOME", "") if env is not None else ""
    parent, _, leaf = folder.rpartition("/")
    if parent != run or not _EN_LINK.fullmatch(leaf) or env != encoder_env(folder):
        return None
    return int(name) if _en_folder_free(folder) else None


def sweep_orphans(home: str) -> int:
    """At start: end the sessions of encoder children a killed streamer left (a stalled
    camera's child never writes, so it never sees its parent die); how many were ended."""
    run = os.path.join(home, ".solus", "stream", "run")
    try:
        names = os.listdir(PROC_DIR)[:PROC_SCAN_MAX]
    except OSError:
        return 0
    ended = 0
    for name in names:
        pid = _en_orphan(name, run)
        with suppress(OSError):
            if pid is not None and pid != os.getpid() and os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGKILL)  # a session the streamer made for its child
                ended += 1
    return ended


# --- the wiring part ------------------------------------------------------------------------


class EncodersPart:
    """The streamer's video part (K20's seam): the probe at the hello, a stream per camera and
    per image topic at `open`, their units on the link, their load on the counters line."""

    ops: frozenset[str] = frozenset()

    def __init__(self, host: Any) -> None:
        self.host, self.dev_dir = host, DEV_DIR
        self.clock: Callable[[], float] = time.monotonic
        self.wall_us: Callable[[], int] = _en_wall_us
        self.choice: EncoderChoice | None = None
        self.streams: dict[int, EncoderStream] = {}

    def facts(self) -> dict[str, Any]:
        home = getattr(self.host, "home", None)
        if type(home) is str:
            sweep_orphans(home)
        self.choice, said = probe_encoders()
        return {"encoders": said, "cams": video_nodes(self.dev_dir)}

    def fds(self) -> list[int]:
        return [fd for stream in self.streams.values() for fd in stream.fds()]

    def ready(self, fd: int) -> None:
        for stream in self.streams.values():
            if fd in stream.fds():
                return stream.ready(fd)

    def _sources(self) -> Any:
        return next((p for p in getattr(self.host, "parts", []) if hasattr(p, "image_sinks")), None)

    def opened(self, req: dict[str, Any], link: Any, run_dir: str) -> dict[str, Any]:
        self.unlink()
        sources = self._sources()
        routed = sources is not None and sources.route is not None
        items = [(c, "camera") for c in req.get("cams", [])]
        items += [(i, "image") for i in req.get("images", [])]
        out: dict[str, list[Any]] = {"video": [], "taken": [], "refused": []}
        for item, kind in items:
            source, c = {**item, "kind": kind}, item["c"]
            word = self._open(source, link, run_dir, routed)
            if word is not None:
                out["refused"].append({"c": c, "reason": word})
                continue
            if kind == "image":
                sources.image_sinks[c] = self.streams[c].feed_frame
            video = {k: item[k] for k in ("width", "height", "fps")}
            w, h = (item["width"], item["height"]) if kind == "camera" else VIDEO_MAX  # at most
            codec = video_codec(self.choice.word, w, h, item["fps"])  # type: ignore[union-attr]
            out["taken"].append(c)
            out["video"].append({"c": c, "encoder": self.choice.word, "codec": codec, **video})  # type: ignore[union-attr]
        return out

    def _open(self, source: dict[str, Any], link: Any, run_dir: str, routed: bool) -> str | None:
        """A stream for `source`, or the refusal's word."""
        if self.choice is None:
            return "no_encoder"
        if source["kind"] == "image" and not routed:
            return "no_reader"
        stream = EncoderStream(
            source["c"], self.choice, source, run_dir, link, self.clock, self.wall_us
        )
        try:
            stream.start(None) if source["kind"] == "camera" else _en_values(source, "jpeg", 0)
        except EncoderRefusedError as refusal:
            return refusal.word
        except OSError:
            return "encoder_failed"
        self.streams[source["c"]] = stream
        return None

    def counters(self) -> dict[str, Any]:
        return {"enc": [s.load() for _, s in sorted(self.streams.items()) if not s.ended]}

    def unlink(self) -> None:
        """Every child: stdin closed, one shared 2 s, then the sessions left are killed."""
        streams, sources = list(self.streams.values()), self._sources()
        for stream in streams:
            stream.close_input()
        deadline = time.monotonic() + STOP_WAIT_S
        for stream in streams:
            stream.stop(deadline)
            if sources is not None:
                sources.image_sinks.pop(stream.c, None)
        self.streams = {}

    close = unlink


# The wiring seam's name (`streamer._st_parts` calls `encoders.stream_part(streamer)`).
stream_part = EncodersPart
