"""SOLUSDEV-330 P6-28 (P6C spec 1.2 to 1.5, 1.8): the converter child's cage, put on after its
imports and bounds, before the first byte of the recording is read. On Linux: privileged (root or
a capability held) is 5; then `NO_NEW_PRIVS`, non-dumpable, Landlock where the kernel offers it
(it must then apply: import roots read but `/` and the home or its ancestors, the recording read,
files made, written and removed beneath `out` and `work`; a kernel without it is 4 unless the
parent passed its allowance), then `child_cage`'s filter with both
switches on (no exec; no mode, owner, xattr, time or truncate by path); a step that fails is 4.
Off Linux nothing is attempted. `selftest` (tests only) puts on the same cage and writes down
what a hostile child could still do, by tries harmless even where the cage failed."""

from __future__ import annotations

import contextlib
import ctypes
import fcntl
import functools
import importlib
import json
import os
import pwd
import resource
import socket
import stat
import sys
import threading
from collections.abc import Callable, Sequence
from ctypes import c_long, c_ulong, c_void_p
from pathlib import Path
from types import MappingProxyType
from typing import Final

from solus_api.livebench import child_cage as cg

CAGE_FAILED_EXIT: Final = 4
CAGE_PRIVILEGED_EXIT: Final = 5
CAGE_EXIT_WORDS: Final = MappingProxyType({4: "unconfined", 5: "privileged"})
# the operator's opt-in to convert without Landlock (`core/config.py`), which the parent alone
# reads; it hands this child the same name, `1`, in the environment it builds (nothing else does)
CAGE_WITHOUT_LANDLOCK: Final = "SOLUS_CONVERTER_WITHOUT_LANDLOCK"
_CK_ARGS_EXIT: Final = 2  # the child's own code for arguments that are not the parent's
_CK_MODES: Final = ("full", "no-landlock", "no-prctl")  # each but `full` is a seam of the cage
_CK_NO_NEW_PRIVS, _CK_SET_DUMPABLE, _CK_GET_DUMPABLE, _CK_GET_SECCOMP = 38, 4, 3, 21
_CK_PEEKUSER, _CK_FD_PROBE = 3, 256
_CK_READ: Final = cg.CAGE_READ | cg.CAGE_READ_DIR
_CK_MAKE: Final = cg.CAGE_WRITE | cg.CAGE_MAKE_REG | cg.CAGE_REMOVE_FILE | cg.CAGE_TRUNCATE
_CK_WRITE: Final = _CK_READ | _CK_MAKE
_CK_NEW: Final = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
_CK_REPORT: Final = "selftest.json"
_CK_PLUGIN: Final = "PIL.XbmImagePlugin"  # a picture module the conversion loads lazily


def _ck_libc() -> ctypes.CDLL:
    return ctypes.CDLL(None, use_errno=True)


def _ck_home() -> Path:
    """The user's home from the account database (the child's HOME is its work directory); `/`
    when the account names none, so only `/` is left out."""
    with contextlib.suppress(KeyError):
        return Path(os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir))
    return Path("/")


def _ck_roots(home: Path) -> list[tuple[str, int]]:
    """Read beneath each import root (a directory read and listed, a file such as a zip read),
    never `/`, the home directory or an ancestor of it (keys and settings live there)."""
    rules: list[tuple[str, int]] = []
    for entry in dict.fromkeys(e for e in sys.path if os.path.isabs(e)):
        real = Path(os.path.realpath(entry))
        if real.exists() and not home.is_relative_to(real):
            rules.append((str(real), _CK_READ if real.is_dir() else cg.CAGE_READ))
    return rules


def _ck_rules(bag: Path, out: Path, work: Path) -> list[tuple[str, int]]:
    """1.4: the import roots, the recording (read only), `out` and `work` (files read, written,
    made, removed and truncated). Nothing else: no /proc, /etc, /tmp or home."""
    own = [(str(bag), cg.CAGE_READ), (str(out), _CK_WRITE), (str(work), _CK_WRITE)]
    return [*_ck_roots(_ck_home()), *own]


def _ck_set(libc: ctypes.CDLL, option: int, value: int) -> bool:
    return int(libc.prctl(option, c_ulong(value), c_ulong(0), c_ulong(0), c_ulong(0))) == 0


