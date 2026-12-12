"""SOLUSDEV-332 - how a new part fits the existing part it sits on (user finding 2026-12-11 on the
SO-101: SOL built plates whose screw holes met solid material, or that covered the wrist's own
M3 holes without using them). Pure geometry on plain tuples: no FreeCAD needed here.

The scene: a block whose top face is z=0, with two M3 holes 8.1 mm apart along x, and a 20 x 20 x
3 mm plate lying flat on it. The plate's bottom face's outward normal (0, 0, -1) points into the
block."""

import math
from collections.abc import Callable, Sequence
from typing import Any

from ..solus.addon.SolusFreeCAD import fit

BLOCK_HOLES = ((-4.05, 0.0), (4.05, 0.0))
HOLE_R = 1.6
Spots = Sequence[tuple[float, float]]
Hole = dict[str, Any]
CONTACT = fit.Contact(part="Wrist", point=(0.0, 0.0, 0.0), normal=(0.0, 0.0, -1.0), area_mm2=400)


def _hole(x: float, y: float, z0: float, z1: float, d: float = 3.2) -> Hole:
    return {
        "center_mm": [x, y, (z0 + z1) / 2],
        "axis": [0.0, 0.0, 1.0],
        "diameter_mm": d,
        "depth_mm": z1 - z0,
        "fits": "M3 clearance",
    }


def _block_holes(spots: Spots = BLOCK_HOLES) -> list[Hole]:
    return [_hole(x, y, -6.0, 0.0) for x, y in spots]


def _in_holes(p: Sequence[float], spots: Spots) -> bool:
    return any(math.hypot(p[0] - x, p[1] - y) < HOLE_R for x, y in spots)


def _scene(
    plate_spots: Spots, block_spots: Spots = BLOCK_HOLES
) -> tuple[Callable[[str, Sequence[float]], bool], Callable[[Sequence[float]], bool]]:
    def inside_part(part: str, p: Sequence[float]) -> bool:
        assert part == "Wrist"
        return -6 < p[2] < 0 and abs(p[0]) < 20 and abs(p[1]) < 20 and not _in_holes(p, block_spots)

    def inside_body(p: Sequence[float]) -> bool:
        return 0 < p[2] < 3 and abs(p[0]) < 10 and abs(p[1]) < 10 and not _in_holes(p, plate_spots)

    return inside_part, inside_body


def _assess(
    plate_spots: Spots,
    block_spots: Spots = BLOCK_HOLES,
    contacts: Sequence[fit.Contact] = (CONTACT,),
    *,
    plate_d: float = 3.2,
    block_d: float = 3.2,
    complete: bool = True,
    all_holes: bool = True,
) -> dict[str, Any]:
    inside_part, inside_body = _scene(plate_spots, block_spots)
    return fit.assess(
        "plate",
        contacts,
        [_hole(x, y, 0.0, 3.0, plate_d) for x, y in plate_spots],
        {"Wrist": [_hole(x, y, -6.0, 0.0, block_d) for x, y in block_spots]},
        inside_part,
        inside_body,
        has_parts=True,
        complete=complete,
        all_holes=all_holes,
    )


def test_a_plate_whose_holes_meet_the_parts_holes_fits() -> None:
    found = _assess(BLOCK_HOLES)
    assert found["warnings"] == []
    (contact,) = found["contacts"]
    assert {h["status"] for h in contact["holes"]} == {"aligned"}
    assert {h["status"] for h in contact["part_holes"]} == {"used"}


def test_a_screw_hole_that_meets_solid_material_is_blocked() -> None:
    # The live take-9 tab: two holes 13 mm apart onto a part whose holes are 8.1 mm apart.
    found = _assess(((-6.5, 0.0), (6.5, 0.0)))
    assert "hole_blocked:plate" in found["warnings"]
    (contact,) = found["contacts"]
    assert {h["status"] for h in contact["holes"]} == {"blocked"}
    # what SOL needs to fix it: the part's own holes on that face, covered by the plate
    assert [h["center_mm"][:2] for h in contact["part_holes"]] == [[-4.05, 0.0], [4.05, 0.0]]
    assert {h["status"] for h in contact["part_holes"]} == {"covered"}


def test_one_good_hole_does_not_excuse_a_blocked_one() -> None:
    found = _assess(((-4.05, 0.0), (6.5, 0.0)))
    assert found["warnings"] == ["hole_blocked:plate"]


