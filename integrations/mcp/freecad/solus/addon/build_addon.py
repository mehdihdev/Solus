"""Stage the installable add-on: FreeCAD's entry files at `SolusFreeCAD/` and everything else in
one private package, `SolusFreeCAD/solus_freecad_addon/` (the plan contract and `rpc_auth` in its
`ops/`).

FreeCAD puts every Mod folder on `sys.path`, so only the entry files may sit at the top: a
top-level `selectors.py` or `inspect.py` would shadow the standard library for the whole session.

The repository keeps ONE copy of the plan IR, the `solus_contracts.design` contract
(ADR-047.7); the staged tree is a build output, not a second source. The companion's install step
(T5) copies a staged tree into FreeCAD's Mod folder and verifies it against `file_hashes`.
Usage: `python build_addon.py <empty-destination>` stages a tree;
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
#: The plan contract: `mcp/_contracts/` in a packaged companion, else the repository's contracts.
_MCP_ROOT = _HERE.parents[2]
_REPO_CONTRACT = _MCP_ROOT.parents[1] / "packages/contracts/python/solus_contracts/design"
_PACKAGED_CONTRACT = _MCP_ROOT / "_contracts" / "solus_contracts" / "design"
CONTRACT_DIR = _PACKAGED_CONTRACT if _PACKAGED_CONTRACT.is_dir() else _REPO_CONTRACT
MANIFEST_PATH = _HERE / "addon-manifest.json"
PACKAGE_DIRNAME = "solus_freecad_addon"
ENTRY_FILES = ("Init.py", "InitGui.py", "package.xml")
_SKIP_DIRS = {"__pycache__"}
_SKIP_SUFFIXES = {".pyc", ".pyo"}


def _copy_tree(source: Path, destination: Path, *, skip: tuple[str, ...] = ()) -> None:
    destination.mkdir(parents=True)
    for entry in sorted(source.iterdir()):
        if (
            entry.name in skip
            or entry.name in _SKIP_DIRS
            or entry.suffix in _SKIP_SUFFIXES
            or entry.is_symlink()
        ):
            continue
        if entry.is_dir():
            _copy_tree(entry, destination / entry.name)
        elif not entry.name.startswith("test_"):
            shutil.copyfile(entry, destination / entry.name)


def stage(destination: Path) -> Path:
    """Write `<destination>/SolusFreeCAD/` (entry files + the private package with its `ops/`).
    The destination must be empty."""
    if destination.exists() and any(destination.iterdir()):
        raise FileExistsError(f"{destination} is not empty")
    root = destination / "SolusFreeCAD"
    package = root / PACKAGE_DIRNAME
    _copy_tree(ADDON_DIR, package, skip=ENTRY_FILES)
    for name in ENTRY_FILES:
        shutil.copyfile(ADDON_DIR / name, root / name)
    _copy_tree(OPS_DIR, package / "ops")
    for entry in sorted(CONTRACT_DIR.iterdir()):
        if entry.is_file() and not entry.is_symlink() and entry.suffix in (".py", ".json"):
            if entry.name != "__init__.py":
                shutil.copyfile(entry, package / "ops" / entry.name)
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
