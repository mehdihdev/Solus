"""body, sketch, pad and pocket of the local preview (FreeCAD plan 3.5, Onshape plan 4.3)."""

from __future__ import annotations

import math

import pytest
from occ_fixtures import box
from solus_api.design import occ_geom as g
from solus_api.design import occ_ops
from solus_api.design.occ_state import BuildState
from solus_api.design.types import DesignOpFailedError
from solus_contracts.design import models as m

PART = ("Wrist_Roll", box((0, 0, 0), (40, 30, 12)))
XY = m.PlaneRef(plane="XY")
RECT = m.Rect(id="r", origin=(0, 0), width=20, height=10)


def _play(*ops: m.Op, parts: tuple[tuple[str, object], ...] = ()) -> BuildState:
    plan = m.DesignPlan(schema_version=1, title="t", document="d", ops=ops)
    state = BuildState.create(plan, list(parts), [])
    for op in ops:
        occ_ops.RUNNERS[type(op)](state, op)
    return state


def _new_body(*ops: m.Op) -> tuple[m.Op, ...]:
    return (m.Body(id="b", name="Mount"), *ops)


def _failure(*ops: m.Op, parts: tuple[tuple[str, object], ...] = ()) -> DesignOpFailedError:
    with pytest.raises(DesignOpFailedError) as raised:
        _play(*ops, parts=parts)
    return raised.value


def test_new_body_is_empty_until_its_first_pad() -> None:
    state = _play(m.Body(id="b", name="Mount"))

    assert "b" not in state.tips
    assert state.names["b"] == "Mount"


def test_existing_body_adopts_the_named_part() -> None:
    state = _play(m.Body(id="b", name="Wrist_Roll", existing=True), parts=(PART,))

    assert g.volume(state.tips["b"]) == pytest.approx(14400.0)
    assert state.edited["b"] == "Wrist_Roll"


def test_existing_body_must_match_exactly_one_part() -> None:
    missing = _failure(m.Body(id="b", name="Nope", existing=True), parts=(PART,))
    twice = _failure(
        m.Body(id="b", name="Wrist_Roll", existing=True), parts=(PART, ("Wrist_Roll", PART[1]))
    )

    assert missing.reason == "object_not_found"
    assert twice.reason == "selector_ambiguous"


def test_sketch_records_frame_metrics_and_warnings() -> None:
    state = _play(
        *_new_body(
            m.Sketch(
                id="s",
                body="b",
                support=m.PlaneRef(plane="XZ", offset_mm=2.0),
                geometry=(RECT,),
                require_fully_constrained=True,
            )
        )
    )

    assert state.frames["s"].n == (0.0, -1.0, 0.0)
    assert state.frames["s"].origin == (0.0, -2.0, 0.0)
    assert state.sketch_metrics == [{"id": "s", "dof": None, "fully_constrained": False}]
    assert state.warnings == ["sketch_underconstrained:s"]


def test_violated_constraint_fails_the_sketch_with_its_path() -> None:
    failure = _failure(
        *_new_body(
            m.Sketch(
                id="s",
                body="b",
                support=XY,
                geometry=(RECT,),
                constraints=(
                    m.Constraint(kind="length", refs=("r.bottom",), value=20.0),
                    m.Constraint(kind="length", refs=("r.right",), value=11.0),
                ),
            )
        )
    )

    assert (failure.reason, failure.op_id, failure.path) == (
        "sketch_inconsistent",
        "s",
        "$.ops[1].constraints[1]",
    )


def test_unchecked_constraint_warns() -> None:
    state = _play(
        *_new_body(
            m.Sketch(
                id="s",
                body="b",
                support=XY,
                geometry=(m.Slot(id="t", center=(0, 0), length=10.0, width=2.0), RECT),
                constraints=(m.Constraint(kind="tangent", refs=("t", "r.bottom")),),
            )
        )
    )

    assert state.warnings == ["sketch_not_checked:s"]


def _pad_ops(length: float = 5.0, **pad: object) -> tuple[m.Op, ...]:
    return _new_body(
        m.Sketch(id="s", body="b", support=XY, geometry=(RECT,)),
        m.Pad(id="p", sketch="s", length_mm=length, **pad),  # type: ignore[arg-type]
    )


def test_pad_extrudes_along_the_normal() -> None:
    state = _play(*_pad_ops())

    assert g.volume(state.tips["b"]) == pytest.approx(1000.0)
    assert g.bbox(state.tips["b"])[1][2] == pytest.approx(5.0, abs=1e-6)
    assert state.owner["p"] == "b"


def test_pad_reversed_and_symmetric() -> None:
    reversed_ = _play(*_pad_ops(direction="reversed")).tips["b"]
    symmetric = _play(*_pad_ops(direction="symmetric")).tips["b"]

    assert [*g.bbox(reversed_)[0], *g.bbox(reversed_)[1]] == pytest.approx(
        [0, 0, -5, 20, 10, 0], abs=1e-6
    )
    assert [*g.bbox(symmetric)[0], *g.bbox(symmetric)[1]] == pytest.approx(
        [0, 0, -2.5, 20, 10, 2.5], abs=1e-6
    )


