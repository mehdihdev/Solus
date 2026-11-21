"""Planning `exec`, `process_start` and `profile_capture`
(docs/api/code-command-execution.md §2.1–2.4). Pure apart from `stat`/`realpath`
and reading a stored profile.

`argv[0]` resolves, first match wins and never via the inherited PATH:
(1) a relative path containing `/` → an executable regular file inside the
workspace; (2) an absolute path → only when its parent directory is one of the
roots below; (3) a bare name → `<environment>/bin`, then (4) the profile's
absolute PATH entries, then (5) `execute.SEARCH_ROOTS`. The deny table is checked
on the proposed name, the resolved program and its realpath.
"""

import errno
import os
import re
import shutil
import stat
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import command_deny, execute, profiles, repl_guard, ros2_env, sandbox
from .plan import Args, Plan, Which, _echo, _refuse, _relative, venv_python
from .workspace import resolve_inside

MAX_ARGV = 64
MAX_ARGV_CHARS = 1024
DEFAULT_EXEC_TIMEOUT_SECONDS = 120
MAX_EXEC_TIMEOUT_SECONDS = 600
MIN_RUNTIME_SECONDS = 60
MAX_RUNTIME_SECONDS = 14400
DEFAULT_RUNTIME_SECONDS = 3600
MAX_LABEL_CHARS = 64
#: `confine` (§3.1) is `exec` only: a long-lived process outlives the thread bwrap dies with.
EXEC_KEYS = frozenset({"argv", "cwd", "environment", "profile", "timeout_seconds", "confine"})
PROCESS_KEYS = frozenset(
    {"argv", "cwd", "environment", "profile", "name", "max_runtime_seconds", "interactive"}
)
CAPTURE_KEYS = frozenset({"name", "setup_file", "extends"})
_FORBIDDEN = ("\x00", "\n", "\r")
SCRIPT_REFUSAL = "script must be an existing .sh/.bash file inside the linked folder"
WORKSPACE_SCOPE = "workspace"
SYSTEM_SCOPE = "system"
#: SOLUSDEV-326 T22: not project code, but a program the user installed or can replace
#: (under HOME, or a file or directory the user can write). Keeps the card.
USER_SCOPE = "user"
#: SOLUSDEV-326 T21: an argv value names a device (T22: or a FIFO, a socket, or anything
#: under /dev or /proc). Always a card.
DEVICE_SCOPE = "device"
#: SOLUSDEV-326 T33 (ADR-031 amendment 2026-11-19): an argument names something that exists
#: outside the linked folder, symlinks followed. Keeps the card.
OUTSIDE_SCOPE = "outside"
#: T22: every name here or beneath is the kernel's or a driver's, never a plain file.
DEVICE_TREES = ("/dev", "/proc")
#: Paths one plan may stat while looking for a device; past it the answer is "device".
MAX_DEVICE_CANDIDATES = 512
#: Devices with no hardware behind them, which any command may name.
HARMLESS_DEVICES = ("/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom")
#: Paths the applied profile's values may add to that; past it the answer is "device".
MAX_PROFILE_DEVICE_CANDIDATES = 4096
#: Symlinks one path may cross, as the kernel allows (MAXSYMLINKS).
MAX_LINK_HOPS = 40
#: Path components one plan may walk, over every candidate and both spellings: a committed
#: chain of long `x/..` link targets makes one candidate cost tens of thousands of
#: readlinks, on the server's event loop. Past it the answer is "device".
MAX_WALK_STEPS = 20_000
#: Nodes that mean the running process's own directory, root, descriptors or executable:
#: the child's are not this process's, so a path through one is never judged, only refused.
PROCESS_RELATIVE = re.compile(
    r"/proc/(self|thread-self|[^/]+/(cwd|fd|root|exe|task))|/dev/(fd|stdin|stdout|stderr)"
)
#: readlink errors that mean "an ordinary or missing name", not "cannot be read".
_NOT_A_LINK = frozenset({errno.EINVAL, errno.ENOENT, errno.ENOTDIR})
_PATH_MAX, _NAME_MAX = 4096, 255
#: Where a profile value may hold more than one path or an option's value.
_VALUE_PARTS = re.compile(r"[\s:;,=]")
#: Where glibc looks for a relative `TZ` when `TZDIR` is unset.
DEFAULT_TZDIR = "/usr/share/zoneinfo"


