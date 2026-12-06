"""Workspace path confinement, re-checked inside FreeCAD (ADR-045.3; the fork is not trusted to be
the only guard). Every call gets the absolute workspace root and a workspace-relative path; each
component is lstat'ed from the root with no symlink followed, so a link planted inside the
workspace cannot lead out of it."""

from __future__ import annotations

import os
import stat
from collections.abc import Sequence
from pathlib import Path

from . import protocol
from ._ops import models, validate

_FILE_MODE_MASK = 0o755


def _outside() -> protocol.AddonError:
    return protocol.AddonError(protocol.CODE_PATH_OUTSIDE)


def workspace_root(workspace: str) -> Path:
    """The resolved workspace directory; refuses a relative, missing or non-directory root."""
    if not isinstance(workspace, str) or not os.path.isabs(workspace):
        raise _outside()
    root = Path(os.path.realpath(workspace))
    if not root.is_dir():
        raise _outside()
    return root


def _segments(relative: str, suffixes: Sequence[str]) -> list[str]:
    try:
        validate.check_workspace_path(relative, "path", suffixes)
    except models.PlanValidationError:
        raise _outside() from None
    return relative.split("/")


def _walk_parents(root: Path, segments: list[str], *, create: bool | None) -> Path:
    """Walk the directory components with no-follow checks. `create` True makes missing ones,
    False refuses them, None (a dry run) tolerates them and creates nothing."""
    current = root
    for position, segment in enumerate(segments[:-1]):
        current = current / segment
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            if create is False:
                raise _outside() from None
            if create is None:
                return current.joinpath(*segments[position + 1 : -1])
            current.mkdir(mode=_FILE_MODE_MASK)
            continue
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise _outside()
    return current


def existing_file(
    workspace: str,
    relative: str,
    suffixes: Sequence[str],
    *,
    max_bytes: int | None = None,
) -> Path:
    """A regular file inside the workspace that must exist (`file_not_found` otherwise)."""
    root = workspace_root(workspace)
    segments = _segments(relative, suffixes)
    target = _walk_parents(root, segments, create=False) / segments[-1]
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        raise protocol.AddonError(protocol.CODE_FILE_NOT_FOUND) from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise _outside()
    if max_bytes is not None and info.st_size > max_bytes:
        raise protocol.AddonError(
            protocol.CODE_INVALID_PLAN, {"issues": [{"path": "path", "code": "plan_too_large"}]}
        )
    return target


def new_file(
    workspace: str,
    relative: str,
    suffixes: Sequence[str],
    *,
    create_parents: bool | None = False,
    overwrite: bool = False,
) -> Path:
    """The destination for a write inside the workspace; an existing file is `file_exists`
    unless `overwrite`. A symlink at the destination is always refused. `create_parents=None`
    checks only (a dry run): missing directories are tolerated and nothing is created."""
    root = workspace_root(workspace)
    segments = _segments(relative, suffixes)
    target = _walk_parents(root, segments, create=create_parents) / segments[-1]
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        return target
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise _outside()
    if not overwrite:
        raise protocol.AddonError(protocol.CODE_FILE_EXISTS)
    return target


def relative_to_workspace(workspace: str, file_path: str) -> str | None:
    """`file_path` as a workspace-relative POSIX path, or None when it is outside (or empty)."""
    if not file_path:
        return None
    try:
        root = workspace_root(workspace)
        return Path(os.path.realpath(file_path)).relative_to(root).as_posix()
    except (ValueError, protocol.AddonError):
        return None


def artifact_directory(directory: str, workspace: str) -> Path:
    """The fork-owned directory an export artifact is written to: exactly the workspace's
    `solus-artifacts` folder, an existing directory, not a symlink. (The fork creates and cleans
    it; the add-on never creates it, and never writes an artifact anywhere else.)"""
    if not isinstance(directory, str) or not os.path.isabs(directory):
        raise _outside()
    try:
        info = os.lstat(directory)
    except OSError:
        raise _outside() from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise _outside()
    resolved = Path(os.path.realpath(directory))
    if resolved != workspace_root(workspace) / models.ARTIFACT_DIR_NAME:
        raise _outside()
    return resolved
