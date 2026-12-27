"""add_zone: a pour inside the outline, filled by the pinned kicad-cli on a private copy."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from board_support import board_with, footprint, install_fake_cli  # isort: skip
from solus.cli_detect import detect_kicad_cli
from solus.development import board_router
from solus.development.board_router import board_copper
from solus.development.board_structural import board_document
from solus.development.board_zone import add_zone
from solus.development.models import DevelopmentError, fingerprint
from solus.development.structural import children, value

BOARD = "adapter.kicad_pcb"
OUTLINE = (
    "\t(gr_rect (start 100 84) (end 132 116) (stroke (width 0.05) (type solid)) (fill no)"
    ' (layer "Edge.Cuts") (uuid "edge"))\n'
)
DATA = board_with(OUTLINE, footprint("R1", "u-r1", at="110 100", nets=("GND", "3V3")))


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(ws))
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    monkeypatch.delenv("KICAD_CLI_PATH", raising=False)
    detect_kicad_cli.cache_clear()
    (ws / BOARD).write_bytes(DATA)
    yield ws
    detect_kicad_cli.cache_clear()


def pin(monkeypatch: pytest.MonkeyPatch, cli: Path) -> None:
    monkeypatch.setenv("KICAD_CLI_PATH", str(cli))
    detect_kicad_cli.cache_clear()


def call(
    net: str = "GND", layer: str = "B.Cu", data: bytes = DATA, dry_run: bool = False
) -> dict[str, Any]:
    return add_zone(BOARD, fingerprint(data), net, layer, dry_run)


def zones(workspace: Path) -> list[Any]:
    return children(board_document((workspace / BOARD).read_bytes()), "zone")


def test_without_a_cli_the_unfilled_zone_is_written_and_the_preview_says_so(
    workspace: Path,
) -> None:
    result = call()
    (zone,) = zones(workspace)
    assert value(children(zone, "net")[0]) == "GND" and value(children(zone, "layer")[0]) == "B.Cu"
    assert value(children(children(zone, "connect_pads")[0], "clearance")[0]) == "0.25"
    assert value(children(zone, "min_thickness")[0]) == "0.2"
    points = [
        (float(value(xy, 1)), float(value(xy, 2)))
        for xy in children(children(children(zone, "polygon")[0], "pts")[0], "xy")
    ]
    assert points == [(100.5, 84.5), (131.5, 84.5), (131.5, 115.5), (100.5, 115.5)]
    assert not children(zone, "filled_polygon")
    notes = {row["label"]: row["after"] for row in result["preview"]}
    assert "not filled" in notes["Zone fill"]


def test_the_cli_fills_the_zone_and_only_the_zone_is_added(
    workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli, record = install_fake_cli(tmp_path / "bin")
    pin(monkeypatch, cli)
    result = call(layer="F.Cu")
    (zone,) = zones(workspace)
    assert children(zone, "filled_polygon")
    assert (workspace / BOARD).read_bytes().startswith(DATA[:-3])
    assert "filled by kicad-cli" in {r["label"]: r["after"] for r in result["preview"]}["Zone fill"]
    argv = json.loads(record.read_text())
    assert argv[:2] == ["pcb", "drc"] and "--refill-zones" in argv and "--save-board" in argv
    assert not Path(argv[-1]).is_relative_to(workspace) and Path(argv[-1]).name == BOARD
    assert not any(Path(a).is_relative_to(workspace) for a in argv if a.startswith("/"))
    assert [p.name for p in workspace.iterdir() if not p.name.startswith(".solus-")] == [BOARD]


def test_a_failing_cli_falls_back_to_the_unfilled_zone(
    workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli, _ = install_fake_cli(tmp_path / "bin", mode="fail")
    pin(monkeypatch, cli)
    result = call()
    (zone,) = zones(workspace)
    assert not children(zone, "filled_polygon")
    assert "not filled" in {r["label"]: r["after"] for r in result["preview"]}["Zone fill"]


def test_a_cli_that_fills_nothing_is_reported_as_unfilled(
    workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli, _ = install_fake_cli(tmp_path / "bin", mode="noop")
    pin(monkeypatch, cli)
    result = call()
    assert not children(zones(workspace)[0], "filled_polygon")
    assert "not filled" in {r["label"]: r["after"] for r in result["preview"]}["Zone fill"]


def test_dry_run_previews_and_writes_nothing(workspace: Path) -> None:
    result = call(dry_run=True)
    assert (workspace / BOARD).read_bytes() == DATA
    labels = [row["label"] for row in result["preview"]]
    assert labels[0] == "Copper zone" and "Board" in labels
    assert "GND" in result["preview"][0]["after"] and "B.Cu" in result["preview"][0]["after"]


def test_the_plan_is_deterministic(workspace: Path) -> None:
    assert call(dry_run=True) == call(dry_run=True)


def test_the_same_zone_twice_is_refused(workspace: Path) -> None:
    call()
    data = (workspace / BOARD).read_bytes()
    with pytest.raises(DevelopmentError) as raised:
        call(data=data)
    assert raised.value.reason == "already_exists"
    other = call(layer="F.Cu", data=data)
    assert other["changed"] is True


@pytest.mark.parametrize(
    ("net", "layer", "reason"),
    [
        ("NOPE", "B.Cu", "not_found"),
        ("GND", "In1.Cu", "invalid_geometry"),
        ("GND", "B.SilkS", "invalid_geometry"),
        ("GND", None, "invalid_geometry"),
        (None, "B.Cu", "unsupported_value"),
        ("", "B.Cu", "unsupported_value"),
        ("bad\nnet", "B.Cu", "unsupported_value"),
    ],
)
def test_invalid_arguments_are_refused(workspace: Path, net: Any, layer: Any, reason: str) -> None:
    with pytest.raises(DevelopmentError) as raised:
        add_zone(BOARD, fingerprint(DATA), net, layer)
    assert raised.value.reason == reason
    assert (workspace / BOARD).read_bytes() == DATA


def test_a_board_without_an_outline_is_refused(workspace: Path) -> None:
    data = board_with(footprint("R1", "u-r1", nets=("GND", "3V3")))
    (workspace / BOARD).write_bytes(data)
    with pytest.raises(DevelopmentError) as raised:
        call(data=data)
    assert raised.value.reason == "invalid_geometry"


def test_an_outline_too_small_for_the_inset_is_refused(workspace: Path) -> None:
    tiny = board_with(
        OUTLINE.replace("(end 132 116)", "(end 100.8 84.8)"),
        footprint("R1", "u-r1", at="100 84", nets=("GND", "3V3")),
    )
    (workspace / BOARD).write_bytes(tiny)
    with pytest.raises(DevelopmentError) as raised:
        call(data=tiny)
    assert raised.value.reason == "invalid_geometry"


def test_stale_fingerprint_is_refused(workspace: Path) -> None:
    with pytest.raises(DevelopmentError) as raised:
        add_zone(BOARD, "0" * 16 + (":" + "0" * 16) * 3, "GND", "B.Cu")
    assert raised.value.reason == "stale_plan"


def clearance_to_others(data: bytes, net: str) -> float:
    copper = board_copper(data)
    vias = [s for s in copper if s.net == net and s.half is None and s.start == s.end]
    return min(o.distance(v.start) - v.reach for v in vias for o in copper if o.net != net)


def test_a_pour_is_joined_to_the_nets_pads_on_the_other_side(workspace: Path) -> None:
    """Live 2026-12-23: two pours met only at one header pin, which KiCad calls an island."""
    data = board_with(
        OUTLINE,
        footprint("R1", "u-r1", at="110 100", nets=("GND", "3V3")),
        footprint("R2", "u-r2", at="120 100", nets=("GND", "SDA")),
    )
    (workspace / BOARD).write_bytes(data)
    result = call(data=data)
    after = (workspace / BOARD).read_bytes()
    root = board_document(after)
    vias = children(root, "via")
    assert len(vias) == 2 and {value(children(v, "net")[0]) for v in vias} == {"GND"}
    assert {value(children(s, "layer")[0]) for s in children(root, "segment")} == {"F.Cu"}
    assert clearance_to_others(after, "GND") >= 0.25 - 1e-6
    notes = {row["label"]: row["after"] for row in result["preview"]}
    assert notes["Vias to the pour"].startswith("2, beside the GND pads")
    assert [item["kind"] for item in result["created"]].count("via") == 2


def test_a_pour_on_the_pads_own_side_adds_no_vias(workspace: Path) -> None:
    call(layer="F.Cu")
    assert not children(board_document((workspace / BOARD).read_bytes()), "via")


def test_a_pad_with_no_room_for_a_via_is_left_alone(workspace: Path) -> None:
    ring = [
        f'\t(segment (start {a}) (end {b}) (width 0.3) (layer "F.Cu") (net "3V3") (uuid "s{n}"))\n'
        for n, (a, b) in enumerate(
            [
                ("108.3 99", "110 99"),
                ("110 99", "110 101"),
                ("110 101", "108.3 101"),
                ("108.3 101", "108.3 99"),
            ]
        )
    ]
    data = board_with(OUTLINE, footprint("R1", "u-r1", at="110 100", nets=("GND", "3V3")), *ring)
    (workspace / BOARD).write_bytes(data)
    result = call(data=data)
    assert [item["kind"] for item in result["created"]] == ["zone"]


def test_a_pad_off_the_board_gets_no_via(workspace: Path) -> None:
    data = board_with(OUTLINE, footprint("R1", "u-r1", at="110 130", nets=("GND", "3V3")))
    (workspace / BOARD).write_bytes(data)
    assert [item["kind"] for item in call(data=data)["created"]] == ["zone"]


@pytest.mark.parametrize("budget", ["MAX_SHAPES", "MAX_MEASURED"])
def test_a_board_too_large_to_search_is_still_poured(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, budget: str
) -> None:
    if budget == "MAX_SHAPES":
        monkeypatch.setattr(board_router, budget, 1)
    else:
        monkeypatch.setattr(board_router.Grid, "_spend", _refuse_all)
    assert [item["kind"] for item in call()["created"]] == ["zone"]


def _refuse_all(_grid: Any, _cells: int) -> None:
    raise DevelopmentError("file_too_large")
