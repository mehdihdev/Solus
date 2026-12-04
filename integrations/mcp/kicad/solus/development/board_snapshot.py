"""Private, no-follow copies of a board project, and the pinned-CLI runner the board checks use.

kicad-cli reads a copy of the design in a 0700 directory outside the workspace, so a check or a
zone fill can never write the customer's files and workspace-confined capabilities cannot reach
the copy. Every read walks the workspace from its root without following links.
"""

import posixpath
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from solus.cli_detect import detect_kicad_cli
from solus.development.commit import (
    parent_directory,
    read_at,
    read_board,
    read_project,
    read_schematic,
)
from solus.development.common import workspace
from solus.development.models import DevelopmentError, board_path
from solus.netlist_export import _child_sheets
from solus.spice_export import _is_flatpak_adapter

MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024
MAX_SHEETS = 64


def usable_cli() -> str | None:
    """The pinned native kicad-cli; the Flatpak adapter holds no `pcb` operations."""
    cli = detect_kicad_cli()
    return None if cli is None or _is_flatpak_adapter(cli) else cli


@contextmanager
def private_directory() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix=".solus-board-") as private:
        directory = Path(private)
        if directory.resolve().is_relative_to(workspace().resolve()):
            raise DevelopmentError("path_escapes_workspace")
        yield directory


def run_cli(cli: str, argv: list[str], timeout: float) -> bool:
    """The pinned binary with a fixed argument list: no shell, no stdio, bounded time."""
    try:
        done = subprocess.run(  # noqa: S603 — pinned binary, fixed operation, no shell
            [cli, *argv],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def project_files(board_relative: str, *, schematic: bool) -> dict[str, bytes]:
    """The board, its project file and (optionally) its schematic closure, by relative path."""
    board = board_path(board_relative)
    root = workspace().resolve()
    files: dict[str, bytes] = {board: read_board(root, board)}
    stem = board.removesuffix(".kicad_pcb")
    project = read_project(root, stem + ".kicad_pro")
    if project is not None:
        files[stem + ".kicad_pro"] = project
    root_sheet = stem + ".kicad_sch"
    if schematic and _exists(root, root_sheet):
        _collect_sheets(root, root_sheet, files)
    if sum(map(len, files.values())) > MAX_SNAPSHOT_BYTES:
        raise DevelopmentError("file_too_large")
    return files


def _exists(root: Path, relative: str) -> bool:
    with parent_directory(root, relative) as (directory, name):
        return read_at(directory, name) is not None


def _collect_sheets(root: Path, sheet: str, files: dict[str, bytes]) -> None:
    stack = [sheet]
    seen: set[str] = set()
    while stack:
        current = posixpath.normpath(stack.pop())
        if current in seen:
            continue
        if len(seen) >= MAX_SHEETS:
            raise DevelopmentError("file_too_large")
        seen.add(current)
        raw = read_schematic(root, current)
        files[current] = raw
        stack.extend(_child_sheets(raw, current))


def write_snapshot(directory: Path, files: dict[str, bytes]) -> None:
    for relative, data in files.items():
        destination = directory / relative
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with destination.open("xb") as handle:
            handle.write(data)