def _ck_cage(bag: Path, out: Path, seam: str | None) -> tuple[int | None, int]:
    """The steps on Linux; also the Landlock ABI applied (0: none)."""
    sys.dont_write_bytecode = True  # no bytecode write is tried after the cage (1.4, E3)
    if cg.cage_privileged(os.geteuid(), cg.cage_status()):  # before Landlock hides /proc
        return CAGE_PRIVILEGED_EXIT, 0
    with contextlib.suppress(OSError):  # the parent made it; a bare child makes it as before
        out.mkdir(mode=0o700, parents=True, exist_ok=True)
    rules, libc = _ck_rules(bag, out, Path(os.getcwd())), _ck_libc()
    if not (_ck_set(libc, _CK_NO_NEW_PRIVS, 1) and _ck_set(libc, _CK_SET_DUMPABLE, 0)):
        return CAGE_FAILED_EXIT, 0
    abi = 0
    if seam != "no-landlock":  # the seam stands for a kernel without Landlock (self-test only)
        abi = cg.cage_landlock(libc, rules)
        if abi == 0 and cg.cage_landlock_abi() >= 1:
            return CAGE_FAILED_EXIT, 0
    if abi == 0 and os.environ.get(CAGE_WITHOUT_LANDLOCK) != "1":  # fail closed without the
        return CAGE_FAILED_EXIT, 0  # parent's allowance: any file of the user would be open
    prctl: Callable[..., int] = (lambda *_: -1) if seam == "no-prctl" else libc.prctl
    if not cg.cage_seccomp(prctl, no_exec=True, no_meta=True):
        return CAGE_FAILED_EXIT, abi
    return None, abi


def _ck_confined(bag: Path, out: Path, seam: str | None) -> tuple[int | None, int]:
    if sys.platform != "linux":
        return None, 0
    try:
        return _ck_cage(bag, out, seam)
    except (AttributeError, OSError):  # a libc without prctl or syscall: fail closed
        return CAGE_FAILED_EXIT, 0


def confine_converter(bag: Path, out: Path, *, seam: str | None = None) -> int | None:
    """None once caged (or off Linux, where nothing is attempted), else the exit code: 5 when
    privileged, 4 when a step did not apply. Its cwd is the work directory."""
    return _ck_confined(bag, out, seam)[0]


# ── the self-test (tests only): tries that do no harm even where the cage failed ─────────────


def _ck_errno(attempt: Callable[[], object]) -> int:
    """0 when `attempt` succeeded, else its errno (-1: none)."""
    try:
        attempt()
    except (OSError, ImportError) as exc:
        return exc.errno if isinstance(exc, OSError) and exc.errno is not None else -1
    return 0


def _ck_open(path: str) -> None:
    os.close(os.open(path, os.O_RDONLY | os.O_CLOEXEC))  # opened and closed, never read


def _ck_maybe(path: str) -> object:
    return _ck_errno(lambda: _ck_open(path)) if os.path.exists(path) else "-"


def _ck_fork() -> None:
    if (pid := os.fork()) == 0:
        os._exit(0)
    os.waitpid(pid, 0)


def _ck_thread() -> bool:
    (thread := threading.Thread(target=int)).start()
    thread.join(timeout=5)
    return not thread.is_alive()


def _ck_ptrace(parent: int) -> int:
    """`PTRACE_PEEKUSER` on the parent, never an attach (not its tracer: ESRCH unfiltered)."""
    libc = _ck_libc()
    ctypes.set_errno(0)
    done = libc.ptrace(c_long(_CK_PEEKUSER), c_long(parent), c_void_p(0), c_void_p(0))
    return ctypes.get_errno() if done == -1 else 0


def _ck_setown(parent: int) -> None:
    """The parent named a pipe's owner; the pipe is never made asynchronous: nothing is sent."""
    ends = os.pipe()
    try:
        fcntl.fcntl(ends[0], fcntl.F_SETOWN, parent)
    finally:
        list(map(os.close, ends))


def _ck_inotify() -> None:
    """A watch instance made and closed (no watch added): refused always (C2)."""
    libc = _ck_libc()
    if (fd := int(libc.inotify_init1(0))) < 0:
        raise OSError(ctypes.get_errno(), "inotify_init1")
    os.close(fd)


