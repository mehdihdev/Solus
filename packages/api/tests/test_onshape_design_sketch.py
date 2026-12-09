"""Sketch planes and geometry: plan frames to Onshape plane frames, in metres."""

from __future__ import annotations

import math
from typing import Any

import pytest
from solus_api.connectors.onshape_design_sketch import (
    PLANE_FRAMES,
    PlaneMap,
    plane_for_normal,
    plane_offset,
    project,
    sketch_entities,
)
from solus_api.design.types import Frame
from solus_contracts.design.models import Arc, Circle, Line, PlanValidationError, Rect, Slot

Z, X, Y = (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)


def _neg(v: tuple[float, float, float]) -> tuple[float, float, float]:
    return (-v[0], -v[1], -v[2])


def test_plane_table_matches_the_documented_frames() -> None:
    assert PLANE_FRAMES["XY"].u == X and PLANE_FRAMES["XY"].v == Y and PLANE_FRAMES["XY"].n == Z
    assert PLANE_FRAMES["XZ"].u == X and PLANE_FRAMES["XZ"].v == Z
    assert PLANE_FRAMES["XZ"].n == _neg(Y)
    assert PLANE_FRAMES["YZ"].u == Y and PLANE_FRAMES["YZ"].v == Z and PLANE_FRAMES["YZ"].n == X


@pytest.mark.parametrize(
    ("normal", "plane"),
    [(Z, "XY"), (_neg(Z), "XY"), (X, "YZ"), (_neg(X), "YZ"), (Y, "XZ"), (_neg(Y), "XZ")],
)
def test_axis_normals_pick_their_default_plane(
    normal: tuple[float, float, float], plane: str
) -> None:
    assert plane_for_normal(normal, "$.ops[0].support").name == plane


def _tilted(degrees: float) -> tuple[float, float, float]:
    r = math.radians(degrees)
    return (math.sin(r), 0.0, math.cos(r))


def test_a_normal_within_the_tolerance_is_accepted() -> None:
    assert plane_for_normal(_tilted(0.005), "$.ops[0].support").name == "XY"


@pytest.mark.parametrize("degrees", [0.02, 0.5, 45.0])
def test_a_tilted_normal_is_unsupported(degrees: float) -> None:
    with pytest.raises(PlanValidationError) as raised:
        plane_for_normal(_tilted(degrees), "$.ops[3].support")
    assert raised.value.issues[0].path == "$.ops[3].support"
    assert raised.value.issues[0].code == "unsupported_support"


def test_offset_is_measured_along_the_plane_normal() -> None:
    assert plane_offset(PLANE_FRAMES["XY"], (5.0, 5.0, 12.0)) == 12.0
    assert plane_offset(PLANE_FRAMES["XZ"], (0.0, 7.0, 0.0)) == -7.0
    assert plane_offset(PLANE_FRAMES["YZ"], (3.0, 0.0, 0.0)) == 3.0


def test_projection_gives_plane_coordinates() -> None:
    assert project((4.0, 5.0, 6.0), PLANE_FRAMES["XY"]) == (4.0, 5.0)
    assert project((4.0, 5.0, 6.0), PLANE_FRAMES["XZ"]) == (4.0, 6.0)
    assert project((4.0, 5.0, 6.0), PLANE_FRAMES["YZ"]) == (5.0, 6.0)


def _frame(
    origin: tuple[float, float, float], u: tuple[float, float, float], n: tuple[float, float, float]
) -> Frame:
    v = (
        n[1] * u[2] - n[2] * u[1],
        n[2] * u[0] - n[0] * u[2],
        n[0] * u[1] - n[1] * u[0],
    )
    return Frame(origin=origin, u=u, v=v, n=n)


@pytest.mark.parametrize(
    ("frame", "plane", "expected"),
    [
        # top face: sketch (3, 4) is global (3, 4, 12); plane XY has the same axes
        (_frame((0, 0, 12), X, Z), "XY", (3.0, 4.0)),
        # bottom face: v = n x u = -Y, so (3, 4) is global (3, -4, 0)
        (_frame((0, 0, 0), X, _neg(Z)), "XY", (3.0, -4.0)),
        # +X face: u = +Y, v = +Z
        (_frame((10, 0, 0), Y, X), "YZ", (3.0, 4.0)),
        # -X face: u = +Y, v = -Z
        (_frame((0, 0, 0), Y, _neg(X)), "YZ", (3.0, -4.0)),
        # +Y face: u = +X, v = -Z
        (_frame((0, 8, 0), X, Y), "XZ", (3.0, -4.0)),
        # -Y face: u = +X, v = +Z
        (_frame((0, 0, 0), X, _neg(Y)), "XZ", (3.0, 4.0)),
    ],
)
def test_face_frame_points_map_into_the_plane_frame(
    frame: Frame, plane: str, expected: tuple[float, float]
) -> None:
    mapping = PlaneMap.from_frame(frame, PLANE_FRAMES[plane])
    got = mapping.point((3.0, 4.0))
    assert got == pytest.approx(expected, abs=1e-12)


