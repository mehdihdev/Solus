"""The streamer's reproducible build (SOLUSDEV-330 P10-07; spec 1.5, 1.18).

`build_streamer()` packs the zipapp `~/.solus/stream/<sha256>.pyz`: a two-line `__main__.py` and,
under `solus_stream/`, every module of `livebench.stream.robot` the streamer runs plus the
definitions module `stream_encoders.py`, each stored with fixed metadata, so the bytes (and the
digest that names the file) are a pure function of those sources. `install.py` and `probe.py`
are never packed: they are stdin scripts, sent as `installer_stdin` (the installer and one
`install_main(<payload>, <sha256>)` line) and `probe_stdin()` (the probe, the definitions' text
and one `probe_main()` line). The relay agent's build (`livebench.remote.build`) is separate.
"""

from __future__ import annotations

import base64
import hashlib
import zipfile
from dataclasses import dataclass
from importlib import resources
from io import BytesIO
from pathlib import Path
from typing import Final

ROBOT_PACKAGE: Final = "livebench.stream.robot"
ZIP_PACKAGE: Final = "solus_stream"  # the robot package's name inside the zipapp
STDIN_SCRIPTS: Final = frozenset({"install.py", "probe.py"})
MAIN_PY: Final = b"import sys, solus_stream.entry as entry\nsys.exit(entry.stream_main(sys.argv))\n"
_BD_STAMP: Final = (1980, 1, 1, 0, 0, 0)


@dataclass(frozen=True)
class StreamerBuild:
    pyz: bytes
    sha256: str
    installer_stdin: bytes


def _bd_robot_sources() -> dict[str, bytes]:
    """Every module the streamer runs, by file name (the stdin scripts left out)."""
    folder = resources.files(ROBOT_PACKAGE)
    return {
        item.name: item.read_bytes()
        for item in folder.iterdir()
        if item.name.endswith(".py") and item.name not in STDIN_SCRIPTS
    }


def _bd_definitions(definitions: Path | None) -> bytes:
    if definitions is not None:
        return definitions.read_bytes()
    return resources.files("livebench.definitions").joinpath("stream_encoders.py").read_bytes()


def _bd_member(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, _BD_STAMP)
    info.compress_type = zipfile.ZIP_STORED
    info.external_attr = 0o100644 << 16
    info.create_system = 3
    return info


def _bd_zip(members: dict[str, bytes]) -> bytes:
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name in sorted(members):
            archive.writestr(_bd_member(name), members[name])
    return out.getvalue()


def _bd_script(name: str) -> str:
    return resources.files(ROBOT_PACKAGE).joinpath(name).read_text(encoding="utf-8").rstrip()


def build_streamer(definitions: Path | None = None) -> StreamerBuild:
    """The zipapp, its digest and its installer's stdin. `definitions` replaces the definitions
    module's file (a scratch build for a live check; the product never passes it)."""
    members = {f"{ZIP_PACKAGE}/{name}": data for name, data in _bd_robot_sources().items()}
    members[f"{ZIP_PACKAGE}/stream_encoders.py"] = _bd_definitions(definitions)
    members["__main__.py"] = MAIN_PY
    pyz = _bd_zip(members)
    sha = hashlib.sha256(pyz).hexdigest()
    payload = base64.b64encode(pyz).decode("ascii")
    stdin = f"{_bd_script('install.py')}\n\ninstall_main({payload!r}, {sha!r})\n"
    return StreamerBuild(pyz=pyz, sha256=sha, installer_stdin=stdin.encode())


def probe_stdin(definitions: Path | None = None) -> bytes:
    """The probe script, the definitions module's text and the line that runs it."""
    encoders = _bd_definitions(definitions).decode("utf-8").rstrip()
    return f"{_bd_script('probe.py')}\n\n\n{encoders}\n\n\nprobe_main()\n".encode()
