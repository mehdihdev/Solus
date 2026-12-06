"""`inspect_parts`: what SOL reads from the stored export before designing (Onshape plan 2)."""

from __future__ import annotations

import pytest
from occ_fixtures import (
    assembly_step_of,
    boss_block,
    box,
    drilled,
    hex_prism,
    recessed,
    step_of,
)
from solus_api.design.occ_inspect import MAX_PLANAR_FACES, inspect_parts
from solus_api.design.occ_step import StepError

BLOCK = box((0, 0, 0), (40, 30, 12))


def _part(shape: object, name: str = "Part") -> dict:  # type: ignore[type-arg]
    (found,) = inspect_parts(step_of({name: shape}))
    return found


def test_part_name_volume_and_box() -> None:
    part = _part(BLOCK, "Wrist_Roll")

    assert part["name"] == "Wrist_Roll"
    assert part["volume_mm3"] == pytest.approx(14400.0)
    assert part["bbox_mm"] == {"min": pytest.approx([0, 0, 0]), "max": pytest.approx([40, 30, 12])}


def test_a_through_hole_is_a_feature_with_diameter_axis_center_and_depth() -> None:
    part = _part(drilled(BLOCK, (10, 5, -1), (0, 0, 1), 1.6, 14.0))

    (hole,) = part["features"]
    assert hole["kind"] == "hole"
    assert hole["diameter_mm"] == pytest.approx(3.2)
    assert hole["axis"] == pytest.approx([0, 0, 1])
    assert hole["center"] == pytest.approx([10, 5, 6])
    assert hole["depth_mm"] == pytest.approx(12.0)


def test_a_hex_nut_recess_is_a_feature() -> None:
    part = _part(recessed(BLOCK, hex_prism((20, 15, 9), 5.5, 4.0)))

    (recess,) = [f for f in part["features"] if f["kind"] == "hex_recess"]
    assert recess["across_flats_mm"] == pytest.approx(5.5, abs=1e-3)
    assert recess["axis"] == pytest.approx([0, 0, 1])
    assert recess["center"][:2] == pytest.approx([20, 15], abs=1e-3)
    assert set(recess) == {"kind", "across_flats_mm", "axis", "center"}


def test_a_boss_and_a_plain_box_have_no_features() -> None:
    assert _part(boss_block())["features"] == []
    assert _part(BLOCK)["features"] == []


def test_planar_faces_come_largest_first_with_outward_normals() -> None:
    faces = _part(BLOCK)["planar_faces"]

    areas = [f["area_mm2"] for f in faces]
    assert areas == sorted(areas, reverse=True)
    assert areas[0] == pytest.approx(1200.0)
    assert len(faces) == 6
    top = next(f for f in faces if f["normal"] == pytest.approx([0, 0, 1]))
    assert top["point"][2] == pytest.approx(12.0)
    assert 0 < top["point"][0] < 40


def test_planar_faces_are_capped_per_part() -> None:
    comb = BLOCK
    for i in range(8):
        comb = recessed(comb, box((2 + 4.5 * i, 2, 10), (2, 26, 3)))

    assert len(_part(comb)["planar_faces"]) == MAX_PLANAR_FACES == 24


def test_every_part_of_an_assembly_export_is_reported() -> None:
    text = assembly_step_of([("A", BLOCK, (0, 0, 0)), ("B", box((0, 0, 0), (5, 5, 5)), (50, 0, 0))])

    assert [p["name"] for p in inspect_parts(text)] == ["A", "B"]


def test_malformed_step_is_refused() -> None:
    with pytest.raises(StepError):
        inspect_parts("nonsense")
