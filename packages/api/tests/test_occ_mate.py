"""insert and mate of the local preview (Onshape plan 3.1 alignment, ADR-047.8)."""

from __future__ import annotations

import pytest
from occ_fixtures import assembly_step_of, box, drilled, step_of
from solus_api.design import occ_dress, occ_mate, occ_ops, occ_step
from solus_api.design import occ_geom as g
from solus_api.design.occ_state import BuildState
from solus_api.design.types import DesignOpFailedError, MateMove
from solus_contracts.design import models as m

LID = box((0, 0, 0), (20, 20, 5))
HOLED_LID = drilled(LID, (10, 10, -1), (0, 0, 1), 3.0, 7.0)
FRAME = box((0, 0, 0), (50, 50, 10))
HOLED_FRAME = drilled(FRAME, (25, 25, -1), (0, 0, 1), 3.0, 12.0)

FLAT = m.Body(id="lid", name="Lid", existing=True)
INSERT = m.Insert(id="i1", body="lid")
BOTTOM = m.FaceSelector(normal=(0, 0, -1), near=(10, 10, 0))
TOP_OF_LID = m.FaceSelector(normal=(0, 0, 1), near=(10, 10, 5))
FRAME_TOP = m.FaceSelector(normal=(0, 0, 1), near=(125, 25, 10))


def _play(
    *ops: m.Op, lid: object = LID, frame: object = FRAME, with_assembly: bool = True
) -> BuildState:
    plan = m.DesignPlan(schema_version=1, title="t", document="d", ops=ops)
    parts = [(p.name, p.shape) for p in occ_step.read_parts(step_of({"Lid": lid}))]
    assembly = []
    if with_assembly:
        text = assembly_step_of([("Frame", frame, (100, 0, 0))])
        assembly = [(p.name, p.shape) for p in occ_step.read_parts(text)]
    state = BuildState.create(plan, parts, assembly)
    runners = {**occ_ops.RUNNERS, **occ_dress.RUNNERS, **occ_mate.RUNNERS}
    for op in ops:
        runners[type(op)](state, op)
    return state


def _mate(kind: str, moving: m.FaceSelector, fixed: m.FaceSelector, **extra: object) -> m.Mate:
    return m.Mate(
        id="m1",
        kind=kind,
        moving=m.MateSide(instance="i1", face=moving),
        fixed=m.MateSide(part="Frame", face=fixed),
        **extra,  # type: ignore[arg-type]
    )


def _failure(*ops: m.Op, **kwargs: object) -> DesignOpFailedError:
    with pytest.raises(DesignOpFailedError) as raised:
        _play(*ops, **kwargs)  # type: ignore[arg-type]
    return raised.value


def test_insert_copies_the_body_at_its_part_studio_position() -> None:
    state = _play(FLAT, INSERT)

    instance = state.instances["i1"]
    assert (instance.body, instance.name) == ("lid", "Lid")
    assert g.volume(instance.shape) == pytest.approx(2000.0)
    assert g.bbox(instance.shape)[0] == pytest.approx((0, 0, 0), abs=1e-6)


def test_insert_of_a_body_with_no_geometry_fails() -> None:
    failure = _failure(m.Body(id="lid", name="Empty"), INSERT)

    assert (failure.reason, failure.op_id) == ("invalid_shape", "i1")


def test_fastened_mate_seats_the_face_with_a_gap_along_the_fixed_normal() -> None:
    state = _play(FLAT, INSERT, _mate("fastened", BOTTOM, FRAME_TOP, offset_mm=1.0))

    (move,) = state.moves
    assert isinstance(move, MateMove)
    assert (move.mate, move.instance) == ("m1", "i1")
    assert move.transform == pytest.approx((1, 0, 0, 115, 0, 1, 0, 15, 0, 0, 1, 11, 0, 0, 0, 1))
    low, high = g.bbox(state.instances["i1"].shape)
    assert low == pytest.approx((115, 15, 11), abs=1e-6)
    assert high == pytest.approx((135, 35, 16), abs=1e-6)


