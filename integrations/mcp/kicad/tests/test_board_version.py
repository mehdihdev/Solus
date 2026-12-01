"""Boards older than KiCad 10's format (net table by code) are refused, never misread."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from board_support import board_with, footprint  # isort: skip
from solus.development import board_common
from solus.development.board_geometry import get_board_geometry
from solus.development.board_model import footprints
from solus.development.board_outline import set_board_outline
from solus.development.board_place import place_footprints
from solus.development.board_structural import MIN_BOARD_VERSION, require_current_format
from solus.development.board_sync import sync_board_from_schematic
from solus.development.board_tracks import add_tracks
from solus.development.board_zone import add_zone
from solus.development.footprint_library import FootprintResolver
from solus.development.models import DevelopmentError, fingerprint
from solus.refusals import REFUSAL_EXPLANATIONS

BOARD = "old.kicad_pcb"
PLACEMENT = {"reference": "R1", "x_mm": 5, "y_mm": 5, "rotation_deg": 0, "side": "front"}
OLD = (
    b'(kicad_pcb (version 20240108) (generator "pcbnew")\n'
    b'\t(net 0 "") (net 1 "GND")\n'
    b'\t(footprint "R:R" (layer "F.Cu") (uuid "u1") (at 10 10)\n'
    b'\t\t(property "Reference" "R1" (at 0 0 0) (layer "F.SilkS") (uuid "u1-r"))\n'
    b'\t\t(pad "1" smd rect (at -1 0) (size 1 1) (layers "F.Cu") (net 1 "GND") (uuid "u1-p1"))\n'
    b'\t\t(pad "2" smd rect (at 1 0) (size 1 1) (layers "F.Cu") (net 1 "GND") (uuid "u1-p2"))\n'
    b"\t)\n)\n"
)
FRAGMENTS = {
    "no version": OLD.replace(b"(version 20240108) ", b""),
    "text version": OLD.replace(b"20240108", b"abc"),
    "just before": OLD.replace(b"20240108", str(MIN_BOARD_VERSION - 1).encode()),
}


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(tmp_path))
    (tmp_path / BOARD).write_bytes(OLD)
    (tmp_path / "s.kicad_sch").write_bytes(b'(kicad_sch (uuid "s"))')
    return tmp_path


def refused(reason: str = "unsupported_board_version") -> Any:
    return pytest.raises(DevelopmentError, match=reason)


def test_the_threshold_is_the_format_kicad_10_0_1_writes() -> None:
    assert MIN_BOARD_VERSION == 20260206


def test_the_reason_has_a_fixed_explanation() -> None:
    assert "KiCad 10" in REFUSAL_EXPLANATIONS["unsupported_board_version"]


def test_geometry_refuses_an_old_board_instead_of_reading_net_one_as_a_name(ws: Path) -> None:
    with refused():
        get_board_geometry(BOARD)


@pytest.mark.parametrize("name", sorted(FRAGMENTS))
def test_missing_unparseable_or_older_versions_are_refused(name: str) -> None:
    with refused():
        require_current_format(FRAGMENTS[name])


def test_the_current_format_is_accepted() -> None:
    assert require_current_format(board_with(footprint("R1", "u1")))


def test_a_legacy_net_node_with_a_code_is_never_read_as_a_name() -> None:
    legacy = board_with(footprint("R1", "u1")).replace(b'(net "N1")', b'(net 1 "N1")')
    with refused():
        footprints(legacy)


def test_every_write_refuses_an_old_board_and_changes_nothing(
    ws: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fp = fingerprint(OLD)
    calls: list[Callable[[], Any]] = [
        lambda: set_board_outline(BOARD, fp, {"x_mm": 1, "y_mm": 1}, 10, 10, []),
        lambda: place_footprints(BOARD, fp, [PLACEMENT]),
        lambda: add_tracks(
            BOARD, fp,
            [{"start": {"reference": "R1", "pad": "1"}, "end": {"reference": "R1", "pad": "2"},
              "waypoints": []}],
        ),
        lambda: add_zone(BOARD, fp, "GND", "F.Cu"),
        lambda: sync_board_from_schematic(BOARD, "s.kicad_sch", fp),
    ]  # fmt: skip
    for call in calls:
        with refused():
            call()
    assert (ws / BOARD).read_bytes() == OLD


def test_a_stale_fingerprint_is_still_reported_as_stale(ws: Path) -> None:
    with refused("stale_plan"):
        add_zone(BOARD, "0" * 16 + (":" + "0" * 16) * 3, "GND", "F.Cu")


def test_the_library_seam_is_not_consulted_for_an_old_board(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never() -> FootprintResolver:
        raise AssertionError("library touched")

    monkeypatch.setattr(board_common, "footprint_resolver", never)
    with refused():
        set_board_outline(BOARD, fingerprint(OLD), {"x_mm": 1, "y_mm": 1}, 10, 10,
                          [{"x_mm": 3, "y_mm": 3}])  # fmt: skip
