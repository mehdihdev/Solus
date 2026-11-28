"""Live Bench's streamer installer (P10-07; spec 1.5): a stdin script on the robot computer.

Runs as `/usr/bin/python3 -I -S -`, Python 3.8 standard library only; `livebench.stream.build`
appends one last line `install_main(<base64>, <sha256>)`. It writes only
`~/.solus/stream/<sha256>.pyz` (directories 0700, the file 0600, created under a temporary name
with `O_EXCL | O_NOFOLLOW`, fsynced, its digest checked, then renamed), removes only older
`<64 hex>.pyz` in `stream/`, and never lists, opens or removes anything in `agent/` (the relay's).
It refuses root, a home that is not the user's or that others may write, and a `~/.solus` or
`stream/` that is a symlink, someone else's, or writable by its group or others. It prints
nothing. Exit codes: 0 done, 10 refused (root or a directory), 11 the payload's digest differs,
12 an I/O error.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import stat
import sys

EXIT_DIR, EXIT_SHA, EXIT_IO = 10, 11, 12
STREAM_NAME = re.compile(r"[0-9a-f]{64}\.pyz")
_IN_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class InstallRefusedError(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


def _in_owned(fd: int, loose: int) -> int:
    """`fd` if it is the user's and grants none of the `loose` bits; else refused (closed)."""
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_mode & loose:
        os.close(fd)
        raise InstallRefusedError(EXIT_DIR)
    return fd


def _in_dir(name: str, parent_fd: int) -> int:
    """Create-or-open `name` under `parent_fd`: a 0700 directory of ours, never a link."""
    try:
        os.mkdir(name, 0o700, dir_fd=parent_fd)
    except FileExistsError:
        pass
    try:
        fd = os.open(name, _IN_DIR_FLAGS, dir_fd=parent_fd)
    except OSError as exc:  # a symlink (ELOOP, ENOTDIR) or not a directory
        raise InstallRefusedError(EXIT_DIR) from exc
    _in_owned(fd, 0o022)
    mode = stat.S_IMODE(os.fstat(fd).st_mode)
    if mode & 0o077:
        os.fchmod(fd, mode & 0o700)  # readable by others: tightened, never loosened
    return fd


def _in_digest(stream_fd: int, name: str) -> str:
    """The SHA-256 of `stream/<name>` if it is a regular, singly-linked file of ours."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    try:
        fd = os.open(name, flags, dir_fd=stream_fd)
    except OSError:
        return ""
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            return ""
        if stat.S_IMODE(info.st_mode) != 0o600:
            os.fchmod(handle.fileno(), 0o600)
        return hashlib.sha256(handle.read()).hexdigest()


def _in_write(stream_fd: int, temporary: str, data: bytes, sha: str) -> None:
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(temporary, flags, 0o600, dir_fd=stream_fd)
    with os.fdopen(fd, "r+b") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
        handle.seek(0)
        if hashlib.sha256(handle.read()).hexdigest() != sha:
            raise InstallRefusedError(EXIT_SHA)


def _in_place(stream_fd: int, target: str, data: bytes, sha: str) -> None:
    temporary = f".{sha}.{os.urandom(4).hex()}.tmp"
    try:
        _in_write(stream_fd, temporary, data, sha)
        os.rename(temporary, target, src_dir_fd=stream_fd, dst_dir_fd=stream_fd)
    except BaseException:
        try:
            os.unlink(temporary, dir_fd=stream_fd)
        except OSError:
            pass
        raise


def place_streamer(home: str, data: bytes, sha: str) -> None:
    """Write `<home>/.solus/stream/<sha>.pyz` and remove the older streamers beside it."""
    home_fd = _in_owned(os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC), 0o002)
    solus_fd = _in_dir(".solus", home_fd)
    stream_fd = _in_dir("stream", solus_fd)
    target = sha + ".pyz"
    if _in_digest(stream_fd, target) != sha:
        _in_place(stream_fd, target, data, sha)
    for name in os.listdir(stream_fd):
        if STREAM_NAME.fullmatch(name) and name != target:
            os.unlink(name, dir_fd=stream_fd)
    os.fsync(stream_fd)
    for fd in (stream_fd, solus_fd, home_fd):
        os.close(fd)


def install_main(payload_b64: str, sha: str) -> None:
    try:
        if os.geteuid() == 0:  # ADR-034: as the user, never root
            raise InstallRefusedError(EXIT_DIR)
        data = base64.b64decode(payload_b64, validate=True)
        if hashlib.sha256(data).hexdigest() != sha:
            raise InstallRefusedError(EXIT_SHA)
        place_streamer(os.path.expanduser("~"), data, sha)
    except InstallRefusedError as exc:
        sys.exit(exc.code)
    except ValueError:
        sys.exit(EXIT_SHA)
    except OSError:
        sys.exit(EXIT_IO)
