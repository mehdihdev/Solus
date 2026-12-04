"""place_footprints: replace named footprint nodes, keeping identity, nets and pad uuids."""

from pathlib import Path
from typing import Any

import pytest

from board_support import board_with, footprint  # isort: skip
from solus.development.board_model import footprints
from solus.development.board_place import place_footprints
from solus.development.models import DevelopmentError, fingerprint

BOARD = "adapter.kicad_pcb"
DATA = board_with(
    footprint("R1", "u-r1", at="10 10", nets=("GND", "3V3")),
    footprint("R2", "u-r2", at="20 10", nets=("3V3", None)),
    footprint("C1", "u-c1", at="30 10", layer="B.Cu", library="Capacitor_SMD:C_0603_1608Metric"),
)


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(tmp_path))
    (tmp_path / BOARD).write_bytes(DATA)
    return tmp_path


def placement(reference: str = "R1", **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "reference": reference, "x_mm": 50.5, "y_mm": 40, "rotation_deg": 90, "side": "back"
    }  # fmt: skip
    base.update(overrides)
    return base


def call(
    *items: dict[str, Any], expected: str | None = None, dry_run: bool = False
) -> dict[str, Any]:
    return place_footprints(
        board_path=BOARD,
        expected_fingerprint=expected or fingerprint(DATA),
        placements=list(items),
        dry_run=dry_run,
    )


def test_back_placement_flips_layers_and_keeps_identity_nets_and_pad_uuids(workspace: Path) -> None:
    call(placement())
    after = footprints((workspace / BOARD).read_bytes())["R1"]
    before = footprints(DATA)["R1"]
    assert (after.x_mm, after.y_mm, after.rotation_deg, after.side) == (50.5, 40.0, 90.0, "back")
    assert after.identity == before.identity and after.value == before.value == "10k"
    assert [(p.number, p.net, p.identity) for p in after.pads] == [
        (p.number, p.net, p.identity) for p in before.pads
    ]
    assert all(p.copper_layers == ("B.Cu",) for p in after.pads)


def test_only_the_named_footprint_changes(workspace: Path) -> None:
    call(placement("R1"))
    result = (workspace / BOARD).read_bytes()
    for other in ("R2", "C1"):
        view = footprints(DATA)[other]
        assert DATA[view.start : view.end] in result
    assert result != DATA


def test_back_footprint_can_return_to_the_front(workspace: Path) -> None:
    call(placement("C1", side="front", rotation_deg=0, x_mm=12, y_mm=12))
    moved = footprints((workspace / BOARD).read_bytes())["C1"]
    assert moved.side == "front" and (moved.x_mm, moved.y_mm) == (12.0, 12.0)
    assert all(p.copper_layers == ("F.Cu",) for p in moved.pads)


def test_dry_run_previews_every_item_and_writes_nothing(workspace: Path) -> None:
    result = call(placement("R1"), placement("R2", side="front"), dry_run=True)
    assert (workspace / BOARD).read_bytes() == DATA
    labels = [row["label"] for row in result["preview"]]
    assert labels[:2] == ["Place R1", "Place R2"] and "Board" in labels
    assert result["preview"][0]["before"] == "(10, 10) 0 deg front"
    assert result["preview"][0]["after"] == "(50.5, 40) 90 deg back"


def test_plan_is_deterministic(workspace: Path) -> None:
    assert call(placement(), dry_run=True) == call(placement(), dry_run=True)


def test_unchanged_pose_is_a_no_op_plan(workspace: Path) -> None:
    result = call(placement("R1", x_mm=10, y_mm=10, rotation_deg=0, side="front"))
    assert result["changed"] is False
    assert (workspace / BOARD).read_bytes() == DATA


def test_stale_fingerprint_is_refused(workspace: Path) -> None:
    with pytest.raises(DevelopmentError) as raised:
        call(placement(), expected="0" * 16 + (":" + "0" * 16) * 3)
    assert raised.value.reason == "stale_plan"


def test_unknown_reference_is_refused(workspace: Path) -> None:
    with pytest.raises(DevelopmentError) as raised:
        call(placement("Q9"))
    assert raised.value.reason == "reference_not_found"


def test_the_same_reference_twice_is_ambiguous(workspace: Path) -> None:
    with pytest.raises(DevelopmentError) as raised:
        call(placement("R1"), placement("R1", x_mm=3))
    assert raised.value.reason == "ambiguous_target"


def test_batches_are_capped_at_twenty(workspace: Path) -> None:
    with pytest.raises(DevelopmentError):
        call(*[placement("R1")] * 21)
    with pytest.raises(DevelopmentError):
        call()


@pytest.mark.parametrize(
    "overrides",
    [
        {"rotation_deg": 45},
        {"rotation_deg": 90.0},
        {"rotation_deg": True},
        {"side": "top"},
        {"side": None},
        {"x_mm": float("nan")},
        {"x_mm": -1},
        {"y_mm": 1001},
        {"x_mm": "5"},
        {"reference": "bad ref"},
        {"extra": 1},
    ],
)
def test_invalid_placements_are_refused_and_write_nothing(
    workspace: Path, overrides: dict[str, Any]
) -> None:
    with pytest.raises(DevelopmentError):
        call(placement(**overrides))
    assert (workspace / BOARD).read_bytes() == DATA


def test_missing_key_is_refused(workspace: Path) -> None:
    item = placement()
    del item["side"]
    with pytest.raises(DevelopmentError):
        call(item)


def test_unsupported_footprint_content_is_refused_without_a_partial_write(
    workspace: Path,
) -> None:
    broken = DATA.replace(b'(layer "F.Fab")', b'(layer "In1.Cu")', 1)
    (workspace / BOARD).write_bytes(broken)
    with pytest.raises(DevelopmentError) as raised:
        call(placement("R2"), placement("R1"), expected=fingerprint(broken))
    assert raised.value.reason == "unsupported_symbol"
    assert (workspace / BOARD).read_bytes() == broken
