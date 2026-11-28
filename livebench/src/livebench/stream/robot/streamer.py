"""The streamer's control loop, its heartbeat and its stop paths (P10-03; spec 1.5, 1.7).

One select loop over stdin (the laptop's records), the link's UDP socket, a signal wake-up pipe
and the wired parts' descriptors; no thread. It writes the hello line, then answers each
control line, strictly parsed and bounded before any state changes: a line it refuses ends it
with an `error` line (exit 4). It ends on end of input, `bye`, `HEARTBEAT_LOST_S` without `hb`,
a protocol violation, a signal, or a closed stdout; every exit closes the link (its socket and
keys), the parts, and the link's run folder `~/.solus/stream/run/<link id>/`, its only writes.

Wiring points (P10-04 `sources`, P10-05 `encoders`, P10-06 `recorder` and `recordings`): a
module, once it exists, gives `stream_part(streamer)`, an object with `ops` (control ops it
answers), `answer(req)`, `facts()` (hello keys), `fds()` and `ready(fd)`, `opened(req, link,
run_dir)` (`{"video", "taken", "refused"}`), `counters()` (keys of the counters line), `close()`.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import select
import shutil
import signal
import stat
import sys
import time
from typing import Any, Callable

from . import link, wire

try:  # P10-04
    from . import sources  # type: ignore[attr-defined, unused-ignore]
except ImportError:
    sources = None  # type: ignore[assignment, unused-ignore]
try:  # P10-05
    from . import encoders  # type: ignore[attr-defined, unused-ignore]
except ImportError:
    encoders = None  # type: ignore[assignment, unused-ignore]
try:  # P10-06
    from . import recorder, recordings  # type: ignore[attr-defined, unused-ignore]
except ImportError:
    recorder = recordings = None  # type: ignore[assignment, unused-ignore]

STREAM_EXIT_OK, STREAM_EXIT_ARGV, STREAM_EXIT_DIGEST = 0, 2, 3
STREAM_EXIT_PROTOCOL, STREAM_EXIT_ROOT = 4, 5
LINK_PROTO = "SOLUS-STREAM/1"
HEARTBEAT_LOST_S = 15.0  # no `hb` for this long: a half-open link
COUNTERS_EVERY_S = 1.0
READ_CHUNK = 65536
DRAIN_S = 2.0  # the last lines' flush at exit
SWEEP_MAX = 256  # run folders looked at by the sweep
DISTROS = ("humble", "iron", "jazzy", "kilted", "rolling")
RMWS = ("rmw_fastrtps_cpp", "rmw_cyclonedds_cpp", "rmw_connextdds", "rmw_zenoh_cpp")
_ST_RATES = {"numbers": 200, "video": 60, "scan": 10, "points": 2}
_ST_PULL_OPS = frozenset(("ping", "hb", "bye", "rec_list", "rec_read", "rec_done", "rec_delete"))
_ST_HEX16, _ST_HEX64 = re.compile(r"[0-9a-f]{16}"), re.compile(r"[0-9a-f]{64}")
_ST_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_ST_NAME = re.compile(r"/?[A-Za-z0-9_][A-Za-z0-9_./:@+-]*")
_ST_CAMERA, _ST_CAN = re.compile(r"/dev/video[0-9]{1,2}"), re.compile(r"(can|vcan|slcan)[0-9]{1,3}")
_ST_SEGMENT, _ST_WORKSPACE = re.compile(r"[0-9]{6}\.mcap"), re.compile(r"/[A-Za-z0-9_./+@,:=-]*")
_ST_OFF = {"state": "off", "run": None, "bytes": 0, "reason": None}

Check = Callable[[Any], bool]
_ST_REFUSALS = (recordings.RecordingRefusedError,) if recordings is not None else ()  # P10-06


def _st_deaf(_answer: dict[str, Any]) -> None:  # P10-06: a part that keeps no answer
    return None


class _StEndError(Exception):
    def __init__(self, code: int, word: str | None = None) -> None:
        super().__init__(code)
        self.code, self.word = code, word


def _st_int(low: int, high: int) -> Check:
    return lambda v: type(v) is int and low <= v <= high


def _st_text(pattern: re.Pattern[str], high: int, low: int = 1) -> Check:
    return lambda v: type(v) is str and low <= len(v) <= high and bool(pattern.fullmatch(v))


def _st_word(*words: str) -> Check:
    return lambda v: type(v) is str and v in words


def _st_maybe(check: Check) -> Check:
    return lambda v: v is None or check(v)


def _st_list(check: Check, high: int) -> Check:
    return lambda v: type(v) is list and len(v) <= high and all(check(i) for i in v)


def _st_obj(fields: dict[str, Check], optional: tuple[str, ...] = ()) -> Check:
    """A JSON object with exactly these keys (the optional ones may be absent), each checked."""
    needed = set(fields) - set(optional)
    return lambda v: (
        type(v) is dict and needed <= set(v) <= set(fields) and all(fields[k](v[k]) for k in v)
    )


def _st_shape(optional: tuple[str, ...] = (), **fields: Check) -> Check:
    return _st_obj({"op": lambda v: True, **fields}, optional)


_ST_C, _ST_RUN = _st_int(0, 1023), _st_text(_ST_UUID, 36)
_ST_TOPIC, _ST_TYPE = _st_text(_ST_NAME, 256), _st_text(_ST_NAME, 128)
_ST_SIDES = {"width": _st_int(16, 1280), "height": _st_int(16, 720), "fps": _st_int(1, 60)}
_ST_AGREED = {  # a channel's agreed budget (17.7): the sources keep it; absent or null, the rate
    "units_per_s": _st_maybe(_st_int(1, wire.CHANNEL_UNITS_MAX)),
    "bytes_per_s": _st_maybe(_st_int(1, wire.CHANNEL_BYTES_MAX)),
}  # fmt: skip
_ST_MAY = tuple(_ST_AGREED)
_ST_ROS = _st_obj({
    "distro": _st_word(*DISTROS), "domain": _st_maybe(_st_int(0, 232)),
    "rmw": _st_maybe(_st_word(*RMWS)),
    "workspace": _st_maybe(lambda v: _st_text(_ST_WORKSPACE, 512, 2)(v) and ".." not in v),
})  # fmt: skip
_ST_OPEN_SHAPE = _st_shape(
    ("want", "cams", "images", "can", "lib"),
    link_id=_st_text(_ST_HEX16, 16), laptop_salt=_st_text(_ST_HEX64, 64),
    carrier=_st_word("udp", "ssh"),
    want=_st_list(_st_obj({
        "c": _ST_C, "topic": _ST_TOPIC, "type": _ST_TYPE, "kind": _st_word(*_ST_RATES),
        "rate_hz": _st_int(1, 200), **_ST_AGREED}, _ST_MAY), 32),
    cams=_st_list(_st_obj({"c": _ST_C, "dev": _st_text(_ST_CAMERA, 13), **_ST_SIDES,
                           **_ST_AGREED}, _ST_MAY), 4),
    images=_st_list(_st_obj({"c": _ST_C, "topic": _ST_TOPIC, **_ST_SIDES, **_ST_AGREED},
                            _ST_MAY), 4),
    can=_st_list(_st_obj({"c": _ST_C, "iface": _st_text(_ST_CAN, 8)}), 2),
    lib=_st_maybe(_st_obj({"c": _ST_C, "port": _st_int(1024, 65535)})),
)  # fmt: skip


def _st_channels(req: dict[str, Any]) -> list[int]:
    lib = [req["lib"]["c"]] if req.get("lib") else []
    return [i["c"] for key in ("want", "cams", "images", "can") for i in req.get(key, [])] + lib


def _st_open(req: Any) -> bool:
    """`open`'s shape, then its fit: unique channels, rates by kind, at most 4 videos, 2 lidars."""
    if not _ST_OPEN_SHAPE(req):
        return False
    kinds = [w["kind"] for w in req.get("want", [])]
    indexes = _st_channels(req)
    videos = len(req.get("cams", [])) + len(req.get("images", [])) + kinds.count("video")
    return (
        len(set(indexes)) == len(indexes)
        and all(w["rate_hz"] <= _ST_RATES[w["kind"]] for w in req.get("want", []))
        and videos <= 4 and kinds.count("scan") + kinds.count("points") <= 2
    )  # fmt: skip


