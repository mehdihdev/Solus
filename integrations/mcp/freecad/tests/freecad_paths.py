"""Bootstrap and canonical paths for the freecad fork's tests (SOLUSDEV-331).

Every sibling test module imports this FIRST. The fork's `solus/` package is imported under the
unique name `freecad_solus` (never bare `solus`: other forks' tests import theirs in the same
pytest session and one sys.modules slot cannot hold two). Modules inside `solus/` import each
other relatively, so the package works under any name.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

OVERLAY_PACKAGE_NAME = "freecad_solus"


def find_repo_root(start: Path | None = None) -> Path:
    """Repo root above *start*: the first directory with `.git`, else the topmost pyproject."""
    origin = (start or Path(__file__)).resolve()
    topmost_pyproject: Path | None = None
    for directory in (origin, *origin.parents):
        if (directory / ".git").exists():
            return directory
        if (directory / "pyproject.toml").is_file():
            topmost_pyproject = directory
    if topmost_pyproject is None:
        raise FileNotFoundError(f"no .git or pyproject.toml above {origin}")
    return topmost_pyproject


REPO_ROOT: Path = find_repo_root()
MCP_ROOT: Path = REPO_ROOT / "integrations" / "mcp"
FORK_DIR: Path = MCP_ROOT / "freecad"
UPSTREAM_DIR: Path = FORK_DIR / "upstream"
SOLUS_DIR: Path = FORK_DIR / "solus"
LAUNCH: Path = FORK_DIR / "bin" / "launch"
LAUNCH_CMD: Path = FORK_DIR / "bin" / "launch.cmd"
PROVENANCE: Path = FORK_DIR / "PROVENANCE.md"
ALLOWLIST: Path = FORK_DIR / "allowlist.yaml"
LOCKFILE: Path = FORK_DIR / "requirements.lock.txt"

# Importing overlay code must never write bytecode into the tree.
sys.dont_write_bytecode = True

_LIB = str(MCP_ROOT / "tests" / "_lib")
if _LIB not in sys.path:
    sys.path.insert(0, _LIB)


def load_overlay_package() -> ModuleType:
    """The fork's `solus/` package, imported as `freecad_solus`. Idempotent."""
    existing = sys.modules.get(OVERLAY_PACKAGE_NAME)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(
        OVERLAY_PACKAGE_NAME,
        SOLUS_DIR / "__init__.py",
        submodule_search_locations=[str(SOLUS_DIR)],
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load the overlay package from {SOLUS_DIR}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[OVERLAY_PACKAGE_NAME] = module
    spec.loader.exec_module(module)
    return module


def overlay_module(name: str) -> ModuleType:
    """`solus/<name>.py` (dotted names allowed), imported as `freecad_solus.<name>`."""
    load_overlay_package()
    return importlib.import_module(f"{OVERLAY_PACKAGE_NAME}.{name}")