def test_the_identity_map_leaves_points_alone() -> None:
    assert PlaneMap.identity().point((1.5, -2.0)) == (1.5, -2.0)


def _line_entities(
    *geometry: Line | Arc | Circle | Rect | Slot, mapping: PlaneMap | None = None
) -> list[dict[str, Any]]:
    return sketch_entities(geometry, mapping or PlaneMap.identity())


def test_a_line_is_posted_in_metres() -> None:
    (entity,) = _line_entities(Line(id="g1", start=(10.0, 0.0), end=(10.0, 20.0)))
    assert entity["btType"] == "BTMSketchCurveSegment-155"
    assert entity["geometry"]["pntX"] == pytest.approx(0.01)
    assert entity["geometry"]["pntY"] == pytest.approx(0.0)
    assert entity["geometry"]["dirY"] == pytest.approx(1.0)
    assert entity["endParam"] == pytest.approx(0.02)


def test_a_circle_is_a_closed_curve_with_a_centre_id() -> None:
    (entity,) = _line_entities(Circle(id="g1", center=(5.0, -5.0), radius=1.6))
    assert entity["btType"] == "BTMSketchCurve-4"
    assert entity["centerId"] == f"{entity['entityId']}.center"
    assert entity["geometry"]["xCenter"] == pytest.approx(0.005)
    assert entity["geometry"]["yCenter"] == pytest.approx(-0.005)
    assert entity["geometry"]["radius"] == pytest.approx(0.0016)


def test_a_rect_is_four_lines_that_share_vertices() -> None:
    entities = _line_entities(Rect(id="g1", origin=(0.0, 0.0), width=40.0, height=30.0))
    assert len(entities) == 4
    ends = [
        (
            e["geometry"]["pntX"] + e["geometry"]["dirX"] * e["endParam"],
            e["geometry"]["pntY"] + e["geometry"]["dirY"] * e["endParam"],
        )
        for e in entities
    ]
    starts = [(e["geometry"]["pntX"], e["geometry"]["pntY"]) for e in entities]
    assert ends[:-1] == pytest.approx(starts[1:])
    assert ends[-1] == pytest.approx(starts[0])
    assert max(s[0] for s in starts) == pytest.approx(0.04)
    assert max(s[1] for s in starts) == pytest.approx(0.03)


def test_a_slot_is_two_lines_and_two_semicircular_caps() -> None:
    entities = _line_entities(Slot(id="g1", center=(0.0, 0.0), length=20.0, width=6.0))
    kinds = [e["geometry"]["btType"] for e in entities]
    assert kinds == [
        "BTCurveGeometryLine-117",
        "BTCurveGeometryCircle-115",
        "BTCurveGeometryLine-117",
        "BTCurveGeometryCircle-115",
    ]
    caps = [e for e in entities if "startParam" in e and "centerId" in e]
    assert sorted(round(c["geometry"]["xCenter"], 6) for c in caps) == [-0.007, 0.007]
    for cap in caps:
        assert cap["endParam"] - cap["startParam"] == pytest.approx(math.pi)
        assert cap["geometry"]["radius"] == pytest.approx(0.003)


def test_an_arc_keeps_its_counter_clockwise_sweep() -> None:
    (entity,) = _line_entities(Arc(id="g1", center=(0, 0), radius=10.0, start_deg=0, end_deg=90))
    assert entity["startParam"] == pytest.approx(0.0)
    assert entity["endParam"] == pytest.approx(math.pi / 2)
    assert entity["geometry"]["xDir"] == 1


def test_a_mirrored_frame_reverses_an_arc_so_it_stays_the_same_curve() -> None:
    bottom = _frame((0, 0, 0), X, _neg(Z))
    mapping = PlaneMap.from_frame(bottom, PLANE_FRAMES["XY"])
    (entity,) = _line_entities(
        Arc(id="g1", center=(0, 0), radius=10.0, start_deg=0, end_deg=90), mapping=mapping
    )
    # (10, 0) -> (10, 0) and (0, 10) -> (0, -10): counter-clockwise from -90 to 0 degrees
    assert entity["startParam"] == pytest.approx(-math.pi / 2)
    assert entity["endParam"] == pytest.approx(0.0)


def test_entity_ids_are_unique_within_a_sketch() -> None:
    entities = _line_entities(
        Rect(id="g1", origin=(0, 0), width=5, height=5), Circle(id="g2", center=(2, 2), radius=1)
    )
    ids = [e["entityId"] for e in entities]
    assert len(ids) == len(set(ids)) == 5
