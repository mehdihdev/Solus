"""sync_board_from_schematic: add-only footprints with pad nets, staged below the board."""

from pathlib import Path
from typing import Any

import pytest

from board_support import board_with, footprint, write_library  # isort: skip
from test_overlay_support import FORK  # noqa: F401  # isort: skip
from solus.development import board_common, board_sync
from solus.development.board_model import footprints, outline_bounds
from solus.development.board_sync import (
    Component,
    SchematicNetlist,
    parse_kicadxml,
    sync_board_from_schematic,
)
from solus.development.footprint_library import FootprintResolver
from solus.development.models import DevelopmentError, fingerprint

BOARD = "adapter.kicad_pcb"
SHEET = "adapter.kicad_sch"
HIROSE = "Connector_FFC-FPC:Hirose_FH12-22S-0.5SH_1x22-1MP_P0.50mm_Horizontal"
TE = "Connector_FFC-FPC:TE_1-84953-5_1x15-1MP_P1.0mm_Horizontal"
OUTLINE = (
    b"\t(gr_rect (start 100 84) (end 132 116) (stroke (width 0.05) (type solid)) (fill no)"
    b' (layer "Edge.Cuts") (uuid "edge"))\n'
)


def netlist() -> SchematicNetlist:
    return SchematicNetlist(
        components={
            "J1": Component(HIROSE, "FH12-22S"),
            "J2": Component(TE, "1-84953-5"),
            "C1": Component("Capacitor_SMD:C_0603_1608Metric", "100nF"),
            "R1": Component("Resistor_SMD:R_0603_1608Metric", "330"),
            "D1": Component("LED_SMD:LED_0603_1608Metric", "LED"),
        },
        pin_nets={
            ("J1", "1"): "GND", ("J1", "2"): "CSI_D0_N", ("J1", "MP"): "GND",
            ("J2", "1"): "GND", ("J2", "2"): "CSI_D0_N",
            ("C1", "1"): "3V3", ("C1", "2"): "GND",
            ("R1", "1"): "3V3", ("R1", "2"): "LED_K",
            ("D1", "1"): "LED_K", ("D1", "2"): "GND",
        },
    )  # fmt: skip


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(ws))
    library = write_library(tmp_path / "lib")
    monkeypatch.setattr(board_common, "footprint_resolver", lambda: FootprintResolver(library))
    monkeypatch.setattr(board_sync, "read_schematic_netlist", lambda path: netlist())
    (ws / BOARD).write_bytes(board_with(OUTLINE.decode()))
    (ws / SHEET).write_bytes(b'(kicad_sch (uuid "s"))')
    return ws


def call(workspace: Path, dry_run: bool = False) -> dict[str, Any]:
    data = (workspace / BOARD).read_bytes()
    return sync_board_from_schematic(
        board_path=BOARD,
        schematic_path=SHEET,
        expected_fingerprint=fingerprint(data),
        dry_run=dry_run,
    )


def test_adds_every_footprint_with_pad_nets_and_values(workspace: Path) -> None:
    result = call(workspace)
    placed = footprints((workspace / BOARD).read_bytes())
    assert set(placed) == {"J1", "J2", "C1", "R1", "D1"}
    assert placed["J1"].library_id == HIROSE and placed["J1"].value == "FH12-22S"
    nets = {p.number: p.net for p in placed["J1"].pads}
    assert nets["1"] == "GND" and nets["2"] == "CSI_D0_N" and nets["3"] is None
    assert [p.net for p in placed["J1"].pads if p.number == "MP"] == ["GND", "GND"]
    assert {c["reference"] for c in result["created"]} == set(placed)
    assert result["remaining"] == 0 and result["skipped"] == []


def test_footprints_are_staged_in_a_row_below_the_board_without_overlap(workspace: Path) -> None:
    call(workspace)
    data = (workspace / BOARD).read_bytes()
    placed = footprints(data)
    bounds = outline_bounds(data)
    assert bounds is not None
    assert all(view.y_mm > bounds[3] for view in placed.values())
    assert all(view.side == "front" and view.rotation_deg == 0 for view in placed.values())
    spans = sorted(
        (min(p.x_mm for p in v.pads) - 0.5, max(p.x_mm for p in v.pads) + 0.5)
        for v in placed.values()
    )
    assert all(a_end <= b_start for (_, a_end), (b_start, _) in zip(spans, spans[1:], strict=False))