_ST_SEG = _st_text(_ST_SEGMENT, 11)
_ST_LINES: dict[str, Check] = {
    "offer": _st_shape(ros=_ST_ROS), "defs": _st_shape(types=_st_list(_ST_TYPE, 64)),
    "open": _st_open, "ping": _st_shape(), "hb": _st_shape(), "bye": _st_shape(),
    "carrier": _st_shape(to=_st_word("ssh", "udp")),
    **{op: _st_shape(run=_ST_RUN) for op in ("record", "record_stop", "rec_list", "rec_delete")},
    "rec_read": _st_shape(
        run=_ST_RUN, name=_ST_SEG, offset=_st_int(0, 17 * 1024 * 1024), n=_st_int(1, 512 * 1024)
    ),
    "rec_done": _st_shape(run=_ST_RUN, name=_ST_SEG, sha256=_st_text(_ST_HEX64, 64)),
}  # fmt: skip


def _st_unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({k for k, _ in pairs}) != len(pairs):
        raise ValueError("a key twice")
    return dict(pairs)


def _st_small_int(text: str) -> int:
    if len(text) > 20:  # no number of the protocol is longer; a huge one costs no time here
        raise ValueError("a number too long")
    return int(text)


def _st_refuse(_text: str) -> Any:
    raise ValueError("NaN or Infinity")


