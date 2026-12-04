"""get_board_geometry: a bounded, read-only view with pad centres in absolute board mm."""

from pathlib import Path
from typing import Any

import pytest

from board_support import FIXTURES, board_with, footprint  # isort: skip
from solus.development.board_geometry import MAX_PADS, get_board_geometry
from solus.development.models import DevelopmentError, fingerprint

BOARD = "b.kicad_pcb"
OUTLINE = (
    "\t(gr_rect (start 100 84) (end 132 116) (stroke (width 0.05) (type solid)) (fill no)"
    ' (layer "Edge.Cuts") (uuid "edge"))\n'
)
TRACK = (
    '\t(segment (start 1 2) (end 3 2) (width 0.25) (layer "F.Cu") (net "GND") (uuid "t1"))\n'
    '\t(via (at 3 2) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND") (uuid "v1"))\n'
    '\t(zone (net "GND") (layer "B.Cu") (uuid "z1") (polygon (pts (xy 0 0) (xy 1 0) (xy 1 1))))\n'
    '\t(zone (net "3V3") (layer "F.Cu") (uuid "z2") (polygon (pts (xy 0 0) (xy 1 0) (xy 1 1)))'
    ' (filled_polygon (layer "F.Cu") (pts (xy 0 0) (xy 1 0) (xy 1 1))))\n'
)


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(tmp_path))
    return tmp_path


def put(ws: Path, data: bytes) -> bytes:
    (ws / BOARD).write_bytes(data)
    return data


def test_everything_is_reported_with_the_current_fingerprint(ws: Path) -> None:
    data = put(
        ws,
        board_with(
            OUTLINE, footprint("R1", "u1", at="10 10"), footprint("C1", "u2", layer="B.Cu"), TRACK
        ),
    )
    result = get_board_geometry(BOARD)
    assert result["fingerprint"] == fingerprint(data) and result["board_path"] == BOARD
    assert result["outline"] == {
        "origin": {"x_mm": 100.0, "y_mm": 84.0}, "width_mm": 32.0, "height_mm": 32.0
    }  # fmt: skip
    r1, c1 = result["footprints"]
    assert (r1["reference"], r1["side"], r1["library_id"]) == (
        "R1", "front", "Resistor_SMD:R_0603_1608Metric"
    )  # fmt: skip
    assert r1["at"] == {"x_mm": 10.0, "y_mm": 10.0, "rotation_deg": 0.0} and c1["side"] == "back"
    assert r1["pads"][0] == {
        "number": "1", "net": "N1", "layers": ["F.Cu"], "x_mm": 9.175, "y_mm": 10.0,
        "size_mm": {"width": 0.8, "height": 0.95},
    }  # fmt: skip
    assert c1["pads"][0]["layers"] == ["B.Cu"]
    assert result["tracks"] == [
        {"start": {"x_mm": 1.0, "y_mm": 2.0}, "end": {"x_mm": 3.0, "y_mm": 2.0},
         "layer": "F.Cu", "width_mm": 0.25, "net": "GND"}
    ]  # fmt: skip
    assert result["vias"] == [
        {"at": {"x_mm": 3.0, "y_mm": 2.0}, "size_mm": 0.6, "drill_mm": 0.3,
         "layers": ["F.Cu", "B.Cu"], "net": "GND"}
    ]  # fmt: skip
    assert result["zones"] == [
        {"net": "GND", "layer": "B.Cu", "filled": False},
        {"net": "3V3", "layer": "F.Cu", "filled": True},
    ]
    assert result["truncated"] is False


def test_a_board_without_an_outline_reports_null(ws: Path) -> None:
    put(ws, board_with(footprint("R1", "u1")))
    assert get_board_geometry(BOARD)["outline"] is None


def test_unconnected_pads_have_a_null_net(ws: Path) -> None:
    put(ws, board_with(footprint("R1", "u1", nets=("A", None))))
    assert [p["net"] for p in get_board_geometry(BOARD)["footprints"][0]["pads"]] == ["A", None]


def test_reference_filters_to_one_footprint(ws: Path) -> None:
    put(ws, board_with(footprint("R1", "u1"), footprint("R2", "u2", at="20 20")))
    result = get_board_geometry(BOARD, "R2")
    assert [f["reference"] for f in result["footprints"]] == ["R2"]
    with pytest.raises(DevelopmentError) as raised:
        get_board_geometry(BOARD, "Q9")
    assert raised.value.reason == "reference_not_found"
    with pytest.raises(DevelopmentError):
        get_board_geometry(BOARD, "bad ref")


def test_output_is_bounded_and_flags_truncation(ws: Path) -> None:
    parts = [footprint(f"R{n}", f"u{n}", at=f"{n} 5") for n in range(1, 200)]
    parts += [
        f'\t(segment (start 1 2) (end 3 2) (width 0.2) (layer "F.Cu") (net "A") (uuid "s{n}"))\n'
        for n in range(400)
    ]
    put(ws, board_with(*parts))
    result = get_board_geometry(BOARD)
    assert sum(len(f["pads"]) for f in result["footprints"]) <= MAX_PADS
    assert len(result["footprints"]) == MAX_PADS // 2
    assert len(result["tracks"]) == 300
    assert result["truncated"] is True and set(result["truncated_lists"]) == {
        "footprints",
        "tracks",
    }


def test_never_writes_and_is_confined(ws: Path) -> None:
    data = put(ws, board_with(footprint("R1", "u1")))
    get_board_geometry(BOARD)
    assert (ws / BOARD).read_bytes() == data
    assert sorted(p.name for p in ws.iterdir()) == [BOARD]
    for bad in ("../b.kicad_pcb", "b.kicad_sch", "missing.kicad_pcb", 3):
        with pytest.raises(DevelopmentError):
            get_board_geometry(bad)  # type: ignore[arg-type]


def test_a_symlinked_board_is_refused(ws: Path, tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside.kicad_pcb"
    outside.write_bytes(board_with(footprint("R1", "u1")))
    (ws / BOARD).symlink_to(outside)
    with pytest.raises(DevelopmentError):
        get_board_geometry(BOARD)


# Pad centres KiCad itself reports (pcbnew `Pad.GetPosition`) for the J1 fixtures.
KICAD_PADS = {
    "syn_front": {"1": (121.25, 89.85), "22": (110.75, 89.85)},
    "syn_front_r90": {"1": (114.15, 93.25), "22": (114.15, 82.75)},
    "syn_back_r90": {"1": (117.85, 93.25), "22": (117.85, 82.75)},
    "syn_back_r270": {"1": (114.15, 82.75), "22": (114.15, 93.25)},
}


@pytest.mark.parametrize("name", sorted(KICAD_PADS))
def test_pad_centres_match_kicad_for_rotated_and_flipped_footprints(ws: Path, name: str) -> None:
    put(ws, (FIXTURES / f"{name}.kicad_pcb").read_bytes())
    pads: dict[str, Any] = {
        p["number"]: p for p in get_board_geometry(BOARD, "J1")["footprints"][0]["pads"]
    }
    for number, (x, y) in KICAD_PADS[name].items():
        assert (pads[number]["x_mm"], pads[number]["y_mm"]) == pytest.approx((x, y), abs=1e-4)
    assert get_board_geometry(BOARD, "J1")["footprints"][0]["side"] == (
        "back" if "back" in name else "front"
    )
