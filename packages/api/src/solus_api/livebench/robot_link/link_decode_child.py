"""SOLUSDEV-330 P10-11 (P10 spec 1.11): the live decoder child, run by `link_decoder` as `python -I
-m <this>`, one a link. It imports P6's adapter and picture measures, then confines itself before
it reads a byte: root or a held capability is exit 5; then its resource limits, `NO_NEW_PRIVS`,
non-dumpable, Landlock, required (a kernel without it is exit 4 too: read beneath the import
roots only, never `/`, the home or an ancestor of it, and no write right anywhere, for the child
has no file to write), then `child_cage`'s filter with no exec and no metadata change; a step that
does not apply is exit 4. Off Linux only the limits are set. It then answers each record of its
input (the records: `link_decoder`'s docstring) until the input ends (exit 0); a record the parent
never sends is exit 2. Each bad record is refused alone, with one fixed word; the child logs
nothing. `--selftest` (tests only) puts on the same cage and writes down what it refuses."""

from __future__ import annotations

import contextlib
import ctypes
import io
import json
import math
import os
import pwd
import re
import resource
import socket
import sys
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Final

from PIL import Image

from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.livebench import child_cage as cg
from solus_api.livebench.recordings import convert_media as cm
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings.ros2 import ros2_decode as rd
from solus_api.livebench.robot_link import link_decoder as ld

_LDC_ARGS_EXIT: Final = 2
_LDC_MODES: Final = ("full", "no-landlock", "no-prctl")  # each but `full` is a seam of the cage
_LDC_NO_NEW_PRIVS, _LDC_SET_DUMPABLE, _LDC_GET_DUMPABLE, _LDC_GET_SECCOMP = 38, 4, 3, 21
_LDC_READ: Final = cg.CAGE_READ | cg.CAGE_READ_DIR
_LDC_LIMITS: Final = (  # (kind, bound), set soft and hard after the imports
    (resource.RLIMIT_CORE, 0), (resource.RLIMIT_AS, ld.DECODER_ADDRESS_BYTES),
    (resource.RLIMIT_FSIZE, 0), (resource.RLIMIT_NOFILE, 32), (resource.RLIMIT_NPROC, 0),
)  # fmt: skip
_LDC_LIMIT_NAMES: Final = ("RLIMIT_AS", "RLIMIT_FSIZE", "RLIMIT_NOFILE", "RLIMIT_NPROC",
                           "RLIMIT_CORE")  # fmt: skip
_LDC_DEVICE: Final = re.compile(it.CHANNEL_NAME_PATTERN)
_LDC_SIGNAL: Final = re.compile(it.SIGNAL_NAME_PATTERN)
_LDC_JPEG: Final = b"\xff\xd8\xff"
_LDC_STILL_PIXELS: Final = 16 * 640 * 360  # as `look_stills`: 4 times the still's box a side
_LDC_STILLS_KEPT: Final = 64  # channels whose last still is kept for `scene_change`
_LDC_SKIP: Final = 64 * 1024
#: what P6's views and Pillow raise on hostile bytes (P6's own error and the picture's are both
#: `ValueError`s); a `MemoryError` ends the child, which the parent restarts once
_LDC_UNREADABLE: Final = (ValueError, TypeError, KeyError, IndexError, OverflowError, EOFError,
                          SyntaxError, OSError, AttributeError)  # fmt: skip
_LDC_VIEWS: Final[dict[str, Callable[[rd.ViewKind], bool]]] = {
    "numbers": lambda view: rd.VIEW_CHANNEL_KINDS[view] in ("scalar", "lidar"),
    "scan": lambda view: view == "laser_scan", "points": lambda view: view == "point_cloud",
}  # fmt: skip


class _LdcProtocolError(Exception):
    """A record the parent never sends: the child ends (exit 2)."""


class _LdcRefusedError(Exception):
    def __init__(self, word: ld.DecoderRefusalWord) -> None:
        super().__init__(word)
        self.word: ld.DecoderRefusalWord = word


@dataclass(frozen=True, slots=True)
class _LdcChannel:
    topic: str
    asked: str  # the parent's view word
    view: rd.ViewKind  # P6's view of the type
    plan: rd.MessagePlan


def _ldc_fits(pattern: re.Pattern[str], name: object, most: int) -> bool:
    return isinstance(name, str) and len(name) <= most and pattern.fullmatch(name) is not None


def _ldc_device_word(device: rd.DeviceReading) -> ld.DecoderRefusalWord | None:
    if not _ldc_fits(_LDC_DEVICE, device.device_id, it.DEVICE_MAX_CHARS):
        return "name"
    if len(device.values) > ld.DECODER_SIGNALS_MAX:
        return "too_many_signals"
    if not all(_ldc_fits(_LDC_SIGNAL, name, it.SIGNAL_MAX_CHARS) for name in device.values):
        return "name"
    return None if all(map(math.isfinite, device.values.values())) else "not_finite"


