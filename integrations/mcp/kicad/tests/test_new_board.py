"""Starting a board: a project with a schematic and no board file gets KiCad 10's empty one."""

import json
from pathlib import Path
from typing import Any

import pytest

from board_support import write_library  # isort: skip
from test_board_sync import netlist  # isort: skip
from solus.development import board_common, board_sync
from solus.development.board_geometry import get_board_geometry
from solus.development.board_model import footprints
from solus.development.board_structural import require_current_format
from solus.development.board_sync import SchematicNetlist, sync_board_from_schematic
from solus.development.footprint_library import FootprintResolver
from solus.development.library import LibraryResolver, find_symbol
from solus.development.models import NO_BOARD_FINGERPRINT, DevelopmentError, fingerprint
from solus.refusals import REFUSAL_EXPLANATIONS

BOARD = "adapter.kicad_pcb"
SHEET = "adapter.kicad_sch"


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(ws))
    library = write_library(tmp_path / "lib")
    monkeypatch.setattr(board_common, "footprint_resolver", lambda: FootprintResolver(library))
    monkeypatch.setattr(board_sync, "read_schematic_netlist", lambda path: netlist())
    (ws / SHEET).write_bytes(b'(kicad_sch (uuid "s"))')
    return ws


def start(dry_run: bool = False, expected: str = NO_BOARD_FINGERPRINT) -> dict[str, Any]:
    return sync_board_from_schematic(BOARD, SHEET, expected, dry_run)


def test_a_missing_board_says_how_to_start_one(workspace: Path) -> None:
    with pytest.raises(DevelopmentError, match="no_board"):
        get_board_geometry(BOARD)
    explanation = REFUSAL_EXPLANATIONS["no_board"]
    assert "sync_board_from_schematic" in explanation and NO_BOARD_FINGERPRINT in explanation


def test_sync_starts_the_board_and_adds_every_footprint(workspace: Path) -> None:
    result = start()
    data = (workspace / BOARD).read_bytes()
    assert require_current_format(data)
    assert set(footprints(data)) == {"J1", "J2", "C1", "R1", "D1"}
    assert result["before_fingerprint"] is None
    assert result["after_fingerprint"] == fingerprint(data)
    assert result["preview"][0]["before"] is None
    assert any(row["label"] == "Create board" for row in result["preview"])


def test_a_dry_run_shows_the_new_board_and_writes_nothing(workspace: Path) -> None:
    result = start(dry_run=True)
    assert result["changed"] and any(r["label"] == "Create board" for r in result["preview"])
    assert not (workspace / BOARD).exists()


