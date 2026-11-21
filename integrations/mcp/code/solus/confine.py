"""Build auto-run confinement (docs/api/code-command-execution.md §3.1, user decision
2026-11-19): a `confine: true` exec runs inside a bubblewrap namespace, then inside the
Landlock helper, then the program.

    bwrap (namespace)  ->  landlock_exec.py (Landlock)  ->  program

The namespace has a minimal /dev (no serial node, no pty made outside), an empty /tmp and
HOME, no /run or /var (so no user bus, docker, tmux or display socket), no network, its own
PID namespace, and the linked folder and the system directories read-only. It is the second
layer behind the plan-time checks and the read-only list (ADR-031 amendment 2026-11-19).
Where it cannot be built nothing runs unconfined: the plan answers `confinable: false` and a
`confine: true` call is refused with `UNAVAILABLE`. A folder is not confinable when it holds a
runtime tree or lies in one, or when it equals, holds or lies inside what the helper runs from:
its script's directory and, for an interpreter outside the system roots, that interpreter, its
pyvenv.cfg and its base prefix (a read-write grant on any of them would let a run plant code
the next helper starts before it leaves the session keyring).
"""

import functools
import logging
import os
import stat
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from . import arduino_process, sandbox
from .landlock_exec import NEW_SESSION_KEYRING, contains, holds_home

if TYPE_CHECKING:
    from .plan import Plan

logger = logging.getLogger("solus.code.confine")

#: The one reason a `confine: true` call that cannot be confined is refused with.
UNAVAILABLE = "confinement unavailable: the command was not run"
#: Bound read-only when they exist (`--ro-bind-try`): merged-/usr and split layouts alike.
SYSTEM_ROOTS: tuple[str, ...] = (
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib32",
    "/lib64",
    "/libx32",
    "/etc",
    "/opt",
    "/sys",
)
WSLG = "/mnt/wslg"  # WSLg's runtime directory and X11 sockets (no systemd to put them in /run)
WSL_SHARED = "/mnt/wsl"  # WSL2's shared tmpfs: Docker Desktop keeps its sockets here
TMP = "/tmp"  # noqa: S108 - the namespace's own empty tmpfs
#: What Landlock still lets the command write inside (a path that holds HOME is skipped).
INSIDE_WRITABLE: tuple[str, ...] = (TMP, *sandbox.LINUX_DEVICES)
#: Same order as the Arduino path, plus a new session (no controlling terminal, no TIOCSTI).
FLAGS: tuple[str, ...] = (
    "--unshare-all",
    "--die-with-parent",
    "--new-session",
    "--cap-drop",
    "ALL",
)
SMOKE_PROGRAM = "/usr/bin/true"
#: Where the session's sockets live (X11 and tmux in /tmp, the user bus and systemd in
#: /run/user/$UID, docker in /run), and the pseudo-filesystems. A linked folder that holds
#: one would be bound back in, and a read-only bind does not stop connect().
RUNTIME_TREES: tuple[str, ...] = (
    TMP,
    "/var/tmp",  # noqa: S108 - named to keep it out, never written
    "/run",
    "/var/run",
    "/dev",
    "/proc",
    "/sys",
    WSLG,
    WSL_SHARED,
)
#: A linked folder inside one of these is never confined: the pseudo-filesystems, and the
#: runtime trees that exist to hold sockets and state (the docker socket is in /run).
NEVER_INSIDE: tuple[str, ...] = ("/proc", "/dev", "/sys", "/run", "/var/run", WSLG, WSL_SHARED)
#: A linked folder inside a shared temp tree is confined only when it holds no socket:
#: /tmp/tmux-$UID, /tmp/.X11-unix and an ssh agent's directory are all in /tmp.
SOCKET_CHECKED: tuple[str, ...] = (TMP, "/var/tmp")  # noqa: S108 - inspected, never written
#: The socket walk's bound; past it the folder is not confined (fail closed).
SOCKET_WALK_LIMIT = 10_000


def holds_socket(root: str, limit: int = SOCKET_WALK_LIMIT) -> bool:
    """Whether a socket or a FIFO lies anywhere beneath `root`, by lstat (no link is followed):
    Landlock's /tmp grant covers a /tmp folder, and a read-only bind does not stop
    open(O_WRONLY) on a FIFO. An unreadable directory, or more than `limit` entries, answers
    True: fail closed."""
    seen, pending = 0, [root]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    seen += 1
                    mode = entry.stat(follow_symlinks=False).st_mode
                    if seen > limit or stat.S_ISSOCK(mode) or stat.S_ISFIFO(mode):
                        return True
                    if stat.S_ISDIR(mode):
                        pending.append(entry.path)
        except OSError:
            return True
    return False