def refusal_of_readings(readings: rd.ViewReadings) -> ld.DecoderRefusalWord | None:
    """The word a message is refused for when its readings pass the parent's bounds, or None."""
    if len(readings.devices) > ld.DECODER_DEVICES_MAX:
        return "too_many_devices"
    return next(filter(None, map(_ldc_device_word, readings.devices)), None)


def _ldc_readings_body(c: int, at_us: int, readings: rd.ViewReadings) -> bytes:
    devices = [
        {"device_id": d.device_id, "values": dict(d.values),
         "units": {name: unit for name, unit in d.units.items() if name in d.values}}
        for d in readings.devices if d.values
    ]  # fmt: skip
    return json.dumps({"c": c, "at_us": at_us, "devices": devices}).encode()


def _ldc_define_args(body: bytes) -> dict[str, Any]:
    try:
        args = json.loads(body)
    except ValueError:
        raise _LdcProtocolError from None
    keys = {"c", "topic", "type", "view", "text"}
    if not isinstance(args, dict) or set(args) != keys or not isinstance(args["c"], int):
        raise _LdcProtocolError
    if not 0 <= args["c"] <= ld.DECODER_CHANNEL_MAX or args["view"] not in tuple(_LDC_VIEWS):
        raise _LdcProtocolError
    return args


def _ldc_plan(args: dict[str, Any]) -> _LdcChannel:
    """The channel a define asks for; `_LdcRefusedError` when its names, text or view fail."""
    topic, type_name, text = args["topic"], args["type"], args["text"]
    if not (_ldc_fits(_LDC_DEVICE, topic, it.TOPIC_MAX_CHARS)
            and _ldc_fits(_LDC_DEVICE, type_name, it.TYPE_MAX_CHARS)):  # fmt: skip
        raise _LdcRefusedError("name")
    if not isinstance(text, str):
        raise _LdcRefusedError("definition")
    try:
        plan = rd.compile_definitions(type_name, text)
    except _LDC_UNREADABLE:
        raise _LdcRefusedError("definition") from None
    view = rd.channel_view(type_name, plan)
    if not _LDC_VIEWS[args["view"]](view):
        raise _LdcRefusedError("view")
    return _LdcChannel(topic, args["view"], view, plan)


def _ldc_lidar(channel: _LdcChannel, message: dict[str, Any]) -> tuple[int, bytes] | None:
    if channel.asked == "scan":
        scan = rd.scan_of(message)
        packed = cm.pack_scan(scan.angle_min, scan.angle_increment, scan.ranges,
                              range_min=scan.range_min, range_max=scan.range_max)  # fmt: skip
        return ld.DECODER_OUT_SCAN, packed
    if channel.asked == "points":
        return ld.DECODER_OUT_POINTS, cm.pack_points(rd.cloud_of(message).points)
    return None


def _ldc_picture(data: bytes) -> cm.StoredPicture:
    """A JPEG still, its header checked first (`look_stills.fit_still`'s rule), decoded once."""
    if not data.startswith(_LDC_JPEG):
        raise _LdcRefusedError("picture")
    try:
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as image:  # the header, no pixels
            width, height = image.size
        if max(width, height) > it.IMAGE_MAX_SIDE or width * height > _LDC_STILL_PIXELS:
            raise _LdcRefusedError("picture")
        return cm.normalise_picture(data)
    except (*_LDC_UNREADABLE, Image.DecompressionBombError):
        raise _LdcRefusedError("picture") from None