def test_a_sheet_with_nothing_to_place_still_starts_the_board(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = SchematicNetlist(components={}, pin_nets={})
    monkeypatch.setattr(board_sync, "read_schematic_netlist", lambda path: empty)
    start()
    assert footprints((workspace / BOARD).read_bytes()) == {}


def test_an_existing_board_is_never_replaced(workspace: Path) -> None:
    start()
    before = (workspace / BOARD).read_bytes()
    with pytest.raises(DevelopmentError, match="stale_plan"):
        start()
    assert (workspace / BOARD).read_bytes() == before


def test_any_other_fingerprint_does_not_start_a_board(workspace: Path) -> None:
    with pytest.raises(DevelopmentError, match="no_board"):
        start(expected=fingerprint(b"something else"))
    assert not (workspace / BOARD).exists()


def test_a_symlinked_board_is_refused_not_followed(workspace: Path, tmp_path: Path) -> None:
    (workspace / BOARD).symlink_to(tmp_path / "outside.kicad_pcb")
    with pytest.raises(DevelopmentError, match="path_escapes_workspace"):
        start()
    assert not (tmp_path / "outside.kicad_pcb").exists()


def _library(root: Path, library: str, *names: str) -> None:
    symbols = "\n".join(
        f'\t(symbol "{name}" (property "Reference" "U") (property "Value" "{name}")'
        f' (symbol "{name}_1_1" (pin passive line (at 0 0 0) (name "A") (number "1"))))'
        for name in names
    )
    (root / f"{library}.kicad_sym").write_text(
        f"(kicad_symbol_lib (version 20250114)\n{symbols}\n)"
    )


def test_a_symbol_in_no_such_library_is_not_called_unsupported(tmp_path: Path) -> None:
    _library(tmp_path, "Sensor_Pressure", "BMP280")
    with pytest.raises(DevelopmentError, match="library_unavailable"):
        LibraryResolver(tmp_path).resolve("Sensor_Pressure:BME280")


def test_the_libraries_that_do_hold_a_symbol_are_found(tmp_path: Path) -> None:
    _library(tmp_path, "Sensor_Pressure", "BMP280", "BME280X")
    _library(tmp_path, "Sensor", "BME280")
    assert find_symbol(tmp_path, "Sensor_Pressure:BME280") == ["Sensor:BME280"]
    assert find_symbol(tmp_path, "Nowhere:bme280") == ["Sensor:BME280"]
    assert find_symbol(tmp_path, "Sensor:Unknown") == []


@pytest.mark.parametrize("identity", ["../Sensor:BME280", "Sensor:../x", 'Sensor:B"', "Sensor", 7])
def test_a_malformed_identity_is_not_searched_for(tmp_path: Path, identity: object) -> None:
    _library(tmp_path, "Sensor", "BME280")
    assert find_symbol(tmp_path, identity) == []


def test_a_wrong_library_answers_with_the_right_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from solus.development import schematic

    _library(tmp_path, "Sensor", "BME280")
    monkeypatch.setattr(schematic, "installed_library_root", lambda: tmp_path)
    answer = schematic.get_symbol_definition("Sensor_Pressure:BME280")
    assert answer == {
        "library_id": "Sensor_Pressure:BME280",
        "found": False,
        "installed_as": ["Sensor:BME280"],
    }
    with pytest.raises(DevelopmentError, match="library_unavailable"):
        schematic.get_symbol_definition("Sensor:Nothing")


@pytest.mark.parametrize("name", ["R1", "#PWR01", "#FLG01"])
def test_a_power_symbol_may_carry_kicads_own_reference(name: str) -> None:
    from solus.development.common import reference

    assert reference(name) == name


@pytest.mark.parametrize("name", ["#", "##A1", "R#1", "#1", "R1)", ""])
def test_no_other_mark_is_a_reference(name: str) -> None:
    from solus.development.common import reference

    with pytest.raises(DevelopmentError, match="unsupported_value"):
        reference(name)


# ── a new sheet in a new folder ─────────────────────────────────────────────────────────────


def _sheet(path: str, **changes: Any) -> dict[str, Any]:
    from solus.development.schematic import create_schematic

    return create_schematic(path, "New", True, **changes)


def test_a_new_sheet_makes_its_folder_and_its_preview_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Live 2026-12-23: "in a new folder" was refused, and SOL hand-wrote the files instead.
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(tmp_path))
    assert _sheet("a/b/new.kicad_sch", dry_run=True)["dry_run"] is True
    assert list(tmp_path.iterdir()) == []
    assert _sheet("a/b/new.kicad_sch")["changed"] is True
    assert (tmp_path / "a/b/new.kicad_sch").is_file()
    # Without the project file, SOL could not find the design again to show its simulation.
    assert json.loads((tmp_path / "a/b/new.kicad_pro").read_text())["meta"]["version"] == 3
    assert _sheet("a/b/second.kicad_sch")["changed"] is True
    assert [p.name for p in (tmp_path / "a/b").glob("*.kicad_pro")] == ["new.kicad_pro"]
    with pytest.raises(DevelopmentError, match="already_exists"):
        _sheet("a/b/new.kicad_sch")


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_new_sheet_never_goes_through_a_link_or_out_of_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dry_run: bool
) -> None:
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "link").symlink_to(outside)
    (root / "file").write_text("x")
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(root))
    for path in ("link/new.kicad_sch", "link/deep/new.kicad_sch", "../new.kicad_sch",
                 "file/new.kicad_sch"):  # fmt: skip
        with pytest.raises(DevelopmentError):
            _sheet(path, dry_run=dry_run)
    assert list(outside.iterdir()) == []
