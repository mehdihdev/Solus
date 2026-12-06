"""The workspace roots this add-on may work in (Phase 4 security M-2).

The companion records each workspace it links to the FreeCAD fork in
`~/.solus/freecad/workspaces.json` (mode 0600, `{"roots": [<real absolute path>, ...]}`). Every
method that names a `workspace` must name one of them, so a caller holding the token cannot widen
the add-on's path confinement to `/` or a home folder. A missing, loose, linked, oversized or
malformed registry allows nothing. Standard library only.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

REGISTRY_FILENAME = "workspaces.json"
MAX_REGISTRY_BYTES = 64 * 1024
MAX_ROOTS = 32


def _read_private(path: Path) -> bytes | None:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            return None
        if os.name == "posix" and info.st_mode & 0o077:
            return None
        raw = handle.read(MAX_REGISTRY_BYTES + 1)
    return raw if len(raw) <= MAX_REGISTRY_BYTES else None


def load_roots(state_dir: Path) -> frozenset[str]:
    """The registered roots, or nothing when the registry is absent or untrustworthy."""
    raw = _read_private(state_dir / REGISTRY_FILENAME)
    if raw is None:
        return frozenset()
    try:
        roots = json.loads(raw.decode("utf-8"))["roots"]
    except (ValueError, KeyError, TypeError):
        return frozenset()
    if not isinstance(roots, list) or len(roots) > MAX_ROOTS:
        return frozenset()
    if not all(isinstance(root, str) and os.path.isabs(root) for root in roots):
        return frozenset()
    return frozenset(roots)


class RootGate:
    """Reads the registry on each check, so a newly linked workspace needs no add-on restart."""

    def __init__(self, state_dir: Path) -> None:
        self._state_dir = state_dir

    def allows(self, workspace: object) -> bool:
        if not isinstance(workspace, str) or not os.path.isabs(workspace):
            return False
        return os.path.realpath(workspace) in load_roots(self._state_dir)
