"""Assembly ops: insert, move and mate steps (docs/api/onshape-design.md 3.1 and 5)."""

from __future__ import annotations

from typing import Any

import pytest
from onshape_design_twin import TARGET, assembly_plan, local_of, plan_of, run_builders
from solus_api.connectors.onshape_design_compile import compile_plan
from solus_api.design.types import Anchor, MateMove
from solus_contracts.design.models import (
    Body,
    DesignPlan,
    FaceSelector,
    Insert,
    Mate,
    MateSide,
    PlanValidationError,
)

ASM = f"/api/v6/assemblies/d/{TARGET.document_id}/w/{TARGET.workspace_id}/e/{TARGET.assembly_id}"


def _mate_op(plan: DesignPlan) -> Mate:
    op = plan.ops[4]
    assert isinstance(op, Mate)
    return op


def _params(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {p["parameterId"]: p for p in body["feature"]["parameters"]}


def test_insert_move_and_mate_are_the_assembly_steps_in_order() -> None:
    plan, local = assembly_plan()
    compiled = compile_plan(plan, local, TARGET, {})
    assert [(s.kind, s.surface, s.op_id) for s in compiled.steps] == [
        ("sketch", "partstudio", "s1"),
        ("extrude", "partstudio", "p1"),
        ("instance", "assembly", "ins"),
        ("move", "assembly", "m1"),
        ("mate", "assembly", "m1"),
    ]
    assert [s.path for s in compiled.steps[2:]] == [
        f"{ASM}/instances",
        f"{ASM}/occurrencetransforms",
        f"{ASM}/features",
    ]


def test_the_estimate_counts_the_move_refresh_and_the_instance_reads() -> None:
    plan, local = assembly_plan()
    # 1 + (sketch, extrude, instance, mate) + 2 + 2 * 1 move + (1 + 1 instance reads)
    assert compile_plan(plan, local, TARGET, {}).call_estimate == 11


def test_the_instance_is_the_part_the_extrude_created() -> None:
    plan, local = assembly_plan()
    bodies = run_builders(compile_plan(plan, local, TARGET, {}))
    instance = bodies[2]
    assert instance["partId"] == "Pmount"
    assert instance["elementId"] == TARGET.element_id
    assert instance["microversionId"] == "mv2"


def test_inserting_an_existing_part_uses_its_part_id() -> None:
    plan = plan_of(Body(id="base", name="Base", existing=True), Insert(id="i", body="base"))
    compiled = compile_plan(plan, local_of(), TARGET, {"Base": "JHD"})
    assert run_builders(compiled, {"Base": "JHD"})[0]["partId"] == "JHD"


def test_the_move_is_the_preview_transform_exactly_in_metres() -> None:
    plan, local = assembly_plan()
    move = run_builders(compile_plan(plan, local, TARGET, {}))[3]
    assert move["occurrences"] == [{"path": ["I3"]}]
    assert move["isRelative"] is True
    assert move["transform"][3] == pytest.approx(0.005)
    assert move["transform"][7] == pytest.approx(0.0)
    assert move["transform"][11] == pytest.approx(0.005)


def test_the_fastened_mate_queries_two_implicit_connectors_by_anchor_point() -> None:
    plan, local = assembly_plan()
    mate = run_builders(compile_plan(plan, local, TARGET, {}))[4]
    params = _params(mate)
    assert mate["sourceMicroversion"] == "mv4"
    assert mate["feature"]["featureType"] == "mate"
    assert params["mateType"]["value"] == "FASTENED"
    moving, fixed = params["mateConnectorsQuery"]["queries"]
    assert moving["path"] == ["I3"]
    # the moving face's anchor (20, 15, 0), carried by the move (+5, 0, +5) it was posted with
    assert "vector(25, 15, 5) * millimeter" in moving["queryString"]
    assert moving["inferenceType"] == "CENTROID"
    assert fixed["path"] == []
    assert "vector(25, 15, 5) * millimeter" in fixed["queryString"]
    assert "mateOffsetDistanceZ" not in params


def test_a_fixed_instance_is_addressed_by_its_own_occurrence() -> None:
    ident = (1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0)
    face = FaceSelector(normal=(0, 0, 1), near=(0, 0, 0))
    plan = plan_of(
        Body(id="a", name="A", existing=True),
        Body(id="b", name="B", existing=True),
        Insert(id="ia", body="a"),
        Insert(id="ib", body="b"),
        Mate(
            id="m",
            kind="planar",
            moving=MateSide(instance="ia", face=face),
            fixed=MateSide(instance="ib", face=face),
            offset_mm=1.5,
        ),
    )
    anchor = Anchor(kind="plane", point=(1.0, 2.0, 3.0), body="a", normal=(0.0, 0.0, 1.0))
    local = local_of(
        anchors={"$.ops[4].moving.face": anchor, "$.ops[4].fixed.face": anchor},
        moves=(MateMove(mate="m", instance="ia", transform=ident),),
    )
    parts = {"A": "JAA", "B": "JBB"}
    bodies = run_builders(compile_plan(plan, local, TARGET, parts), parts)
    mate = bodies[-1]
    params = _params(mate)
    moving, fixed = params["mateConnectorsQuery"]["queries"]
    assert (moving["path"], fixed["path"]) == (["I1"], ["I2"])
    assert params["mateType"]["value"] == "PLANAR"
    assert params["mateOffsetDistanceZ"]["expression"] == "1.5 mm"


def test_a_mate_of_an_instance_this_plan_did_not_insert_is_refused() -> None:
    plan, local = assembly_plan()
    mate = _mate_op(plan)
    broken = plan_of(
        *plan.ops[:4],
        Mate(
            id="m1",
            kind="fastened",
            moving=MateSide(instance="nope", face=mate.moving.face),
            fixed=mate.fixed,
        ),
    )
    with pytest.raises(PlanValidationError) as raised:
        compile_plan(broken, local, TARGET, {})
    assert raised.value.issues[0].path == "$.ops[4].moving.instance"
    assert raised.value.issues[0].code == "bad_value"


def test_a_mate_without_a_preview_move_is_a_build_error() -> None:
    plan, local = assembly_plan()
    with pytest.raises(ValueError, match="move"):
        compile_plan(plan, local_of(anchors=dict(local.anchors)), TARGET, {})


def test_a_cylinder_face_connector_uses_the_centre_inference() -> None:
    plan, local = assembly_plan()
    anchors = dict(local.anchors)
    anchors["$.ops[4].moving.face"] = Anchor(
        kind="cylinder", point=(20.0, 15.0, 0.0), body="mount", axis=(0.0, 0.0, 1.0), radius_mm=3.0
    )
    revolute = plan_of(
        *plan.ops[:4],
        Mate(
            id="m1",
            kind="revolute",
            moving=_mate_op(plan).moving,
            fixed=_mate_op(plan).fixed,
        ),
    )
    built = run_builders(
        compile_plan(revolute, local_of(anchors, moves=local.mate_moves), TARGET, {})
    )
    queries = _params(built[4])["mateConnectorsQuery"]["queries"]
    assert queries[0]["inferenceType"] == "CENTER"
