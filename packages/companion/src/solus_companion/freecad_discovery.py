"""Locate the customer's FreeCAD install, its version and its user Mod directory (ADR-045).

Like `kicad_discovery`, this probes a FIXED set of absolute, OS-specific locations and never
reads a search path or an ambient override, so a hostile `PATH` cannot redirect it. The only
process it may start is the pinned `freecadcmd --version`, as an argument list with a timeout.
"""

import os
import plistlib
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

VERSION_TIMEOUT_SECONDS = 10.0
_MAX_BANNER_CHARS = 4096
_MAX_COMPONENT = 9999
_VERSION_RE = re.compile(r"FreeCAD\s+(\d{1,6})\.(\d{1,6})(?:\.(\d{1,6}))?")
_MOD_DIR_RE = re.compile(r"v\d{1,6}-\d{1,6}")
_PROBE_ENV_KEYS = ("HOME", "USERPROFILE", "APPDATA", "SYSTEMROOT", "LANG")

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


@dataclass(frozen=True)
class FreecadVersion:
    major: int
    minor: int
    patch: int = 0

    @property
    def mod_dirname(self) -> str:
        """FreeCAD's per-version user directory name, e.g. `v26-3`."""
        return f"v{self.major}-{self.minor}"

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"


@dataclass(frozen=True)
class Candidate:
    """One place FreeCAD may live: the pinned command, plus macOS's Info.plist."""

    command: Path
    plist: Path | None = None


@dataclass(frozen=True)
class FreecadInstall:
    command: Path
    version: FreecadVersion | None


def parse_version(text: str) -> FreecadVersion | None:
    match = _VERSION_RE.search(text[:_MAX_BANNER_CHARS])
    if match is None:
        return None
    major, minor, patch = (int(part or 0) for part in match.groups())
    if max(major, minor, patch) > _MAX_COMPONENT:
        return None
    return FreecadVersion(major, minor, patch)


def candidates(
    platform: str, home: Path, program_files: Sequence[Path] | None = None
) -> tuple[Candidate, ...]:
    """The fixed install locations probed on *platform* (empty if unsupported)."""
    if platform == "darwin":
        apps = (Path("/Applications/FreeCAD.app"), home / "Applications" / "FreeCAD.app")
        return tuple(
            Candidate(
                command=app / "Contents" / "Resources" / "bin" / "freecadcmd",
                plist=app / "Contents" / "Info.plist",
            )
            for app in apps
        )
    if platform == "linux":
        return tuple(
            Candidate(command=Path(p))
            for p in (
                "/usr/bin/freecadcmd",
                "/usr/local/bin/freecadcmd",
                "/opt/freecad/bin/freecadcmd",
            )
        )
    if platform == "win32":
        roots = program_files or (Path("C:\\Program Files"), Path("C:\\Program Files (x86)"))
        found: list[Candidate] = []
        for root in roots:
            try:
                dirs = sorted(root.glob("FreeCAD*"), reverse=True)
            except OSError:
                continue
            found.extend(Candidate(command=d / "bin" / "freecadcmd.exe") for d in dirs)
        return tuple(found)
    return ()


def _is_pinnable(path: Path) -> bool:
    return path.is_absolute() and path.is_file() and os.access(path, os.X_OK)


def _plist_version(plist: Path | None) -> FreecadVersion | None:
    if plist is None:
        return None
    try:
        with plist.open("rb") as stream:
            data = plistlib.load(stream)
        return parse_version(f"FreeCAD {data['CFBundleShortVersionString']}")
    except (OSError, KeyError, ValueError, plistlib.InvalidFileException):
        return None


def _probe_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in _PROBE_ENV_KEYS if k in os.environ}
    env["PATH"] = "/usr/bin:/bin"
    return env


def _command_version(command: Path, run: Runner) -> FreecadVersion | None:
    try:
        done = run(
            [str(command), "--version"],
            capture_output=True,
            text=True,
            timeout=VERSION_TIMEOUT_SECONDS,
            check=False,
            env=_probe_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_version(done.stdout or "")


def find_freecad(
    candidate_list: Sequence[Candidate] | None = None,
    *,
    run: Runner = subprocess.run,
    platform: str = sys.platform,
    home: Path | None = None,
) -> FreecadInstall | None:
    """The first installed FreeCAD, or None. *candidate_list* and *run* are test seams."""
    cands = candidates(platform, home or Path.home()) if candidate_list is None else candidate_list
    for cand in cands:
        if not _is_pinnable(cand.command):
            continue
        command = Path(os.path.realpath(cand.command))
        version = _plist_version(cand.plist) or _command_version(command, run)
        return FreecadInstall(command=command, version=version)
    return None


def _data_root(platform: str, home: Path, env: Mapping[str, str]) -> Path | None:
    if platform == "darwin":
        return home / "Library" / "Application Support" / "FreeCAD"
    if platform == "linux":
        return home / ".local" / "share" / "FreeCAD"
    if platform == "win32":
        appdata = env.get("APPDATA", "")
        base = Path(appdata) if appdata and Path(appdata).is_absolute() else None
        return (base or home / "AppData" / "Roaming") / "FreeCAD"
    return None


def user_mod_dir(
    platform: str, version: FreecadVersion, home: Path, env: Mapping[str, str] | None = None
) -> Path | None:
    """FreeCAD's versioned per-user Mod directory (it may not exist yet)."""
    root = _data_root(platform, home, os.environ if env is None else env)
    return None if root is None else root / version.mod_dirname / "Mod"


def existing_mod_dirs(
    platform: str, home: Path, env: Mapping[str, str] | None = None
) -> tuple[Path, ...]:
    """Every versioned user Mod directory that exists, sorted by name."""
    root = _data_root(platform, home, os.environ if env is None else env)
    if root is None or not root.is_dir():
        return ()
    return tuple(
        mod
        for d in sorted(root.iterdir())
        if _MOD_DIR_RE.fullmatch(d.name) and (mod := d / "Mod").is_dir()
    )
