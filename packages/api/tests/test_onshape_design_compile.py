"""The plan compiler: ops to ordered Onshape steps and payloads (docs/api/onshape-design.md 5)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from onshape_design_twin import (
    TARGET,
    TOP_FACE,
    TOP_FRAME,
    edge_anchor,
    local_of,
    mount_plan,
    plan_of,
    query_strings,
    run_builders,
)
from solus_api.connectors.onshape_design_compile import compile_plan
from solus_api.design.types import Frame
from solus_contracts.design.models import (
    Body,
    Circle,
    EdgeSelector,
    FaceRef,
    FaceSelector,
    Fillet,
    Hole,
    ImportStep,
    Pad,
    PlaneRef,
    PlanValidationError,
    Pocket,
    Sketch,
)

PARTS = {"Base": "JHD"}


def _params(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {p["parameterId"]: p for p in body["feature"]["parameters"]}


def _mount() -> tuple[Any, list[dict[str, Any]]]:
    plan, local = mount_plan()
    compiled = compile_plan(plan, local, TARGET, {})
    return compiled, run_builders(compiled)


def test_a_mount_plan_compiles_to_the_documented_order() -> None:
    compiled, _ = _mount()
    assert [(s.kind, s.op_id) for s in compiled.steps] == [
        ("sketch", "s1"),
        ("extrude", "p1"),
        ("plane", "s2"),
        ("sketch", "s2"),
        ("extrude", "k1"),
        ("sketch", "h1"),
        ("extrude", "h1"),
        ("sketch", "h1"),
        ("extrude", "h1"),
        ("fillet", "f1"),
        ("chamfer", "c1"),
    ]
    assert all(step.surface == "partstudio" for step in compiled.steps)


def test_the_estimate_follows_the_doc_formula() -> None:
    compiled, _ = _mount()
    # 1 microversion + 1 plane + 10 features + 2 final reads
    assert compiled.call_estimate == 14


def test_every_feature_posts_to_the_part_studio_features_endpoint() -> None:
    compiled, _ = _mount()
    expected = (
        f"/api/v6/partstudios/d/{TARGET.document_id}/w/{TARGET.workspace_id}"
        f"/e/{TARGET.element_id}/features"
    )
    assert {step.path for step in compiled.steps} == {expected}


def test_steps_chain_the_previous_microversion_and_reject_skew() -> None:
    _, bodies = _mount()
    assert [b["sourceMicroversion"] for b in bodies] == [f"mv{i}" for i in range(11)]
    assert all(b["rejectMicroversionSkew"] is True for b in bodies)


def test_the_first_pad_of_a_new_body_is_extrude_new_named_after_the_body() -> None:
    _, bodies = _mount()
    pad = bodies[1]["feature"]
    params = _params(bodies[1])
    assert pad["name"] == "Wrist mount"
    assert params["operationType"]["value"] == "NEW"
    assert params["depth"]["expression"] == "12 mm"
    assert params["entities"]["queries"][0]["featureId"] == "F1"
    assert "booleanScope" not in params


def test_a_sketch_on_the_default_plane_binds_the_default_plane_id() -> None:
    _, bodies = _mount()
    (plane,) = _params(bodies[0])["sketchPlane"]["queries"]
    assert plane == {"btType": "BTMIndividualQuery-138", "deterministicIds": ["JDC"]}


def test_a_face_sketch_goes_on_one_offset_plane_through_the_face() -> None:
    _, bodies = _mount()
    plane = _params(bodies[2])
    assert bodies[2]["feature"]["featureType"] == "cPlane"
    assert plane["offset"]["expression"] == "12 mm"
    assert plane["oppositeDirection"]["value"] is False
    (query,) = _params(bodies[3])["sketchPlane"]["queries"]
    assert query["queryString"] == 'query=qCreatedBy(makeId("F3"), EntityType.FACE);'


def test_the_pocket_removes_from_the_body_this_plan_created() -> None:
    _, bodies = _mount()
    params = _params(bodies[4])
    assert params["operationType"]["value"] == "REMOVE"
    assert params["depth"]["expression"] == "3 mm"
    # cutting into the +Z face runs against the plane normal
    assert params["oppositeDirection"]["value"] is True
    assert params["booleanScope"]["queries"][0]["queryString"] == (
        'query=qCreatedBy(makeId("F2"), EntityType.BODY);'
    )
    assert params["defaultScope"]["value"] is False


def test_the_counterbored_hole_is_two_concentric_sketch_extrude_pairs() -> None:
    _, bodies = _mount()
    hole_sketch, hole_cut, bore_sketch, bore_cut = bodies[5:9]
    # the offset plane is shared with the pocket's sketch, so it is not posted again
    assert hole_sketch["feature"]["featureType"] == "newSketch"
    (hole,) = hole_sketch["feature"]["entities"]
    (bore,) = bore_sketch["feature"]["entities"]
    assert hole["geometry"]["xCenter"] == pytest.approx(0.01)
    assert hole["geometry"]["yCenter"] == pytest.approx(0.005)
    assert hole["geometry"]["radius"] == pytest.approx(0.0016)
    assert bore["geometry"]["xCenter"] == pytest.approx(0.01)
    assert bore["geometry"]["radius"] == pytest.approx(0.003)
    assert _params(hole_cut)["depth"]["expression"] == "8 mm"
    assert _params(bore_cut)["depth"]["expression"] == "2 mm"
    for cut in (hole_cut, bore_cut):
        assert _params(cut)["operationType"]["value"] == "REMOVE"
        assert _params(cut)["oppositeDirection"]["value"] is True


def test_a_through_hole_has_no_depth() -> None:
    plan = plan_of(
        Body(id="base", name="Base", existing=True),
        Hole(
            id="h",
            body="base",
            face=TOP_FACE,
            positions=((1.0, 2.0, 12.0),),
            diameter_mm=4.0,
            through_all=True,
        ),
    )
    compiled = compile_plan(plan, local_of(frames={"h": TOP_FRAME}), TARGET, PARTS)
    cut = run_builders(compiled, PARTS)[-1]
    assert _params(cut)["endBound"]["value"] == "THROUGH_ALL"
    assert "depth" not in _params(cut)
    assert _params(cut)["booleanScope"]["queries"] == [
        {"btType": "BTMIndividualQuery-138", "deterministicIds": ["JHD"]}
    ]


def test_fillet_and_chamfer_query_the_edge_anchor_of_the_created_body() -> None:
    _, bodies = _mount()
    fillet, chamfer = _params(bodies[9]), _params(bodies[10])
    assert fillet["entities"]["queries"][0]["queryString"] == (
        'query=qContainsPoint(qOwnedByBody(qCreatedBy(makeId("F2"), EntityType.BODY), '
        "EntityType.EDGE), vector(0, 0, 6) * millimeter);"
    )
    assert fillet["radius"]["expression"] == "1 mm"
    assert chamfer["entities"]["queries"][0]["queryString"].endswith(
        "vector(40, 0, 6) * millimeter);"
    )
    assert chamfer["width"]["expression"] == "0.5 mm"


def test_existing_parts_are_addressed_by_their_part_id() -> None:
    plan = plan_of(
        Body(id="base", name="Base", existing=True),
        Fillet(id="f", body="base", edges=(EdgeSelector(near=(1.0, 2.0, 3.0)),), radius_mm=1.0),
    )
    local = local_of(anchors={"$.ops[1].edges[0]": edge_anchor((1.0, 2.0, 3.0), "base")})
    compiled = compile_plan(plan, local, TARGET, PARTS)
    (query,) = _params(run_builders(compiled, PARTS)[0])["entities"]["queries"]
    assert 'qTransient("JHD")' in query["queryString"]
    assert compiled.existing_parts == {"base": "JHD"}
    assert compiled.new_bodies == {}


def test_pad_on_an_existing_body_adds_to_that_part() -> None:
    plan = plan_of(
        Body(id="base", name="Base", existing=True),
        Sketch(
            id="s",
            body="base",
            support=PlaneRef(plane="XY"),
            geometry=(Circle(id="g", center=(0.0, 0.0), radius=3.0),),
        ),
        Pad(id="p", sketch="s", length_mm=2.0),
    )
    compiled = compile_plan(plan, local_of(), TARGET, PARTS)
    params = _params(run_builders(compiled, PARTS)[1])
    assert params["operationType"]["value"] == "ADD"
    assert params["booleanScope"]["queries"][0]["deterministicIds"] == ["JHD"]


def test_a_second_pad_on_a_new_body_adds_to_the_created_body() -> None:
    plan = plan_of(
        Body(id="b", name="B"),
        Sketch(
            id="s",
            body="b",
            support=PlaneRef(plane="XY"),
            geometry=(Circle(id="g", center=(0.0, 0.0), radius=3.0),),
        ),
        Pad(id="p1", sketch="s", length_mm=2.0),
        Pad(id="p2", sketch="s", length_mm=1.0),
    )
    compiled = compile_plan(plan, local_of(), TARGET, {})
    bodies = run_builders(compiled)
    assert _params(bodies[1])["operationType"]["value"] == "NEW"
    assert _params(bodies[2])["operationType"]["value"] == "ADD"
    assert 'makeId("F2")' in _params(bodies[2])["booleanScope"]["queries"][0]["queryString"]


def _face_frame(
    origin: tuple[float, float, float], u: tuple[float, float, float], n: tuple[float, float, float]
) -> Frame:
    v = (n[1] * u[2] - n[2] * u[1], n[2] * u[0] - n[0] * u[2], n[0] * u[1] - n[1] * u[0])
    return Frame(origin=origin, u=u, v=v, n=n)


@pytest.mark.parametrize(
    ("frame", "plane_id", "offset", "centre", "flipped"),
    [
        (_face_frame((0, 0, 12), (1, 0, 0), (0, 0, 1)), "JDC", "12 mm", (3.0, 4.0), False),
        (_face_frame((0, 0, -2), (1, 0, 0), (0, 0, -1)), "JDC", "2 mm", (3.0, -4.0), True),
        (_face_frame((10, 0, 0), (0, 1, 0), (1, 0, 0)), "JEC", "10 mm", (3.0, 4.0), False),
        (_face_frame((-5, 0, 0), (0, 1, 0), (-1, 0, 0)), "JEC", "5 mm", (3.0, -4.0), True),
        (_face_frame((0, 8, 0), (1, 0, 0), (0, 1, 0)), "JCC", "8 mm", (3.0, -4.0), True),
        (_face_frame((0, -7, 0), (1, 0, 0), (0, -1, 0)), "JCC", "7 mm", (3.0, 4.0), False),
    ],
)
def test_face_frames_become_default_planes_with_transformed_geometry(
    frame: Frame, plane_id: str, offset: str, centre: tuple[float, float], flipped: bool
) -> None:
    plan = plan_of(
        Body(id="base", name="Base", existing=True),
        Sketch(
            id="s",
            body="base",
            support=FaceRef(face=FaceSelector(normal=frame.n, near=frame.origin)),
            geometry=(Circle(id="g", center=(3.0, 4.0), radius=1.0),),
        ),
        Pad(id="p", sketch="s", length_mm=2.0),
    )
    compiled = compile_plan(plan, local_of(frames={"s": frame}), TARGET, PARTS)
    plane, sketch, pad = run_builders(compiled, PARTS)
    assert _params(plane)["entities"]["queries"][0]["deterministicIds"] == [plane_id]
    assert _params(plane)["offset"]["expression"] == offset
    (circle,) = sketch["feature"]["entities"]
    assert circle["geometry"]["xCenter"] == pytest.approx(centre[0] / 1000)
    assert circle["geometry"]["yCenter"] == pytest.approx(centre[1] / 1000)
    # a pad grows along the face's outward normal; flip when that opposes the plane normal
    assert _params(pad)["oppositeDirection"]["value"] is flipped


def test_a_face_on_a_default_plane_needs_no_construction_plane() -> None:
    frame = _face_frame((0, 0, 0), (1, 0, 0), (0, 0, 1))
    plan = plan_of(
        Body(id="base", name="Base", existing=True),
        Sketch(
            id="s",
            body="base",
            support=FaceRef(face=TOP_FACE),
            geometry=(Circle(id="g", center=(0.0, 0.0), radius=1.0),),
        ),
    )
    compiled = compile_plan(plan, local_of(frames={"s": frame}), TARGET, PARTS)
    assert [s.kind for s in compiled.steps] == ["sketch"]


def test_an_offset_plane_is_posted_once_per_distinct_plane_and_offset() -> None:
    def sketch(name: str, offset: float) -> Sketch:
        return Sketch(
            id=name,
            body="base",
            support=PlaneRef(plane="XY", offset_mm=offset),
            geometry=(Circle(id="g", center=(0.0, 0.0), radius=1.0),),
        )

    plan = plan_of(
        Body(id="base", name="Base", existing=True),
        sketch("a", 5.0),
        sketch("b", 5.0),
        sketch("c", 6.0),
    )
    compiled = compile_plan(plan, local_of(), TARGET, PARTS)
    assert [s.kind for s in compiled.steps].count("plane") == 2


def test_a_tilted_face_is_unsupported() -> None:
    tilted = Frame(origin=(0, 0, 0), u=(1, 0, 0), v=(0, 0.9998, -0.02), n=(0, 0.02, 0.9998))
    plan = plan_of(
        Body(id="base", name="Base", existing=True),
        Sketch(
            id="s",
            body="base",
            support=FaceRef(face=TOP_FACE),
            geometry=(Circle(id="g", center=(0.0, 0.0), radius=1.0),),
        ),
    )
    with pytest.raises(PlanValidationError) as raised:
        compile_plan(plan, local_of(frames={"s": tilted}), TARGET, PARTS)
    assert raised.value.issues[0].path == "$.ops[1].support"
    assert raised.value.issues[0].code == "unsupported_support"


def test_a_tilted_hole_face_is_unsupported() -> None:
    tilted = Frame(origin=(0, 0, 0), u=(1, 0, 0), v=(0, 0.9998, -0.02), n=(0, 0.02, 0.9998))
    plan = plan_of(
        Body(id="base", name="Base", existing=True),
        Hole(
            id="h",
            body="base",
            face=TOP_FACE,
            positions=((0.0, 0.0, 0.0),),
            diameter_mm=3.0,
            through_all=True,
        ),
    )
    with pytest.raises(PlanValidationError) as raised:
        compile_plan(plan, local_of(frames={"h": tilted}), TARGET, PARTS)
    assert raised.value.issues[0].path == "$.ops[1].face"
    assert raised.value.issues[0].code == "unsupported_support"


def test_no_plan_text_or_plan_id_reaches_any_query_string() -> None:
    plan = plan_of(
        Body(id="zqbody", name="ZQNAME", label="ZQLABEL"),
        Sketch(
            id="zqsketch",
            body="zqbody",
            support=PlaneRef(plane="XY"),
            geometry=(Circle(id="zqgeom", center=(0.0, 0.0), radius=3.0),),
            label="ZQSKETCHLABEL",
        ),
        Pad(id="zqpad", sketch="zqsketch", length_mm=2.0, label="ZQPADLABEL"),
        Fillet(
            id="zqfillet",
            body="zqbody",
            edges=(EdgeSelector(near=(0.0, 0.0, 1.0)),),
            radius_mm=0.5,
        ),
    )
    local = local_of(anchors={"$.ops[3].edges[0]": edge_anchor((0.0, 0.0, 1.0), "zqbody")})
    strings = query_strings(run_builders(compile_plan(plan, local, TARGET, {})))
    assert strings
    for text in ("zq", "ZQ"):
        assert all(text not in s for s in strings)


def test_a_body_named_with_query_syntax_stays_out_of_queries() -> None:
    name = 'x"); qEverything(EntityType.BODY); ("'
    plan = plan_of(
        Body(id="b", name=name),
        Sketch(
            id="s",
            body="b",
            support=PlaneRef(plane="XY"),
            geometry=(Circle(id="g", center=(0.0, 0.0), radius=3.0),),
        ),
        Pad(id="p1", sketch="s", length_mm=2.0),
        Pocket(id="k", sketch="s", depth_mm=1.0),
    )
    bodies = run_builders(compile_plan(plan, local_of(), TARGET, {}))
    assert bodies[1]["feature"]["name"] == name  # a name is JSON data, never a query
    assert all("qEverything" not in s and 'x"' not in s for s in query_strings(bodies))
    json.dumps(bodies)


def test_unsupported_ops_are_refused_at_their_path() -> None:
    plan = plan_of(Body(id="b", name="B"), ImportStep(id="i", path="a.step", name="A"))
    with pytest.raises(PlanValidationError) as raised:
        compile_plan(plan, local_of(), TARGET, {})
    assert raised.value.issues[0].path == "$.ops[1].op"
    assert raised.value.issues[0].code == "unsupported_op"


def test_an_existing_body_that_is_not_in_the_part_studio_is_not_found() -> None:
    plan = plan_of(Body(id="b", name="Ghost", existing=True))
    with pytest.raises(PlanValidationError) as raised:
        compile_plan(plan, local_of(), TARGET, PARTS)
    assert raised.value.issues[0].path == "$.ops[0].name"
    assert raised.value.issues[0].code == "object_not_found"


def test_a_missing_anchor_is_a_build_error() -> None:
    plan = plan_of(
        Body(id="base", name="Base", existing=True),
        Fillet(id="f", body="base", edges=(EdgeSelector(near=(1.0, 2.0, 3.0)),), radius_mm=1.0),
    )
    with pytest.raises(ValueError, match="anchor"):
        compile_plan(plan, local_of(), TARGET, PARTS)


def test_taper_is_refused_rather_than_built_wrong() -> None:
    plan = plan_of(
        Body(id="b", name="B"),
        Sketch(
            id="s",
            body="b",
            support=PlaneRef(plane="XY"),
            geometry=(Circle(id="g", center=(0.0, 0.0), radius=3.0),),
        ),
        Pad(id="p", sketch="s", length_mm=2.0, taper_deg=5.0),
    )
    with pytest.raises(PlanValidationError) as raised:
        compile_plan(plan, local_of(), TARGET, {})
    assert raised.value.issues[0].path == "$.ops[2].taper_deg"
    assert raised.value.issues[0].code == "unsupported_taper"


def test_a_symmetric_through_all_pocket_is_refused() -> None:
    plan = plan_of(
        Body(id="b", name="Base", existing=True),
        Sketch(
            id="s",
            body="b",
            support=PlaneRef(plane="XY"),
            geometry=(Circle(id="g", center=(0.0, 0.0), radius=3.0),),
        ),
        Pocket(id="k", sketch="s", through_all=True, direction="symmetric"),
    )
    with pytest.raises(PlanValidationError) as raised:
        compile_plan(plan, local_of(), TARGET, PARTS)
    assert raised.value.issues[0].code == "unsupported_direction"


def test_symmetric_and_reversed_pads() -> None:
    def pad(direction: str) -> dict[str, Any]:
        plan = plan_of(
            Body(id="b", name="Base", existing=True),
            Sketch(
                id="s",
                body="b",
                support=PlaneRef(plane="XY"),
                geometry=(Circle(id="g", center=(0.0, 0.0), radius=3.0),),
            ),
            Pad(id="p", sketch="s", length_mm=2.0, direction=direction),
        )
        return _params(run_builders(compile_plan(plan, local_of(), TARGET, PARTS), PARTS)[1])

    assert pad("symmetric")["endBound"]["value"] == "SYMMETRIC"
    assert pad("reversed")["oppositeDirection"]["value"] is True
    assert pad("normal")["oppositeDirection"]["value"] is False


def test_a_plane_sketch_uses_the_documented_plane_frames() -> None:
    plan = plan_of(
        Body(id="b", name="Base", existing=True),
        Sketch(
            id="s",
            body="b",
            support=PlaneRef(plane="XZ", offset_mm=-4.0),
            geometry=(Circle(id="g", center=(3.0, 4.0), radius=1.0),),
        ),
        Pad(id="p", sketch="s", length_mm=2.0),
    )
    plane, sketch, pad = run_builders(compile_plan(plan, local_of(), TARGET, PARTS), PARTS)
    assert _params(plane)["entities"]["queries"][0]["deterministicIds"] == ["JCC"]
    assert _params(plane)["offset"]["expression"] == "4 mm"
    assert _params(plane)["oppositeDirection"]["value"] is True
    # a plane sketch is posted as drawn: x, y are the plane's own axes
    assert sketch["feature"]["entities"][0]["geometry"]["xCenter"] == pytest.approx(0.003)
    assert _params(pad)["oppositeDirection"]["value"] is False


def test_bad_target_ids_are_refused() -> None:
    plan = plan_of(Body(id="b", name="Base", existing=True))
    bad = type(TARGET)(document_id="../x", workspace_id="w" * 24, element_id="e" * 24)
    with pytest.raises(ValueError, match="Onshape ids"):
        compile_plan(plan, local_of(), bad, PARTS)


def test_assembly_ops_need_an_assembly_target() -> None:
    from solus_contracts.design.models import Insert

    plan = plan_of(Body(id="b", name="Base", existing=True), Insert(id="i", body="b"))
    no_assembly = type(TARGET)(document_id="d" * 24, workspace_id="w" * 24, element_id="e" * 24)
    with pytest.raises(PlanValidationError) as raised:
        compile_plan(plan, local_of(), no_assembly, PARTS)
    assert raised.value.issues[0].code == "missing_field"
