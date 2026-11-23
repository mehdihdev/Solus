"""Which program of THIS user holds a tty (SOLUSDEV-326 FU-A), so a busy port can be named.

Linux reads /proc/<pid>/fd; macOS asks a pinned lsof (argument list, short timeout). Only
processes owned by the current user are looked at or named. The name is untrusted text: one
printable line, clipped. Bounded, and never raises: anything unexpected is "unknown" (None).
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

logger = logging.getLogger(__name__)

MAX_NAME_CHARS: Final = 64
MAX_PROCESSES: Final = 4096
BUDGET_S: Final = 0.5
_LSOF: Final = "/usr/sbin/lsof"
_PS: Final = "/bin/ps"
_COMMAND_TIMEOUT_S: Final = 2.0
_MAX_PIDS: Final = 8

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def _owner_uid(pid_dir: Path) -> int:
    return pid_dir.stat().st_uid


def _one_printable_line(text: str) -> str | None:
    """One printable line of at most MAX_NAME_CHARS, or None when nothing printable is left."""
    cleaned = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    return cleaned[:MAX_NAME_CHARS].rstrip() or None


def holding_program(
    device_path: str,
    *,
    proc_root: Path = Path("/proc"),
    platform: str = sys.platform,
    runner: Runner = subprocess.run,
    owner_of: Callable[[Path], int] = _owner_uid,
    max_processes: int = MAX_PROCESSES,
    budget_s: float = BUDGET_S,
) -> str | None:
    """The name of a process of the current user holding `device_path` open, else None."""
    try:
        if platform.startswith("linux"):
            return _from_proc(device_path, proc_root, owner_of, max_processes, budget_s)
        if platform == "darwin":
            return _from_lsof(device_path, runner)
    except Exception as exc:  # noqa: BLE001 - a lookup for a nicer message must never raise
        logger.debug("port holder lookup failed: %s", type(exc).__name__)
    return None


def _from_proc(
    device_path: str,
    root: Path,
    owner_of: Callable[[Path], int],
    max_processes: int,
    budget_s: float,
) -> str | None:
    target = os.path.realpath(device_path)
    deadline = time.monotonic() + budget_s
    me, own_pid = os.getuid(), str(os.getpid())
    pid_dirs = sorted((p for p in root.iterdir() if p.name.isdigit()), key=lambda p: int(p.name))
    for scanned, pid_dir in enumerate(pid_dirs):
        if scanned >= max_processes or time.monotonic() > deadline:
            return None
        if pid_dir.name != own_pid and _fd_points_at(pid_dir, target, me, owner_of):
            return _one_printable_line((pid_dir / "comm").read_text(errors="replace"))
    return None


def _fd_points_at(pid_dir: Path, target: str, me: int, owner_of: Callable[[Path], int]) -> bool:
    try:
        if owner_of(pid_dir) != me:
            return False
        return any(os.readlink(fd) == target for fd in (pid_dir / "fd").iterdir())
    except OSError:  # exited meanwhile, or not ours to read
        return False


def _from_lsof(device_path: str, runner: Runner) -> str | None:
    found = _stdout_of(runner, [_LSOF, "-t", "--", device_path])
    me = str(os.getuid())
    for pid in [p for p in found.split() if p.isdigit()][:_MAX_PIDS]:
        fields = _stdout_of(runner, [_PS, "-o", "uid=,comm=", "-p", pid]).strip().split(None, 1)
        if len(fields) == 2 and fields[0] == me:
            return _one_printable_line(os.path.basename(fields[1].strip()))
    return None


def _stdout_of(runner: Runner, argv: list[str]) -> str:
    kwargs: dict[str, Any] = {"capture_output": True, "text": True, "timeout": _COMMAND_TIMEOUT_S}
    return runner(argv, check=False, **kwargs).stdout or ""