def _bounded_int(args: Args, key: str, default: int, low: int, high: int) -> int | None:
    value = args.get(key, default)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        return None
    return value


def validate_argv(value: object) -> list[str] | str:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_ARGV:
        return f"argv must be a list of 1 to {MAX_ARGV} strings"
    for item in value:
        if not isinstance(item, str) or not 1 <= len(item) <= MAX_ARGV_CHARS:
            return f"every argv item must be a string of 1 to {MAX_ARGV_CHARS} chars"
        if any(char in item for char in _FORBIDDEN):
            return "argv items may not contain NUL, CR or LF"
    return list(value)


def _cwd(root: Path, args: Args) -> str | None:
    value = args.get("cwd", ".")
    if value in (None, "."):
        return "."
    if not isinstance(value, str) or not _relative(value):
        return None
    resolved = resolve_inside(value, root)
    return value if resolved is not None and resolved.is_dir() else None


def _environment(root: Path, args: Args) -> tuple[str | None, str | None] | str:
    """`(environment, its bin dir)`; both None when not requested."""
    environment = args.get("environment")
    if environment is None:
        return None, None
    if not isinstance(environment, str) or not _relative(environment):
        return "environment must be a relative path inside the linked folder"
    if venv_python(root, environment) is None:
        return f"no virtualenv found at {_echo(environment)} (create_environment first)"
    return environment, str(execute.venv_bin_dir(root, environment))


def _profile(root: Path, value: object) -> profiles.Profile | None | str:
    if value is None:
        return None
    return profiles.load(root, value)


def profile_path_dirs(profile: profiles.Profile | None) -> list[str]:
    if profile is None:
        return []
    path = dict(profile.variables).get("PATH", "")
    return [
        entry for entry in path.split(os.pathsep) if os.path.isabs(entry) and os.path.isdir(entry)
    ]


