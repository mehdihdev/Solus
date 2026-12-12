"""`build_local`: a DesignPlan trial-built on the stored STEP exports (SOLUSDEV-331 T3, ADR-047.2).

The plans here are what SOL would send; the reference parts are written through XCAF so they
round-trip exactly like an Onshape export."""

from __future__ import annotations

import math
import tempfile
import time
from pathlib import Path

import pytest
from occ_fixtures import assembly_step_of, box, drilled, slotted_block, step_of
from solus_api.design.occ_build import build_local
from solus_api.design.occ_step import StepError
from solus_api.design.types import DesignOpFailedError, Frame, LocalBuild
from solus_contracts.design import models as m

WRIST = box((0, 0, 0), (40, 30, 12))
STUDIO = step_of({"Wrist_Roll": WRIST})
TOP = m.FaceSelector(normal=(0, 0, 1), near=(20, 15, 12))
CAMERA_TOP = m.FaceSelector(normal=(0, 0, 1), near=(20, 15, 17))
CAMERA_TOP_AWAY_FROM_BORE = m.FaceSelector(normal=(0, 0, 1), near=(10, 10, 17))


def _plan(*ops: m.Op) -> m.DesignPlan:
    return m.DesignPlan(schema_version=1, title="t", document="d", ops=ops)


def _camera_mount() -> m.DesignPlan:
    return _plan(
        m.Body(id="mount", name="Camera mount"),
        m.Sketch(
            id="base",
            body="mount",
            support=m.PlaneRef(plane="XY", offset_mm=12.0),
            geometry=(m.Rect(id="r", origin=(0, 0), width=40, height=30),),
        ),
        m.Pad(id="plate", sketch="base", length_mm=5.0),
        m.Sketch(
            id="lens",
            body="mount",
            support=m.FaceRef(face=CAMERA_TOP),
            geometry=(m.Circle(id="c", center=(20, 15), radius=4.0),),
        ),
        m.Pocket(id="bore", sketch="lens", through_all=True),
        m.Hole(
            id="screws",
            body="mount",
            face=CAMERA_TOP_AWAY_FROM_BORE,
            positions=((5.0, 5.0, 17.0), (35.0, 5.0, 17.0)),
            diameter_mm=3.0,
            through_all=True,
            counterbore=m.Counterbore(diameter_mm=6.0, depth_mm=2.0),
        ),
        m.Fillet(
            id="round",
            body="mount",
            edges=(m.EdgeSelector(near=(0, 0, 14.5), direction=(0, 0, 1)),),
            radius_mm=2.0,
        ),
    )


def _failure(
    plan: m.DesignPlan, studio: str = STUDIO, assembly: str | None = None
) -> DesignOpFailedError:
    with pytest.raises(DesignOpFailedError) as raised:
        build_local(plan, studio, assembly)
    return raised.value


def test_camera_mount_builds_with_exact_volumes() -> None:
    build = build_local(_camera_mount(), STUDIO)

    plate = 40 * 30 * 5.0
    bore = math.pi * 16.0 * 5.0
    screw = math.pi * 9.0 * 2.0 + math.pi * 2.25 * 3.0
    corner = (1.0 - math.pi / 4.0) * 4.0 * 5.0
    mount = plate - bore - 2 * screw - corner
    assert build.metrics["bodies"][0]["volume_mm3"] == pytest.approx(mount, rel=1e-6)
    assert build.metrics["volume_mm3"] == pytest.approx(14400.0 + mount, rel=1e-6)
    assert build.metrics["bbox_mm"]["min"] == pytest.approx([0, 0, 0])
    assert build.metrics["bbox_mm"]["max"] == pytest.approx([40, 30, 17])
    assert build.metrics["interference"] == {"count": 0, "pairs": []}
    # SOLUSDEV-332: its screws go straight down into the solid, hole-free block below.
    assert build.warnings == ("hole_blocked:mount",)


def test_camera_mount_records_frames_and_an_anchor_per_selector() -> None:
    build = build_local(_camera_mount(), STUDIO)

    assert set(build.frames) == {"base", "lens", "screws"}
    assert build.frames["lens"].origin == pytest.approx((0, 0, 17))
    assert set(build.anchors) == {"$.ops[3].support.face", "$.ops[5].face", "$.ops[6].edges[0]"}
    top = build.anchors["$.ops[3].support.face"]
    assert (top.kind, top.body) == ("plane", "mount")
    assert top.normal == pytest.approx((0, 0, 1))
    assert top.point[2] == pytest.approx(17.0)
    assert 0 < top.point[0] < 40
    assert 0 < top.point[1] < 30
    edge = build.anchors["$.ops[6].edges[0]"]
    assert edge.kind == "edge"
    assert edge.point == pytest.approx((0, 0, 14.5), abs=1e-6)


