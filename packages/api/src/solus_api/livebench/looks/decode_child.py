"""SOLUSDEV-330 P7-22 (spec 1.19; 6.B31): the decoder's sandboxed child.

`python -I -m solus_api.livebench.looks.decode_child <work> <binary>`, started by `still_decoder`,
reads no setting. It never runs as root (`EXIT_ROOT`, before anything). Before the binary runs:
(1) `NO_NEW_PRIVS` and a seccomp deny-list filter in three groups: refused always (no socket, no
new process, no ptrace, no io_uring, whose ring makes calls no filter sees, no pidfd, namespace,
mount, module, keyring or System V IPC call; threads and the one exec allowed), the metadata group
(P6-31: truncate by path, the chmod and chown families, the extended-attribute setters and
removers, the utime family; Landlock governs none of them, so a child taken over by a hostile
video could otherwise open up the permissions of the API user's files or age another job's spool
entries) and self only (`kill`, `prlimit64`, `sched_set*` and the like reach the child's own pid,
baked in, or 0); one that does not install ends the child before any exec (`EXIT_UNCONFINED`);
(2) Landlock, required (read the
binary's directory and the libraries, execute only the binary and the loader, read and write the
work dir; no TCP, no signal out): ABI 0 ends it before any exec (`EXIT_FILES_OPEN`); (3) the
rlimits, never `RLIMIT_NPROC` (it counts threads); (4) `confined.json`, then `execv` of
`decode_argv`'s argv. `--selftest <work> <stand-in>` (tests only): the same cage, its refusals
tried and written down. The filter and Landlock are `child_cage`'s (P6-27); the rules are here."""

from __future__ import annotations

import contextlib
import ctypes
import fcntl
import functools
import json
import os
import resource
import socket
import stat
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from types import MappingProxyType
from typing import Final

from solus_api.livebench import child_cage as cg
from solus_api.livebench.looks import decode_argv as da
from solus_api.livebench.looks.look_types import (
    DECODE_ADDRESS_BYTES,
    DECODE_CPU_S,
    DECODE_FILE_BYTES,
    DECODE_OPEN_FILES,
)

EXIT_REFUSED: Final = 2  # arguments or request.json not what the parent writes: nothing ran
EXIT_UNCONFINED: Final = 3  # the seccomp filter did not install: nothing was exec'd
EXIT_FILES_OPEN: Final = 4  # no Landlock (none in the kernel, or not applied): nothing was exec'd
EXIT_ROOT: Final = 5  # the effective uid is 0: nothing was done
UNAVAILABLE_EXITS: Final = MappingProxyType({3: "unconfined", 4: "files_open", 5: "root"})
REQUEST_FILE: Final = "request.json"
CONFINED_FILE: Final = "confined.json"
VERSION_FILE: Final = "version.txt"
SELFTEST_FILE: Final = "selftest.json"
REQUEST_MAX_BYTES: Final = 512

_DC_LOADER: Final = MappingProxyType({
    "aarch64": "/lib/ld-linux-aarch64.so.1", "x86_64": "/lib64/ld-linux-x86-64.so.2"})  # fmt: skip
_DC_KEYS: Final = frozenset({"mode", "indices", "max_width", "max_height", "count"})
_DC_LIBRARIES: Final = ("/lib", "/lib64", "/usr/lib", "/etc/ld.so.cache")
_DC_NEW: Final = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
_DC_FD_PROBE: Final = 256
_DC_LIMITS: Final = (
    (resource.RLIMIT_AS, DECODE_ADDRESS_BYTES), (resource.RLIMIT_CPU, DECODE_CPU_S),
    (resource.RLIMIT_FSIZE, DECODE_FILE_BYTES), (resource.RLIMIT_NOFILE, DECODE_OPEN_FILES),
    (resource.RLIMIT_CORE, 0),
)  # fmt: skip


def _dc_rules(binary: str, work: str) -> list[tuple[str, int]]:
    loader = _DC_LOADER.get(os.uname().machine, "")
    read = cg.CAGE_READ | cg.CAGE_READ_DIR
    paths = [(os.path.dirname(binary), read), *((p, read) for p in _DC_LIBRARIES)]
    paths += [(binary, cg.CAGE_EXEC | cg.CAGE_READ), (loader, cg.CAGE_EXEC | cg.CAGE_READ)]
    return [*paths, (work, read | cg.CAGE_WRITE | cg.CAGE_MAKE_REG | cg.CAGE_TRUNCATE)]