def _executable_file(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def resolve_program(root: Path, name: str, roots: Sequence[str]) -> str | None:
    """The absolute program for `name` per the documented order, or None. A program
    whose realpath is in the sandbox's writable set outside the workspace is never
    resolved (§9.5)."""
    found = _locate(root, name, roots)
    return None if found is None or sandbox.foreign_writable(found, root) else found


def _locate(root: Path, name: str, roots: Sequence[str]) -> str | None:
    if "/" in name and not os.path.isabs(name):
        inside = resolve_inside(name, root) if _relative(name) else None
        return str(inside) if inside is not None and _executable_file(str(inside)) else None
    if os.path.isabs(name):
        parent = os.path.normpath(os.path.dirname(name))
        allowed = {os.path.normpath(entry) for entry in roots}
        program = os.path.normpath(name)
        return program if parent in allowed and _executable_file(program) else None
    return shutil.which(name, path=os.pathsep.join(roots))


def _search_roots(env_bin: str | None, profile: profiles.Profile | None) -> list[str]:
    pinned = [os.path.expanduser(entry) for entry in execute.SEARCH_ROOTS]
    return [*([env_bin] if env_bin else []), *profile_path_dirs(profile), *pinned]


def _command(root: Path, args: Args, action: str, keys: frozenset[str]) -> Plan | str:
    """The shared part of `exec` and `process_start`: a Plan or a refusal reason."""
    unknown = sorted(set(args) - keys)
    if unknown:
        return f"unexpected argument: {_echo(unknown[0])}"
    argv = validate_argv(args.get("argv"))
    if isinstance(argv, str):
        return argv
    denied = command_deny.denied_reason(argv)
    if denied is not None:
        return denied
    cwd = _cwd(root, args)
    if cwd is None:
        return "cwd must be an existing directory inside the linked folder"
    environment = _environment(root, args)
    if isinstance(environment, str):
        return environment
    profile = _profile(root, args.get("profile"))
    if isinstance(profile, str):
        return profile
    program = resolve_program(root, argv[0], _search_roots(environment[1], profile))
    if program is None:
        return f"program not found in the allowed locations: {_echo(argv[0])}"
    resolved = (program, os.path.realpath(program))
    denied = command_deny.denied_reason(
        argv, resolved=resolved, inside=lambda path: _within(root, path)
    )
    if denied is not None:
        return denied
    if command_deny.shell_script(argv) and not _script_file(root, cwd, argv[1]):
        return SCRIPT_REFUSAL
    return Plan(
        action=action,
        ok=True,
        argv=[program, *argv[1:]],
        cwd=cwd,
        environment=environment[0],
        profile=profile,
    )


def _module_file(root: Path, cwd: str, module: str) -> bool:
    """§11.1: a python `-m` module's top-level package is a workspace package (a dir
    with `__init__.py`) or `.py` file in the planned `cwd` (python's sys.path[0])."""
    top = module.split(".", 1)[0]
    if not top.isidentifier():
        return False
    candidates = (os.path.join(top, "__init__.py"), f"{top}.py")
    return any(_script_file(root, cwd, candidate) for candidate in candidates)


def _module_path_ok(root: Path, profile: profiles.Profile | None) -> bool:
    """No PYTHONSAFEPATH, and every PYTHONPATH entry of the profile is in the workspace
    (an empty or relative entry is the working directory, which is)."""
    for name, value in profile.variables if profile is not None else ():
        if name == "PYTHONSAFEPATH":
            return False
        if name == "PYTHONPATH":
            entries = value.split(os.pathsep)
            if any(os.path.isabs(entry) and not _within(root, entry) for entry in entries):
                return False
    return True


def repl_check(
    root: Path,
    cwd: str,
    argv: Sequence[str],
    resolved: Sequence[str] = (),
    *,
    profile: profiles.Profile | None = None,
) -> str | None:
    """The §11.1 interactive-mode refusal for `argv` run from workspace-relative `cwd`."""
    workspace = repl_guard.Workspace(
        script_file=lambda script: _script_file(root, cwd, script),
        module_file=lambda module: _module_file(root, cwd, module),
        cwd=os.path.join(root, cwd),
        module_path_ok=_module_path_ok(root, profile),
    )
    return repl_guard.repl_reason(
        argv, resolved=resolved, inside=lambda path: _within(root, path), workspace=workspace
    )


def _script_file(root: Path, cwd: str, script: str) -> bool:
    """§10.2: the shell's script (relative to `cwd`) is a regular file in the workspace."""
    resolved = resolve_inside(os.path.normpath(os.path.join(cwd, script)), root)
    return resolved is not None and resolved.is_file()


#: §10.1: programs that run project code whatever their arguments (except info-only
#: `--version`/`--help`). A denylist: anything not listed is judged by path and profile.
PROJECT_RUNNERS: frozenset[str] = frozenset(
    {
        "pytest",
        "py.test",
        "tox",
        "nox",
        "npm",
        "npx",
        "pnpm",
        "yarn",
        "bun",
        "deno",
        "cargo",
        "go",
        "make",
        "gmake",
        "ninja",
        "cmake",
        "ctest",
        "meson",
        "scons",
        "bazel",
        "bazelisk",
        "colcon",
        "catkin",
        "catkin_make",
        "rosrun",
        "roslaunch",
        "gradle",
        "gradlew",
        "mvn",
        "rake",
        "pdm",
        "rye",
        "pixi",
        "hatch",
        "just",
        "task",
        "invoke",
        "pre-commit",
        # SOLUSDEV-326 T22: the cloud's list (agent/command_risks.py), mirrored. rustup
        # proxies: rust-toolchain.toml in the working directory picks the binary.
        "rustc",
        "rustup",
        "rustdoc",
        "rustfmt",
        "cargo-fmt",
        "cargo-clippy",
        "clippy-driver",
        "rust-analyzer",
        "rust-gdb",
        "rust-gdbgui",
        "rust-lldb",
        "rls",
        "cargo-miri",
        # Load workspace plugins or config code before they answer --version/--help.
        "flake8",
        "pylint",
        "idf.py",
        "conan",
        "sbt",
        "poetry",
        "west",
        "mix",
        "rebar3",
        "dotnet",
        "fab",
    }
)
_CONDA = frozenset({"run", "install", "env"})
#: ...and programs that do so through one of these subcommands.
SUBCOMMAND_RUNNERS: dict[str, frozenset[str]] = {
    "ros2": frozenset({"run", "launch"}),
    "bundle": frozenset({"exec"}),
    "pip": frozenset({"install", "download", "wheel"}),
    "uv": frozenset({"sync", "pip", "run", "build", "tool"}),
    "pipenv": frozenset({"run"}),
    "conda": _CONDA,
    "mamba": _CONDA,
    "micromamba": _CONDA,
    "platformio": frozenset({"run"}),
    "pio": frozenset({"run"}),
}
#: The only interpreter arguments that run no script or module.
INFO_FLAGS: frozenset[str] = frozenset({"--version", "-V", "-VV", "--help", "-h", "-v"})
#: Runner invocations made only of these print a version or help (`-v` is verbose for many).
#: Profile variables whose entries decide what code a program loads (§10.1).
SEARCH_PATH_VARIABLES: frozenset[str] = (
    frozenset(
        {
            "PATH",
            "PYTHONPATH",
            "LD_LIBRARY_PATH",
            "DYLD_LIBRARY_PATH",
            "AMENT_PREFIX_PATH",
            "COLCON_PREFIX_PATH",
            "CMAKE_PREFIX_PATH",
            "ROS_PACKAGE_PATH",
            "NODE_PATH",
            "GEM_PATH",
            "PERL5LIB",
            "RUBYLIB",
            "CLASSPATH",
            # SOLUSDEV-321 P6 (R136): where a Python program (`ros2` is one) loads from — the user
            # site, the prefix, the platform lib dir and the executable it reports — so a profile
            # pointing any of them into the workspace makes the program project code.
            "PYTHONUSERBASE",
            "PYTHONHOME",
            "PYTHONPLATLIBDIR",
            "PYTHONEXECUTABLE",
            # R137: the bytecode cache Python loads in place of a module's source, and the
            # executable a macOS launcher reports (the pyvenv.cfg beside it picks the prefix and
            # site-packages).
            "PYTHONPYCACHEPREFIX",
            "__PYVENV_LAUNCHER__",
            # R137: configuration `ros2` loads through libcrypto (providers and engines are
            # libraries) and, below, through its middleware layer (a Cyclone file can name plugin
            # libraries): the one list of those files is `ros2_env.MIDDLEWARE_CONFIG`.
            "OPENSSL_CONF",
            "OPENSSL_MODULES",
            "OPENSSL_ENGINES",
        }
    )
    | ros2_env.MIDDLEWARE_CONFIG
)
#: An absolute path anywhere in a variable's value: a list entry, an option's value
#: (`-javaagent:/x`, `--config=/x`) or a URI's path (`file:///x`).
ABSOLUTE_PATH = re.compile(r"/[^\s:;,=\"'<>]*")


def planned_program(root: Path, argv0: str, which: Which) -> str | None:
    """The path that will be executed for `argv0` (not following its final link)."""
    if os.path.isabs(argv0):
        return argv0
    if "/" in argv0:
        return os.path.normpath(os.path.join(root, argv0))
    return which(argv0)


def _runs_project_code(path: str, args: Sequence[str]) -> bool:
    name = command_deny.program_name(path, exact=True)
    if name in command_deny.INLINE_CODE:
        return not all(arg in INFO_FLAGS for arg in args)
    # Runners match their normalised name (`cmake3`, `pip3.12`) or exact basename (`ros2`).
    candidates = (name, os.path.basename(path).casefold())
    # Always project code, even for --version/--help: `pytest --help` loads conftest
    # plugins, and cargo/bazelisk fetch toolchains named by workspace files.
    if any(candidate in PROJECT_RUNNERS for candidate in candidates):
        return True
    return any(arg in SUBCOMMAND_RUNNERS.get(c, ()) for c in candidates for arg in args)


def _profile_reaches_workspace(root: Path, profile: profiles.Profile | None) -> bool:
    """A variable of the applied profile names a path in the workspace. Any absolute path in
    any variable's value counts (R137: no list of loader variables is ever complete, and a
    colcon package hook can export any variable); for a search-path variable an empty or
    relative entry counts too, since it means the working directory, which is the workspace."""
    if profile is None:
        return False
    if _profile_from_workspace(root, profile):
        return True
    for name, value in profile.variables:
        if any(_within(root, path, unresolved=True) for path in ABSOLUTE_PATH.findall(value)):
            return True
        entries = value.split(os.pathsep)
        if name in SEARCH_PATH_VARIABLES and not all(map(os.path.isabs, entries)):
            return True
    return False


def _profile_from_workspace(root: Path, profile: profiles.Profile) -> bool:
    """The profile, or one it was captured on top of, came from a setup file in the
    workspace: project code wrote every value, and it can name any directory outside the
    linked folder (a monorepo's `<repo>/tools/bin` ahead of the pinned roots), so no value
    check clears it. An `extends` that cannot be loaded, or that loops, counts too."""
    seen: set[str] = set()
    current: profiles.Profile | str | None = profile
    while current is not None:
        if isinstance(current, str) or current.name in seen:
            return True
        seen.add(current.name)
        setup = current.setup_file
        if not os.path.isabs(setup) or _within(root, setup, unresolved=True):
            return True
        current = profiles.load(root, current.extends) if current.extends else None
    return False


def _device_candidates(argv: Sequence[str]) -> Iterator[str]:
    """Every path an argument may hand the program: the argument, the text after its first
    `=`, and for a single-dash cluster each suffix (getopt attaches a value to any letter,
    as in `-n5f/dev/x`)."""
    for arg in argv:
        yield arg
        _, _, value = arg.partition("=")
        if value:
            yield value
        if arg.startswith("-") and not arg.startswith("--"):
            yield from (arg[start:] for start in range(2, len(arg)))


def _is_device(path: str) -> bool:
    """The resolved `path` is a device, or cannot be judged (anything but not-found fails
    closed): /dev or /proc themselves and every name beneath them but the five harmless
    nodes (so also a board not plugged in yet, which `tail -F` opens when it appears); a
    character or block device anywhere; a FIFO (it blocks its reader) or a socket (its
    name can reach a daemon). stat only: nothing is ever opened."""
    if path in DEVICE_TREES or path.startswith(tuple(f"{tree}/" for tree in DEVICE_TREES)):
        return path not in HARMLESS_DEVICES
    try:
        mode = os.stat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return False
    except (OSError, ValueError):
        return True
    return stat.S_ISBLK(mode) or stat.S_ISCHR(mode) or stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)


