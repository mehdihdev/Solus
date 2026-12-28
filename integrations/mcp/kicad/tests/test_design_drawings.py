"""SOLUSDEV-341 (ADR-049): the drawings and facts a design report is made of."""

import json
import shutil
import stat
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from board_support import EMPTY_BOARD, footprint  # isort: skip
from test_overlay_support import write_minimal_project  # isort: skip
from solus.cli_detect import detect_kicad_cli
from solus.development import design_drawings, design_facts
from solus.development.design_drawings import DRAWINGS_FAILED_REASON, export_design_drawings
from solus.development.models import DevelopmentError
from solus.pdf_export import NO_BOARD_REASON, PDF_CLI_UNAVAILABLE_REASON
from solus.simulation.bench import parse_bench, stated

SAMPLE = Path(__file__).parent / "fixtures" / "solus_sample"
_MACOS_CLI = Path("/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli")
REAL_CLI = shutil.which("kicad-cli") or (str(_MACOS_CLI) if _MACOS_CLI.is_file() else None)
needs_kicad = pytest.mark.skipif(REAL_CLI is None, reason="needs kicad-cli")

DRILL = """M48
; #@! TA.AperFunction,Plated,PTH,ViaDrill
T1C0.300
; #@! TA.AperFunction,Plated,PTH,ComponentDrill
T2C1.000
; #@! TA.AperFunction,NonPlated,NPTH,ComponentDrill
T3C2.200
%
G90
T1
X111.0Y-106.8
X112.0Y-113.7
T2
X103.0Y-105.0G85X104.5Y-105.0
T3
M30
"""

PARTS = (
    ",".join(design_facts.BOM_FIELDS)
    + '\n"C1,C2",100n,Capacitor_SMD:C_0603,2,,"","",,,,GRM188,,,,,\n'
    + '"U1","BME\x07280",LGA:LGA-8,1,DNP,Bosch,,,,,,,"0273 141 185",,,\n'
)


@pytest.fixture(autouse=True)
def _cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    (tmp_path / "empty").mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.delenv("KICAD_CLI_PATH", raising=False)
    detect_kicad_cli.cache_clear()
    yield
    detect_kicad_cli.cache_clear()


@pytest.fixture
def project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(workspace))
    pro = write_minimal_project(workspace / "proj")
    (pro.parent / "board.kicad_pcb").write_bytes(EMPTY_BOARD)
    return pro


FAKE = """#!{python}
import json, os, sys
argv = sys.argv[1:]
if argv == ["version"]:
    sys.exit(print("10.0.1-rc"))
open({record!r}, "a").write(json.dumps(argv) + "\\n")
kind, target = argv[2], argv[argv.index("--output") + 1]
payload = {payloads!r}.get(kind)
if payload is None:
    sys.exit(3)
if os.path.isdir(target):
    target = os.path.join(target, os.path.basename(argv[-1]).rsplit(".", 1)[0] + ".drl")
open(target, "wb").write(payload)
"""


def pin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, payloads: dict[str, bytes]) -> Path:
    cli, record = tmp_path / "bin" / "kicad-cli", tmp_path / "calls.jsonl"
    cli.parent.mkdir()
    cli.write_text(FAKE.format(python=sys.executable, record=str(record), payloads=payloads))
    cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("KICAD_CLI_PATH", str(cli))
    detect_kicad_cli.cache_clear()
    return record


def test_a_drill_file_is_read_tool_by_tool_with_y_down() -> None:
    tools, cut = design_facts.holes(DRILL)
    assert cut is False
    assert [(t["diameter_mm"], t["plated"], t["used_for"]) for t in tools] == [
        (0.3, True, "via"),
        (1.0, True, "part"),
    ]
    assert tools[0]["hits"] == [[111.0, 106.8], [112.0, 113.7]]
    assert tools[1]["hits"] == [[103.0, 105.0, 104.5, 105.0]]  # a slot, from end to end


def test_holes_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(design_facts, "MAX_HOLES", 1)
    tools, cut = design_facts.holes(DRILL)
    assert cut is True and sum(len(t["hits"]) for t in tools) == 1


def test_a_parts_list_finds_part_numbers_under_their_usual_names() -> None:
    rows, _ = design_facts.parts_list(PARTS)
    assert rows[0]["references"] == "C1, C2" and rows[0]["quantity"] == 2
    assert (rows[0]["manufacturer"], rows[0]["part_number"]) == (None, "GRM188")
    assert (rows[1]["manufacturer"], rows[1]["part_number"]) == ("Bosch", "0273 141 185")
    assert rows[1]["not_fitted"] is True and rows[0]["not_fitted"] is False
    assert rows[1]["value"] == "BME 280"  # never a control character


