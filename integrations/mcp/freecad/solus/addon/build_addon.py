"""Stage the installable add-on: `SolusFreeCAD/` plus the plan IR copied in as `SolusFreeCAD/ops/`.

The repository keeps ONE copy of the plan IR (`solus/ops/`); the staged tree is a build output, not
a second source. The companion's install step (T5) copies a staged tree into FreeCAD's Mod folder
and verifies it against `file_hashes`. Usage: `python build_addon.py <empty-destination>`.
"""

from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
ADDON_DIR = _HERE / "SolusFreeCAD"
OPS_DIR = _HERE.parent / "ops"
_SKIP_DIRS = {"__pycache__"}
_SKIP_SUFFIXES = {".pyc", ".pyo"}


def _copy_tree(source: Path, destination: Path) -> None:
    destination.mkdir(parents=True)
    for entry in sorted(source.iterdir()):
        if entry.name in _SKIP_DIRS or entry.suffix in _SKIP_SUFFIXES or entry.is_symlink():
            continue
        if entry.is_dir():
            _copy_tree(entry, destination / entry.name)
        elif not entry.name.startswith("test_"):
            shutil.copyfile(entry, destination / entry.name)


def stage(destination: Path) -> Path:
    """Write `<destination>/SolusFreeCAD/` (add-on + `ops/`). The destination must be empty."""
    if destination.exists() and any(destination.iterdir()):
        raise FileExistsError(f"{destination} is not empty")
    root = destination / "SolusFreeCAD"
    _copy_tree(ADDON_DIR, root)
    _copy_tree(OPS_DIR, root / "ops")
    return destination


def file_hashes(root: Path) -> dict[str, str]:
    """`{posix relative path: sha256 hex}` for every file under `root`, sorted by path."""
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.stderr.write("usage: build_addon.py <empty-destination>\n")
        return 2
    stage(Path(argv[1]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