def _walk(path: str, budget: Iterator[int]) -> str | None:
    """Where the absolute `path` leads: links followed one component at a time, as open(2)
    does (`link/..` is the target's parent), and carried on by name past a missing one, so
    a dangling link still answers its target. None when this process cannot judge it: a
    process-relative node on the way, more links than the kernel follows, a component
    that cannot be read, or the plan's `budget` (one item per component) spent.
    readlink only; never recursive."""
    pending = path.split("/")[::-1]
    current, hops = "/", 0
    while pending:
        if next(budget, None) is None:
            return None
        part = pending.pop()
        if part in ("", "."):
            continue
        if part == "..":
            current = os.path.dirname(current)
            continue
        current = os.path.join(current, part)
        if PROCESS_RELATIVE.fullmatch(current):
            return None
        try:
            target = os.readlink(current)
        except OSError as error:
            if error.errno in _NOT_A_LINK:
                continue
            return None
        hops += 1
        if hops > MAX_LINK_HOPS:
            return None
        current = "/" if target.startswith("/") else os.path.dirname(current)
        pending.extend(reversed(target.split("/")))
    return current


def _leads_to_device(base: str, candidate: str, budget: Iterator[int]) -> bool:
    """Judged twice: as open(2) walks it and as a program that normalises first would."""
    joined = os.path.join(base, candidate)
    for spelled in (joined, os.path.normpath(joined)):
        resolved = _walk(spelled, budget)
        if resolved is None or _is_device(resolved):
            return True
    return False


