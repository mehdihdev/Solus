"""The ROS reader child: started in its one constant form, read within bounds, stopped (P10-04).

The only child this module starts is `/bin/sh -c READER_TEMPLATE sh <distro> <domain|->
<rmw|-> <workspace|-> <run dir> READER_CODE` (the owner's answer 6.D13; 1.5): every positional
is checked against its grammar before anything starts, and no topic, type or message ever
reaches a command line (they travel only as JSON lines on the reader's stdin). The child runs in
its own session with closed descriptors, stderr discarded and a fixed environment. Its output is
untrusted: each record is held to its kind's bounds (`ros_reader.RECORD_BOUNDS`) and the reader
to a ceiling of records and bytes a second; a reader that dies, hangs, floods or writes a
malformed record ends with one fixed word, and only its own source ends.
"""

from __future__ import annotations

import json
import os
import re
import select
import signal
import struct
import subprocess
import time
from contextlib import suppress
from typing import Any, Callable

from . import ros_reader

_CH_SH = "/bin/sh"
STOP_WAIT_S = 2.0  # after `stop` and the closed stdin, the reader's session is killed
SAY_WAIT_S = 1.0  # a line the reader does not take within this: it hangs
READ_CHUNK = 64 * 1024
READER_RECORDS_PER_S = 20_000  # far above 32 topics and 4 cameras; past it the reader floods
READER_BYTES_PER_S = 192 * 1024 * 1024  # four raw 720p cameras at 15 frames a second, and slack
WORKSPACE_MAX = 512
_CH_DISTROS = ("humble", "iron", "jazzy", "kilted", "rolling")
_CH_RMWS = ("rmw_fastrtps_cpp", "rmw_cyclonedds_cpp", "rmw_connextdds", "rmw_zenoh_cpp")
_CH_WORKSPACE = re.compile(r"/[A-Za-z0-9_./+@,:=-]*")  # no space, quote, `;`, `$` or newline
_CH_RUN_NAME = re.compile(r"[0-9a-f]{16}")
_CH_HEAD = struct.Struct(">BI")
_CH_STOP = b'{"op":"stop"}\n'

Other = Callable[[int, bytes], None]


class ReaderRefusedError(ValueError):
    """A substitution outside its grammar; `word` names which, never its value."""

    def __init__(self, word: str) -> None:
        super().__init__(word)
        self.word = word


def _ch_domain(value: Any) -> str:
    if value is None:
        return "-"
    if type(value) is int and 0 <= value <= 232:
        return str(value)
    raise ReaderRefusedError("domain")


def _ch_workspace(value: Any) -> str:
    if value is None:
        return "-"
    fits = type(value) is str and 2 <= len(value) <= WORKSPACE_MAX and ".." not in value
    if not fits or not _CH_WORKSPACE.fullmatch(value):
        raise ReaderRefusedError("workspace")
    return str(value)


def _ch_run_dir(home: str, run_dir: Any) -> str:
    """`<home>/.solus/stream/run/<16 hex>` exactly: the streamer's run folder of this link."""
    root = os.path.join(home, ".solus", "stream", "run")
    parent, name = os.path.split(run_dir) if type(run_dir) is str else ("", "")
    if not os.path.isabs(home) or parent != root or not _CH_RUN_NAME.fullmatch(name):
        raise ReaderRefusedError("run_dir")
    return str(run_dir)


def reader_args(home: str, ros: dict[str, Any], run_dir: str) -> list[str]:
    """The six positionals of the template, each validated; refused before anything starts."""
    distro, rmw = ros.get("distro"), ros.get("rmw")
    if type(distro) is not str or distro not in _CH_DISTROS:
        raise ReaderRefusedError("distro")
    if rmw is not None and (type(rmw) is not str or rmw not in _CH_RMWS):
        raise ReaderRefusedError("rmw")
    domain, workspace = _ch_domain(ros.get("domain")), _ch_workspace(ros.get("workspace"))
    run = _ch_run_dir(home, run_dir)
    return [distro, domain, rmw or "-", workspace, run, ros_reader.READER_CODE]


def reader_env(home: str) -> dict[str, str]:
    """The reader's whole environment; ROS's own scripts add theirs inside the template."""
    return {"PATH": "/usr/bin:/bin", "HOME": home, "LC_ALL": "C"}


class RateWindow:
    """At most `count` items and `size` bytes in each one-second window."""

    def __init__(self, count: int, size: int, clock: Callable[[], float]) -> None:
        self.count, self.size, self.clock = count, size, clock
        self.start, self.used, self.bytes = clock(), 0, 0

    def take(self, size: int) -> bool:
        now = self.clock()
        if now - self.start >= 1.0:
            self.start, self.used, self.bytes = now, 0, 0
        if self.used + 1 > self.count or self.bytes + size > self.size:
            return False
        self.used, self.bytes = self.used + 1, self.bytes + size
        return True


