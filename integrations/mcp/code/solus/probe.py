"""`probe_environment` (docs/api/code-environment.md §4): read-only.

System interpreters via `which` over a fixed name list (resolved against the
pinned search roots in `execute.py`, never the inherited PATH), versions via
argv `[exe, "--version"]` with a 10 s timeout, the workspace venv = the
first of `.venv`/`venv`/`env` that is a real venv, conda envs via
`[conda, "env", "list", "--json"]` (≤ 32 names).

Whatever it runs, it runs as an info-only command does (§10.1, SOLUSDEV-326 T22): from
an empty private directory under `~/.solus`, never the linked folder (the server's own
cwd), and only a program `command_plan.user_controlled` does not call the user's. A
program under HOME, or one the user can write, is reported by path and is never started
by the automatic probe; such a conda's env names are read from disk (T27: its root, the
root's `envs/`, `~/.conda/environments.txt`), under the same bounds. Its version is read
from files where one is reliable (T34a: a Homebrew Cellar path, `pyvenv.cfg`, a conda
prefix's `conda-meta`, uv's receipt, one `lib/pythonX.Y`), each answer naming its
`version_source`; otherwise it stays null with the program file's size and mtime. Only
the explicit `check_versions` input (the user's "Check versions" button, never SOL) asks
those still unknown for `--version`, the same isolated way.

The workspace venv is NEVER executed (docs/api/code-command-execution.md §9.1):
its interpreter, pip and `uv pip list` would import workspace content (`.pth`
files, `sitecustomize`). Its packages are read from
`site-packages/*.dist-info/METADATA` (Name/Version headers; bounded entries,
bytes and ≤ 300 packages + `truncated`) and its Python version from
`pyvenv.cfg`. Every probe is injectable, every failure reads as null/empty, and
nothing here raises. Interpreter `path`s are absolute (the contract's shape);
the venv is reported by its workspace-relative name.
"""

import functools
import itertools
import json
import logging
import os
import re
import selectors
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import command_plan
from .execute import (
    CHILD_PATH,
    PASSTHROUGH_NAMES,
    _kill_group,
    isolated_env,
    pinned_which,
    private_directory,
    search_path,
)
from .plan import _relative, venv_python
from .safe_read import read_regular
from .sandbox import default_home
from .workspace import resolve_inside

logger = logging.getLogger("solus.code.probe")

INTERPRETER_NAMES: tuple[str, ...] = ("python3", "python3.12", "python3.11", "python3.10", "python")
VENV_DIR_NAMES: tuple[str, ...] = (".venv", "venv", "env")
MAX_INTERPRETERS = 8
MAX_PACKAGES = 300
MAX_CONDA_ENVS = 32
VERSION_TIMEOUT_SECONDS = 10
#: site-packages directory entries scanned per venv (all site dirs together).
MAX_SITE_ENTRIES = 4096
#: Site-packages directories considered (`lib/python3.X/site-packages`, `Lib/…`).
MAX_SITE_DIRS = 4
#: Bytes read from one METADATA / pyvenv.cfg file (headers come first).
MAX_METADATA_BYTES = 64 * 1024
#: A run that prints more than this is killed and answers nothing (conda env list, --version).
MAX_CAPTURE_BYTES = 1024 * 1024
#: How often a silent child is asked whether it has exited (its pipe may never reach EOF).
_EXIT_POLL_SECONDS = 0.05
#: Under the cloud's 40-char entropic-redaction threshold.
MAX_WIRE_CHARS = 39
_VERSION = re.compile(r"\d+\.\d+(?:\.\d+)?")

Which = Callable[[str], str | None]
Capture = Callable[[list[str], int], str | None]


def _probe_env() -> dict[str, str]:
    env = {name: os.environ[name] for name in PASSTHROUGH_NAMES if os.environ.get(name)}
    return {**env, "PATH": f"{search_path()}{os.pathsep}{CHILD_PATH}"}