def test_add_only_existing_footprints_are_never_touched(workspace: Path) -> None:
    existing = board_with(OUTLINE.decode(), footprint("R1", "u-r1", at="110 100", nets=("X", "Y")))
    (workspace / BOARD).write_bytes(existing)
    result = call(workspace)
    data = (workspace / BOARD).read_bytes()
    assert existing[existing.index(b'\t(footprint "Resistor') : existing.rindex(b")\n")] in data
    assert footprints(data)["R1"].x_mm == 110.0
    assert "R1" not in {c["reference"] for c in result["created"]}


def test_dry_run_lists_every_footprint_and_writes_nothing(workspace: Path) -> None:
    before = (workspace / BOARD).read_bytes()
    result = call(workspace, dry_run=True)
    assert (workspace / BOARD).read_bytes() == before
    labels = [row["label"] for row in result["preview"]]
    assert [label for label in labels if label.startswith("Add footprint")] == [
        f"Add footprint {ref}" for ref in ("C1", "D1", "J1", "J2", "R1")
    ]
    assert "Board" in labels
    assert "2 of 3 pads connected" not in str(result["preview"])
    j1 = next(row for row in result["preview"] if row["label"] == "Add footprint J1")
    assert HIROSE in j1["after"] and "pads connected" in j1["after"]


def test_the_plan_is_deterministic(workspace: Path) -> None:
    assert call(workspace, dry_run=True) == call(workspace, dry_run=True)