def test_result_is_immutable_and_pure() -> None:
    before = sorted(Path(tempfile.gettempdir()).glob("solus-occ-*"))

    build = build_local(_camera_mount(), STUDIO)

    assert isinstance(build, LocalBuild)
    with pytest.raises(TypeError):
        build.anchors["x"] = build.anchors["$.ops[3].support.face"]  # type: ignore[index]
    assert sorted(Path(tempfile.gettempdir()).glob("solus-occ-*")) == before


def test_ten_op_plan_builds_well_under_two_seconds() -> None:
    plan = _camera_mount()
    start = time.perf_counter()

    build_local(plan, STUDIO)

    assert time.perf_counter() - start < 2.0


def test_edit_an_existing_part_with_holes_on_its_face() -> None:
    plan = _plan(
        m.Body(id="roll", name="Wrist_Roll", existing=True),
        m.Hole(
            id="h1",
            body="roll",
            face=TOP,
            positions=((10.0, 10.0, 12.0), (30.0, 10.0, 12.0)),
            diameter_mm=4.0,
            depth_mm=6.0,
        ),
    )

    build = build_local(plan, STUDIO)

    assert build.metrics["volume_mm3"] == pytest.approx(14400.0 - 2 * math.pi * 4.0 * 6.0, rel=1e-6)
    assert build.metrics["bodies"][0]["id"] == "roll"
    assert build.anchors["$.ops[1].face"].body == "roll"


@pytest.mark.parametrize(
    ("second", "reason", "path"),
    [
        ((10.0, 10.0, 12.0), "position_in_face_opening", "$.ops[2].positions[0]"),
        ((0.5, 15.0, 12.0), "hole_crosses_face_edge", "$.ops[2].positions[0]"),
        ((60.0, 15.0, 12.0), "position_outside_face", "$.ops[2].positions[0]"),
    ],
)
def test_hole_placement_failures(
    second: tuple[float, float, float], reason: str, path: str
) -> None:
    plan = _plan(
        m.Body(id="roll", name="Wrist_Roll", existing=True),
        m.Hole(
            id="h1",
            body="roll",
            face=TOP,
            positions=((10.0, 10.0, 12.0),),
            diameter_mm=4.0,
            depth_mm=6.0,
        ),
        m.Hole(id="h2", body="roll", face=TOP, positions=(second,), diameter_mm=2.0, depth_mm=3.0),
    )

    failure = _failure(plan)

    assert (failure.reason, failure.op_id, failure.path) == (reason, "h2", path)


def test_a_new_pad_into_a_reference_part_is_interference() -> None:
    plan = _plan(
        m.Body(id="mount", name="Mount"),
        m.Sketch(
            id="s",
            body="mount",
            support=m.PlaneRef(plane="XY", offset_mm=6.0),
            geometry=(m.Rect(id="r", origin=(0, 0), width=10, height=10),),
        ),
        m.Pad(id="p", sketch="s", length_mm=10.0),
    )

    build = build_local(plan, STUDIO)

    assert build.metrics["interference"]["count"] == 1
    pair = build.metrics["interference"]["pairs"][0]
    assert (pair["a"], pair["b"]) == ("Wrist_Roll", "Mount")
    assert pair["volume_mm3"] == pytest.approx(600.0)
    # SOLUSDEV-332: the new body is inside the existing part, a misfit the build refuses
    assert build.warnings == ("interference_present", "enters_part:mount")


def test_selector_with_no_match_and_an_ambiguous_one() -> None:
    far = m.Hole(
        id="h",
        body="roll",
        face=m.FaceSelector(normal=(0, 0, 1), near=(20, 15, 50)),
        positions=((10.0, 10.0, 12.0),),
        diameter_mm=4.0,
        depth_mm=3.0,
    )
    plan = _plan(m.Body(id="roll", name="Wrist_Roll", existing=True), far)
    twin = _plan(
        m.Body(id="roll", name="Slotted", existing=True),
        m.Hole(
            id="h",
            body="roll",
            face=TOP,
            positions=((10.0, 10.0, 12.0),),
            diameter_mm=2.0,
            depth_mm=3.0,
        ),
    )

    no_match = _failure(plan)
    ambiguous = _failure(twin, step_of({"Slotted": slotted_block()}))

    assert (no_match.reason, no_match.path) == ("selector_no_match", "$.ops[1].face")
    assert (ambiguous.reason, ambiguous.path) == ("selector_ambiguous", "$.ops[1].face")


def test_unknown_existing_part_is_object_not_found() -> None:
    failure = _failure(_plan(m.Body(id="x", name="Nope", existing=True)))

    assert (failure.reason, failure.op_id) == ("object_not_found", "x")


