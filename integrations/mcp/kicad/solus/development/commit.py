"""Confined no-follow publication with stale checks and verified read-back."""

import json
import os
import secrets
import stat
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from solus.development.models import (
    MAX_SCHEMATIC_BYTES,
    DevelopmentError,
    board_path,
    design_path,
    fingerprint,
    project_path,
    schematic_path,
)
from solus.development.plan import MutationPlan
from solus.write.sexpr import SExprSyntaxError, tokenize

_LOCK = threading.RLock()


@contextmanager
def parent_directory(
    root: Path, relative: str, validate: Callable[[Any], str] = design_path
) -> Iterator[tuple[int, str]]:
    parts = validate(relative).split("/")
    descriptors = []
    try:
        if not root.is_absolute() or root.resolve() != root:
            raise DevelopmentError("path_escapes_workspace")
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        descriptors.append(fd)
        for part in parts[:-1]:
            fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            descriptors.append(fd)
        yield fd, parts[-1]
    except OSError as exc:
        raise DevelopmentError("path_escapes_workspace") from exc
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


def ensure_folder(root: Path, relative: str) -> None:
    """Make the folders a NEW file goes in, one level at a time and never through a link."""
    if not root.is_absolute() or root.resolve() != root:
        raise DevelopmentError("path_escapes_workspace")
    descriptors = []
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        descriptors.append(fd)
        for part in design_path(relative).split("/")[:-1]:
            with suppress(FileExistsError):
                os.mkdir(part, 0o755, dir_fd=fd)
            fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            descriptors.append(fd)
    except OSError as exc:
        raise DevelopmentError("path_escapes_workspace") from exc
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


def absent(root: Path, relative: str) -> bool:
    """Whether nothing is at `relative` yet, its folder included."""
    try:
        with parent_directory(root, relative) as (directory, name):
            return read_at(directory, name) is None
    except DevelopmentError as exc:
        if isinstance(exc.__cause__, FileNotFoundError):
            return True  # a folder on the way is missing; a link or a file there still refuses
        raise


def lacks_project(root: Path, relative: str) -> bool:
    """Whether the folder of `relative` (it may not exist yet) holds no KiCad project file."""
    try:
        with parent_directory(root, relative) as (directory, _name):
            return not any(name.endswith(".kicad_pro") for name in os.listdir(directory))
    except DevelopmentError as exc:
        if isinstance(exc.__cause__, FileNotFoundError):
            return True
        raise


def create_project(root: Path, sheet: str) -> None:
    """The project file KiCad pairs with a new sheet; one that appeared meanwhile is kept."""
    with parent_directory(root, sheet) as (directory, name):
        project = name.removesuffix(".kicad_sch") + ".kicad_pro"
        content = json.dumps({"meta": {"filename": project, "version": 3}}, indent=2) + "\n"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with suppress(FileExistsError):
            with os.fdopen(os.open(project, flags, 0o600, dir_fd=directory), "wb") as handle:
                handle.write(content.encode())


def read_at(directory: int, name: str) -> bytes | None:
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise DevelopmentError("path_escapes_workspace")
        data = handle.read(MAX_SCHEMATIC_BYTES + 1)
    if len(data) > MAX_SCHEMATIC_BYTES:
        raise DevelopmentError("file_too_large")
    return data


def _read_design(root: Path, relative: str) -> bytes:
    with parent_directory(root, relative) as (directory, name):
        data = read_at(directory, name)
        if data is None:
            raise DevelopmentError("path_escapes_workspace")
        return data


def read_schematic(root: Path, relative: str) -> bytes:
    return _read_design(root, schematic_path(relative))


def read_board(root: Path, relative: str) -> bytes:
    data = read_board_if_any(root, relative)
    if data is None:
        raise DevelopmentError("no_board")
    return data


def read_board_if_any(root: Path, relative: str) -> bytes | None:
    """The board file, or None when its folder exists and the board does not yet."""
    with parent_directory(root, board_path(relative)) as (directory, name):
        return read_at(directory, name)


def read_project(root: Path, relative: str) -> bytes | None:
    """The `.kicad_pro` project file, or None when the project has none."""
    with parent_directory(root, relative, project_path) as (directory, name):
        return read_at(directory, name)


def read_design(root: Path, relative: str) -> bytes:
    """A sheet or a board, by its validated suffix."""
    return _read_design(root, design_path(relative))


