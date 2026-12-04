"""Stage the installable add-on: `SolusFreeCAD/` plus the plan IR copied in as `SolusFreeCAD/ops/`.

The repository keeps ONE copy of the plan IR (`solus/ops/`); the staged tree is a build output, not
a second source. The companion's install step (T5) copies a staged tree into FreeCAD's Mod folder
and verifies it against `file_hashes`. Usage: `python build_addon.py <empty-destination>` stages
a tree;
`python build_addon.py --write-manifest` regenerates the committed `addon-manifest.json` (the
hashes of the staged tree, which the companion verifies the source against before it copies).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path

_HERE = Path(__file__).resolve().parent
ADDON_DIR = _HERE / "SolusFreeCAD"
OPS_DIR = _HERE.parent / "ops"
MANIFEST_PATH = _HERE / "addon-manifest.json"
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


def staged_hashes() -> dict[str, str]:
    """The hashes of a freshly staged tree, keyed relative to `SolusFreeCAD/` (the Mod layout)."""
    with tempfile.TemporaryDirectory() as scratch:
        return file_hashes(stage(Path(scratch) / "out") / "SolusFreeCAD")


def write_manifest(path: Path = MANIFEST_PATH) -> dict[str, str]:
    """Regenerate the committed manifest from the current sources."""
    hashes = staged_hashes()
    path.write_text(json.dumps(hashes, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return hashes


def main(argv: list[str]) -> int:
    if argv[1:] == ["--write-manifest"]:
        write_manifest()
        return 0
    if len(argv) != 2:
        sys.stderr.write("usage: build_addon.py <empty-destination> | --write-manifest\n")
        return 2
    stage(Path(argv[1]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