def test_inconsistent_sketch_names_the_constraint_path() -> None:
    plan = _plan(
        m.Body(id="mount", name="Mount"),
        m.Sketch(
            id="s",
            body="mount",
            support=m.PlaneRef(plane="XY"),
            geometry=(m.Rect(id="r", origin=(0, 0), width=40, height=30),),
            constraints=(m.Constraint(kind="length", refs=("r.bottom",), value=50.0),),
        ),
    )

    failure = _failure(plan)

    assert (failure.reason, failure.op_id, failure.path) == (
        "sketch_inconsistent",
        "s",
        "$.ops[1].constraints[0]",
    )


@pytest.mark.parametrize(
    ("plane", "bbox_min", "bbox_max"),
    [
        ("XY", [1, 2, 3], [2, 3, 7]),
        ("XZ", [1, -7, 2], [2, -3, 3]),
        ("YZ", [3, 1, 2], [7, 2, 3]),
    ],
)
def test_every_plane_of_the_table_lands_where_the_doc_says(
    plane: str, bbox_min: list[float], bbox_max: list[float]
) -> None:
    plan = _plan(
        m.Body(id="b", name="B"),
        m.Sketch(
            id="s",
            body="b",
            support=m.PlaneRef(plane=plane, offset_mm=3.0),
            geometry=(m.Rect(id="r", origin=(1, 2), width=1, height=1),),
        ),
        m.Pad(id="p", sketch="s", length_mm=4.0),
    )

    build = build_local(plan, STUDIO)

    box_ = build.metrics["bodies"][0]["bbox_mm"]
    assert box_["min"] == pytest.approx(bbox_min, abs=1e-6)
    assert box_["max"] == pytest.approx(bbox_max, abs=1e-6)


def test_face_support_frames_follow_the_face_frame_rule() -> None:
    def frame_for(normal: tuple[float, float, float], near: tuple[float, float, float]) -> Frame:
        plan = _plan(
            m.Body(id="roll", name="Wrist_Roll", existing=True),
            m.Sketch(
                id="s",
                body="roll",
                support=m.FaceRef(face=m.FaceSelector(normal=normal, near=near)),
                geometry=(m.Rect(id="r", origin=(0, 0), width=1, height=1),),
            ),
        )
        return build_local(plan, STUDIO).frames["s"]

    top = frame_for((0, 0, 1), (20, 15, 12))
    side = frame_for((1, 0, 0), (40, 15, 6))

    assert [*top.origin, *top.u, *top.v] == pytest.approx([0, 0, 12, 1, 0, 0, 0, 1, 0])
    assert [*side.origin, *side.u, *side.v] == pytest.approx([40, 0, 0, 0, 1, 0, 0, 0, 1])


def test_anchor_of_a_face_with_a_hole_avoids_the_hole() -> None:
    drilled_part = drilled(WRIST, (20, 15, -1), (0, 0, 1), 6.0, 14.0)
    plan = _plan(
        m.Body(id="roll", name="Plate", existing=True),
        m.Sketch(
            id="s",
            body="roll",
            support=m.FaceRef(face=m.FaceSelector(normal=(0, 0, 1), near=(35, 15, 12))),
            geometry=(m.Rect(id="r", origin=(0, 0), width=1, height=1),),
        ),
    )

    build = build_local(plan, step_of({"Plate": drilled_part}))

    x, y, z = build.anchors["$.ops[1].support.face"].point
    assert z == pytest.approx(12.0)
    assert math.hypot(x - 20, y - 15) > 6.0


LID_PLAN = (
    m.Body(id="lid", name="Lid", existing=True),
    m.Insert(id="i1", body="lid"),
)
FRAME = box((0, 0, 0), (50, 50, 10))
ASSEMBLY = assembly_step_of([("Frame", FRAME, (100, 0, 0))])
LID_STUDIO = step_of({"Lid": box((0, 0, 0), (20, 20, 5))})


def test_fastened_mate_emits_the_move_and_assembly_anchors() -> None:
    plan = _plan(
        *LID_PLAN,
        m.Mate(
            id="seat",
            kind="fastened",
            moving=m.MateSide(
                instance="i1", face=m.FaceSelector(normal=(0, 0, -1), near=(10, 10, 0))
            ),
            fixed=m.MateSide(
                part="Frame", face=m.FaceSelector(normal=(0, 0, 1), near=(125, 25, 10))
            ),
            offset_mm=1.0,
        ),
    )

    build = build_local(plan, LID_STUDIO, ASSEMBLY)

    (move,) = build.mate_moves
    assert (move.mate, move.instance) == ("seat", "i1")
    assert move.transform == pytest.approx((1, 0, 0, 115, 0, 1, 0, 15, 0, 0, 1, 11, 0, 0, 0, 1))
    assert build.anchors["$.ops[2].fixed.face"].body == "part:Frame"
    assert build.anchors["$.ops[2].moving.face"].body == "lid"
    assert build.metrics["interference"]["count"] == 0
    assert build.metrics["bbox_mm"]["max"] == pytest.approx([150, 50, 16])


