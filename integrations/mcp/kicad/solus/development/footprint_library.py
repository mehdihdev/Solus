"""Read installed footprints (`<Lib>.pretty/<Name>.kicad_mod`) from fixed install roots only."""

import os
import platform
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

from solus.development.models import DevelopmentError, fingerprint
from solus.development.structural import children, head, value
from solus.write.sexpr import SExprSyntaxError, parse

MAX_FOOTPRINT_BYTES = 512 * 1024
_ID_PART = re.compile(r"[A-Za-z0-9_.+,()#\- ]{1,128}")
_FLATPAK_TRUSTED = (Path("/var/lib/flatpak/runtime"), Path.home() / ".local/share/flatpak/runtime")


@dataclass(frozen=True)
class FootprintDefinition:
    library_id: str
    name: str
    data: bytes
    fingerprint: str
    pad_numbers: list[str]


def _native_footprint_roots() -> list[Path]:
    system = platform.system()
    if system == "Linux":
        return [Path("/usr/share/kicad/footprints"), Path("/usr/local/share/kicad/footprints")]
    if system == "Darwin":
        return [
            Path("/Applications/KiCad/KiCad.app/Contents/SharedSupport/footprints"),
            Path("/Library/Application Support/kicad/footprints"),
        ]
    if system == "Windows":
        root = Path("C:/Program Files/KiCad")
        if root.is_dir():
            versions = sorted(
                (p for p in root.iterdir() if re.fullmatch(r"[0-9]+\.[0-9]+", p.name)),
                key=lambda p: tuple(int(v) for v in p.name.split(".")),
                reverse=True,
            )
            return [path / "share/kicad/footprints" for path in versions[:32]]
    return []


def installed_footprint_root() -> Path:
    """Fixed installation roots or package-manager query; no caller search path."""
    for native in _native_footprint_roots():
        if native.is_dir():
            return native.resolve()
    try:
        result = subprocess.run(
            ["/usr/bin/flatpak", "info", "--show-location", "org.kicad.KiCad.Library.Footprints"],
            capture_output=True,
            timeout=5,
            check=True,
        )
        location = Path(result.stdout.decode().strip())
        if not location.is_absolute() or not any(
            location.resolve().is_relative_to(p.resolve()) for p in _FLATPAK_TRUSTED
        ):
            raise DevelopmentError("library_unavailable")
        root = location / "files/footprints"
        if not root.is_dir():
            raise DevelopmentError("library_unavailable")
        return root.resolve()
    except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
        raise DevelopmentError("library_unavailable") from exc


def _split(library_id: object) -> tuple[str, str]:
    if not isinstance(library_id, str) or library_id.count(":") != 1:
        raise DevelopmentError("library_unavailable")
    library, name = library_id.split(":")
    for part in (library, name):
        if part in (".", "..") or not _ID_PART.fullmatch(part):
            raise DevelopmentError("library_unavailable")
    return library, name


class FootprintResolver:
    """Root is trusted launch configuration, never a tool argument."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def resolve(self, library_id: str) -> FootprintDefinition:
        library, name = _split(library_id)
        descriptors: list[int] = []
        try:
            descriptors.append(os.open(self.root, os.O_RDONLY | os.O_DIRECTORY))
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            descriptors.append(os.open(library + ".pretty", flags, dir_fd=descriptors[0]))
            data = _read_regular(descriptors[1], name + ".kicad_mod")
        except OSError as exc:
            raise DevelopmentError("library_unavailable") from exc
        finally:
            for descriptor in reversed(descriptors):
                os.close(descriptor)
        return _definition(library_id, name, data)


def _read_regular(directory: int, filename: str) -> bytes:
    fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise DevelopmentError("library_unavailable")
        data = handle.read(MAX_FOOTPRINT_BYTES + 1)
    if len(data) > MAX_FOOTPRINT_BYTES:
        raise DevelopmentError("file_too_large")
    return data


def _definition(library_id: str, name: str, data: bytes) -> FootprintDefinition:
    try:
        node = parse(data)
        if head(node) != "footprint" or value(node) != name:
            raise DevelopmentError("library_unavailable")
        pads = [value(pad) for pad in children(node, "pad")]
    except (SExprSyntaxError, UnicodeError) as exc:
        raise DevelopmentError("library_unavailable") from exc
    return FootprintDefinition(library_id, name, data, fingerprint(data), pads)