def exposes_runtime(root: str) -> bool:
    """The linked folder equals or holds a runtime tree, lies in a pseudo-filesystem, /run or
    the session's runtime directory, or lies in a temp tree and holds a socket: binding it
    would bring session sockets back in, and a read-only bind does not stop connect(). Also
    when it equals, holds or lies inside what the helper runs from (`_helper_paths`), or could
    supply its standard library another way (`_supplies_stdlib`): an approved run may write the
    folder, so it could plant code the next confined helper starts.
    ponytail: the socket walk runs only for temp-tree folders. A socket a running process
    made inside an ordinary project folder stays reachable, and no read-only-list program
    connects to one; walking a large repository on every plan would cost more than it buys."""
    session = os.environ.get("XDG_RUNTIME_DIR", "")
    mine = (session,) if os.path.isabs(session) else ()
    if any(contains(root, tree) for tree in (*RUNTIME_TREES, *mine)):
        return True
    if any(contains(tree, root) for tree in (*NEVER_INSIDE, *mine)):
        return True
    script, *runtime = _helper_paths()
    if any(
        contains(root, path) or contains(path, root) for path in (*runtime, os.path.dirname(script))
    ):
        return True
    if _supplies_stdlib(root):
        return True
    in_temp = any(contains(tree, root) for tree in SOCKET_CHECKED)
    return in_temp and holds_socket(os.path.realpath(root))


def _supplies_stdlib(root: str) -> bool:
    """For a helper interpreter outside the system roots, two ways a folder could supply its
    standard library that `_helper_paths` does not list. A copy with no pyvenv.cfg looks in
    every ancestor of the copy: nothing bounds that, so no folder is confinable. And CPython
    looks for `lib/pythonXY.zip` in every ancestor of the base's bin directory first, so a
    folder that IS such a `lib` could hold it (a folder inside one cannot make that file; one
    that holds it holds the base and is refused above)."""
    python = _helper_python()
    if _in_system(python):
        return False
    prefix = os.path.realpath(sys.base_prefix)
    if not contains(prefix, python) and not os.path.isfile(os.path.join(sys.prefix, "pyvenv.cfg")):
        return True
    above = os.path.dirname(prefix)
    while True:
        lib = os.path.join(above, "lib")
        if contains(root, lib) and contains(lib, root):
            return True
        if above == os.path.dirname(above):
            return False
        above = os.path.dirname(above)


def _in_system(path: str) -> bool:
    return any(contains(system, path) for system in SYSTEM_ROOTS)


def _helper_python() -> str:
    """The interpreter the helper runs under. A venv's base interpreter in a system root is
    preferred: it needs no copy bound, and with no pyvenv.cfg beside the copy CPython would
    look for its standard library in ancestors of the copy, which the linked folder can be."""
    base = os.path.realpath(getattr(sys, "_base_executable", sys.executable))
    return base if _in_system(base) else os.path.realpath(sys.executable)


def _helper_paths() -> list[str]:
    """What the helper runs from, the script first: bound read-only, and a linked folder may not
    equal, hold or lie inside it. Outside the system roots (not user-writable) that adds the
    interpreter, the base prefix (a uv or conda one) and the venv's pyvenv.cfg."""
    paths = [str(sandbox.LANDLOCK_HELPER)]
    python = _helper_python()
    if not _in_system(python):
        prefix = os.path.realpath(sys.base_prefix)
        paths.append(prefix)
        if not contains(prefix, python):
            paths.append(python)  # the `venv --copies` file in <data>/mcp-envs/code
        cfg = os.path.join(sys.prefix, "pyvenv.cfg")
        if os.path.isfile(cfg):  # without it CPython walks up from the copy for its stdlib
            paths.append(cfg)
    return paths


def _binds(root: str, workdir: str, homes: Sequence[str], bind_workdir: bool) -> list[str]:
    """bwrap applies these in order: the system, then the empty /dev, /tmp and HOME, then
    the linked folder and what the helper needs (bwrap makes their parents as it goes)."""
    options: list[str] = []
    for path in SYSTEM_ROOTS:
        options += ["--ro-bind-try", path, path]
    options += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", TMP]
    for path in homes:  # HOME as the child's environment spells it, and where it really is
        options += ["--tmpfs", path]
    extra = [root, *_helper_paths()]
    if bind_workdir:
        extra.append(workdir)  # an info-only run's empty private directory
    for path in extra:
        options += ["--ro-bind", path, path]
    return options


def _argv(
    program: Sequence[str],
    root: Path,
    cwd: str,
    home: Path,
    env_fd: int,
    bind_workdir: bool,
    status_fd: int | None = None,
) -> list[str]:
    real_home = os.path.realpath(home)
    helper = sandbox.helper_argv(_helper_python())  # -I -S: nothing from site-packages starts
    helper += [NEW_SESSION_KEYRING, "--env-fd", str(env_fd)]
    if status_fd is not None:
        helper += ["--status-fd", str(status_fd)]
    helper += ["--home", real_home]
    for path in INSIDE_WRITABLE:
        if not holds_home(path, real_home):
            helper += ["--rw", path]
    homes = list(dict.fromkeys([real_home, os.path.abspath(home)]))
    binds = _binds(os.path.realpath(root), cwd, homes, bind_workdir)
    return [
        str(arduino_process.BWRAP),
        *FLAGS,
        *binds,
        "--chdir",
        cwd,
        "--",
        *helper,
        "--",
        *program,
    ]