def _openable(path: str) -> bool:
    """No open(2) accepts a longer path or component, so it names nothing."""
    return len(path) < _PATH_MAX and all(len(part) <= _NAME_MAX for part in path.split("/"))


def _profile_candidates(profile: profiles.Profile) -> set[str]:
    """Every path a variable of the applied profile may hand the child (`TZ`, which glibc
    opens in every program, `PIP_CONFIG_FILE`, `ARDUINO_*`): each absolute path in the
    value, each part between whitespace, `:`, `;`, `,` and `=`, and `TZ` under `TZDIR`."""
    variables = dict(profile.variables)
    found: set[str] = set()
    for value in variables.values():
        found.update(_VALUE_PARTS.split(value))
        found.update(ABSOLUTE_PATH.findall(value))
    if "TZ" in variables:
        zone_dir = variables.get("TZDIR") or DEFAULT_TZDIR
        found.add(os.path.join(zone_dir, variables["TZ"].lstrip(":")))
    return {path for path in found if path and _openable(path)}


def _any_device(base: str, candidates: Iterable[str], cap: int, budget: Iterator[int]) -> bool:
    for count, candidate in enumerate(candidates):
        if count >= cap or _leads_to_device(base, candidate, budget):
            return True
    return False


def names_device(
    root: Path,
    cwd: str,
    argv: Sequence[str],
    profile: profiles.Profile | None = None,
    budget: Iterator[int] | None = None,
) -> bool:
    """An argv value, or a value of the applied profile, leads from the planned cwd to a
    device: through any spelling (`/dev/./x`, `//`) or symlink, which only the filesystem
    can tell; to a name under /dev that is not there yet; or through a process-relative
    node (`/proc/self/cwd`, `/dev/fd`), which is the child's and not this process's.
    Never raises."""
    base = os.path.join(root, cwd)
    if budget is None:
        budget = iter(range(MAX_WALK_STEPS))  # one per plan, spent by every walk below
    try:
        if _any_device(base, _device_candidates(argv), MAX_DEVICE_CANDIDATES, budget):
            return True
        values = sorted(_profile_candidates(profile)) if profile is not None else ()
        return _any_device(base, values, MAX_PROFILE_DEVICE_CANDIDATES, budget)
    except (OSError, ValueError, RecursionError):
        return True