def test_pad_taper_narrows_and_symmetric_taper_is_refused() -> None:
    drafted = _play(*_pad_ops(taper_deg=5.0)).tips["b"]

    assert 700.0 < g.volume(drafted) < 1000.0
    assert _failure(*_pad_ops(taper_deg=5.0, direction="symmetric")).reason == "recompute_failed"


def test_pad_fuses_into_an_existing_body() -> None:
    state = _play(
        m.Body(id="b", name="Wrist_Roll", existing=True),
        m.Sketch(
            id="s",
            body="b",
            support=m.PlaneRef(plane="XY", offset_mm=12.0),
            geometry=(m.Rect(id="r", origin=(5, 5), width=10, height=10),),
        ),
        m.Pad(id="p", sketch="s", length_mm=3.0),
        parts=(PART,),
    )

    assert g.volume(state.tips["b"]) == pytest.approx(14400.0 + 300.0)
    assert g.volume(state.results["p"]) == pytest.approx(14700.0)


def test_pad_with_an_open_profile_fails_the_op() -> None:
    failure = _failure(
        *_new_body(
            m.Sketch(
                id="s",
                body="b",
                support=XY,
                geometry=(m.Line(id="l", start=(0, 0), end=(5, 0)),),
            ),
            m.Pad(id="p", sketch="s", length_mm=3.0),
        )
    )

    assert (failure.reason, failure.op_id) == ("recompute_failed", "p")


def _pocket_ops(**pocket: object) -> tuple[m.Op, ...]:
    return (
        m.Body(id="b", name="Wrist_Roll", existing=True),
        m.Sketch(
            id="s",
            body="b",
            support=m.FaceRef(face=m.FaceSelector(normal=(0, 0, 1), near=(20, 15, 12))),
            geometry=(m.Circle(id="c", center=(20, 15), radius=4.0),),
        ),
        m.Pocket(id="k", sketch="s", **pocket),  # type: ignore[arg-type]
    )


def test_pocket_cuts_into_the_material_by_depth() -> None:
    state = _play(*_pocket_ops(depth_mm=5.0), parts=(PART,))

    assert g.volume(state.tips["b"]) == pytest.approx(14400.0 - math.pi * 16.0 * 5.0, rel=1e-6)
    assert state.anchors["$.ops[1].support.face"].normal == pytest.approx((0, 0, 1))
    assert state.frames["s"].origin == pytest.approx((0, 0, 12))


def test_pocket_through_all_and_symmetric() -> None:
    through = _play(*_pocket_ops(through_all=True), parts=(PART,)).tips["b"]
    sym = _play(*_pocket_ops(depth_mm=4.0, direction="symmetric"), parts=(PART,)).tips["b"]

    assert g.volume(through) == pytest.approx(14400.0 - math.pi * 16.0 * 12.0, rel=1e-6)
    assert g.volume(sym) == pytest.approx(14400.0 - math.pi * 16.0 * 2.0, rel=1e-6)


def test_pocket_that_removes_nothing_fails() -> None:
    failure = _failure(
        m.Body(id="b", name="Wrist_Roll", existing=True),
        m.Sketch(
            id="s",
            body="b",
            support=m.PlaneRef(plane="XY", offset_mm=50.0),
            geometry=(m.Circle(id="c", center=(20, 15), radius=4.0),),
        ),
        m.Pocket(id="k", sketch="s", depth_mm=5.0),
        parts=(PART,),
    )

    assert (failure.reason, failure.op_id) == ("invalid_shape", "k")


def test_face_support_selector_failure_names_the_support_path() -> None:
    failure = _failure(
        m.Body(id="b", name="Wrist_Roll", existing=True),
        m.Sketch(
            id="s",
            body="b",
            support=m.FaceRef(face=m.FaceSelector(normal=(0, 0, 1), near=(20, 15, 40))),
            geometry=(RECT,),
        ),
        parts=(PART,),
    )

    assert (failure.reason, failure.path) == ("selector_no_match", "$.ops[1].support.face")


def test_pocket_symmetric_through_all_cuts_both_ways() -> None:
    state = _play(*_pocket_ops(through_all=True, direction="symmetric"), parts=(PART,))

    assert g.volume(state.tips["b"]) == pytest.approx(14400.0 - math.pi * 16.0 * 12.0, rel=1e-6)


def test_pocket_with_an_open_profile_fails_the_op() -> None:
    failure = _failure(
        m.Body(id="b", name="Wrist_Roll", existing=True),
        m.Sketch(
            id="s",
            body="b",
            support=m.PlaneRef(plane="XY", offset_mm=12.0),
            geometry=(m.Line(id="l", start=(0, 0), end=(5, 0)),),
        ),
        m.Pocket(id="k", sketch="s", depth_mm=2.0),
        parts=(PART,),
    )

    assert (failure.reason, failure.op_id) == ("recompute_failed", "k")