def run_capture(root: Path, argv: list[str], timeout_seconds: int) -> str | None:
    """stdout of a successful argv run, else None: also when it outlives the timeout or
    prints more than MAX_CAPTURE_BYTES. Never raises. Either kills the whole process
    group (own session), not just the child.

    It runs as an info-only command does (§10.1): from a fresh, empty, private directory
    under `~/.solus`, removed afterwards, never from the server's own cwd, which is the
    linked folder `root`. When that directory cannot be made, nothing runs."""
    scratch = private_directory(root)
    if scratch is None:
        return None
    try:
        return _captured(argv, timeout_seconds, scratch)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _captured(argv: list[str], timeout_seconds: int, cwd: str) -> str | None:
    try:
        proc = subprocess.Popen(  # noqa: S603 - fixed argv over probed absolute binaries
            argv,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=isolated_env(_probe_env()),
            start_new_session=True,
            close_fds=True,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    assert proc.stdout is not None  # noqa: S101 - stdout=PIPE above
    with proc.stdout:
        try:
            stdout = _bounded_stdout(proc, proc.stdout.fileno(), time.monotonic() + timeout_seconds)
        finally:
            if proc.poll() is None:
                _kill_group(proc)
                proc.wait()
    if stdout is None or proc.returncode != 0:
        return None
    return stdout.decode("utf-8", errors="replace")


def _bounded_stdout(proc: subprocess.Popen[bytes], fd: int, deadline: float) -> bytes | None:
    """What the direct child wrote before it exited, or None past the deadline or past
    MAX_CAPTURE_BYTES (never more than one byte over is read). It follows the child, not
    EOF: a descendant that left the group can hold the pipe open for as long as it lives."""
    os.set_blocking(fd, False)
    data = b""
    exited = False
    with selectors.DefaultSelector() as ready:
        ready.register(fd, selectors.EVENT_READ)
        while len(data) <= MAX_CAPTURE_BYTES:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            if ready.select(0 if exited else min(remaining, _EXIT_POLL_SECONDS)):
                chunk = os.read(fd, MAX_CAPTURE_BYTES + 1 - len(data))
                if chunk:
                    data += chunk
                    continue
            elif not exited:
                exited = proc.poll() is not None
                continue
            # EOF, or the child is gone and the pipe is drained.
            try:
                proc.wait(timeout=max(deadline - time.monotonic(), 0))
            except subprocess.TimeoutExpired:
                return None
            return data
    return None


def _version(executable: str, capture: Capture) -> str | None:
    text = capture([executable, "--version"], VERSION_TIMEOUT_SECONDS)
    match = _VERSION.search(text or "")
    return match.group() if match else None


def _read_small(path: Path) -> str | None:
    """A regular, non-symlinked file's first MAX_METADATA_BYTES as text, else None
    (a FIFO never blocks: see `safe_read`)."""
    data = read_regular(path, MAX_METADATA_BYTES)
    return None if data is None else data.decode("utf-8", errors="replace")


def _cfg_version(base: Path) -> str | None:
    """`version` / `version_info` from `pyvenv.cfg` (never by running the interpreter)."""
    for line in (_read_small(base / "pyvenv.cfg") or "").splitlines():
        key, separator, value = line.partition("=")
        if separator and key.strip().casefold() in ("version", "version_info"):
            match = _VERSION.match(value.strip())
            if match:
                return match.group()
    return None


# --- Versions read from files (SOLUSDEV-326 T34a; user, 2026-11-19): nothing is executed ---


def _prefix(path: str) -> Path:
    """`<prefix>` of a resolved `<prefix>/bin/<program>`."""
    return Path(os.path.realpath(path)).parent.parent


def _names(directory: Path) -> list[str] | None:
    """A directory's entry names, or None when it cannot be listed or holds more than
    MAX_SITE_ENTRIES: a list that was cut answers nothing."""
    try:
        with os.scandir(directory) as entries:
            names = [entry.name for entry in itertools.islice(entries, MAX_SITE_ENTRIES + 1)]
    except OSError:
        return None
    return names if len(names) <= MAX_SITE_ENTRIES else None


def _cellar(formula: re.Pattern[str], path: str) -> str | None:
    """Homebrew: `…/Cellar/<formula>/<version>[_<revision>]/…` in the resolved path."""
    parts = Path(os.path.realpath(path)).parts
    if "Cellar" not in parts:
        return None
    keg = parts[parts.index("Cellar") + 1 :]
    if len(keg) < 3 or not formula.fullmatch(keg[0]):
        return None
    match = _CELLAR_VERSION.fullmatch(keg[1])
    return match.group(1) if match else None


def _venv_cfg(path: str) -> str | None:
    """An interpreter in `<venv>/bin` (the link itself, unresolved) with `<venv>/pyvenv.cfg`.
    A value over the `_DOTTED` bound is no answer, as for every other file source."""
    version = _cfg_version(Path(path).parent.parent)
    return version if version and _RECEIPT_VERSION.fullmatch(version) else None


def _conda_meta(path: str) -> str | None:
    """A conda prefix's one `conda-meta/python-X.Y.Z-<build>.json`, by its name alone."""
    names = _names(_prefix(path) / "conda-meta") or []
    found = {match.group(1) for match in map(_CONDA_PYTHON.fullmatch, names) if match}
    return found.pop() if len(found) == 1 else None


def _lib(path: str) -> str | None:
    """Exactly one `<prefix>/lib/pythonX.Y` directory gives the partial version "X.Y",
    unless the interpreter's own name (`python3.11`) says otherwise."""
    lib = _prefix(path) / "lib"
    found = [
        match.group(1)
        for name, match in ((name, _LIB_PYTHON.fullmatch(name)) for name in _names(lib) or [])
        if match and (lib / name).is_dir()
    ]
    named = _LIB_PYTHON.fullmatch(os.path.basename(path))
    if len(found) != 1 or (named and named.group(1) != found[0]):
        return None
    return found[0]


def _uv_receipt(path: str) -> str | None:
    """`${XDG_CONFIG_HOME:-~/.config}/uv/uv-receipt.json` (the standalone installer's),
    when its install prefix is the directory the resolved `uv` is in."""
    config = os.environ.get("XDG_CONFIG_HOME") or ""
    base = Path(config) if os.path.isabs(config) else default_home() / ".config"
    try:
        receipt = json.loads(_read_small(base / "uv" / "uv-receipt.json") or "")
    except ValueError:
        return None
    if not isinstance(receipt, dict):
        return None
    prefix, version = receipt.get("install_prefix"), receipt.get("version")
    if not isinstance(prefix, str) or not isinstance(version, str) or not os.path.isabs(prefix):
        return None
    if os.path.realpath(prefix) != os.path.dirname(os.path.realpath(path)):
        return None
    return version if _RECEIPT_VERSION.fullmatch(version) else None


Source = tuple[str, Callable[[str], str | None]]
#: Two to four numeric parts of at most nine digits: never over MAX_WIRE_CHARS.
_DOTTED = r"\d{1,9}(?:\.\d{1,9}){1,3}"
_CELLAR_VERSION = re.compile(rf"({_DOTTED})(?:_\d+)?")
_RECEIPT_VERSION = re.compile(_DOTTED)
_CONDA_PYTHON = re.compile(r"python-(\d{1,9}\.\d{1,9}\.\d{1,9})-[^-]+\.json")
_LIB_PYTHON = re.compile(r"python(\d{1,9}\.\d{1,9})")
#: Most exact first; "lib" is partial ("X.Y") and so the last resort.
_INTERPRETER_SOURCES: tuple[Source, ...] = (
    ("cellar", functools.partial(_cellar, re.compile(r"python(@[\d.]+)?"))),
    ("pyvenv.cfg", _venv_cfg),
    ("conda-meta", _conda_meta),
    ("lib", _lib),
)
_UV_SOURCES: tuple[Source, ...] = (
    ("cellar", functools.partial(_cellar, re.compile("uv"))),
    ("uv-receipt", _uv_receipt),
)


def _from_files(path: str, sources: tuple[Source, ...]) -> dict[str, Any] | None:
    for name, read in sources:
        try:
            version = read(path)
        except (OSError, ValueError, RuntimeError):
            version = None
        if version:
            return {"version": version, "version_source": name}
    return None


def _stamp(path: str) -> dict[str, int]:
    """The program file's size and mtime (links followed): what a kept checked version is
    valid for. Empty when it cannot be stat'd."""
    try:
        status = os.stat(path)
    except (OSError, ValueError):
        return {}
    return {"size": status.st_size, "mtime_ns": status.st_mtime_ns}


def _in_folder(root: Path, path: str) -> bool:
    folder = os.path.realpath(root)
    return any(Path(each).is_relative_to(folder) for each in (path, os.path.realpath(path)))


def _own_program(
    root: Path, path: str, sources: tuple[Source, ...], capture: Capture, check: bool
) -> dict[str, Any]:
    """A program the user controls: its version from files, else unknown with the file's
    stamp. Only `check` (the user's own "Check versions") asks it for `--version`, through
    `capture` (private directory, isolated environment, bounded), and never a program in
    the linked folder."""
    known = _from_files(path, sources)
    if known:
        return {"path": path, **known}
    version = _version(path, capture) if check and not _in_folder(root, path) else None
    checked = {"version_source": "checked"} if version else {}
    return {"path": path, "version": version, **checked, **_stamp(path)}


def _interpreters(root: Path, which: Which, capture: Capture, check: bool) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for name in INTERPRETER_NAMES:
        if len(found) == MAX_INTERPRETERS:
            break
        path = which(name)
        if path is None:
            continue
        real = os.path.realpath(path)
        if real in seen:
            continue
        if command_plan.user_controlled(path):
            entry = _own_program(root, path, _INTERPRETER_SOURCES, capture, check)
        else:
            version = _version(path, capture)
            if version is None:
                continue
            entry = {"path": path, "version": version}
        seen.add(real)
        found.append(entry)
    return found


def _headers(text: str) -> dict[str, str]:
    """The first `Name`/`Version` of an RFC 822 header block (stops at the body)."""
    found: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            break
        key, separator, value = line.partition(":")
        key = key.strip().casefold()
        if separator and key in ("name", "version") and key not in found:
            found[key] = value.strip()
    return found


def _site_dirs(base: Path) -> list[Path]:
    """`lib/python*/site-packages` and `Lib/site-packages`, real dirs inside `base`."""
    candidates = sorted(base.glob("lib/python*/site-packages")) + [base / "Lib" / "site-packages"]
    found: list[Path] = []
    for candidate in candidates[:MAX_SITE_DIRS]:
        if not candidate.is_symlink() and candidate.is_dir():
            if Path(os.path.realpath(candidate)).is_relative_to(base):
                found.append(candidate)
    return found


def _dist_infos(sites: list[Path]) -> tuple[list[Path], bool]:
    """`*.dist-info` directories (never via a symlink), and whether the scan was cut."""
    infos: list[Path] = []
    scanned = 0
    for site in sites:
        try:
            entries = sorted(os.scandir(site), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            scanned += 1
            if scanned > MAX_SITE_ENTRIES:
                return infos, True
            if entry.name.endswith(".dist-info") and entry.is_dir(follow_symlinks=False):
                infos.append(Path(entry.path))
    return infos, False


def _packages(base: Path) -> tuple[list[dict[str, str]], bool]:
    """The venv's installed distributions read from disk; `truncated` when the list
    is cut, shortened, or a distribution's metadata is unreadable."""
    infos, truncated = _dist_infos(_site_dirs(base))
    found: dict[str, dict[str, str]] = {}
    for info in infos:
        headers = _headers(_read_small(info / "METADATA") or "")
        name, version = headers.get("name"), headers.get("version")
        if not name or not version:
            truncated = True
            continue
        truncated |= len(name) > MAX_WIRE_CHARS or len(version) > MAX_WIRE_CHARS
        found.setdefault(
            name.casefold(), {"name": name[:MAX_WIRE_CHARS], "version": version[:MAX_WIRE_CHARS]}
        )
    packages = [found[key] for key in sorted(found)]
    if len(packages) > MAX_PACKAGES:
        return packages[:MAX_PACKAGES], True
    return packages, truncated


def _venv(root: Path, environment: str | None) -> dict[str, Any] | None:
    if environment is not None and not _relative(environment):
        return None
    for name in VENV_DIR_NAMES if environment is None else (environment,):
        if venv_python(root, name) is None:
            continue
        base = resolve_inside(name, root)
        if base is None:
            return None
        packages, truncated = _packages(base)
        return {
            "path": name,
            "python_version": _cfg_version(base),
            "packages": packages,
            "truncated": truncated,
        }
    return None


def _is_conda_env(path: Path) -> bool:
    """Total: a path that cannot be stat'd (no permission, too long, a NUL) is not one."""
    try:
        return path.is_absolute() and (path / "conda-meta").is_dir()
    except (OSError, ValueError):
        return False


def _conda_envs_on_disk(path: str) -> list[str]:
    """The env paths of a conda that is never started (T27), read from disk in the order
    `conda env list` answers: the root (`<root>/bin/conda`, links followed) as base, the
    root's `envs/*`, then the lines of `~/.conda/environments.txt`. Kept only when it is a
    directory holding `conda-meta/`, which is what conda itself calls an environment."""
    root = Path(os.path.realpath(path)).parent.parent
    try:
        with os.scandir(root / "envs") as entries:
            names = sorted(entry.name for entry in itertools.islice(entries, MAX_SITE_ENTRIES))
    except OSError:
        names = []
    registry = default_home() / ".conda" / "environments.txt"
    listed = (_read_small(registry) or "").splitlines()
    candidates = [
        root,
        *(root / "envs" / name for name in names),
        *map(Path, map(str.strip, listed)),
    ]
    found: dict[str, str] = {}
    for candidate in candidates:
        if len(found) == MAX_CONDA_ENVS:
            break
        if _is_conda_env(candidate):
            found.setdefault(os.path.realpath(candidate), str(candidate))
    return list(found.values())


def _conda(which: Which, capture: Capture) -> dict[str, Any] | None:
    path = which("conda")
    if path is None:
        return None
    if command_plan.user_controlled(path):
        envs: Any = _conda_envs_on_disk(path)
    else:
        text = capture([path, "env", "list", "--json"], VERSION_TIMEOUT_SECONDS)
        try:
            listed = json.loads(text or "{}")
        except ValueError:
            listed = {}
        envs = listed.get("envs") if isinstance(listed, dict) else None
    # A directory name that is not UTF-8 arrives as a lone surrogate from either source,
    # and the MCP answer cannot serialize one: each becomes "?".
    names = [
        Path(item).name.encode("utf-8", "replace").decode()[:MAX_WIRE_CHARS]
        for item in (envs if isinstance(envs, list) else [])
        if isinstance(item, str) and item
    ]
    return {"path": path, "envs": names[:MAX_CONDA_ENVS]}


def _uv(root: Path, which: Which, capture: Capture, check: bool) -> dict[str, Any] | None:
    path = which("uv")
    if path is None:
        return None
    if command_plan.user_controlled(path):
        return _own_program(root, path, _UV_SOURCES, capture, check)
    version = _version(path, capture)
    return {"path": path, "version": version} if version else None


def empty_probe() -> dict[str, Any]:
    return {"python": None, "interpreters": [], "venv": None, "conda": None, "uv": None}


def _guard(name: str, body: Callable[[], Any], fallback: Any) -> Any:
    try:
        return body()
    except Exception as exc:  # noqa: BLE001 - a failing probe reads as "not there"
        logger.warning("probe %s failed: %s", name, type(exc).__name__)
        return fallback


def probe_environment(
    root: Path,
    *,
    environment: str | None = None,
    which: Which = pinned_which,
    capture: Capture | None = None,
    check_versions: bool = False,
) -> dict[str, Any]:
    """The §4 `probe_environment` shape. Never raises. `check_versions` is the user's own
    "Check versions" press: only then is a program the user controls asked `--version`."""
    run = capture or (lambda argv, timeout: run_capture(root, argv, timeout))
    check = check_versions is True
    interpreters = _guard("interpreters", lambda: _interpreters(root, which, run, check), [])
    return {
        "python": interpreters[0] if interpreters else None,
        "interpreters": interpreters,
        "venv": _guard("venv", lambda: _venv(root, environment), None),
        "conda": _guard("conda", lambda: _conda(which, run), None),
        "uv": _guard("uv", lambda: _uv(root, which, run, check), None),
    }