def _st_parse(body: bytes) -> dict[str, Any]:
    """One laptop control line, refused whole unless its op and every key are as 1.7 says."""
    try:
        if not body.isascii():
            raise ValueError("not ASCII")
        req = json.loads(
            body, object_pairs_hook=_st_unique, parse_int=_st_small_int, parse_constant=_st_refuse
        )
    except (ValueError, RecursionError):
        raise _StEndError(STREAM_EXIT_PROTOCOL, "bad_line") from None
    if type(req) is not dict or type(req.get("op")) is not str:
        raise _StEndError(STREAM_EXIT_PROTOCOL, "bad_line")
    check = _ST_LINES.get(req["op"])
    if check is None:
        raise _StEndError(STREAM_EXIT_PROTOCOL, "unknown_op")
    if not check(req):
        raise _StEndError(STREAM_EXIT_PROTOCOL, "bad_line")
    return dict(req)


# --- the run folder: the streamer's only writes ---------------------------------------------


def _st_run_owned(path: str) -> bool:
    """A real directory (no link) of this user that no one else may enter."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077


def _st_run_sweep(run: str) -> None:
    """Remove run folders a crashed streamer left: those whose lock nobody holds."""
    with os.scandir(run) as entries:
        names = [e.name for _, e in zip(range(SWEEP_MAX), entries)]
    for name in names:
        path = os.path.join(run, name)
        if not _ST_HEX16.fullmatch(name) or not _st_run_owned(path):
            continue
        try:
            fd = os.open(os.path.join(path, ".lock"), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            shutil.rmtree(path, ignore_errors=True)
            continue
        except OSError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            shutil.rmtree(path, ignore_errors=True)
        except OSError:  # held: a live streamer's
            pass
        finally:
            os.close(fd)


def _st_run_make(home: str, link_hex: str) -> tuple[str, int] | None:
    """`~/.solus/stream/run/<link id>/` (0700) and its held lock, or None."""
    stream = os.path.join(home, ".solus", "stream")
    run = os.path.join(stream, "run")
    try:
        if _st_run_owned(stream) and not os.path.lexists(run):
            os.mkdir(run, 0o700)
        if not _st_run_owned(run):
            return None
        _st_run_sweep(run)
        path = os.path.join(run, link_hex)
        os.mkdir(path, 0o700)
    except OSError:
        return None
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(os.path.join(path, ".lock"), flags, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        shutil.rmtree(path, ignore_errors=True)
        return None
    return path, fd


def _st_run_remove(made: tuple[str, int]) -> None:
    shutil.rmtree(made[0], ignore_errors=True)
    os.close(made[1])


# --- the streamer ---------------------------------------------------------------------------


def _st_parts(host: Streamer) -> list[Any]:
    """The wired parts; in `pull` mode only the recordings (no socket, no child)."""
    wired = (recordings,) if host.mode == "pull" else (sources, encoders, recorder, recordings)
    return [module.stream_part(host) for module in wired if module is not None]


class Streamer:
    """One streamer process: its stdio, its link (if any) and its parts."""

    def __init__(self, nonce: str, mode: str, sha: str, in_fd: int, out_fd: int) -> None:
        self.nonce, self.mode, self.sha, self.in_fd = nonce, mode, sha, in_fd
        self.writer = link.StreamWriter(out_fd)
        self.aead = wire.load_aead()
        self.addresses = link.ssh_addresses(os.environ.get("SSH_CONNECTION"))
        self.home = os.path.expanduser("~")
        self.link: link.RobotLink | None = None
        self.run_dir: tuple[str, int] | None = None
        self.inbuf = bytearray()
        self.last_hb = time.monotonic()
        self.next_counters = self.last_hb + COUNTERS_EVERY_S
        self.signalled, self.wake = False, _StWake(self)
        self.parts = _st_parts(self)

    def serve(self) -> int:
        try:
            self.wake.install()
            self._hello()
            while True:
                self._step()
        except _StEndError as stop:
            if stop.word is not None:
                self._line({"op": "error", "code": stop.word})
            return stop.code
        except Exception:  # a fault here must end the process cleanly, never leak a path
            self._line({"op": "error", "code": "internal"})
            return STREAM_EXIT_PROTOCOL
        finally:
            self._close()

    def _hello(self) -> None:
        facts: dict[str, Any] = {
            "v": 1, "sha": self.sha, "mode": self.mode, "py": list(sys.version_info[:3]),
            "time_ns": time.time_ns(), "mono_ns": time.monotonic_ns(),
            "cipher": "none" if self.aead is None else "chacha20poly1305",
            "distros": [d for d in DISTROS if os.path.isfile(f"/opt/ros/{d}/setup.sh")],
            "encoders": {"h264": None, "vp8": False, "jpeg": False}, "cams": [], "can": [],
            "disk_free": _st_disk_free(self.home), "rec_used": 0, "leftovers": [],
        }  # fmt: skip
        for part in self.parts:
            facts.update(part.facts())
        body = json.dumps(facts, separators=(",", ":"))
        self.writer.put(f"{LINK_PROTO} {self.nonce} {body}\n".encode("ascii"))
        # the laptop writes nothing before the hello: its `hb` clock starts now, after the probe
        self.last_hb = time.monotonic()
        self.next_counters = self.last_hb + COUNTERS_EVERY_S

    def _line(self, obj: dict[str, Any]) -> bool:
        data = json.dumps(obj, separators=(",", ":")).encode("ascii")
        return self.writer.put(wire.wire_record(wire.KIND_JSON, data))

    def _say(self, obj: dict[str, Any]) -> None:
        if not self._line(obj):  # the laptop stopped reading: nothing more can be said
            raise _StEndError(STREAM_EXIT_OK)

    def _timers(self) -> float:
        now = time.monotonic()
        if self.signalled or self.writer.broken:
            raise _StEndError(STREAM_EXIT_OK)
        if now - self.last_hb > HEARTBEAT_LOST_S:
            raise _StEndError(STREAM_EXIT_OK, "heartbeat")
        if self.link is not None and self.link.ended is not None:
            raise _StEndError(STREAM_EXIT_OK, None if self.link.ended == "bye" else self.link.ended)
        if now >= self.next_counters:
            self._say(self._counters())
            self.next_counters = now + COUNTERS_EVERY_S
        return max(0.0, min(self.next_counters, self.last_hb + HEARTBEAT_LOST_S) - now)

    def _step(self) -> None:
        timeout = self._timers()
        own = [self.in_fd, self.wake.read_fd, self.link.fileno() if self.link else None]
        readers = [fd for fd in own if fd is not None] + [f for p in self.parts for f in p.fds()]
        writers = [self.writer.fd] if self.writer.pending else []
        wait = self.link.udp_wait_s() if self.link is not None else None  # a unit waits for UDP
        if wait is not None:  # the socket is selected once the laptop's link bucket has room
            writers += [self.link.fileno()] if wait == 0 else []  # type: ignore[union-attr, list-item]
            timeout = min(timeout, wait or link.UDP_WAIT_S)  # a stale unit is dropped on time
        readable, writable, _ = select.select(readers, writers, [], timeout)
        if self.writer.fd in writable:
            self.writer.flush()
        if wait is not None:  # one slice a wake, between the control lines: a stale unit drops here
            self.link.flush_udp()  # type: ignore[union-attr]
        for fd in readable:
            self._ready(fd)

    def _ready(self, fd: int) -> None:
        if fd == self.in_fd:
            self._read_input()
        elif fd == self.wake.read_fd:
            self.wake.drain()
        elif self.link is not None and fd == self.link.fileno():
            self.link.on_readable()
        else:
            for part in self.parts:
                part.ready(fd)

    def _read_input(self) -> None:
        chunk = os.read(self.in_fd, READ_CHUNK)
        if not chunk:
            raise _StEndError(STREAM_EXIT_OK)
        self.inbuf += chunk
        while len(self.inbuf) >= wire.RECORD_HEAD:
            try:
                kind, length = wire.wire_record_head(self.inbuf)
            except wire.StreamRefusalError:
                raise _StEndError(STREAM_EXIT_PROTOCOL, "protocol") from None
            if len(self.inbuf) < wire.RECORD_HEAD + length:
                return
            body = bytes(self.inbuf[wire.RECORD_HEAD : wire.RECORD_HEAD + length])
            del self.inbuf[: wire.RECORD_HEAD + length]
            self._record(kind, body)

    def _record(self, kind: int, body: bytes) -> None:
        if kind == wire.KIND_JSON:
            self._control(_st_parse(body))
            return
        if self.link is None:
            raise _StEndError(STREAM_EXIT_PROTOCOL, "protocol")
        try:
            self.link.on_record(kind, body)
        except wire.StreamRefusalError:
            raise _StEndError(STREAM_EXIT_PROTOCOL, "protocol") from None

    def _control(self, req: dict[str, Any]) -> None:
        op = req["op"]
        if self.mode == "pull" and op not in _ST_PULL_OPS:
            raise _StEndError(STREAM_EXIT_PROTOCOL, "pull_mode")
        owner = next((part for part in self.parts if op in part.ops), None)
        try:
            answer = owner.answer(req) if owner is not None else self._answer(op, req)
        except _ST_REFUSALS as refusal:  # P10-06: a `rec_*` the robot refuses ends it, its word
            raise _StEndError(STREAM_EXIT_PROTOCOL, refusal.word) from None
        if answer is not None:
            for part in self.parts:  # P10-06: the recorder keeps the `defs` texts it answered
                getattr(part, "heard", _st_deaf)(answer)
            self._say(answer)

    def _answer(self, op: str, req: dict[str, Any]) -> dict[str, Any] | None:
        if op == "ping":
            return {"op": "pong", "time_ns": time.time_ns()}
        if op == "hb":
            self.last_hb = time.monotonic()
            return None
        if op == "bye":
            raise _StEndError(STREAM_EXIT_OK)
        if op == "offer":  # no reader wired: nothing to offer
            return {"op": "offered", "topics": [], "refused": [], "workspace_used": False}
        if op == "defs":
            return {"op": "defs", "defs": [{"type": t, "text": None} for t in req["types"]]}
        if op == "open":
            return self._open(req)
        if op == "carrier" and self.link is not None:
            return {"op": "carrier", "to": self.link.set_carrier(req["to"])}
        raise _StEndError(STREAM_EXIT_PROTOCOL, "unsupported")

    def _open(self, req: dict[str, Any]) -> dict[str, Any]:
        """A new link: a new run folder, a new session key, new keys; the old link ends first."""
        self._end_link()
        self.run_dir = _st_run_make(self.home, req["link_id"])
        if self.run_dir is None:
            raise _StEndError(STREAM_EXIT_OK, "run_dir")
        self.link = link.RobotLink(self.writer, self.aead, self.addresses)
        salt = bytearray.fromhex(req["laptop_salt"])
        key_hex, port = self.link.open(bytes.fromhex(req["link_id"]), salt, req["carrier"])
        video: list[Any] = []
        refused: list[Any] = []
        taken: set[int] = set()
        for part in self.parts:
            got = part.opened(req, self.link, self.run_dir[0])
            video, refused = video + got["video"], refused + got["refused"]
            taken |= set(got["taken"]) | {r["c"] for r in got["refused"]}
        refused += [{"c": c, "reason": "no_source"} for c in _st_channels(req) if c not in taken]
        opened = {"op": "opened", "session_key": key_hex, "udp_port": port}
        return {**opened, "video": video, "refused": refused}

    def _counters(self) -> dict[str, Any]:
        sent = self.link.counters() if self.link else {"sent": 0, "sent_udp": 0, "sent_ssh": 0}
        drops = dict(self.link.drops) if self.link else {"queue": 0, "budget": 0, "reader": 0}
        line = {"op": "counters", **sent, "drops": drops, "rec": dict(_ST_OFF), "enc": []}
        for part in self.parts:
            line.update(part.counters())
        return line

    def run_folder(self) -> str | None:
        """P10-04: the run folder for a child started before `open` (the offer's ROS reader):
        the open link's, else one under a fresh random id, removed by the next `open` or exit."""
        if self.run_dir is None:
            self.run_dir = _st_run_make(self.home, os.urandom(8).hex())
        return None if self.run_dir is None else self.run_dir[0]

    def _end_link(self) -> None:
        if self.link is not None:
            self.link.close()
            self.link = None
        for part in self.parts:  # P10-04: a part's children stop before their run folder goes
            unlink = getattr(part, "unlink", None)
            if unlink is not None:
                unlink()
        if self.run_dir is not None:
            _st_run_remove(self.run_dir)
            self.run_dir = None

    def _close(self) -> None:
        self._end_link()
        for part in self.parts:
            part.close()
        self.writer.drain(DRAIN_S)
        self.wake.restore()


def _st_disk_free(home: str) -> int:
    try:
        info = os.statvfs(home)
    except OSError:
        return 0
    return int(info.f_bavail * info.f_frsize)


class _StWake:
    """SIGTERM, SIGHUP and SIGINT set a flag and wake the select loop (main thread only)."""

    def __init__(self, host: Streamer) -> None:
        self.host = host
        self.read_fd: int | None = None
        self.write_fd: int | None = None
        self.saved: list[tuple[int, Any]] = []
        self.old_fd = -1

    def install(self) -> None:
        read_fd, write_fd = os.pipe()
        for fd in (read_fd, write_fd):
            os.set_blocking(fd, False)
        try:
            self.old_fd = signal.set_wakeup_fd(write_fd)
        except ValueError:  # not the main thread (a test): no signals to take
            os.close(read_fd)
            os.close(write_fd)
            return
        self.read_fd, self.write_fd = read_fd, write_fd
        for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            self.saved.append((signum, signal.signal(signum, self._caught)))

    def _caught(self, _signum: int, _frame: Any) -> None:
        self.host.signalled = True

    def drain(self) -> None:
        if self.read_fd is not None:
            while os.read(self.read_fd, 64) if select.select([self.read_fd], [], [], 0)[0] else b"":
                continue
        self.host.signalled = True

    def restore(self) -> None:
        for signum, handler in self.saved:
            signal.signal(signum, handler)
        if self.read_fd is not None and self.write_fd is not None:
            signal.set_wakeup_fd(self.old_fd)
            os.close(self.read_fd)
            os.close(self.write_fd)
            self.read_fd = self.write_fd = None


def serve_stream(nonce: str, mode: str, sha: str, in_fd: int, out_fd: int) -> int:
    """Run one streamer on these descriptors until a stop path; its exit code."""
    return Streamer(nonce, mode, sha, in_fd, out_fd).serve()