def _leads_outside(root: Path, base: str, candidate: str, budget: Iterator[int]) -> bool:
    """Judged in both spellings, as `_leads_to_device` does. A walk that cannot be judged
    is outside; a name that does not exist is not (it names nothing to read)."""
    joined = os.path.join(base, candidate)
    for spelled in (joined, os.path.normpath(joined)):
        resolved = _walk(spelled, budget)
        if resolved is None or (os.path.lexists(resolved) and not _within(root, resolved)):
            return True
    return False


def names_outside(root: Path, cwd: str, args: Sequence[str], budget: Iterator[int]) -> bool:
    """ADR-031 amendment 2026-11-19: an argument (not the program), its `=value` or a value
    attached to a short option leads from the planned cwd to something that exists outside
    the linked folder, symlinks followed. Same candidates, cap and walk `budget` as the
    device check; past either the answer is True. A hard link is not seen (§3).
    Never raises."""
    base = os.path.join(root, cwd)
    try:
        for count, candidate in enumerate(_device_candidates(args)):
            if count >= MAX_DEVICE_CANDIDATES or _leads_outside(root, base, candidate, budget):
                return True
    except (OSError, ValueError, RecursionError):
        return True
    return False


def _owned(path: str) -> bool:
    return os.stat(path).st_uid == os.geteuid()