def test_every_reference_of_a_big_group_is_listed_and_a_cut_is_owned_up_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = ",".join(f"C{n}" for n in range(1, 61))
    head = ",".join(design_facts.BOM_FIELDS)
    rows, cut = design_facts.parts_list(f'{head}\n"{names}",100n,,60\n')
    assert rows[0]["references"].split(", ") == names.split(",") and cut is False
    monkeypatch.setattr(design_facts, "MAX_REFERENCES", 9)
    rows, cut = design_facts.parts_list(f'{head}\n"{names}",100n,,60\n')
    assert rows[0]["references"] == "C1, C2" and cut is True


def test_a_parts_list_the_reader_refuses_is_missing_and_no_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: Path
) -> None:
    huge = f'Reference,Value\n"R1","{"x" * 200_000}"\n'.encode()
    pin(monkeypatch, tmp_path, {"pdf": b"%PDF-1.5 x", "bom": huge})
    result = export_design_drawings(str(project), "schematic")
    assert result["degraded"] is False and "parts list" in result["missing"]


def test_the_fingerprint_covers_every_sheet_and_needs_no_kicad(project: Path) -> None:
    root = project.with_suffix(".kicad_sch")
    sheet = (
        '(sheet (at 10 10) (size 20 20) (uuid "33333333-3333-4333-8333-333333333333")'
        ' (property "Sheetname" "a") (property "Sheetfile" "child.kicad_sch"))'
    )
    child = root.parent / "child.kicad_sch"
    child.write_bytes(root.read_bytes())
    root.write_text(root.read_text().rstrip()[:-1] + sheet + ")\n")

    def now() -> str:
        answer = export_design_drawings(str(project), "schematic", fingerprint_only=True)
        assert answer["artifact_path"] is None and answer["degraded"] is False
        return str(answer["fingerprint"])

    first = now()
    assert now() == first
    child.write_text(child.read_text() + "\n")
    assert now() != first


def test_a_zero_is_no_measurement_and_no_stackup_is_no_layers() -> None:
    stats = {"board": {"width": "20.0000 mm", "min_drill_diameter": "0.0000 mm"}}
    numbers = design_facts.board_numbers(json.dumps(stats).encode())
    assert numbers["width_mm"] == 20.0 and numbers["smallest_drill_mm"] is None
    built = design_facts.build(EMPTY_BOARD)
    assert built["copper_layers"] == 2 and built["stackup"] == [] and built["finish"] is None


def test_a_stackup_is_read_as_the_board_states_it() -> None:
    stack = (
        b'(setup (stackup (layer "F.Cu" (type "copper") (thickness 0.035)) (layer "dielectric 1" '
        b'(type "core") (thickness 1.51) (material "FR4")) (copper_finish "ENIG")) '
    )
    built = design_facts.build(EMPTY_BOARD.replace(b"(setup ", stack))
    assert built["finish"] == "ENIG"
    assert built["stackup"][1] == {
        "name": "dielectric 1", "type": "core", "thickness_mm": 1.51, "material": "FR4",
        "color": None,
    }  # fmt: skip


def test_a_curved_outline_gives_no_corner() -> None:
    circle = b'(gr_circle (center 50 50) (end 60 50) (layer "Edge.Cuts") (uuid "c")))\n'
    board = EMPTY_BOARD.rstrip()[:-1] + circle
    assert design_facts.corner(board, {"width_mm": 20.0, "height_mm": 20.0}) is None


def test_exports_run_one_after_another_and_the_design_is_never_written(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: Path
) -> None:
    before = {p: p.read_bytes() for p in project.parent.iterdir()}
    stats = json.dumps({"board": {"width": "20 mm"}}).encode()
    record = pin(
        monkeypatch, tmp_path, {"pdf": b"%PDF-1.5 x", "stats": stats, "drill": DRILL.encode()}
    )
    result = export_design_drawings(str(project), "board")
    assert result["degraded"] is False and result["filename"] == "board-board-drawings.pdf"
    assert result["facts"]["size"]["width_mm"] == 20.0 and len(result["facts"]["holes"]) == 2
    assert result["facts"]["placements"] is None
    assert result["missing"] == ["part positions"]
    calls = [json.loads(line) for line in record.read_text().splitlines()]
    assert [c[2] for c in calls] == ["pdf", "stats", "pos", "drill"]
    workspace = project.parent.parent
    assert all(not Path(c[-1]).is_relative_to(workspace) for c in calls)
    assert {p: p.read_bytes() for p in project.parent.iterdir()} == before
    assert (workspace / result["artifact_path"]).read_bytes() == b"%PDF-1.5 x"


@pytest.mark.parametrize("payload", [None, b"<html>", b"%PDF-" + b"x" * 200])
def test_drawings_that_are_no_usable_pdf_are_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: Path, payload: bytes | None
) -> None:
    monkeypatch.setattr(design_drawings, "MAX_DRAWINGS_BYTES", 100)
    pin(monkeypatch, tmp_path, {} if payload is None else {"pdf": payload})
    result = export_design_drawings(str(project), "schematic")
    assert (result["degraded"], result["reason"]) == (True, DRAWINGS_FAILED_REASON)
    assert result["artifact_path"] is None and result["facts"] == {}