def commit_plan(root: Path, plan: MutationPlan, *, editor_saved: bool = False) -> str:
    """Publish `plan.proposed`. `editor_saved` (ADR-040) means KiCad holds the
    sheet open and has just saved it: its lock is expected, and a re-save that
    only changed formatting (same tokens) still matches the plan. A new file's
    missing folders are made first."""
    if plan.original is None:
        ensure_folder(root, plan.path)
    with (
        _LOCK,
        parent_directory(root, plan.path) as (directory, name),
        _writer_lock(directory, name),
    ):
        temp = ".solus-" + secrets.token_hex(12) + ".tmp"
        published = False
        try:
            _check_editor_lock(directory, name, expected=editor_saved)
            current = read_at(directory, name)
            if plan.original is None and current is not None:
                raise DevelopmentError("already_exists")
            if not _matches(current, plan.original, editor_saved):
                raise DevelopmentError("stale_plan")
            mode = (
                0o600
                if current is None
                else stat.S_IMODE(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode)
            )
            fd = os.open(
                temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=directory
            )
            with os.fdopen(fd, "wb") as handle:
                handle.write(plan.proposed)
                handle.flush()
                os.fsync(handle.fileno())
            _verify_parent(root, plan.path, directory)
            _check_editor_lock(directory, name, expected=editor_saved)
            if read_at(directory, name) != current:
                raise DevelopmentError("stale_plan")
            published = True
            if plan.original is None:
                try:
                    os.link(
                        temp,
                        name,
                        src_dir_fd=directory,
                        dst_dir_fd=directory,
                        follow_symlinks=False,
                    )
                except FileExistsError as exc:
                    raise DevelopmentError("already_exists") from exc
            else:
                os.replace(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
            if read_at(directory, name) != plan.proposed:
                raise DevelopmentError("mutation_unverified")
            _verify_parent(root, plan.path, directory)
            return fingerprint(plan.proposed)
        except (OSError, DevelopmentError) as exc:
            raise _publication_error(exc, published) from exc
        finally:
            try:
                os.unlink(temp, dir_fd=directory)
            except FileNotFoundError:
                pass


def _publication_error(exc: OSError | DevelopmentError, published: bool) -> DevelopmentError:
    if published:
        return DevelopmentError("mutation_unverified")
    return exc if isinstance(exc, DevelopmentError) else DevelopmentError("guard_failed")


def _matches(current: bytes | None, original: bytes | None, editor_saved: bool) -> bool:
    if current == original:
        return True
    if not editor_saved or current is None or original is None:
        return False
    try:
        return [(t.kind, t.value) for t in tokenize(current)] == [
            (t.kind, t.value) for t in tokenize(original)
        ]
    except SExprSyntaxError:
        return False


def editor_lock_present(root: Path, relative: str) -> bool:
    """Whether KiCad holds `relative` open (its editor lock exists)."""
    with parent_directory(root, relative) as (directory, name):
        try:
            _check_editor_lock(directory, name)
        except DevelopmentError:
            return True
    return False


def _check_editor_lock(directory: int, name: str, *, expected: bool = False) -> None:
    if expected:
        return
    for lock_name in ("~" + name + ".lck", name + ".lck"):
        try:
            os.stat(lock_name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            continue
        # KiCad holds this sheet open; it would clobber (and never reload) our write.
        raise DevelopmentError("open_in_editor")


def _verify_parent(root: Path, relative: str, opened: int) -> None:
    with parent_directory(root, relative) as (current, _name):
        before, now = os.fstat(opened), os.fstat(current)
        if (before.st_dev, before.st_ino) != (now.st_dev, now.st_ino):
            raise DevelopmentError("path_escapes_workspace")


@contextmanager
def _writer_lock(directory: int, name: str) -> Iterator[None]:
    # A persistent inode coordinates separate companion processes. Never unlink
    # it: a waiter must not lock an old inode while a new writer locks another.
    try:
        import fcntl
    except ImportError as exc:
        raise DevelopmentError("guard_failed") from exc
    lock_name = ".solus-" + fingerprint(name.encode()).replace(":", "") + ".lock"
    fd = os.open(
        lock_name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory
    )
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise DevelopmentError("path_escapes_workspace")
        deadline = time.monotonic() + 2
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise DevelopmentError("stale_plan") from None
                time.sleep(0.01)
        yield
    finally:
        os.close(fd)