def _dc_limits() -> None:
    """The rlimits; one the OS refuses is tolerated (the filter and the wall still hold)."""
    for kind, value in _DC_LIMITS:
        with contextlib.suppress(ValueError, OSError):
            resource.setrlimit(kind, (value, value))


def _dc_confine(binary: str, work: str, seam: str | None) -> int | None:
    """The filter, then Landlock: its ABI (0: absent), or None when the filter did not install.
    The seams only refuse more: `--no-prctl` fails the filter, `--no-landlock` reports ABI 0."""
    prctl: Callable[..., int] | None = (lambda *_: -1) if seam == "--no-prctl" else None
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        installed = cg.cage_seccomp(prctl or libc.prctl, no_exec=False, no_meta=True)
    except (AttributeError, OSError):  # no prctl (not Linux): fail closed
        return None
    if not installed:
        return None
    return 0 if seam == "--no-landlock" else cg.cage_landlock(libc, _dc_rules(binary, work))


def _dc_refusal(euid: int, abi: int | None) -> int | None:
    """The exit that ends the child before any exec: root, then no filter, then no Landlock."""
    if euid == 0:
        return EXIT_ROOT
    if abi is None:
        return EXIT_UNCONFINED
    return EXIT_FILES_OPEN if abi < 1 else None


def _dc_write(name: str, data: bytes) -> int:
    """A new file of this child's (never an existing one, never through a link), still open."""
    fd = os.open(name, _DC_NEW, 0o600)
    os.write(fd, data)
    return fd


def _dc_argv(binary: str) -> tuple[str, list[str]]:
    """The mode and the binary's argv, from `request.json` (server-made; checked all the same)."""
    with open(REQUEST_FILE, "rb") as stream:
        raw = stream.read(REQUEST_MAX_BYTES + 1)
    request = json.loads(raw) if len(raw) <= REQUEST_MAX_BYTES else None
    if not isinstance(request, dict) or set(request) != _DC_KEYS:
        raise ValueError("request")
    if request["mode"] == "version":
        return "version", da.version_argv(binary)
    if request["mode"] != "decode":
        raise ValueError("request")
    size = {"width": request["max_width"], "height": request["max_height"]}
    return "decode", da.decode_argv(binary, request["indices"], **size, count=request["count"])


def _dc_run(work: str, binary: str, seam: str | None) -> int:
    if cg.cage_privileged(os.geteuid(), cg.cage_status()):  # before anything: survives the exec
        return EXIT_ROOT
    os.chdir(work)
    mode, argv = _dc_argv(binary)
    abi = _dc_confine(binary, work, seam)
    if (refused := _dc_refusal(os.geteuid(), abi)) is not None:
        return refused  # nothing exec'd, no confined.json
    _dc_limits()
    report = {"seccomp": True, "landlock": True, "landlock_abi": abi}
    os.close(_dc_write(CONFINED_FILE, json.dumps(report).encode()))
    if mode == "version":
        os.dup2(out := _dc_write(VERSION_FILE, b""), 1)
        os.close(out)
    os.execv(argv[0], argv)  # noqa: S606 - the pinned binary, decode_argv's fixed argv, no shell


def _dc_errno(attempt: Callable[[], object]) -> int:
    """0 when `attempt` succeeded (what it opened is closed), else its errno (-1: none)."""
    try:
        made = attempt()
    except OSError as exc:
        return exc.errno if exc.errno is not None else -1
    with contextlib.suppress(Exception):
        made.close()  # type: ignore[attr-defined]
    return 0


def _dc_fork() -> None:
    if (pid := os.fork()) == 0:
        os._exit(0)
    os.waitpid(pid, 0)


def _dc_thread() -> bool:
    (thread := threading.Thread(target=int)).start()
    thread.join(timeout=5)
    return not thread.is_alive()


