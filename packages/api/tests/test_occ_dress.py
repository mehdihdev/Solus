"""hole, fillet and chamfer of the local preview (FreeCAD plan 3.5, Onshape plan 4.3)."""

from __future__ import annotations

import math

import pytest
from occ_fixtures import box
from solus_api.design import occ_dress, occ_ops
from solus_api.design import occ_geom as g
from solus_api.design.occ_state import BuildState
from solus_api.design.types import DesignOpFailedError
from solus_contracts.design import models as m

PART = ("P", box((0, 0, 0), (40, 30, 12)))
TOP = m.FaceSelector(normal=(0, 0, 1), near=(20, 15, 12))
BODY = m.Body(id="b", name="P", existing=True)


def _play(*ops: m.Op) -> BuildState:
    plan = m.DesignPlan(schema_version=1, title="t", document="d", ops=(BODY, *ops))
    state = BuildState.create(plan, [PART], [])
    runners = {**occ_ops.RUNNERS, **occ_dress.RUNNERS}
    for op in plan.ops:
        runners[type(op)](state, op)
    return state


def _failure(*ops: m.Op) -> DesignOpFailedError:
    with pytest.raises(DesignOpFailedError) as raised:
        _play(*ops)
    return raised.value


def _hole(**fields: object) -> m.Hole:
    base: dict[str, object] = {
        "id": "h",
        "body": "b",
        "face": TOP,
        "positions": ((10.0, 10.0, 12.0),),
        "diameter_mm": 4.0,
        "depth_mm": 6.0,
    }
    return m.Hole(**{**base, **fields})  # type: ignore[arg-type]


def _volume(state: BuildState) -> float:
    return g.volume(state.tips["b"])


def test_blind_hole_removes_a_cylinder_per_position() -> None:
    state = _play(_hole(positions=((10.0, 10.0, 12.0), (30.0, 10.0, 12.0))))

    assert _volume(state) == pytest.approx(14400.0 - 2 * math.pi * 4.0 * 6.0, rel=1e-6)


def test_through_hole_and_counterbore() -> None:
    through = _play(_hole(depth_mm=None, through_all=True))
    bored = _play(_hole(counterbore=m.Counterbore(diameter_mm=8.0, depth_mm=3.0)))

    assert _volume(through) == pytest.approx(14400.0 - math.pi * 4.0 * 12.0, rel=1e-6)
    removed = math.pi * 16.0 * 3.0 + math.pi * 4.0 * 3.0
    assert _volume(bored) == pytest.approx(14400.0 - removed, rel=1e-6)


def test_hole_records_its_frame_and_face_anchor() -> None:
    state = _play(_hole())

    frame = state.frames["h"]
    assert frame.origin == pytest.approx((0, 0, 12))
    assert frame.n == pytest.approx((0, 0, 1))
    anchor = state.anchors["$.ops[1].face"]
    assert (anchor.kind, anchor.body) == ("plane", "b")
    assert anchor.point[2] == pytest.approx(12.0)


def test_position_is_projected_onto_the_face_plane() -> None:
    state = _play(_hole(positions=((10.0, 10.0, 99.0),)))

    assert _volume(state) == pytest.approx(14400.0 - math.pi * 4.0 * 6.0, rel=1e-6)


@pytest.mark.parametrize(
    ("position", "reason"),
    [((50.0, 15.0, 12.0), "position_outside_face"), ((1.0, 15.0, 12.0), "hole_crosses_face_edge")],
)
def test_placement_checks_against_the_face_boundary(
    position: tuple[float, float, float], reason: str
) -> None:
    failure = _failure(_hole(positions=((10.0, 10.0, 12.0), position)))

    assert (failure.reason, failure.op_id) == (reason, "h")
    assert failure.path == "$.ops[1].positions[1]"


def test_a_second_hole_inside_an_opening_is_refused() -> None:
    failure = _failure(_hole(), _hole(id="h2", diameter_mm=2.0))

    assert (failure.reason, failure.path) == (
        "position_in_face_opening",
        "$.ops[2].positions[0]",
    )


def test_a_rim_over_an_existing_opening_is_refused() -> None:
    failure = _failure(_hole(), _hole(id="h2", positions=((13.5, 10.0, 12.0),), diameter_mm=4.0))

    assert failure.reason == "position_in_face_opening"


def test_counterbore_rim_counts_for_the_edge_check() -> None:
    failure = _failure(
        _hole(
            positions=((3.0, 15.0, 12.0),),
            counterbore=m.Counterbore(diameter_mm=8.0, depth_mm=3.0),
        )
    )

    assert failure.reason == "hole_crosses_face_edge"


def test_hole_selector_failure_names_the_face_path() -> None:
    failure = _failure(_hole(face=m.FaceSelector(normal=(0, 0, 1), near=(20, 15, 40))))

    assert (failure.reason, failure.path) == ("selector_no_match", "$.ops[1].face")


def _edges(*near: tuple[float, float, float]) -> tuple[m.EdgeSelector, ...]:
    return tuple(m.EdgeSelector(near=p, direction=(0, 0, 1)) for p in near)


def test_fillet_rounds_the_selected_edge_and_anchors_it() -> None:
    state = _play(m.Fillet(id="f", body="b", edges=_edges((0, 0, 6)), radius_mm=2.0))

    removed = (1.0 - math.pi / 4.0) * 4.0 * 12.0
    assert _volume(state) == pytest.approx(14400.0 - removed, rel=1e-6)
    anchor = state.anchors["$.ops[1].edges[0]"]
    assert (anchor.kind, anchor.body) == ("edge", "b")
    assert anchor.point == pytest.approx((0, 0, 6), abs=1e-6)


def test_chamfer_cuts_the_selected_edges_and_duplicate_selectors_collapse() -> None:
    state = _play(
        m.Chamfer(id="c", body="b", edges=_edges((0, 0, 6), (0, 0, 6.2), (40, 0, 6)), size_mm=1.0)
    )

    assert _volume(state) == pytest.approx(14400.0 - 2 * 0.5 * 12.0, rel=1e-6)
    assert {"$.ops[1].edges[0]", "$.ops[1].edges[1]", "$.ops[1].edges[2]"} <= set(state.anchors)


def test_fillet_with_an_oversized_radius_fails_the_op() -> None:
    failure = _failure(m.Fillet(id="f", body="b", edges=_edges((0, 0, 6)), radius_mm=50.0))

    assert (failure.reason, failure.op_id) == ("recompute_failed", "f")


def test_edge_selector_failures_name_the_edge_path() -> None:
    far = _failure(m.Fillet(id="f", body="b", edges=_edges((0, 0, 6), (20, 15, 6)), radius_mm=1.0))

    assert (far.reason, far.path) == ("selector_no_match", "$.ops[1].edges[1]")


def test_edge_of_another_op_is_matched_onto_the_tip() -> None:
    state = _play(
        _hole(),
        m.Fillet(
            id="f",
            body="b",
            edges=(m.EdgeSelector(near=(0, 0, 6), direction=(0, 0, 1), of="b"),),
            radius_mm=2.0,
        ),
    )

    assert _volume(state) < 14400.0 - math.pi * 4.0 * 6.0
