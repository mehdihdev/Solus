"""The board tools against a real KiCad install: sync, outline, flip, route, pour, DRC, render.

Skipped when kicad-cli or the installed footprint libraries are absent. Nothing here drives the
KiCad GUI; kicad-cli only ever reads private copies.
"""

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from board_support import EMPTY_BOARD  # isort: skip
from test_overlay_support import FORK  # noqa: F401  # isort: skip
from solus.cli_detect import detect_kicad_cli
from solus.development.board_drc import check_board_drc
from solus.development.board_glb import export_board_glb_impl
from solus.development.board_model import footprints
from solus.development.board_outline import set_board_outline
from solus.development.board_place import place_footprints
from solus.development.board_render import render_board_impl
from solus.development.board_structural import board_document
from solus.development.board_sync import sync_board_from_schematic
from solus.development.board_tracks import add_tracks
from solus.development.board_zone import add_zone
from solus.development.footprint_library import installed_footprint_root
from solus.development.models import DevelopmentError, fingerprint
from solus.development.structural import children

SAMPLE = Path(__file__).parent / "fixtures" / "solus_sample"
BOARD = "solus_sample.kicad_pcb"


_MACOS_CLI = Path("/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli")


def _available() -> bool:
    detect_kicad_cli.cache_clear()
    try:
        installed_footprint_root()
    except DevelopmentError:
        return False
    cli = shutil.which("kicad-cli") or (str(_MACOS_CLI) if _MACOS_CLI.is_file() else None)
    return cli is not None


pytestmark = pytest.mark.skipif(not _available(), reason="needs kicad-cli and KiCad libraries")


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    ws = (tmp_path / "ws").resolve()
    ws.mkdir()
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(ws))
    cli = shutil.which("kicad-cli") or str(_MACOS_CLI)
    monkeypatch.setenv("KICAD_CLI_PATH", cli)
    detect_kicad_cli.cache_clear()
    for name in ("solus_sample.kicad_sch", "solus_sample.kicad_pro"):
        shutil.copy(SAMPLE / name, ws / name)
    (ws / BOARD).write_bytes(EMPTY_BOARD)
    yield ws
    detect_kicad_cli.cache_clear()


def _fingerprint(ws: Path) -> str:
    return fingerprint((ws / BOARD).read_bytes())


def test_a_small_board_is_laid_out_checked_and_rendered(workspace: Path) -> None:
    ws = workspace
    set_board_outline(
        BOARD, _fingerprint(ws), {"x_mm": 100, "y_mm": 84}, 60, 50,
        [{"x_mm": 3, "y_mm": 3}, {"x_mm": 57, "y_mm": 3}],
    )  # fmt: skip
    synced = sync_board_from_schematic(BOARD, "solus_sample.kicad_sch", _fingerprint(ws))
    assert {s["reference"] for s in synced["skipped"]} == {"U2"}  # its keepout zone is refused
    place_footprints(
        BOARD, _fingerprint(ws),
        [{"reference": "U1", "x_mm": 130, "y_mm": 100, "rotation_deg": 0, "side": "back"}],
    )  # fmt: skip
    placed = footprints((ws / BOARD).read_bytes())
    assert placed["U1"].side == "back" and placed["R1"].side == "front"

    c1, c2 = placed["C1"], placed["C2"]
    shared = next(p for p in c1.pads if p.net and p.net in {q.net for q in c2.pads})
    other = next(p for p in c2.pads if p.net == shared.net)
    lift = shared.y_mm - 1.5
    add_tracks(
        BOARD, _fingerprint(ws),
        [{
            "start": {"reference": "C1", "pad": shared.number},
            "end": {"reference": "C2", "pad": other.number},
            "waypoints": [
                {"x_mm": round(shared.x_mm + 1.5, 4), "y_mm": round(lift, 4)},
                {"x_mm": round(other.x_mm - 1.5, 4), "y_mm": round(lift, 4)},
            ],
        }],
    )  # fmt: skip
    zone = add_zone(BOARD, _fingerprint(ws), shared.net or "", "F.Cu")
    assert any("filled by kicad-cli" in str(row["after"]) for row in zone["preview"])
    assert children(board_document((ws / BOARD).read_bytes()), "zone")

    report = check_board_drc(BOARD)
    assert report["checked"] is True and report["schematic_parity_checked"] is True
    assert report["errors"] == 0, report["violations"][:5]
    parity = {v["type"] for v in report["violations"] if "Missing footprint" in v["description"]}
    assert parity == {"missing_footprint"} and report["parity_violations"] == 1

    image = render_board_impl(str(ws / "solus_sample.kicad_pro"))
    assert image["degraded"] is False and image["bytes"] > 10_000
    published = ws / image["artifact_path"]
    assert published.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

    model = export_board_glb_impl(str(ws / "solus_sample.kicad_pro"))
    assert model["degraded"] is False and model["bytes"] > 1_000, model["reason"]
    assert (ws / model["artifact_path"]).read_bytes().startswith(b"glTF")