class _LdcServer:
    """The child's state: each channel's compiled definition and each camera's last still."""

    def __init__(self, write: Callable[[int, bytes], None]) -> None:
        self._write = write
        self._channels: dict[int, _LdcChannel] = {}
        self._stills: dict[int, cm.StoredPicture] = {}

    def take(self, kind: int, body: bytes) -> None:
        if kind == ld.DECODER_IN_DEFINE:
            args = _ldc_define_args(body)
            self._answer(args["c"], lambda: self._define(args))
            return
        if len(body) < ld.DECODER_STAMP.size:
            raise _LdcProtocolError
        c, at_us = ld.DECODER_STAMP.unpack_from(body)
        data = body[ld.DECODER_STAMP.size :]
        step = self._message if kind == ld.DECODER_IN_MESSAGE else self._still
        self._answer(
            c, lambda: step(c, at_us, data) if 0 <= at_us <= MAX_SAFE_INT else _ldc_no("time")
        )

    def refuse(self, c: int, word: ld.DecoderRefusalWord) -> None:
        self._write(ld.DECODER_OUT_REFUSED, json.dumps({"c": c, "reason": word}).encode())

    def _answer(self, c: int, step: Callable[[], None]) -> None:
        try:
            step()
        except _LdcRefusedError as refused:
            self.refuse(c, refused.word)

    def _define(self, args: dict[str, Any]) -> None:
        self._channels = {**self._channels, args["c"]: _ldc_plan(args)}
        self._write(ld.DECODER_OUT_READINGS, _ldc_readings_body(args["c"], 0, rd.ViewReadings(())))

    def _message(self, c: int, at_us: int, data: bytes) -> None:
        channel = self._channels.get(c)
        if channel is None:
            raise _LdcRefusedError("undefined")
        try:
            message = rd.decode_message(channel.plan, data)
            lidar = _ldc_lidar(channel, message)
            readings = rd.scalar_readings(channel.view, channel.topic, message)
        except _LDC_UNREADABLE:
            raise _LdcRefusedError("undecodable") from None
        if (word := refusal_of_readings(readings)) is not None:
            raise _LdcRefusedError(word)
        if lidar is not None:
            self._write(*lidar)
        self._write(ld.DECODER_OUT_READINGS, _ldc_readings_body(c, at_us, readings))

    def _still(self, c: int, at_us: int, data: bytes) -> None:
        picture = _ldc_picture(data)
        values = cm.frame_measures(picture, previous=self._stills.get(c), frame_rate=None)
        kept = {k: v for k, v in self._stills.items() if k != c}
        kept = dict(list(kept.items())[-(_LDC_STILLS_KEPT - 1) :])
        self._stills = {**kept, c: picture}
        units = {name: cm.MEASURE_UNITS[name] for name in values}
        body = {"c": c, "at_us": at_us, "values": values, "units": units}
        self._write(ld.DECODER_OUT_MEASURES, json.dumps(body).encode())


def _ldc_no(word: ld.DecoderRefusalWord) -> None:
    raise _LdcRefusedError(word)


def _ldc_exact(read: Callable[[int], bytes], size: int) -> bytes | None:
    """`size` bytes of the input, or None when it ends first."""
    data = bytearray()
    while len(data) < size:
        part = read(size - len(data))
        if not part:
            return None
        data += part
    return bytes(data)


def _ldc_skip(read: Callable[[int], bytes], size: int) -> bool:
    """A record past its bound is read and dropped, never kept; False when the input ends."""
    while size > 0:
        part = read(min(size, _LDC_SKIP))
        if not part:
            return False
        size -= len(part)
    return True


def _ldc_oversize(read: Callable[[int], bytes], kind: int, size: int, server: _LdcServer) -> bool:
    """A message or still past its bound is refused by its channel; a define is the parent's
    fault (exit 2). False when the input ends."""
    if kind == ld.DECODER_IN_DEFINE:
        raise _LdcProtocolError
    stamp = _ldc_exact(read, ld.DECODER_STAMP.size)
    if stamp is None or not _ldc_skip(read, size - len(stamp)):
        return False
    server.refuse(ld.DECODER_STAMP.unpack(stamp)[0], "too_large")
    return True


def _ldc_serve(read: Callable[[int], bytes], write: Callable[[int, bytes], None]) -> int:
    server = _LdcServer(write)
    try:
        while (head := _ldc_exact(read, ld.DECODER_RECORD.size)) is not None:
            kind, size = ld.DECODER_RECORD.unpack(head)
            if kind not in ld.DECODER_IN_MAX:
                return _LDC_ARGS_EXIT
            if size > ld.DECODER_IN_MAX[kind]:
                if not _ldc_oversize(read, kind, size, server):
                    return 0
                continue
            if (body := _ldc_exact(read, size)) is None:
                return 0
            server.take(kind, body)
    except _LdcProtocolError:
        return _LDC_ARGS_EXIT
    return 0


def _ldc_writer(out: BinaryIO) -> Callable[[int, bytes], None]:
    def write(kind: int, body: bytes) -> None:
        out.write(ld.DECODER_RECORD.pack(kind, len(body)) + body)
        out.flush()

    return write


# ── the cage ─────────────────────────────────────────────────────────────────────────────────


def _ldc_rules() -> list[tuple[str, int]]:
    """Read beneath each import root (a file such as a zip read only), never `/`, the home
    directory or an ancestor of it (keys and settings live there). No write right at all."""
    home = Path("/")
    with contextlib.suppress(KeyError):
        home = Path(os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir))
    rules: list[tuple[str, int]] = []
    for entry in dict.fromkeys(e for e in sys.path if os.path.isabs(e)):
        real = Path(os.path.realpath(entry))
        if real.exists() and not home.is_relative_to(real):
            rules.append((str(real), _LDC_READ if real.is_dir() else cg.CAGE_READ))
    return rules


def _ldc_limits() -> None:
    """Each bound, soft and hard (never above a hard bound already lower); raises when refused."""
    for kind, bound in _LDC_LIMITS:
        hard = resource.getrlimit(kind)[1]
        value = bound if hard == resource.RLIM_INFINITY else min(bound, hard)
        resource.setrlimit(kind, (value, value))