def _checked_workdir(
    root: Path, workdir: Path, private: Path | None, home: Path
) -> tuple[str, bool]:
    """(the workdir resolved once, whether it needs its own bind). Outside the linked folder
    only the info-only private directory is allowed; inside it, the resolved path (a swapped
    link would lead out) must hold neither HOME nor a runtime tree."""
    cwd = os.path.realpath(workdir)
    if private is not None and cwd == os.path.realpath(private):
        return cwd, not contains(os.path.realpath(root), cwd)
    if not contains(os.path.realpath(root), cwd):
        raise ValueError("the working directory is outside the linked folder")
    conflict = sandbox.home_conflict(Path(cwd), home)
    if conflict is not None:
        raise ValueError(conflict)
    if exposes_runtime(cwd):
        raise ValueError(UNAVAILABLE)
    return cwd, False


def namespace_argv(
    program: Sequence[str],
    *,
    root: Path,
    workdir: Path,
    env_fd: int,
    home: Path | None = None,
    private: Path | None = None,
    status_fd: int | None = None,
) -> list[str]:
    """The argv that runs `program` (absolute path first) confined. ValueError when the
    linked folder holds HOME (§9.4) or a runtime tree, the working directory is neither inside
    the folder nor `private` (an info-only run's own directory), or confinement is
    unavailable: then nothing runs. OSError if a path cannot be resolved."""
    home = home if home is not None else sandbox.default_home()
    conflict = sandbox.home_conflict(root, home)
    if conflict is not None:
        raise ValueError(conflict)
    if unavailable() is not None or exposes_runtime(str(root)):
        raise ValueError(UNAVAILABLE)
    cwd, bind = _checked_workdir(root, workdir, private, home)
    return _argv(program, root, cwd, home, env_fd, bind, status_fd)


def bwrap_smoke() -> bool:
    """The real argv runs `/usr/bin/true` here: catches a kernel or AppArmor that refuses
    user namespaces, a bwrap without one of the flags, and a helper interpreter the
    namespace cannot see."""
    folder = sandbox.LANDLOCK_HELPER.parent
    try:
        descriptor = sandbox.env_descriptor({"PATH": sandbox.HELPER_PATH})
    except (ValueError, OSError):
        return False
    try:
        argv = _argv(
            [SMOKE_PROGRAM], folder, str(folder), sandbox.default_home(), descriptor, False
        )
        result = subprocess.run(  # noqa: S603 - constant argv, no shell
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=sandbox.SMOKE_TIMEOUT_SECONDS,
            env={"PATH": sandbox.HELPER_PATH},
            pass_fds=(descriptor,),
            check=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    finally:
        os.close(descriptor)
    if result.returncode != 0:
        first = (result.stderr or b"").decode("utf-8", "replace").strip().splitlines()[:1]
        logger.warning("bwrap smoke run failed (exit %s): %s", result.returncode, first)
    return result.returncode == 0


def bwrap_unavailable(
    platform: str = sys.platform,
    *,
    trusted: Callable[[], bool] | None = None,
    smoke: Callable[[], bool] | None = None,
) -> str | None:
    """Why no command can be confined here, or None when one can."""
    if not platform.startswith("linux"):
        return f"unsupported platform: {platform[:32]}"
    if not (trusted or arduino_process.trusted_bwrap)():
        return f"no trusted {arduino_process.BWRAP}"
    if not (smoke or bwrap_smoke)():
        return "bubblewrap cannot build the namespace on this machine"
    return None


@functools.cache
def unavailable() -> str | None:
    """`bwrap_unavailable`, cached for the server's lifetime and logged once."""
    reason = bwrap_unavailable()
    if reason is not None:
        logger.warning("Build auto-run confinement is unavailable: %s", reason)
    return reason


def _visible_inside(root: Path, home: str, path: str) -> bool:
    """`path` exists in the namespace: in the linked folder, or under a system root that
    neither tmpfs (HOME, /tmp) covers."""
    if contains(str(root), path):
        return True
    hidden = contains(home, path) or contains(TMP, path)
    return not hidden and any(contains(system, path) for system in SYSTEM_ROOTS)


def confinable(root: Path, plan: "Plan") -> bool:
    """The plan's `confinable`: the host can confine, the linked folder holds no runtime
    tree and none of what the helper runs from (`exposes_runtime`), HOME is a real directory
    apart from the helper interpreter, and the namespace holds the program and every existing
    path the applied profile names (a ROS overlay under HOME would silently drop its packages)."""
    from .command_plan import ABSOLUTE_PATH  # lazy: command_plan imports execute

    if unavailable() is not None or plan.program_realpath is None or exposes_runtime(str(root)):
        return False
    home = os.path.realpath(sandbox.default_home())
    if home == "/" or not os.path.isabs(home) or holds_home(sys.base_prefix, home):
        return False
    needed = {plan.program_realpath, *(arg for arg in plan.argv[:1] if os.path.isabs(arg))}
    for _name, value in plan.profile.variables if plan.profile else ():
        needed.update(path for path in ABSOLUTE_PATH.findall(value) if os.path.exists(path))
    return all(_visible_inside(root, home, path) for path in needed)
