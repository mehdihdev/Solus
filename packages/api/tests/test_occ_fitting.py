"""SOLUSDEV-332: the fit of a new body on the existing parts in the local OpenCascade preview (the
Onshape API route). A 40 x 40 x 6 block whose top face is z=0, two M3 holes 8.1 mm apart through
it, and a 20 x 20 x 3 plate on top."""

from __future__ import annotations

from typing import Any

from occ_fixtures import box, drilled
from solus_api.design import occ_fitting
from solus_api.design.occ_state import BuildState
from solus_contracts.design import models as m

SPOTS = ((-4.05, 0.0), (4.05, 0.0))


def _block() -> Any:
    shape = box((-20, -20, -6), (40, 40, 6))
    for x, y in SPOTS:
        shape = drilled(shape, (x, y, -6), (0, 0, 1), 1.6, 6)
    return shape


def _plate(spots: tuple[tuple[float, float], ...], z: float = 0.0) -> Any:
    shape = box((-10, -10, z), (20, 20, 3))
    for x, y in spots:
        shape = drilled(shape, (x, y, z), (0, 0, 1), 1.6, 3)
    return shape


def _state(plate: Any) -> BuildState:
    plan = m.DesignPlan(
        schema_version=1, title="t", document="d", ops=(m.Body(id="plate", name="Plate"),)
    )
    state = BuildState.create(plan, [("Wrist", _block())], [])
    state.names["plate"] = "Plate"
    state.tips["plate"] = plate
    return state


def test_holes_on_the_parts_holes_fit() -> None:
    found = occ_fitting.report(_state(_plate(SPOTS)))
    assert found["warnings"] == []
    (body,) = found["bodies"]
    (contact,) = body["contacts"]
    assert contact["part"] == "Wrist"
    assert {h["status"] for h in contact["holes"]} == {"aligned"}
    assert {h["status"] for h in contact["part_holes"]} == {"used"}


def test_holes_13_mm_apart_meet_solid_material() -> None:
    found = occ_fitting.report(_state(_plate(((-6.5, 0.0), (6.5, 0.0)))))
    assert found["warnings"] == ["hole_blocked:plate", "not_fastened:plate"]


def test_a_plate_with_no_holes_over_the_parts_holes_is_not_fastened() -> None:
    assert occ_fitting.report(_state(_plate(())))["warnings"] == ["not_fastened:plate"]


def test_a_plate_in_mid_air_touches_nothing() -> None:
    assert occ_fitting.report(_state(_plate(SPOTS, z=5.0)))["warnings"] == ["not_touching:plate"]


def test_an_edited_part_is_not_judged_against_itself() -> None:
    plan = m.DesignPlan(
        schema_version=1,
        title="t",
        document="d",
        ops=(m.Body(id="w", name="Wrist", existing=True),),
    )
    state = BuildState.create(plan, [("Wrist", _block())], [])
    state.edited["w"] = "Wrist"
    state.tips["w"] = _block()
    assert occ_fitting.report(state) == {"bodies": [], "warnings": []}


def test_a_plate_sunk_into_the_part_enters_it() -> None:
    found = occ_fitting.report(_state(_plate(SPOTS, z=-1.2)))
    assert found["warnings"] == ["enters_part:plate"]
    assert found["bodies"][0]["enters"] == ["Wrist"]
