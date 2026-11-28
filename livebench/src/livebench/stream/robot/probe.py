"""Live Bench's streamer probe (P10-07; 1.5, 1.18): `/usr/bin/python3 -I -S -` reads it, the
definitions module's text (`GST_INSPECT`, `GST_LAUNCH`, `AV_LAUNCH`, `AV_LIST`, `PROBE_ORDER`,
`STILL_ENCODERS`, and the trial's `HEADS`, `TRIAL_SOURCES`, `ENCODE`, `TRIAL_VALUES`) and
`probe_main()`. One JSON line of the hello's facts; its encoder is the first present branch that
passes the streamer's own trial (K34 a), with the streamer's limits and, like its, every check
scanning the plugins cold, so the install card names the encoder that will run; every wait
bounded; nothing left behind (one mkdtemp folder, a fresh registry folder per check inside it,
removed); the cipher a presence check (only `wire.py`
imports it); no annotations or f-strings."""

import json
import os
import re
import select
import shutil
import signal
import sys
import tempfile
import time
from subprocess import DEVNULL, PIPE, Popen, TimeoutExpired

PROBE_PYTHON_MIN, EXIT_PYTHON_OLD = (3, 8), 6
PROBE_TOTAL_S, PROBE_CHECK_S, PROBE_OUT_MAX = 12.0, 5.0, 64 * 1024  # the streamer's limits
TRIAL_S, TRIAL_OUT_MAX = 2.0, 1024 * 1024  # one trial and its output: the streamer's (1.6)
KILL_WAIT_S = 2.0  # the most a killed check is waited for (the streamer's STOP_WAIT_S)
DISTROS, H264_WORDS = ("humble", "iron", "jazzy", "kilted", "rolling"), ("hardware", "x264")
_PR_VIDEO, _PR_CAN = re.compile(r"video[0-9]{1,2}\Z"), re.compile(r"(can|vcan|slcan)[0-9]{1,3}\Z")
_PR_AEAD = os.path.join("hazmat", "primitives", "ciphers", "aead.py")
_PR_AUD, _PR_START = b"\x00\x00\x01\x09", b"\x00\x00\x01"


def _pr_finish(proc, end):  # type: (Popen[bytes], float) -> int | None
    try:
        return proc.wait(timeout=max(0.0, end - time.monotonic()))
    except TimeoutExpired:  # not reaped yet, so its group is still its own: no other is hit
        os.killpg(proc.pid, signal.SIGKILL)  # its own session: the check and its children
        try:
            proc.wait(timeout=KILL_WAIT_S)  # a child stuck in a driver is left to the kernel
        except TimeoutExpired:
            pass
        return None


def _pr_env(folder):  # type: (str) -> dict[str, str]
    """A check's whole environment: a home and plugin registry of its own, new in `folder`, so
    every check scans the plugins cold, as the streamer's (whose registry is never written)."""
    own = tempfile.mkdtemp(dir=folder)
    return {"PATH": "/usr/bin:/bin", "HOME": own, "LC_ALL": "C",
            "GST_REGISTRY": os.path.join(own, "gst-registry.bin")}  # fmt: skip


def _pr_inspect(element, folder, total):  # type: (str, str, float) -> bool
    end = min(time.monotonic() + PROBE_CHECK_S, total)
    argv = [GST_INSPECT, element]  # type: ignore[name-defined]  # noqa: F821
    try:
        proc = Popen(argv, stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL, close_fds=True,  # noqa: S603
                     start_new_session=True, env=_pr_env(folder))  # fmt: skip
    except OSError:
        return False
    return _pr_finish(proc, end) == 0


def _pr_read(proc, end, most):  # type: (Popen[bytes], float, int) -> tuple[bytes, int | None]
    """At most `most` bytes of a check's stdout by `end`, and its exit code (None: killed)."""
    out = b""
    with proc.stdout:  # type: ignore[union-attr]
        fd = proc.stdout.fileno()  # type: ignore[union-attr]
        chunk = b"-"
        while chunk and len(out) < most:
            ready = select.select([fd], [], [], max(0.0, end - time.monotonic()))[0]
            chunk = os.read(fd, most - len(out)) if ready else b""
            out += chunk
    return out, _pr_finish(proc, 0.0 if len(out) >= most else end)  # past the cap: ended at once


def _pr_listed(folder, total):  # type: (str, float) -> set[str]
    end = min(time.monotonic() + PROBE_CHECK_S, total)
    argv = [AV_LAUNCH] + list(AV_LIST)  # type: ignore[name-defined]  # noqa: F821
    try:
        proc = Popen(argv, stdin=DEVNULL, stdout=PIPE, stderr=DEVNULL, close_fds=True,  # noqa: S603
                     start_new_session=True, env=_pr_env(folder))  # fmt: skip
    except OSError:
        return set()
    out = _pr_read(proc, end, PROBE_OUT_MAX)[0]
    rows = [line.split() for line in out.decode("ascii", "replace").splitlines()]
    return set(row[1] for row in rows if len(row) > 1)


def _pr_key(unit):  # type: (bytes) -> bool | None
    """An H.264 unit's key flag; None for an IDR without SPS and PPS before it."""
    types, at = [], unit.find(_PR_START)
    while 0 <= at < len(unit) - 3:
        types.append(unit[at + 3] & 0x1F)
        at = unit.find(_PR_START, at + 3)
    if 5 not in types:
        return False
    return True if {7, 8} <= set(types[: types.index(5)]) else None


