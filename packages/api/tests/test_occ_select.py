"""Geometry selectors, face frames and anchors (SOLUSDEV-331 T3; FreeCAD plan 3.4, Onshape 4.4)."""

from __future__ import annotations

import math

import pytest
from occ_fixtures import boss_block, box, drilled, slotted_block
from solus_api.design import occ_geom as g
from solus_api.design import occ_select as s

BLOCK = box((0, 0, 0), (40, 30, 12))


def test_resolves_the_planar_face_by_outward_normal_and_nearest_point() -> None:
    face = s.resolve_face(BLOCK, (0, 0, 1), (20, 15, 12))

    assert g.face_normal(face) == pytest.approx((0, 0, 1))
    assert g.volume(BLOCK) == pytest.approx(14400.0)


def test_normal_may_be_off_by_less_than_five_degrees() -> None:
    tilted = (math.sin(math.radians(4)), 0.0, math.cos(math.radians(4)))

    assert g.face_normal(s.resolve_face(BLOCK, tilted, (20, 15, 12))) == pytest.approx((0, 0, 1))


def test_far_point_is_no_match() -> None:
    with pytest.raises(s.SelectorError) as raised:
        s.resolve_face(BLOCK, (0, 0, 1), (20, 15, 30))

    assert raised.value.reason == "selector_no_match"


def test_wrong_normal_is_no_match() -> None:
    with pytest.raises(s.SelectorError) as raised:
        s.resolve_face(BLOCK, (0, 0, 1), (0, 15, 6))

    assert raised.value.reason == "selector_no_match"


def test_two_equally_near_faces_are_ambiguous() -> None:
    with pytest.raises(s.SelectorError) as raised:
        s.resolve_face(slotted_block(), (0, 0, 1), (20, 15, 12))

    assert raised.value.reason == "selector_ambiguous"


def test_edge_resolution_by_point_and_direction() -> None:
    edge = s.resolve_edge(BLOCK, (0, 0, 6), (0, 0, 1), 1.0)

    assert g.edge_midpoint(edge) == pytest.approx((0, 0, 6), abs=1e-6)


def test_edge_near_a_corner_is_ambiguous_without_direction_and_unique_with_it() -> None:
    with pytest.raises(s.SelectorError) as raised:
        s.resolve_edge(BLOCK, (0, 0, 12), None, 1.0)
    assert raised.value.reason == "selector_ambiguous"

    edge = s.resolve_edge(BLOCK, (0, 0, 12), (1, 0, 0), 1.0)
    assert g.edge_midpoint(edge) == pytest.approx((20, 0, 12), abs=1e-6)


def test_edge_far_away_is_no_match() -> None:
    with pytest.raises(s.SelectorError) as raised:
        s.resolve_edge(BLOCK, (20, 15, 6), None, 1.0)

    assert raised.value.reason == "selector_no_match"


@pytest.mark.parametrize(
    ("normal", "near", "origin", "u", "v"),
    [
        ((0, 0, 1), (20, 15, 12), (0, 0, 12), (1, 0, 0), (0, 1, 0)),
        ((0, 0, -1), (20, 15, 0), (0, 0, 0), (1, 0, 0), (0, -1, 0)),
        ((0, 1, 0), (20, 30, 6), (0, 30, 0), (1, 0, 0), (0, 0, -1)),
        ((1, 0, 0), (40, 15, 6), (40, 0, 0), (0, 1, 0), (0, 0, 1)),
        ((-1, 0, 0), (0, 15, 6), (0, 0, 0), (0, 1, 0), (0, 0, -1)),
    ],
)
def test_face_frame_rule_including_the_x_exception(
    normal: tuple[float, float, float],
    near: tuple[float, float, float],
    origin: tuple[float, float, float],
    u: tuple[float, float, float],
    v: tuple[float, float, float],
) -> None:
    frame = s.face_frame(s.resolve_face(BLOCK, normal, near))

    assert frame.origin == pytest.approx(origin, abs=1e-9)
    assert frame.u == pytest.approx(u, abs=1e-9)
    assert frame.v == pytest.approx(v, abs=1e-9)
    assert frame.n == pytest.approx(normal, abs=1e-9)