def test_face_normals_are_turned_to_oppose() -> None:
    state = _play(FLAT, INSERT, _mate("fastened", TOP_OF_LID, FRAME_TOP))

    low, high = g.bbox(state.instances["i1"].shape)
    assert (low[2], high[2]) == pytest.approx((10.0, 15.0), abs=1e-6)
    assert ((low[0] + high[0]) / 2, (low[1] + high[1]) / 2) == pytest.approx((125, 25), abs=1e-6)


def test_revolute_mate_makes_the_hole_axes_coaxial() -> None:
    selector = m.FaceSelector(normal=(0, 0, 1), near=(10, 10, 2.5))
    fixed = m.FaceSelector(normal=(0, 0, 1), near=(125, 25, 5))
    state = _play(
        FLAT, INSERT, _mate("revolute", selector, fixed), lid=HOLED_LID, frame=HOLED_FRAME
    )

    low, high = g.bbox(state.instances["i1"].shape)
    assert ((low[0] + high[0]) / 2, (low[1] + high[1]) / 2) == pytest.approx((125, 25), abs=1e-6)
    assert low[2] == pytest.approx(2.5, abs=1e-6)  # the two near points share an axial position


def test_every_selector_has_an_anchor_in_its_bodys_frame() -> None:
    state = _play(FLAT, INSERT, _mate("fastened", BOTTOM, FRAME_TOP))

    moving, fixed = state.anchors["$.ops[2].moving.face"], state.anchors["$.ops[2].fixed.face"]
    assert (moving.kind, moving.body) == ("plane", "lid")
    assert moving.normal == pytest.approx((0, 0, -1))
    assert (fixed.kind, fixed.body) == ("plane", "part:Frame")
    assert fixed.point[2] == pytest.approx(10.0)
    assert 100 < fixed.point[0] < 150


def test_cylinder_anchors_for_a_revolute_mate() -> None:
    selector = m.FaceSelector(normal=(0, 0, 1), near=(10, 10, 2.5))
    fixed = m.FaceSelector(normal=(0, 0, 1), near=(125, 25, 5))
    state = _play(
        FLAT, INSERT, _mate("cylindrical", selector, fixed), lid=HOLED_LID, frame=HOLED_FRAME
    )

    anchor = state.anchors["$.ops[2].fixed.face"]
    assert (anchor.kind, anchor.radius_mm, anchor.body) == ("cylinder", 3.0, "part:Frame")


def test_a_second_mate_sees_the_moved_instance() -> None:
    other = m.Insert(id="i2", body="lid")
    second = m.Mate(
        id="m2",
        kind="fastened",
        moving=m.MateSide(instance="i2", face=BOTTOM),
        fixed=m.MateSide(instance="i1", face=m.FaceSelector(normal=(0, 0, 1), near=(125, 25, 15))),
        offset_mm=0.0,
    )
    first = _mate("fastened", BOTTOM, FRAME_TOP)

    state = _play(FLAT, INSERT, other, first, second)

    assert [mv.mate for mv in state.moves] == ["m1", "m2"]
    assert state.anchors["$.ops[4].fixed.face"].body == "lid"
    assert g.bbox(state.instances["i2"].shape)[0][2] == pytest.approx(15.0, abs=1e-6)


def test_unknown_assembly_part_and_missing_assembly_fail() -> None:
    ghost = m.Mate(
        id="m1",
        kind="fastened",
        moving=m.MateSide(instance="i1", face=BOTTOM),
        fixed=m.MateSide(part="Ghost", face=FRAME_TOP),
    )

    assert _failure(FLAT, INSERT, ghost).reason == "object_not_found"
    assert (
        _failure(FLAT, INSERT, _mate("fastened", BOTTOM, FRAME_TOP), with_assembly=False).reason
        == "object_not_found"
    )


def test_selector_failures_name_their_side() -> None:
    far = m.FaceSelector(normal=(0, 0, 1), near=(125, 25, 80))

    failure = _failure(FLAT, INSERT, _mate("fastened", BOTTOM, far))

    assert (failure.reason, failure.path) == ("selector_no_match", "$.ops[2].fixed.face")