def test_a_plate_that_covers_the_parts_holes_without_using_them_is_not_fastened() -> None:
    found = _assess(())
    assert found["warnings"] == ["not_fastened:plate"]


def test_a_plate_beside_the_parts_holes_only_hears_where_they_are() -> None:
    found = _assess((), block_spots=((-15.0, 0.0), (15.0, 0.0)))
    assert found["warnings"] == ["no_fastener_holes:plate"]
    (contact,) = found["contacts"]
    assert {h["status"] for h in contact["part_holes"]} == {"free"}


def test_a_plate_on_a_face_with_no_holes_has_nothing_to_say() -> None:
    found = _assess((), block_spots=())
    assert found["warnings"] == []


def test_a_plate_that_touches_no_existing_part_is_floating() -> None:
    found = _assess(BLOCK_HOLES, contacts=())
    assert found["warnings"] == ["not_touching:plate"]
    assert found["contacts"] == []


def test_a_plate_with_no_existing_part_to_touch_is_left_alone() -> None:
    inside_part, inside_body = _scene(())
    found = fit.assess("plate", (), [], {}, inside_part, inside_body, has_parts=False)
    assert found["warnings"] == []


def test_holes_that_do_not_open_on_the_contact_face_are_not_judged() -> None:
    sideways = {**_hole(0.0, 0.0, 0.0, 3.0), "axis": [1.0, 0.0, 0.0], "center_mm": [0, 0, 1.5]}
    inside_part, inside_body = _scene(())
    found = fit.assess(
        "plate", (CONTACT,), [sideways], {"Wrist": []}, inside_part, inside_body, has_parts=True
    )
    assert found["warnings"] == []
    assert found["contacts"][0]["holes"] == []


def test_blocking_warnings_are_the_ones_a_build_refuses() -> None:
    assert fit.blocking(["hole_blocked:plate", "no_fastener_holes:x", "not_touching:y"]) == [
        "hole_blocked:plate"
    ]
    # interference between parts that already exist is never the new body's misfit
    assert fit.blocking(["not_fastened:plate", "interference_present", "enters_part:p"]) == [
        "not_fastened:plate",
        "enters_part:p",
    ]


def test_a_plate_partly_inside_the_part_enters_it() -> None:
    inside_part, inside_body = _scene(BLOCK_HOLES)
    found = fit.assess(
        "plate",
        (CONTACT,),
        [],
        {"Wrist": _block_holes()},
        inside_part,
        inside_body,
        has_parts=True,
        entered=("Wrist",),
    )
    assert found["warnings"] == ["enters_part:plate"]
    assert found["enters"] == ["Wrist"]


def test_the_report_is_bounded() -> None:
    many = [(-9.0 + 0.5 * i, 9.0) for i in range(40)]
    found = _assess((), block_spots=many)
    assert len(found["contacts"][0]["part_holes"]) <= fit.MAX_HOLES_LISTED


def test_a_hole_that_is_not_screw_sized_may_sit_over_solid_material() -> None:
    # Phase 4 HIGH: a 5.5 mm cable pass-through or a 1.5 mm pin hole is not a screw hole.
    for d in (1.5, 5.5):
        found = _assess(((0.0, 6.0),), (), plate_d=d)
        (hole,) = found["contacts"][0]["holes"]
        assert hole["status"] == "over_solid" and hole["screw"] is False
        assert fit.blocking(found["warnings"]) == []


def test_covering_holes_that_are_not_screw_sized_is_not_a_misfit() -> None:
    found = _assess((), block_d=5.5)  # vents or cable holes of the part, covered
    assert fit.blocking(found["warnings"]) == []
    assert {h["status"] for h in found["contacts"][0]["part_holes"]} == {"covered"}


def test_a_check_the_kernel_could_not_finish_stops_the_build() -> None:
    found = _assess(BLOCK_HOLES, complete=False)
    assert fit.blocking(found["warnings"]) == ["fit_unchecked:plate"]


def test_holes_the_kernel_could_not_all_read_are_said_but_do_not_stop_it() -> None:
    found = _assess(BLOCK_HOLES, all_holes=False)
    assert found["warnings"] == ["fit_partial:plate"]
    assert fit.blocking(found["warnings"]) == []