def test_plane_anchor_is_interior_and_carries_the_outward_normal() -> None:
    anchor = s.face_anchor(s.resolve_face(BLOCK, (0, 0, 1), (20, 15, 12)), "mount")

    assert anchor.kind == "plane"
    assert anchor.body == "mount"
    assert anchor.normal == pytest.approx((0, 0, 1))
    x, y, z = anchor.point
    assert z == pytest.approx(12.0)
    assert 0.0 < x < 40.0
    assert 0.0 < y < 30.0


def test_plane_anchor_of_a_drilled_face_stays_out_of_the_hole() -> None:
    plate = drilled(BLOCK, (20, 15, 0), (0, 0, 1), 5.0, 12.0)
    anchor = s.face_anchor(s.resolve_face(plate, (0, 0, 1), (35, 15, 12)), "mount")

    assert math.hypot(anchor.point[0] - 20, anchor.point[1] - 15) > 5.0


def test_edge_anchor_is_the_midpoint_with_the_tangent() -> None:
    anchor = s.edge_anchor(s.resolve_edge(BLOCK, (0, 0, 6), (0, 0, 1), 1.0), "mount")

    assert anchor.kind == "edge"
    assert anchor.point == pytest.approx((0, 0, 6), abs=1e-6)
    assert g.parallel_angle_deg(anchor.axis or (0, 0, 0), (0, 0, 1)) < 1e-6


def test_cylinder_resolution_picks_the_face_whose_axis_matches() -> None:
    plate = drilled(BLOCK, (10, 10, -1), (0, 0, 1), 3.0, 14.0)

    face = s.resolve_cylinder(plate, (0, 0, 1), (10, 10, 6))
    anchor = s.cylinder_anchor(face, "mount")

    assert anchor.kind == "cylinder"
    assert anchor.radius_mm == pytest.approx(3.0)
    assert g.parallel_angle_deg(anchor.axis or (0, 0, 0), (0, 0, 1)) < 1e-6
    assert math.hypot(anchor.point[0] - 10, anchor.point[1] - 10) == pytest.approx(3.0, abs=1e-6)


def test_cylinder_resolution_rejects_a_perpendicular_axis_and_a_far_point() -> None:
    plate = drilled(BLOCK, (10, 10, -1), (0, 0, 1), 3.0, 14.0)

    with pytest.raises(s.SelectorError):
        s.resolve_cylinder(plate, (1, 0, 0), (10, 10, 6))
    with pytest.raises(s.SelectorError):
        s.resolve_cylinder(plate, (0, 0, 1), (30, 25, 6))


def test_match_edge_finds_the_same_edge_on_another_shape() -> None:
    other = boss_block()
    edge = s.resolve_edge(BLOCK, (0, 0, 6), (0, 0, 1), 1.0)

    assert g.edge_midpoint(s.match_edge(edge, other)) == pytest.approx((0, 0, 6), abs=1e-6)


def test_selector_point_is_near_projected_onto_the_face_plane() -> None:
    face = s.resolve_face(BLOCK, (0, 0, 1), (20, 15, 12))

    assert s.plane_point(face, (7, 8, 12.4)) == pytest.approx((7, 8, 12), abs=1e-9)


def test_two_distinct_equally_near_holes_are_ambiguous() -> None:
    plate = drilled(
        drilled(BLOCK, (10, 15, -1), (0, 0, 1), 3.0, 14.0), (16, 15, -1), (0, 0, 1), 3.0, 14.0
    )

    with pytest.raises(s.SelectorError) as raised:
        s.resolve_cylinder(plate, (0, 0, 1), (13, 15, 6))

    assert raised.value.reason == "selector_ambiguous"