def test_components_without_a_footprint_or_in_no_library_are_skipped_and_reported(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = netlist()
    components = {
        **base.components,
        "R9": Component("", "1k"),
        "R8": Component("Resistor_SMD:Nope", "1k"),
        "#PWR01": Component("", "GND"),
    }
    monkeypatch.setattr(
        board_sync,
        "read_schematic_netlist",
        lambda path: SchematicNetlist(components, base.pin_nets),
    )
    result = call(workspace)
    assert {s["reference"]: s["reason"] for s in result["skipped"]} == {
        "R9": "no footprint assigned",
        "R8": "footprint not found in the installed libraries",
    }
    assert "R8" not in footprints((workspace / BOARD).read_bytes())


def test_footprints_with_content_this_tool_cannot_place_are_skipped_and_reported(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    library = tmp_path / "lib" / "Sensor.pretty"
    library.mkdir(parents=True)
    (library / "Q.kicad_mod").write_text(
        '(footprint "Q" (layer "F.Cu") (pad "1" smd rect (at 0 0) (size 1 1)'
        ' (layers "F.Cu")) (zone (net 0)))'
    )
    resolver = FootprintResolver(tmp_path / "lib")
    monkeypatch.setattr(board_common, "footprint_resolver", lambda: resolver)
    monkeypatch.setattr(
        board_sync,
        "read_schematic_netlist",
        lambda path: SchematicNetlist({"U1": Component("Sensor:Q", "x")}, {}),
    )
    result = call(workspace)
    assert result["skipped"] == [{"reference": "U1", "reason": board_sync.NOT_PLACEABLE}]
    assert result["created"] == []


def test_batches_are_capped_at_twenty_and_the_rest_is_reported(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    components = {f"R{n}": Component("Resistor_SMD:R_0603_1608Metric", "1k") for n in range(1, 26)}
    monkeypatch.setattr(
        board_sync, "read_schematic_netlist", lambda path: SchematicNetlist(components, {})
    )
    result = call(workspace)
    placed = footprints((workspace / BOARD).read_bytes())
    assert len(placed) == 20 and result["remaining"] == 5
    assert "R2" in placed and "R20" in placed and "R21" not in placed
    again = call(workspace)
    assert len(footprints((workspace / BOARD).read_bytes())) == 25 and again["remaining"] == 0


def test_nothing_to_add_is_a_no_op(workspace: Path) -> None:
    call(workspace)
    result = call(workspace)
    assert result["changed"] is False and result["created"] == []


def test_stale_fingerprint_and_missing_schematic_are_refused(workspace: Path) -> None:
    with pytest.raises(DevelopmentError) as raised:
        sync_board_from_schematic(BOARD, SHEET, "0" * 16 + (":" + "0" * 16) * 3)
    assert raised.value.reason == "stale_plan"
    (workspace / SHEET).unlink()
    with pytest.raises(DevelopmentError):
        call(workspace)


@pytest.mark.parametrize("bad", ["../a.kicad_sch", "a.kicad_pcb", "/etc/passwd", 3])
def test_schematic_path_is_validated(workspace: Path, bad: Any) -> None:
    data = (workspace / BOARD).read_bytes()
    with pytest.raises(DevelopmentError):
        sync_board_from_schematic(BOARD, bad, fingerprint(data))


def test_missing_cli_is_a_stable_refusal(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(workspace))
    monkeypatch.setattr(board_sync, "detect_kicad_cli", lambda: None)
    with pytest.raises(DevelopmentError) as raised:
        call(workspace)
    assert raised.value.reason == "cli_failed"


SAMPLE = Path(__file__).parent / "fixtures" / "solus_sample" / "solus_sample.net.xml"


def test_kicadxml_is_parsed_into_footprints_values_and_connected_pins() -> None:
    parsed = parse_kicadxml(SAMPLE.read_bytes())
    c1 = parsed.components["C1"]
    assert (c1.footprint, c1.value) == ("Capacitor_SMD:C_0603_1608Metric", "100nF")
    # KiCad's own `unconnected-(...)` nets are kept: its schematic parity expects them on the pads
    assert parsed.pin_nets[("U1", "7")] == "unconnected-(U1-PA1-Pad7)"
    assert parsed.pin_nets[("R1", "2")] and all(parsed.pin_nets.values())
    assert ("MPN", "CL10B104KB8NNNC") in parsed.components["C1"].fields
    assert ("Description", "Unpolarized capacitor") in c1.fields
    assert all(name not in {"Footprint", "Value", "Reference"} for name, _ in c1.fields)
    assert all(text not in ("", "~") for _, text in c1.fields)


@pytest.mark.parametrize(
    "data",
    [
        b"<!DOCTYPE x [<!ENTITY a 'b'>]><export/>",
        b"<not-xml",
        b"<other/>",
        b"\xff\xfe",
        b'<export><components><comp ref="R1"/><comp ref="R1"/></components><nets/></export>',
        b'<export><components><comp ref="R1"/></components><nets><net name="A">'
        b'<node ref="R1" pin="1"/><node ref="R1" pin="1"/></net></nets></export>',
        b'<export><components><comp ref="R1"/></components><nets><net name="A">'
        b'<node ref="Q9" pin="1"/></net></nets></export>',
    ],
)
def test_hostile_or_inconsistent_netlists_are_refused(data: bytes) -> None:
    with pytest.raises(DevelopmentError):
        parse_kicadxml(data)


def test_symbol_fields_become_hidden_footprint_properties_and_unconnected_pads_are_not_counted(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = netlist()
    components = {
        **base.components,
        "R1": Component("Resistor_SMD:R_0603_1608Metric", "330", (("MPN", "RC0603"),)),
    }
    pins = {**base.pin_nets, ("R1", "2"): "unconnected-(R1-Pad2)"}
    monkeypatch.setattr(
        board_sync, "read_schematic_netlist", lambda path: SchematicNetlist(components, pins)
    )
    result = call(workspace, dry_run=True)
    row = next(r for r in result["preview"] if r["label"] == "Add footprint R1")
    assert "1 of 2 pads connected" in row["after"]
    call(workspace)
    data = (workspace / BOARD).read_bytes()
    assert b'(property "MPN" "RC0603"' in b" ".join(data.split())
    assert footprints(data)["R1"].pads[1].net == "unconnected-(R1-Pad2)"


def test_schematic_pins_with_no_matching_pad_are_listed_in_the_preview(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = netlist()
    pins = {**base.pin_nets, ("R1", "3"): "X", ("R1", "A"): "Y", ("R1", "bad pin\n"): "Z"}
    monkeypatch.setattr(
        board_sync, "read_schematic_netlist", lambda path: SchematicNetlist(base.components, pins)
    )
    result = call(workspace, dry_run=True)
    row = next(r for r in result["preview"] if r["label"] == "No matching pad R1")
    assert "3" in str(row["after"]) and "A" in str(row["after"]) and "bad pin" not in str(row)
    assert result["unmatched_pins"] == {"R1": ["3", "A"]}
    assert len(result["preview"]) <= 36


def test_an_unusable_reference_message_is_accurate(workspace: Path) -> None:
    assert "annotated" not in board_sync.NOT_ANNOTATED
    assert "letter" in board_sync.NOT_ANNOTATED