def user_controlled(program: str | None) -> bool:
    """§10.1 (SOLUSDEV-326 T22): the program is the user's own, not the system's. Its path
    or realpath is under HOME, or the user can write the file or its directory (owning
    either counts: it is one chmod away). True as well when HOME is unknown or "/", when
    nothing resolved, and when it cannot be judged. Never raises."""
    if program is None:
        return True
    try:
        home = os.path.realpath(sandbox.default_home())
        if not os.path.isabs(home) or home == "/":
            return True
        for path in {program, os.path.realpath(program)}:
            directory = os.path.dirname(path)
            if _within(Path(home), path, unresolved=True) or any(
                os.access(entry, os.W_OK) or _owned(entry) for entry in (path, directory)
            ):
                return True
    except (OSError, ValueError, RuntimeError, RecursionError):
        return True
    return False


def _project_code(root: Path, planned: Plan, program: str | None) -> bool:
    """What runs is project code — the program's path (before or after following links)
    is in the workspace (any workspace venv's bin included); an explicit workspace venv
    or a profile search path into the workspace is applied; it is a §10.2 shell script,
    an interpreter given a script or module, a project runner, or a capture of a
    workspace setup file."""
    argv = planned.argv
    names = [argv[0]]
    if program is not None:
        if _within(root, os.path.dirname(program)) or _within(root, program):
            return True
        names.append(os.path.realpath(program))
    uses_venv = planned.environment is not None and planned.action != "create_environment"
    setup = planned.setup_file
    return (
        uses_venv
        or _profile_reaches_workspace(root, planned.profile)
        or (setup is not None and _within(root, setup))
        or command_deny.shell_script(argv)
        or any(_runs_project_code(name, argv[1:]) for name in names)
    )


def program_scope(root: Path, planned: Plan, program: str | None) -> str:
    """§10.1: "device" when an argv value names a device (checked first: hardware keeps its
    card whatever runs). "workspace" when what runs is project code (`_project_code`).
    "outside" when an argument names something that exists outside the linked folder
    (`names_outside`). "user" when the program is the user's own (`user_controlled`).
    Otherwise "system"."""
    budget = iter(range(MAX_WALK_STEPS))  # one per plan, spent by both walks
    if names_device(root, planned.cwd, planned.argv, planned.profile, budget):
        return DEVICE_SCOPE
    if _project_code(root, planned, program):
        return WORKSPACE_SCOPE
    if names_outside(root, planned.cwd, planned.argv[1:], budget):
        return OUTSIDE_SCOPE
    return USER_SCOPE if user_controlled(program) else SYSTEM_SCOPE


def _finish(action: str, planned: Plan | str, **fields: Any) -> Plan:
    if isinstance(planned, str):
        return _refuse(action, planned)
    return replace(planned, **fields)


def plan_exec(root: Path, args: Args, _which: Which) -> Plan:
    timeout = _bounded_int(
        args, "timeout_seconds", DEFAULT_EXEC_TIMEOUT_SECONDS, 1, MAX_EXEC_TIMEOUT_SECONDS
    )
    if timeout is None:
        return _refuse("exec", "timeout_seconds must be an integer from 1 to 600")
    confine = args.get("confine", False)
    if not isinstance(confine, bool):
        return _refuse("exec", "confine must be true or false")
    planned = _command(root, args, "exec", EXEC_KEYS)
    return _finish("exec", planned, timeout_seconds=timeout, confine=confine)


