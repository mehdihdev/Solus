"""ADR-040 amendment 2: the live handshake also covers a board open in the PCB Editor."""

from pathlib import Path
from typing import Any

import pytest

from board_support import EMPTY_BOARD  # isort: skip
from solus.development import live_kicad
from solus.development.board_structural import insert_board_nodes
from solus.development.common import finish
from solus.development.live_kicad import LiveEditError, OsascriptEditor
from solus.development.models import DevelopmentError, fingerprint
from solus.development.plan import MutationPlan

from test_live_kicad import FakeEditor, Runner  # isort: skip

BOARD = "live.kicad_pcb"
LINE = b'(gr_line (start 0 0) (end 1 0) (layer "Edge.Cuts") (uuid "e1"))'


@pytest.fixture
def board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(live_kicad, "live_editor", lambda: None)
    monkeypatch.setattr(live_kicad, "live_board_editor", lambda: None)
    monkeypatch.setattr(live_kicad, "_LIVE_PREVIEWS", {})
    (tmp_path / BOARD).write_bytes(EMPTY_BOARD)
    (tmp_path / f"~{BOARD}.lck").write_text("user@host")
    proposed = insert_board_nodes(EMPTY_BOARD, [LINE])
    plan = MutationPlan.build(BOARD, EMPTY_BOARD, proposed, {"operation": "t"}, [])
    return {"path": tmp_path / BOARD, "plan": plan}


def test_open_board_is_saved_written_reverted_and_resaved(
    board: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    path: Path = board["path"]
    editor = FakeEditor(path)
    monkeypatch.setattr(live_kicad, "live_board_editor", lambda: editor)
    plan: MutationPlan = board["plan"]

    finish(plan, True, [])
    result = finish(plan, False, [])

    assert [c[0] for c in editor.calls] == ["available", "available", "save", "revert", "save"]
    assert all(c[1] == "live" for c in editor.calls)
    assert result["kicad_reload"] == "reloaded"
    assert result["board_path"] == BOARD and "schematic_path" not in result
    assert fingerprint(path.read_bytes()) == result["after_fingerprint"]


def test_board_dry_run_discloses_the_pcb_editor_handshake(
    board: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    path: Path = board["path"]
    monkeypatch.setattr(live_kicad, "live_board_editor", lambda: FakeEditor(path))
    result = finish(board["plan"], True, [])
    row = result["preview"][-1]
    assert row["label"] == live_kicad.APPROVAL_REQUIRED_LABEL
    assert "PCB Editor" in row["after"]
    assert path.read_bytes() == EMPTY_BOARD


def test_board_live_write_needs_a_preview_that_showed_the_handshake(
    board: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    path: Path = board["path"]
    monkeypatch.setattr(live_kicad, "live_board_editor", lambda: FakeEditor(path))
    with pytest.raises(DevelopmentError) as raised:
        finish(board["plan"], False, [])
    assert raised.value.reason == "live_preview_required"
    assert path.read_bytes() == EMPTY_BOARD


def test_open_board_without_a_reachable_driver_is_refused(board: dict[str, Any]) -> None:
    with pytest.raises(DevelopmentError) as raised:
        finish(board["plan"], True, [])
    assert raised.value.reason == "open_in_editor"


def test_a_board_never_uses_the_schematic_driver(
    board: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    path: Path = board["path"]
    monkeypatch.setattr(live_kicad, "live_editor", lambda: FakeEditor(path))
    with pytest.raises(DevelopmentError) as raised:
        finish(board["plan"], True, [])
    assert raised.value.reason == "open_in_editor"


def test_closed_board_is_written_directly(board: dict[str, Any], tmp_path: Path) -> None:
    (tmp_path / f"~{BOARD}.lck").unlink()
    result = finish(board["plan"], False, [])
    assert "kicad_reload" not in result
    assert board["path"].read_bytes() == board["plan"].proposed


def test_board_driver_passes_the_fixed_kind_as_a_fourth_argv_value() -> None:
    runner = Runner()
    hostile = 'x" & (do shell script "id") & "'
    OsascriptEditor(runner, kind="board").save(hostile, "/w/" + hostile)
    (argv,) = runner.argv
    assert argv[2] == live_kicad.SCRIPT and hostile not in argv[2]
    assert argv[3:] == ["save", hostile, "/w/" + hostile, "board"]


def test_schematic_driver_argv_is_unchanged() -> None:
    runner = Runner()
    OsascriptEditor(runner).revert("live", "/w/live.kicad_sch")
    assert runner.argv[0][3:] == ["revert", "live", "/w/live.kicad_sch"]


def test_unknown_editor_kind_is_refused() -> None:
    with pytest.raises(ValueError):
        OsascriptEditor(Runner(), kind='board" & (do shell script "id")')


def test_script_knows_the_pcb_editor_and_stays_a_fixed_vocabulary() -> None:
    script = live_kicad.SCRIPT
    assert '"PCB Editor"' in script and '{"kicad", "pcbnew"}' in script
    assert '{"kicad", "eeschema"}' in script
    assert "keystroke" not in script and "do shell script" not in script


def test_board_factory_is_off_outside_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.platform", "linux")
    assert live_kicad.default_live_board_editor() is None
    monkeypatch.setattr("sys.platform", "darwin")
    assert isinstance(live_kicad.default_live_board_editor(), OsascriptEditor)


def test_board_driver_failure_names_only_a_known_reason() -> None:
    editor = OsascriptEditor(
        Runner(returncode=1, stdout="x execution error: ambiguous (-2700)"), kind="board"
    )
    with pytest.raises(LiveEditError) as raised:
        editor.save("live", "/w/live.kicad_pcb")
    assert raised.value.reason == "ambiguous"