def test_without_kicad_or_a_board_the_reason_is_plain(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: Path
) -> None:
    assert export_design_drawings(str(project), "board")["reason"] == PDF_CLI_UNAVAILABLE_REASON
    pin(monkeypatch, tmp_path, {})
    (project.parent / "board.kicad_pcb").unlink()
    without = export_design_drawings(str(project), "board")
    assert (without["reason"], without["absent"]) == (NO_BOARD_REASON, True)


def test_a_board_that_is_a_link_out_of_the_workspace_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, project: Path
) -> None:
    pin(monkeypatch, tmp_path, {"pdf": b"%PDF-1.5 x"})
    outside = tmp_path / "outside.kicad_pcb"
    outside.write_bytes(EMPTY_BOARD)
    board = project.parent / "board.kicad_pcb"
    board.unlink()
    board.symlink_to(outside)
    with pytest.raises(DevelopmentError):
        export_design_drawings(str(project), "board")


def test_a_bench_states_what_it_assumes() -> None:
    bench: dict[str, Any] = {
        "ground_net": "GND",
        "supplies": [{"at": "+3V3", "volts": 3.3, "ramp_s": 0.001}],
        "loads": [{"at": "+3V3", "amps": 0.0036, "steps": [{"at_s": 0.002, "amps": 0.5}]}],
        "signals": [
            {"at": "SDA", "kind": "open_drain", "freq_hz": 400_000},
            {"at": "CLK", "kind": "push_pull", "freq_hz": 1_000_000, "high_v": 3.3},
        ],
        "capacitance": [{"at": "SDA", "farads": 300e-12}],
        "high_impedance": ["U1"],
        "checks": [{"name": "rail", "measure": "voltage_min", "at": "+3V3", "min": 3.2}],
    }
    assert stated(parse_bench(bench)) == [
        "3.3 V supply at +3V3, up in 1 ms through 50 mΩ",
        "3.6 mA load at +3V3, 500 mA from 2 ms",
        "open-drain signal at SDA, 400 kHz, 25 Ω driver",
        "push-pull signal at CLK, 0 to 3.3 V, 1 MHz, 25 Ω driver",
        "300 pF at SDA",
        "U1 taken as drawing no current",
    ]


@needs_kicad
def test_real_kicad_draws_a_board_and_a_schematic(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ws = (tmp_path / "real").resolve()
    ws.mkdir()
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(ws))
    monkeypatch.setenv("KICAD_CLI_PATH", str(REAL_CLI))
    detect_kicad_cli.cache_clear()
    for name in ("solus_sample.kicad_sch", "solus_sample.kicad_pro"):
        shutil.copy(SAMPLE / name, ws / name)
    outline = (
        "(gr_rect (start 100 80) (end 140 110) (stroke (width 0.1) (type solid)) (fill no)"
        ' (layer "Edge.Cuts") (uuid "11111111-1111-4111-8111-111111111111"))'
    )
    part = footprint("R1", "22222222-2222-4222-8222-222222222222", at="110 90")
    text = EMPTY_BOARD.decode().rstrip()[:-1] + outline + part + ")\n"
    (ws / "solus_sample.kicad_pcb").write_text(text)
    pro = str(ws / "solus_sample.kicad_pro")

    board = export_design_drawings(pro, "board")
    assert board["degraded"] is False and board["missing"] == []
    known = board["facts"]
    assert (known["size"]["width_mm"], known["size"]["height_mm"]) == (40.0, 30.0)
    assert known["corner_mm"] == [100.0, 110.0]
    assert [(p["reference"], p["x_mm"], p["y_mm"], p["side"]) for p in known["placements"]] == [
        ("R1", 110.0, 90.0, "top")
    ]
    schematic = export_design_drawings(pro, "schematic")
    assert schematic["degraded"] is False and schematic["missing"] == []
    assert schematic["facts"]["parts"] and schematic["facts"]["kicad_version"][0].isdigit()
    assert (ws / schematic["artifact_path"]).read_bytes().startswith(b"%PDF-")


@needs_kicad
def test_real_kicad_keeps_different_part_numbers_apart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ws = (tmp_path / "bom").resolve()
    ws.mkdir()
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(ws))
    monkeypatch.setenv("KICAD_CLI_PATH", str(REAL_CLI))
    detect_kicad_cli.cache_clear()
    grouped = design_drawings._PARTS[design_drawings._PARTS.index("--group-by") + 1].split(",")
    assert {*design_facts.PART_NUMBER_FIELDS, *design_facts.MANUFACTURER_FIELDS} < set(grouped)
    for name in ("solus_sample.kicad_sch", "solus_sample.kicad_pro"):
        shutil.copy(SAMPLE / name, ws / name)
    result = export_design_drawings(str(ws / "solus_sample.kicad_pro"), "schematic")
    parts = result["facts"]["parts"]
    assert parts and all(p["quantity"] == len(p["references"].split(", ")) for p in parts)