def _label(value: object) -> str | None | bool:
    """The label, None when absent, False when invalid."""
    if value is None:
        return None
    if isinstance(value, str) and 1 <= len(value) <= MAX_LABEL_CHARS and value.isprintable():
        return value
    return False


def plan_process_start(root: Path, args: Args, _which: Which) -> Plan:
    action = "process_start"
    runtime = _bounded_int(
        args,
        "max_runtime_seconds",
        DEFAULT_RUNTIME_SECONDS,
        MIN_RUNTIME_SECONDS,
        MAX_RUNTIME_SECONDS,
    )
    if runtime is None:
        return _refuse(action, "max_runtime_seconds must be an integer from 60 to 14400")
    label = _label(args.get("name"))
    if label is False:
        return _refuse(action, "name must be 1 to 64 printable characters")
    interactive = args.get("interactive")
    if interactive is None:
        interactive = False
    if not isinstance(interactive, bool):
        return _refuse(action, "interactive must be true or false")
    planned = _command(root, args, action, PROCESS_KEYS)
    fields: dict[str, Any] = {"max_runtime_seconds": runtime, "label": label or None}
    if interactive and not isinstance(planned, str):
        resolved = (planned.argv[0], os.path.realpath(planned.argv[0]))
        argv = [args["argv"][0], *planned.argv[1:]]
        repl = repl_check(root, planned.cwd, argv, resolved, profile=planned.profile)
        if repl is not None:
            return replace(_refuse(action, repl), interactive=True)
    return replace(_finish(action, planned, **fields), interactive=interactive)


def plan_profile_capture(root: Path, args: Args, _which: Which) -> Plan:
    action = "profile_capture"
    unknown = sorted(set(args) - CAPTURE_KEYS)
    if unknown:
        return _refuse(action, f"unexpected argument: {_echo(unknown[0])}")
    name = args.get("name")
    error = profiles.name_error(name)
    if error is not None:
        return _refuse(action, error)
    setup = profiles.resolve_setup_file(root, args.get("setup_file"))
    if isinstance(setup, profiles.Refusal):
        return _refuse(action, setup.reason)
    extends = _profile(root, args.get("extends"))
    if isinstance(extends, str):
        return _refuse(action, extends)
    return Plan(
        action=action,
        ok=True,
        argv=profiles.capture_argv(setup),
        timeout_seconds=profiles.CAPTURE_TIMEOUT_SECONDS,
        profile=extends,
        capture_name=str(name),
        setup_file=setup,
    )


COMMAND_PLANNERS: dict[str, Callable[[Path, Args, Which], Plan]] = {
    "exec": plan_exec,
    "process_start": plan_process_start,
    "profile_capture": plan_profile_capture,
}


def _within(root: Path, path: str, *, unresolved: bool = False) -> bool:
    """True when `path`'s realpath is the workspace or beneath it, judged by
    (st_dev, st_ino) ancestry so a case-insensitive filesystem cannot fool it.
    Missing trailing components are skipped (their existing ancestor decides).
    `unresolved` is the answer for a path realpath cannot follow (a symlink chain past
    the recursion limit): the caller names whichever answer is its closed one."""
    try:
        target = os.stat(root)
    except OSError:
        return False
    try:
        current = Path(os.path.realpath(path))
    except (ValueError, RecursionError):
        return unresolved
    for candidate in (current, *current.parents):
        try:
            info = os.stat(candidate)
        except FileNotFoundError:
            continue  # a not-yet-built path is judged by its nearest existing ancestor
        except OSError:
            return False
        if (info.st_dev, info.st_ino) == (target.st_dev, target.st_ino):
            return True
    return False