def _pr_h264_ok(out):  # type: (bytes) -> bool
    """Cut at each delimiter as the streamer's splitter does: it opens with a whole key unit."""
    if not out.startswith((_PR_AUD, b"\x00" + _PR_AUD)):
        return False
    starts, at = [0], out.find(_PR_AUD, 3)
    while at >= 0:
        starts.append(at - 1 if out[at - 1] == 0 else at)
        at = out.find(_PR_AUD, at + 3)
    keys = [_pr_key(out[a:b]) for a, b in zip(starts, starts[1:] + [len(out)])]
    return keys[0] is True and None not in keys


def _pr_ivf_ok(out):  # type: (bytes) -> bool
    """VP8 in IVF, read as the streamer's splitter does: its first whole frame is a key frame."""
    if len(out) < 32 or out[:4] != b"DKIF" or out[8:12] != b"VP80":
        return False
    at, keys = 32, []
    while len(out) - at >= 12:
        size = int.from_bytes(out[at : at + 4], "little")
        if not 0 < size <= TRIAL_OUT_MAX:
            return False
        if len(out) < at + 12 + size:
            break
        keys.append(not out[at + 12] & 1)
        at += 12 + size
    return bool(keys) and keys[0]


def _pr_trial(branch, folder, total):  # type: (tuple[str, str, str], str, float) -> bool
    """The streamer's trial (1.6): the definitions' test pattern through the branch's own fixed
    pipeline, by the same pinned binary, within `TRIAL_S` and the probe's total."""
    word, tool, name = branch
    end = min(time.monotonic() + TRIAL_S, total)
    if end <= time.monotonic():
        return False
    parts = HEADS[tool] + TRIAL_SOURCES[tool] + ENCODE[name]  # type: ignore[name-defined]  # noqa: F821
    tail = [token.format(**TRIAL_VALUES) for token in parts]  # type: ignore[name-defined]  # noqa: F821
    argv = [GST_LAUNCH] + tail  # type: ignore[name-defined]  # noqa: F821
    if tool == "av":
        argv = [AV_LAUNCH] + tail  # type: ignore[name-defined]  # noqa: F821
    try:
        proc = Popen(argv, stdin=DEVNULL, stdout=PIPE, stderr=DEVNULL, close_fds=True,  # noqa: S603
                     start_new_session=True, env=_pr_env(folder))  # fmt: skip
    except OSError:
        return False
    out, code = _pr_read(proc, end, TRIAL_OUT_MAX)
    return code == 0 and (_pr_ivf_ok(out) if word == "vp8" else _pr_h264_ok(out))


def _pr_encoders(folder, total):  # type: (str, float) -> dict[str, object]
    """The words of the first present branch that passes its trial, as the streamer chooses
    (K34 a); `vp8` stays a present library unless every trial failed (none will run)."""
    order, stills = PROBE_ORDER, STILL_ENCODERS  # type: ignore[name-defined]  # noqa: F821
    elements = [name for _, tool, name in order if tool == "gst"] + [stills["gst"]]
    have = set(n for n in elements if time.monotonic() < total and _pr_inspect(n, folder, total))
    libraries = set(name for _, tool, name in order if tool == "av") | {stills["av"]}
    have |= _pr_listed(folder, total) & libraries if time.monotonic() < total else set()
    found = next((b for b in order if b[2] in have and _pr_trial(b, folder, total)), None)
    h264 = found[0] if found is not None and found[0] in H264_WORDS else None
    vp8 = found is not None and any(word == "vp8" and name in have for word, _, name in order)
    return {"h264": h264, "vp8": vp8, "jpeg": found is not None and stills[found[1]] in have}


def _pr_trusted(path):  # type: (str) -> bool
    info = os.stat(path) if os.path.isdir(path) else None
    return info is not None and info.st_uid == 0 and not info.st_mode & 0o022


def probe_cipher(dirs):  # type: (list[str]) -> str
    for base in dirs:
        package = os.path.realpath(os.path.join(base, "cryptography"))
        inside = os.path.dirname(package) == os.path.realpath(base) and _pr_trusted(base)
        if inside and _pr_trusted(package) and os.path.isfile(os.path.join(package, _PR_AEAD)):
            return "chacha20poly1305"
    return "none"


def _pr_names(folder, pattern):  # type: (str, re.Pattern[str]) -> list[str]
    return sorted(filter(pattern.match, os.listdir(folder))) if os.path.isdir(folder) else []


def probe_facts():  # type: () -> dict[str, object]
    folder = tempfile.mkdtemp()
    try:
        encoders = _pr_encoders(folder, time.monotonic() + PROBE_TOTAL_S)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    lib = "python3." + str(sys.version_info[1]) + "/site-packages"
    dirs = ["/usr/lib/python3/dist-packages", "/usr/lib/" + lib, "/usr/lib64/" + lib]
    cams = sorted(_pr_names("/dev", _PR_VIDEO), key=lambda name: int(name[5:]))[:16]
    try:
        disk = os.statvfs(os.path.expanduser("~"))
        disk_free = int(disk.f_bavail * disk.f_frsize)
    except OSError:
        disk_free = 0
    return {"v": 1, "py": list(sys.version_info[:3]), "cipher": probe_cipher(dirs),
            "distros": [d for d in DISTROS if os.path.isfile("/opt/ros/" + d + "/setup.sh")],
            "encoders": encoders, "cams": ["/dev/" + name for name in cams],
            "can": _pr_names("/sys/class/net", _PR_CAN)[:8], "disk_free": disk_free}  # fmt: skip


def probe_main():  # type: () -> None
    if tuple(sys.version_info[:2]) < PROBE_PYTHON_MIN:
        sys.stdout.write("python_old\n")
        sys.exit(EXIT_PYTHON_OLD)
    sys.stdout.write(json.dumps(probe_facts(), separators=(",", ":")) + "\n")
