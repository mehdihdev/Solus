"""Installer for the relay agent: runs as `/usr/bin/python3 -I -S -` on a robot computer.

Stdlib only, Python 3.8+. build.py appends one last line `main(<base64>, <sha256>)`.
Writes only ~/.solus/agent/<sha256>.pyz (dirs 0700, file 0600) and names no path in any
output. Exit codes: 0 done, 10 a directory is a symlink, someone else's or (home) writable
by others, or the user is root, 11 the payload
does not hash to the expected sha, 12 an I/O error.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import stat
import sys

EXIT_DIR, EXIT_SHA, EXIT_IO = 10, 11, 12
PYZ_NAME = re.compile(r"[0-9a-f]{64}\.pyz")
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class RefusedError(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


def own_dir(name: str, parent_fd: int) -> int:
    """Create-or-open `name` under parent_fd as a 0700 directory of ours; never loosen."""
    try:
        os.mkdir(name, 0o700, dir_fd=parent_fd)
    except FileExistsError:
        pass
    try:
        fd = os.open(name, DIR_FLAGS, dir_fd=parent_fd)
    except OSError as exc:  # a symlink (ELOOP/ENOTDIR) or not a directory
        raise RefusedError(EXIT_DIR) from exc
    st = os.fstat(fd)
    if st.st_uid != os.getuid():
        os.close(fd)
        raise RefusedError(EXIT_DIR)
    if st.st_mode & 0o077:
        os.fchmod(fd, st.st_mode & 0o700)
    return fd


def digest_at(agent_fd: int, name: str) -> str:
    """sha256 of agent/<name> if it is a regular, singly-linked file of ours (tightened to
    0600); anything else (a FIFO, a foreign or linked file) counts as missing."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    try:
        fd = os.open(name, flags, dir_fd=agent_fd)
    except OSError:
        return ""
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1:
            return ""
        if stat.S_IMODE(st.st_mode) != 0o600:
            os.fchmod(fh.fileno(), 0o600)
        return hashlib.sha256(fh.read()).hexdigest()


def write_tmp(agent_fd: int, tmp: str, data: bytes, sha: str) -> None:
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(tmp, flags, 0o600, dir_fd=agent_fd)
    with os.fdopen(fd, "r+b") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
        fh.seek(0)
        if hashlib.sha256(fh.read()).hexdigest() != sha:
            raise RefusedError(EXIT_SHA)


def install(agent_fd: int, target: str, data: bytes, sha: str) -> None:
    tmp = f".{sha}.{os.urandom(4).hex()}.tmp"
    try:
        write_tmp(agent_fd, tmp, data, sha)
        os.rename(tmp, target, src_dir_fd=agent_fd, dst_dir_fd=agent_fd)
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=agent_fd)
        except OSError:
            pass
        raise


def place_agent(home: str, data: bytes, sha: str) -> None:
    home_fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    st = os.fstat(home_fd)  # the relay is started through home: others must not rename .solus
    if st.st_uid != os.getuid() or st.st_mode & 0o002:
        raise RefusedError(EXIT_DIR)
    agent_fd = own_dir("agent", own_dir(".solus", home_fd))
    target = sha + ".pyz"
    if digest_at(agent_fd, target) != sha:
        install(agent_fd, target, data, sha)
    for name in os.listdir(agent_fd):
        if PYZ_NAME.fullmatch(name) and name != target:
            os.unlink(name, dir_fd=agent_fd)
    os.fsync(agent_fd)


def main(payload_b64: str, sha: str) -> None:
    try:
        if os.geteuid() == 0:  # ADR-034: runs as the user, never root
            raise RefusedError(EXIT_DIR)
        data = base64.b64decode(payload_b64, validate=True)
        if hashlib.sha256(data).hexdigest() != sha:
            raise RefusedError(EXIT_SHA)
        place_agent(os.path.expanduser("~"), data, sha)
    except RefusedError as exc:
        sys.exit(exc.code)
    except ValueError:
        sys.exit(EXIT_SHA)
    except OSError:
        sys.exit(EXIT_IO)