def _ch_sort(
    records: list[tuple[int, bytes]], kind: int, room: int, other: Other | None
) -> list[bytes]:
    found: list[bytes] = []
    for got, body in records:
        if got == kind and len(found) < room:
            found.append(body)
        elif other is not None:
            other(got, body)
    return found


class ReaderChild:
    """One reader process: its stdin lines, its bounded records, its stop. `ended` is a word."""

    def __init__(
        self, home: str, ros: dict[str, Any], run_dir: str,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:  # fmt: skip
        args = reader_args(home, ros, run_dir)
        self.ros = dict(ros)
        self.ended: str | None = None
        self.buf = bytearray()
        self.window = RateWindow(READER_RECORDS_PER_S, READER_BYTES_PER_S, clock)
        argv = [_CH_SH, "-c", ros_reader.READER_TEMPLATE, "sh"] + args
        self.proc = subprocess.Popen(  # noqa: S603 - the one constant shell form, checked args
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            close_fds=True, start_new_session=True, env=reader_env(home),
        )  # fmt: skip
        if self.proc.stdin is None or self.proc.stdout is None:
            raise OSError("the reader has no pipes")
        self.in_fd, self.out_fd = self.proc.stdin.fileno(), self.proc.stdout.fileno()
        os.set_blocking(self.in_fd, False)
        os.set_blocking(self.out_fd, False)

    def fileno(self) -> int | None:
        return None if self.ended else self.out_fd

    def say(self, obj: dict[str, Any]) -> bool:
        """One JSON line to the reader; a reader that does not take it in time hangs."""
        if self.ended:
            return False
        data = memoryview(json.dumps(obj, separators=(",", ":")).encode("ascii") + b"\n")
        deadline = time.monotonic() + SAY_WAIT_S
        while data:
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([], [self.in_fd], [], left)[1]:
                self.end("hung")
                return False
            try:
                data = data[os.write(self.in_fd, data) :]
            except BlockingIOError:
                continue
            except OSError:
                self.end("died")
                return False
        return True

    def records(self) -> list[tuple[int, bytes]]:
        """The whole records the reader wrote; it ends at end of output, a bad record, a flood."""
        if self.ended:
            return []
        try:
            chunk = os.read(self.out_fd, READ_CHUNK)
        except BlockingIOError:
            return []
        except OSError:
            chunk = b""
        if not chunk:
            self.end("died")
            return []
        self.buf += chunk
        return self._parse()

    def _parse(self) -> list[tuple[int, bytes]]:
        out: list[tuple[int, bytes]] = []
        while len(self.buf) >= _CH_HEAD.size:
            kind, length = _CH_HEAD.unpack_from(self.buf)
            bounds = ros_reader.RECORD_BOUNDS.get(kind)
            if bounds is None or not bounds[0] <= length <= bounds[1]:
                self.end("malformed")
                return out
            end = _CH_HEAD.size + length
            if len(self.buf) < end:
                break
            if not self.window.take(length):
                self.end("flood")
                return out
            out.append((kind, bytes(self.buf[_CH_HEAD.size : end])))
            del self.buf[:end]
        return out

    def wait_records(
        self, kind: int, count: int, seconds: float, other: Other | None = None
    ) -> list[bytes]:
        """Up to `count` records of `kind` within `seconds` (others go to `other`); late: hung."""
        found: list[bytes] = []
        deadline = time.monotonic() + seconds
        while len(found) < count and not self.ended:
            left = deadline - time.monotonic()
            if left <= 0:
                self.end("hung")
                break
            if select.select([self.out_fd], [], [], left)[0]:
                found += _ch_sort(self.records(), kind, count - len(found), other)
        return found

    def wait_record(self, kind: int, seconds: float, other: Other | None = None) -> bytes | None:
        found = self.wait_records(kind, 1, seconds, other)
        return found[0] if found else None

    def end(self, word: str) -> None:
        """`stop`, stdin closed, 2 s, then the reader's own session killed; once."""
        if self.ended:
            return
        self.ended = word
        with suppress(OSError):
            os.write(self.in_fd, _CH_STOP)
        with suppress(OSError):
            self.proc.stdin.close()  # type: ignore[union-attr]
        try:
            self.proc.wait(timeout=STOP_WAIT_S)
        except subprocess.TimeoutExpired:
            with suppress(OSError):
                os.killpg(self.proc.pid, signal.SIGKILL)
            with suppress(subprocess.TimeoutExpired):
                self.proc.wait(timeout=STOP_WAIT_S)
        with suppress(OSError):
            self.proc.stdout.close()  # type: ignore[union-attr]