def _dc_tries(parent: int) -> dict[str, object]:
    return {
        "socket": _dc_errno(socket.socket), "fork": _dc_errno(_dc_fork),
        "spawn": _dc_errno(lambda: subprocess.run(["/bin/true"], check=False, timeout=5)),
        "thread": _dc_thread(),
        "environ": _dc_errno(lambda: open(f"/proc/{parent}/environ", "rb")),  # noqa: SIM115
        "hostname": _dc_errno(lambda: open("/etc/hostname", "rb")),  # noqa: SIM115
        "shell": _dc_errno(lambda: os.execv("/bin/sh", ["/bin/sh"])),  # noqa: S606 - refused
        # harmless even unfiltered: signal 0 checks permission only, a limit is read, not set
        "kill_parent": _dc_errno(lambda: os.kill(parent, 0)),
        "kill_self": _dc_errno(lambda: os.kill(os.getpid(), 0)),
        "prlimit_parent": _dc_errno(lambda: resource.prlimit(parent, resource.RLIMIT_CPU)),
        "prlimit_self": _dc_errno(lambda: resource.prlimit(0, resource.RLIMIT_CPU)),
        "pidfd": _dc_errno(lambda: os.close(os.pidfd_open(parent))),
        "unshare": _dc_errno(lambda: os.unshare(os.CLONE_NEWUSER)),
        "setown": _dc_errno(lambda: _dc_setown(parent)),
        # P6-31, harmless even unfiltered: the work dir's own mode and times, set to what they are
        "chmod": _dc_errno(lambda: os.chmod(".", stat.S_IMODE(os.stat(".").st_mode))),
        "utime": _dc_errno(_dc_same_times),
    }  # fmt: skip


def _dc_same_times() -> None:
    now = os.stat(".")
    os.utime(".", ns=(now.st_atime_ns, now.st_mtime_ns))


def _dc_setown(parent: int) -> None:
    """The parent named as a pipe's owner (the kernel would signal it on the child's behalf).
    Harmless even unfiltered: the pipe is never made asynchronous, so nothing is ever sent."""
    ends = os.pipe()
    try:
        fcntl.fcntl(ends[0], fcntl.F_SETOWN, parent)
    finally:
        os.close(ends[0])
        os.close(ends[1])


def _dc_selftest(work: str, stand_in: str) -> int:
    """Tests only: the same cage as a decode (and its refusals), its tries written down, then the
    stand-in."""
    if cg.cage_privileged(os.geteuid(), cg.cage_status()):
        return EXIT_ROOT
    fds = [fd for fd in range(_DC_FD_PROBE) if _dc_errno(functools.partial(os.fstat, fd)) == 0]
    os.chdir(work)
    libc = ctypes.CDLL(None, use_errno=True)
    if not cg.cage_seccomp(libc.prctl, no_exec=False, no_meta=True):
        return EXIT_UNCONFINED
    with open("/proc/self/status") as status:
        line = next((s.strip() for s in status if s.startswith("Seccomp:")), "")
    abi = cg.cage_landlock(libc, _dc_rules(stand_in, work))
    if (refused := _dc_refusal(os.geteuid(), abi)) is not None:
        return refused
    report = {"fds": fds, "seccomp": True, "seccomp_line": line, "landlock_abi": abi}
    report |= {"machine": os.uname().machine, **_dc_tries(os.getppid())}
    os.close(_dc_write(SELFTEST_FILE, json.dumps(report).encode()))
    os.execv(stand_in, [stand_in])  # noqa: S606 - an exec is no new process: allowed


def _dc_main(argv: Sequence[str]) -> int:
    """`[--no-prctl | --no-landlock] <work> <binary>`; a seam (tests) makes the filter fail to
    install or Landlock report ABI 0, so it can only refuse more. Both paths absolute and the
    binary a regular file, else refused."""
    args = list(argv)
    if args[:1] == ["--selftest"] and len(args) == 3:
        return _dc_selftest(args[1], args[2])
    seam = args.pop(0) if args[:1] in (["--no-prctl"], ["--no-landlock"]) else None
    ok = len(args) == 2 and all(os.path.isabs(a) for a in args)
    with contextlib.suppress(OSError, ValueError):
        if ok and stat.S_ISREG(os.stat(args[1]).st_mode):
            return _dc_run(args[0], args[1], seam)
    return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(_dc_main(sys.argv[1:]))