def _ldc_set(libc: ctypes.CDLL, option: int, value: int) -> bool:
    ulong = ctypes.c_ulong
    return int(libc.prctl(option, ulong(value), ulong(0), ulong(0), ulong(0))) == 0


def _ldc_cage(seam: str | None) -> tuple[int | None, int]:
    """The steps on Linux; also the Landlock ABI applied. None applied is unconfined (K23)."""
    sys.dont_write_bytecode = True
    if cg.cage_privileged(os.geteuid(), cg.cage_status()):  # before Landlock hides /proc
        return ld.DECODER_PRIVILEGED_EXIT, 0
    rules, libc = _ldc_rules(), ctypes.CDLL(None, use_errno=True)
    _ldc_limits()
    if not (_ldc_set(libc, _LDC_NO_NEW_PRIVS, 1) and _ldc_set(libc, _LDC_SET_DUMPABLE, 0)):
        return ld.DECODER_UNCONFINED_EXIT, 0
    abi = 0 if seam == "no-landlock" else cg.cage_landlock(libc, rules)  # the seam: not applied
    if abi == 0:  # no kernel Landlock, a refusal or the seam: the import roots stay writable
        return ld.DECODER_UNCONFINED_EXIT, 0
    prctl: Callable[..., int] = (lambda *_: -1) if seam == "no-prctl" else libc.prctl
    if not cg.cage_seccomp(prctl, no_exec=True, no_meta=True):
        return ld.DECODER_UNCONFINED_EXIT, abi
    return None, abi


def _ldc_confined(seam: str | None) -> tuple[int | None, int]:
    """None once caged (off Linux: once limited), else the exit code; and the Landlock ABI."""
    try:
        if sys.platform != "linux":
            _ldc_limits()
            return None, 0
        return _ldc_cage(seam)
    except (AttributeError, OSError, ValueError):  # a refused bound, a libc without a call
        return ld.DECODER_UNCONFINED_EXIT, 0


def _ldc_errno(attempt: Callable[[], object]) -> int:
    """0 when `attempt` succeeded, else its errno (-1: none)."""
    try:
        attempt()
    except OSError as exc:
        return exc.errno if exc.errno is not None else -1
    return 0


def _ldc_open(path: str) -> None:
    os.close(os.open(path, os.O_RDONLY | os.O_CLOEXEC))  # opened and closed, never read


def _ldc_selftest(args: list[str]) -> int:
    """`<mode> <outside file> <empty dir>` (tests only): the cage, then harmless tries, as JSON."""
    if len(args) != 3 or args[0] not in _LDC_MODES or not all(map(os.path.isabs, args[1:])):
        return _LDC_ARGS_EXIT
    code, abi = _ldc_confined(None if args[0] == "full" else args[0])
    if code is not None:
        return code
    libc, absent = ctypes.CDLL(None, use_errno=True), os.path.join(args[2], "absent")
    made = os.path.join(args[2], "made")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC
    report = {
        "seccomp_mode": int(libc.prctl(_LDC_GET_SECCOMP, 0, 0, 0, 0)), "landlock_abi": abi,
        "dumpable": int(libc.prctl(_LDC_GET_DUMPABLE, 0, 0, 0, 0)),
        "socket": _ldc_errno(lambda: socket.socket().close()),
        "execve": _ldc_errno(lambda: os.execv(absent, [absent])),  # noqa: S606 - absent: ENOENT
        "read_root": _ldc_errno(lambda: _ldc_open(__file__)),
        "read_outside": _ldc_errno(lambda: _ldc_open(args[1])),
        "make_file": _ldc_errno(lambda: os.close(os.open(made, flags, 0o600))),
        "limits": {n: list(resource.getrlimit(getattr(resource, n))) for n in _LDC_LIMIT_NAMES},
    }  # fmt: skip
    os.write(1, json.dumps(report).encode())
    return 0


def _ldc_main() -> int:
    """Bounds on pictures, the arguments, the cage, then the records."""
    Image.MAX_IMAGE_PIXELS = it.IMAGE_MAX_PIXELS
    warnings.simplefilter("error", Image.DecompressionBombWarning)
    Image.preinit()  # every picture module the child opens is loaded before the cage
    args = sys.argv[1:]
    if args[:1] == ["--selftest"]:
        return _ldc_selftest(args[1:])
    if args:
        return _LDC_ARGS_EXIT
    if (caged := _ldc_confined(None)[0]) is not None:
        return caged  # 4 or 5: not confined, nothing read
    return _ldc_serve(sys.stdin.buffer.read, _ldc_writer(sys.stdout.buffer))


if __name__ == "__main__":
    sys.exit(_ldc_main())
