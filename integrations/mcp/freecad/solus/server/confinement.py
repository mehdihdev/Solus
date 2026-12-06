"""Workspace confinement: every path the server touches stays under the linked workspace root.

Paths are workspace-relative (shape rules live in `ops.validate.check_workspace_path`); each
component is checked no-follow, so a symlinked file or directory is refused. The add-on re-checks
every path itself (docs/api/freecad-development.md s1); this is the fork's own guard.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from solus_contracts.design.models import ARTIFACT_DIR_NAME, PlanValidationError
from solus_contracts.design.validate import check_workspace_path

from .errors import FreeCADToolError

_ARTIFACT_NAME: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_PRIVATE_DIR: Final = 0o700
_PRIVATE_FILE: Final = 0o600


@dataclass(frozen=True)
class Confined:
    """A path verified to sit inside the workspace without following any symlink."""

    relative: str
    absolute: Path
    exists: bool


def _outside() -> FreeCADToolError:
    return FreeCADToolError("path_outside_workspace")


def valid_artifact_name(name: object) -> bool:
    return isinstance(name, str) and _ARTIFACT_NAME.match(name) is not None


class Workspace:
    """The confined workspace root (`SOLUS_MCP_WORKSPACE`) and its private artifact directory."""

    def __init__(self, raw_root: str | None) -> None:
        self._raw = raw_root

    @property
    def configured(self) -> bool:
        return bool(self._raw)

    @property
    def root(self) -> Path:
        """The resolved absolute root; fails closed when unset, relative or not a directory."""
        raw = self._raw
        if not raw or "\x00" in raw or not os.path.isabs(raw):
            raise _outside()
        try:
            resolved = Path(raw).resolve(strict=True)
        except (OSError, RuntimeError):
            raise _outside() from None
        if not resolved.is_dir():
            raise _outside()
        return resolved

    def confine(self, relative: str, *, must_exist: bool) -> Confined:
        try:
            check_workspace_path(relative, "$.path")
        except PlanValidationError:
            raise _outside() from None
        root = self.root
        parts = relative.split("/")
        current = root
        exists = True
        for index, part in enumerate(parts):
            current = current / part
            try:
                mode = os.lstat(current).st_mode
            except FileNotFoundError:
                exists = False
                break
            except OSError:
                raise _outside() from None
            wanted = stat.S_ISREG if index == len(parts) - 1 else stat.S_ISDIR
            if stat.S_ISLNK(mode) or not wanted(mode):
                raise _outside()
        if not exists and must_exist:
            raise FreeCADToolError("file_not_found")
        return Confined(relative=relative, absolute=root.joinpath(*parts), exists=exists)

    def artifact_dir(self) -> Path:
        """The private artifact directory, created 0700; a symlink in its place is refused."""
        directory = self.root / ARTIFACT_DIR_NAME
        try:
            os.mkdir(directory, _PRIVATE_DIR)
        except FileExistsError:
            pass
        except OSError:
            raise _outside() from None
        try:
            mode = os.lstat(directory).st_mode
        except OSError:
            raise _outside() from None
        if not stat.S_ISDIR(mode):
            raise _outside()
        return directory

    def publish(self, name: str, data: bytes) -> str:
        """Write a NEW private file into the artifact directory; returns its relative path."""
        if not valid_artifact_name(name):
            raise _outside()
        target = self.artifact_dir() / name
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(target, flags, _PRIVATE_FILE)
        except FileExistsError:
            raise FreeCADToolError("file_exists") from None
        except OSError:
            raise _outside() from None
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        return f"{ARTIFACT_DIR_NAME}/{name}"

    def artifact_size(self, name: str, limit: int) -> int:
        """Size of an artifact the add-on wrote; only a regular file within `limit` bytes."""
        if not valid_artifact_name(name):
            raise _outside()
        try:
            info = os.lstat(self.artifact_dir() / name)
        except FileNotFoundError:
            raise FreeCADToolError("file_not_found") from None
        except OSError:
            raise _outside() from None
        if not stat.S_ISREG(info.st_mode):
            raise _outside()
        if info.st_size > limit:
            raise FreeCADToolError("op_failed", {"reason": "artifact_too_large"})
        return info.st_size
