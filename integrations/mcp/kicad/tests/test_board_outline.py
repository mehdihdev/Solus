"""set_board_outline: one Edge.Cuts rectangle plus M2 mounting holes, previewed and gated."""

from pathlib import Path
from typing import Any

import pytest

from board_support import EMPTY_BOARD, board_with, footprint, write_library  # isort: skip
from solus.development import board_common
from solus.development.board_model import footprints, outline_bounds
from solus.development.board_outline import set_board_outline
from solus.development.footprint_library import FootprintResolver
from solus.development.models import DevelopmentError, fingerprint

BOARD = "adapter.kicad_pcb"
HOLES = [
    {"x_mm": 2, "y_mm": 2},
    {"x_mm": 30, "y_mm": 2},
    {"x_mm": 2, "y_mm": 30},
    {"x_mm": 30, "y_mm": 30},
]


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    library = write_library(tmp_path / "lib")
    monkeypatch.setattr(board_common, "footprint_resolver", lambda: FootprintResolver(library))
    (tmp_path / "ws" / BOARD).write_bytes(EMPTY_BOARD)
    return tmp_path / "ws"


def args(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "board_path": BOARD,
        "expected_fingerprint": fingerprint(EMPTY_BOARD),
        "origin": {"x_mm": 100, "y_mm": 84},
        "width_mm": 32,
        "height_mm": 32,
        "mounting_holes": HOLES,
    }
    base.update(overrides)
    return base


def test_dry_run_previews_every_item_and_writes_nothing(workspace: Path) -> None:
    result = set_board_outline(**args(), dry_run=True)
    assert (workspace / BOARD).read_bytes() == EMPTY_BOARD
    assert result["dry_run"] is True and result["changed"] is True
    labels = [row["label"] for row in result["preview"]]
    assert labels[0] == "Board outline"
    assert [label for label in labels if label.startswith("Mounting hole")] == [
        f"Mounting hole H{i}" for i in range(1, 5)
    ]
    assert "Board" in labels and "File fingerprint" in labels
    assert result["preview"][0]["after"] == "32 x 32 mm at (100, 84)"


def test_commit_writes_the_outline_and_the_holes_at_absolute_positions(workspace: Path) -> None:
    result = set_board_outline(**args())
    data = (workspace / BOARD).read_bytes()
    assert fingerprint(data) == result["after_fingerprint"]
    assert outline_bounds(data) == (100.0, 84.0, 132.0, 116.0)
    holes = footprints(data)
    assert {k: (v.x_mm, v.y_mm) for k, v in holes.items()} == {
        "H1": (102.0, 86.0), "H2": (130.0, 86.0), "H3": (102.0, 114.0), "H4": (130.0, 114.0)
    }  # fmt: skip
    assert all(v.library_id == "MountingHole:MountingHole_2.2mm_M2" for v in holes.values())
    assert [c["kind"] for c in result["created"]] == ["outline"] + ["footprint"] * 4


def test_holes_are_marked_as_not_in_the_schematic(workspace: Path) -> None:
    """Mounting holes have no schematic symbol: without `board_only` KiCad's schematic parity
    reports each one as an extra footprint."""
    set_board_outline(**args())
    data = b" ".join((workspace / BOARD).read_bytes().split())
    assert data.count(b"board_only") == 4


def test_the_plan_is_deterministic(workspace: Path) -> None:
    first = set_board_outline(**args(), dry_run=True)
    again = set_board_outline(**args(), dry_run=True)
    assert first == again


def test_no_holes_is_a_plain_outline(workspace: Path) -> None:
    set_board_outline(**args(mounting_holes=[]))
    data = (workspace / BOARD).read_bytes()
    assert footprints(data) == {} and outline_bounds(data) is not None


def test_hole_numbering_skips_existing_references(workspace: Path) -> None:
    data = board_with(footprint("H1", "u-h1"), footprint("H3", "u-h3"))
    (workspace / BOARD).write_bytes(data)
    set_board_outline(**args(expected_fingerprint=fingerprint(data), mounting_holes=HOLES[:2]))
    assert set(footprints((workspace / BOARD).read_bytes())) == {"H1", "H3", "H2", "H4"}


def test_an_existing_outline_is_refused(workspace: Path) -> None:
    set_board_outline(**args())
    data = (workspace / BOARD).read_bytes()
    with pytest.raises(DevelopmentError) as raised:
        set_board_outline(**args(expected_fingerprint=fingerprint(data)))
    assert raised.value.reason == "already_exists"


def test_stale_fingerprint_is_refused_before_anything_is_planned(workspace: Path) -> None:
    with pytest.raises(DevelopmentError) as raised:
        set_board_outline(**args(expected_fingerprint="0" * 16 + (":" + "0" * 16) * 3))
    assert raised.value.reason == "stale_plan"


@pytest.mark.parametrize(
    "overrides",
    [
        {"width_mm": 0},
        {"width_mm": -5},
        {"width_mm": float("nan")},
        {"height_mm": 5000},
        {"width_mm": "32"},
        {"origin": {"x_mm": 1}},
        {"origin": {"x_mm": 1, "y_mm": 2, "z": 3}},
        {"origin": {"x_mm": -1, "y_mm": 2}},
        {"mounting_holes": [{"x_mm": 0.2, "y_mm": 5}]},
        {"mounting_holes": [{"x_mm": 5, "y_mm": 5}, {"x_mm": 5, "y_mm": 5}]},
        {"mounting_holes": [{"x_mm": 40, "y_mm": 5}]},
        {"mounting_holes": HOLES + [{"x_mm": 16, "y_mm": 16}]},
        {"mounting_holes": "none"},
        {"mounting_holes": [{"x_mm": True, "y_mm": 5}]},
        {"board_path": "../adapter.kicad_pcb"},
        {"board_path": "adapter.kicad_sch"},
    ],
)
def test_invalid_arguments_are_refused_and_write_nothing(
    workspace: Path, overrides: dict[str, Any]
) -> None:
    with pytest.raises(DevelopmentError):
        set_board_outline(**args(**overrides))
    assert (workspace / BOARD).read_bytes() == EMPTY_BOARD


def test_missing_footprint_library_refuses_without_writing(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable() -> FootprintResolver:
        raise DevelopmentError("library_unavailable")

    monkeypatch.setattr(board_common, "footprint_resolver", unavailable)
    with pytest.raises(DevelopmentError) as raised:
        set_board_outline(**args())
    assert raised.value.reason == "library_unavailable"
    assert (workspace / BOARD).read_bytes() == EMPTY_BOARD
