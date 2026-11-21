"""`~/.solus/ssh/known_hosts` for the SSH runner (ADR-034 amendment 2026-11-15).

Reads fail closed (HostError host_keys_unreadable). The one write is the pin an approved card
names, add-only under a lock on `ssh/`, written whole to a temp file and renamed. Nothing here
repairs a bad file.
"""

from __future__ import annotations

import fcntl
import os
import secrets
import stat
from pathlib import Path

from solus_contracts.local_state import SOLUS_HOME_DIRNAME, SOLUS_HOME_MODE
from solus_contracts.ssh_known_hosts import (
    KNOWN_HOSTS_FILE_MODE,
    KNOWN_HOSTS_FILENAME,
    KNOWN_HOSTS_MAX_BYTES,
    KNOWN_HOSTS_MAX_ENTRIES,
    SSH_DIR_MODE,
    SSH_DIRNAME,
    HostKeyPin,
    KnownHostsError,
    format_known_hosts,
    parse_known_hosts,
)


class HostError(Exception):
    """A refusal with a fixed code (host_keys_unreadable, pin_conflict, host_key_changed...).
    Carries the code only: never ssh's stderr, a user name or a path."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _private(info: os.stat_result, kind: int) -> bool:
    return (
        stat.S_IFMT(info.st_mode) == kind
        and info.st_uid == os.getuid()
        and not (info.st_mode & 0o077)
    )


def _open_dir(home: Path, *, create: bool) -> int | None:
    """A no-follow fd on `~/.solus/ssh`, checked private; None when absent and not creating."""
    directory = home / SOLUS_HOME_DIRNAME / SSH_DIRNAME
    if create:  # ground rule 4: creation and takeover both enforce the modes
        for path, mode in ((directory.parent, SOLUS_HOME_MODE), (directory, SSH_DIR_MODE)):
            existed = path.exists()
            path.mkdir(mode=mode, exist_ok=True)
            if path.is_symlink() or path.lstat().st_uid != os.getuid():
                raise KnownHostsError("~/.solus/ssh is not private")
            if not existed or path is directory.parent:  # a loose ssh/ is refused, not repaired
                path.chmod(mode)
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError:
        raise KnownHostsError("~/.solus/ssh is not private") from None
    if not _private(os.fstat(fd), stat.S_IFDIR):
        os.close(fd)
        raise KnownHostsError("~/.solus/ssh is not private")
    return fd


def _read(directory: int) -> dict[str, HostKeyPin]:
    try:
        fd = os.open(
            KNOWN_HOSTS_FILENAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
        )
    except FileNotFoundError:
        return {}
    except OSError:  # ELOOP (a symlink) and the like
        raise KnownHostsError("known_hosts is not a private regular file") from None
    with os.fdopen(fd, "rb") as stream:
        if not _private(os.fstat(fd), stat.S_IFREG):
            raise KnownHostsError("known_hosts is not a private regular file")
        return parse_known_hosts(stream.read(KNOWN_HOSTS_MAX_BYTES + 1))


def _read_pins(home: Path) -> dict[str, HostKeyPin]:
    """Every pin; {} when nothing is pinned; KnownHostsError (every host stops) otherwise."""
    directory = _open_dir(home, create=False)
    if directory is None:
        return {}
    try:
        return _read(directory)
    finally:
        os.close(directory)


def _pin_host(home: Path, pin: HostKeyPin) -> None:
    """Add the pin an approved "Trust and pin" card names. A robot computer is identified by its
    key (Q2, 2026-11-20), so a brain id names one key for life: a missing alias gains its line,
    the same key already there writes nothing, and any other key there refuses."""
    directory = _open_dir(home, create=True)
    assert directory is not None
    temporary = f".{KNOWN_HOSTS_FILENAME}.{secrets.token_hex(8)}.tmp"
    try:
        fcntl.flock(
            directory, fcntl.LOCK_EX
        )  # ponytail: flock is POSIX-only; there is no SSH runner on Windows.
        pins = _read(directory)
        current = pins.get(pin.alias)
        if current == pin:
            return
        if current is not None:
            raise HostError("pin_conflict")
        if len(pins) >= KNOWN_HOSTS_MAX_ENTRIES:
            raise HostError("too_many_pins")
        data = format_known_hosts({**pins, pin.alias: pin}.values())
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(temporary, flags, KNOWN_HOSTS_FILE_MODE, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, KNOWN_HOSTS_FILENAME, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        except BaseException:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass
            raise
    finally:
        os.close(directory)  # releases the lock


def read_pins(home: Path) -> dict[str, HostKeyPin]:
    """Every pin; {} when nothing is pinned; HostError host_keys_unreadable (every host stops)."""
    try:
        return _read_pins(home)
    except (KnownHostsError, OSError):
        raise HostError("host_keys_unreadable") from None


def pinned_line(home: Path, alias: str) -> HostKeyPin | None:
    """The pin for one brain id, or None when it was never pinned."""
    return read_pins(home).get(alias)


def pin_host(home: Path, pin: HostKeyPin) -> None:
    try:
        _pin_host(home, pin)
    except (KnownHostsError, OSError):
        raise HostError("host_keys_unreadable") from None