def test_revolute_mate_uses_cylindrical_faces() -> None:
    studio = step_of(
        {"Lid": drilled(box((0, 0, 0), (20, 20, 5)), (10, 10, -1), (0, 0, 1), 3.0, 7.0)}
    )
    assembly = assembly_step_of(
        [("Frame", drilled(FRAME, (25, 25, -1), (0, 0, 1), 3.0, 12.0), (100, 0, 0))]
    )
    plan = _plan(
        *LID_PLAN,
        m.Mate(
            id="hinge",
            kind="revolute",
            moving=m.MateSide(
                instance="i1", face=m.FaceSelector(normal=(0, 0, 1), near=(10, 10, 2.5))
            ),
            fixed=m.MateSide(
                part="Frame", face=m.FaceSelector(normal=(0, 0, 1), near=(125, 25, 5))
            ),
        ),
    )

    build = build_local(plan, studio, assembly)

    assert build.anchors["$.ops[2].moving.face"].kind == "cylinder"
    assert build.mate_moves[0].transform == pytest.approx(
        (1, 0, 0, 115, 0, 1, 0, 15, 0, 0, 1, 2.5, 0, 0, 0, 1)
    )


def test_mate_against_a_missing_assembly_is_object_not_found() -> None:
    plan = _plan(
        *LID_PLAN,
        m.Mate(
            id="seat",
            kind="fastened",
            moving=m.MateSide(
                instance="i1", face=m.FaceSelector(normal=(0, 0, -1), near=(10, 10, 0))
            ),
            fixed=m.MateSide(
                part="Frame", face=m.FaceSelector(normal=(0, 0, 1), near=(125, 25, 10))
            ),
        ),
    )

    assert _failure(plan, LID_STUDIO, None).reason == "object_not_found"


def test_malformed_and_oversized_exports_are_refused_with_a_clear_error() -> None:
    plan = _plan(m.Body(id="b", name="B"))

    with pytest.raises(StepError):
        build_local(plan, "this is not a STEP file")
    with pytest.raises(StepError):
        build_local(plan, STUDIO, "garbage")


def test_a_plan_with_a_part_op_the_engine_does_not_run_is_refused() -> None:
    plan = _plan(m.Body(id="b", name="B"), m.Save(id="save"))

    assert _failure(plan).reason == "unsupported_op"


def test_an_unexpected_engine_error_is_reported_as_a_failed_op(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from solus_api.design import occ_build

    def boom(*_args: object) -> None:
        raise RuntimeError("secret geometry text")

    monkeypatch.setitem(occ_build._RUNNERS, m.Body, boom)

    failure = _failure(_plan(m.Body(id="b", name="B")))

    assert (failure.reason, failure.op_id) == ("recompute_failed", "b")
    assert "secret" not in str(failure)


DRILLED = step_of(
    {
        "Wrist_Roll": drilled(
            drilled(box((0, 0, 0), (40, 30, 12)), (15.95, 15, 0), (0, 0, 1), 1.6, 12),
            (24.05, 15, 0),
            (0, 0, 1),
            1.6,
            12,
        )
    }
)


def _plate_on_top(*centres: tuple[float, float]) -> m.DesignPlan:
    return _plan(
        m.Body(id="plate", name="Plate"),
        m.Sketch(
            id="s",
            body="plate",
            support=m.PlaneRef(plane="XY", offset_mm=12.0),
            geometry=(
                m.Rect(id="r", origin=(10, 5), width=20, height=20),
                *(m.Circle(id=f"h{i}", center=c, radius=1.6) for i, c in enumerate(centres)),
            ),
        ),
        m.Pad(id="p", sketch="s", length_mm=3.0),
    )


def test_the_preview_says_whether_a_plates_holes_meet_the_parts_holes() -> None:
    # SOLUSDEV-332: the Onshape API route judges the fit exactly as FreeCAD does.
    aligned = build_local(_plate_on_top((15.95, 15), (24.05, 15)), DRILLED)
    blocked = build_local(_plate_on_top((13.5, 15), (26.5, 15)), DRILLED)

    assert aligned.warnings == ()
    (contact,) = aligned.metrics["fit"]["bodies"][0]["contacts"]
    assert {h["status"] for h in contact["holes"]} == {"aligned"}
    assert blocked.warnings == ("hole_blocked:plate", "not_fastened:plate")