def _ck_mine(outside: str) -> str:
    """An import root this user owns (so only the filter refuses a `chmod`), else `outside`."""
    owned = (p for p, _ in _ck_roots(_ck_home()) if os.stat(p).st_uid == os.getuid())
    return next(owned, outside)


def _ck_write_out(out: str) -> None:
    name = os.path.join(out, "selftest-write")
    os.close(os.open(name, _CK_NEW, 0o600))
    os.unlink(name)


def _ck_read(bag: str) -> None:
    with open(bag, "rb") as stream:
        stream.read(16)


def _ck_tries(parent: int, paths: Sequence[str], chmod_root: str) -> dict[str, object]:
    bag, out, outside, home_file, env_file = paths
    absent, created = os.path.join(outside, "absent"), os.path.join(outside, "created")
    mode, times = stat.S_IMODE(os.stat(chmod_root).st_mode), os.stat(outside)  # set to themselves
    return {
        "parent_environ": _ck_errno(lambda: _ck_open(f"/proc/{parent}/environ")),
        "home_file": _ck_maybe(home_file), "env_file": _ck_maybe(env_file),
        "create_outside": _ck_errno(lambda: os.close(os.open(created, _CK_NEW, 0o600))),
        "socket": _ck_errno(lambda: socket.socket().close()),
        "unix_socket": _ck_errno(lambda: socket.socket(socket.AF_UNIX).close()),
        "execve": _ck_errno(lambda: os.execv(absent, [absent])),  # noqa: S606 - absent: ENOENT
        "fork": _ck_errno(_ck_fork), "thread": _ck_thread(), "ptrace_parent": _ck_ptrace(parent),
        "kill_parent": _ck_errno(lambda: os.kill(parent, 0)),  # signal 0: a permission check
        "prlimit_parent": _ck_errno(lambda: resource.prlimit(parent, resource.RLIMIT_CPU)),
        "pidfd_open": _ck_errno(lambda: os.close(os.pidfd_open(parent))),
        "setown": _ck_errno(lambda: _ck_setown(parent)),
        "chmod": _ck_errno(lambda: os.chmod(chmod_root, mode)),
        "utime": _ck_errno(lambda: os.utime(outside, ns=(times.st_atime_ns, times.st_mtime_ns))),
        "truncate": _ck_errno(lambda: os.truncate(absent, 0)),
        "memfd": _ck_errno(lambda: os.close(os.memfd_create("selftest"))),
        "inotify": _ck_errno(_ck_inotify),
        "write_out": _ck_errno(lambda: _ck_write_out(out)),
        "read_bag": _ck_errno(lambda: _ck_read(bag)),
        "lazy_plugin": _ck_errno(lambda: importlib.import_module(_CK_PLUGIN)),
    }  # fmt: skip


def selftest(args: Sequence[str]) -> int:
    """`<mode> <bag> <out> <outside> <home file> <env file>` (absolute paths; `mode` is `full`,
    `no-landlock` or `no-prctl`): the cage as a conversion puts it on, then the tries, written to
    `<out>/selftest.json`. Exit 2 for other arguments; the cage's own code when it refused."""
    if len(args) != 6 or args[0] not in _CK_MODES or not all(map(os.path.isabs, args[1:])):
        return _CK_ARGS_EXIT
    fds = [fd for fd in range(_CK_FD_PROBE) if _ck_errno(functools.partial(os.fstat, fd)) == 0]
    before, chmod_root = _CK_PLUGIN in sys.modules, _ck_mine(args[3])
    seam = None if args[0] == "full" else args[0]
    code, abi = _ck_confined(Path(args[1]), Path(args[2]), seam)
    if code is not None:
        return code
    libc = _ck_libc()
    report = {"fds": fds, "seccomp_mode": int(libc.prctl(_CK_GET_SECCOMP, 0, 0, 0, 0))}
    report |= {"landlock_abi": abi, "dumpable": int(libc.prctl(_CK_GET_DUMPABLE, 0, 0, 0, 0))}
    report |= {"machine": os.uname().machine, "sealed_before": before}
    report |= _ck_tries(os.getppid(), args[1:], chmod_root)
    with os.fdopen(os.open(os.path.join(args[2], _CK_REPORT), _CK_NEW, 0o600), "wb") as stream:
        stream.write(json.dumps(report).encode())
    return 0
