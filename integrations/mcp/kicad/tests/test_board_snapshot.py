"""Private, no-follow project snapshots and the pinned-CLI runner the board checks share."""

import os
import stat
import subprocess
import tempfile
from pathlib import Path

import pytest

from board_support import EMPTY_BOARD  # isort: skip
from solus.cli_detect import detect_kicad_cli
from solus.development import board_snapshot
from solus.development.board_snapshot import private_directory, project_files, run_cli, usable_cli
from solus.development.models import DevelopmentError

SHEET = b'(kicad_sch (uuid "root") (sheet (property "Sheetfile" "child.kicad_sch")))'
CHILD = b'(kicad_sch (uuid "child"))'


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    ws = tmp_path / "ws"
    (ws / "proj").mkdir(parents=True)
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(ws))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.delenv("KICAD_CLI_PATH", raising=False)
    detect_kicad_cli.cache_clear()
    (ws / "proj" / "b.kicad_pcb").write_bytes(EMPTY_BOARD)
    return ws


def test_project_files_collect_the_board_project_and_schematic_closure(workspace: Path) -> None:
    (workspace / "proj" / "b.kicad_pro").write_bytes(b"{}")
    (workspace / "proj" / "b.kicad_sch").write_bytes(SHEET)
    (workspace / "proj" / "child.kicad_sch").write_bytes(CHILD)
    files = project_files("proj/b.kicad_pcb", schematic=True)
    assert files == {
        "proj/b.kicad_pcb": EMPTY_BOARD,
        "proj/b.kicad_pro": b"{}",
        "proj/b.kicad_sch": SHEET,
        "proj/child.kicad_sch": CHILD,
    }
    assert set(project_files("proj/b.kicad_pcb", schematic=False)) == {
        "proj/b.kicad_pcb",
        "proj/b.kicad_pro",
    }


def test_a_board_alone_is_enough(workspace: Path) -> None:
    assert project_files("proj/b.kicad_pcb", schematic=True) == {"proj/b.kicad_pcb": EMPTY_BOARD}


def test_symlinked_or_escaping_inputs_are_refused(workspace: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.kicad_sch"
    outside.write_bytes(SHEET)
    (workspace / "proj" / "b.kicad_sch").symlink_to(outside)
    with pytest.raises(DevelopmentError):
        project_files("proj/b.kicad_pcb", schematic=True)
    (workspace / "proj" / "b.kicad_sch").unlink()
    (workspace / "proj" / "b.kicad_sch").write_bytes(
        b'(kicad_sch (uuid "r") (sheet (property "Sheetfile" "../../x.kicad_sch")))'
    )
    with pytest.raises(DevelopmentError):
        project_files("proj/b.kicad_pcb", schematic=True)


def test_missing_or_non_board_paths_are_refused(workspace: Path) -> None:
    with pytest.raises(DevelopmentError):
        project_files("proj/none.kicad_pcb", schematic=False)
    with pytest.raises(DevelopmentError):
        project_files("proj/b.kicad_sch", schematic=False)


def test_the_private_directory_is_outside_the_workspace_and_removed(workspace: Path) -> None:
    with private_directory() as directory:
        assert not directory.is_relative_to(workspace)
        assert stat.S_IMODE(os.stat(directory).st_mode) == 0o700
        kept = directory
    assert not kept.exists()


def test_a_private_directory_inside_the_workspace_is_refused(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(workspace))
    with pytest.raises(DevelopmentError), private_directory():
        pass


def test_usable_cli_needs_a_native_binary(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert usable_cli() is None
    adapter = workspace.parent / "adapter"
    adapter.write_text("#!/bin/sh\n")
    monkeypatch.setattr(board_snapshot, "detect_kicad_cli", lambda: str(adapter))
    monkeypatch.setattr(board_snapshot, "_is_flatpak_adapter", lambda cli: True)
    assert usable_cli() is None
    monkeypatch.setattr(board_snapshot, "_is_flatpak_adapter", lambda cli: False)
    assert usable_cli() == str(adapter)


def test_run_cli_uses_an_argument_list_without_a_shell_and_reports_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    def fake_run(argv: list[str], **kwargs: object) -> object:
        seen.update(argv=argv, **kwargs)
        return type("Done", (), {"returncode": 0})()

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert run_cli("/pinned/kicad-cli", ["pcb", "drc", "x; rm -rf /"], 5) is True
    assert seen["argv"] == ["/pinned/kicad-cli", "pcb", "drc", "x; rm -rf /"]
    assert seen.get("shell") in (None, False) and seen["timeout"] == 5
    assert seen["stdin"] == subprocess.DEVNULL

    def boom(*args: object, **kwargs: object) -> object:
        raise subprocess.TimeoutExpired("x", 1)

    monkeypatch.setattr(subprocess, "run", boom)
    assert run_cli("/pinned/kicad-cli", ["pcb"], 1) is False
