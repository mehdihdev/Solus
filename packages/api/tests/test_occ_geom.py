"""Low-level OpenCascade helpers of the local preview (SOLUSDEV-331 T3, ADR-047.2)."""

from __future__ import annotations

import math
from typing import Any

import pytest
from occ_fixtures import box, cylinder, drilled
from solus_api.design import occ_geom as g
from solus_api.design.types import DesignOpFailedError


def test_volume_and_bbox_of_a_box() -> None:
    shape = box((1, 2, 3), (4, 5, 6))

    assert g.volume(shape) == pytest.approx(120.0)
    low, high = g.bbox(shape)
    assert low == pytest.approx((1, 2, 3), abs=1e-6)
    assert high == pytest.approx((5, 7, 9), abs=1e-6)


def test_vector_helpers() -> None:
    assert g.cross((1, 0, 0), (0, 1, 0)) == (0, 0, 1)
    assert g.unit((0, 3, 4)) == pytest.approx((0, 0.6, 0.8))
    assert g.parallel_angle_deg((0, 0, 1), (0, 0, -1)) == pytest.approx(0.0, abs=1e-9)
    assert g.angle_deg((1, 0, 0), (0, 1, 0)) == pytest.approx(90.0)


def test_entities_are_enumerated_once() -> None:
    shape = box((0, 0, 0), (1, 1, 1))

    assert len(g.faces_of(shape)) == 6
    assert len(g.edges_of(shape)) == 12
    assert len(g.solids_of(shape)) == 1


def test_fuse_merges_coplanar_faces() -> None:
    joined = g.fuse(box((0, 0, 0), (10, 10, 5)), box((10, 0, 0), (10, 10, 5)))

    assert len(g.faces_of(joined)) == 6
    assert g.volume(joined) == pytest.approx(1000.0)


def test_cut_removes_volume() -> None:
    cut = g.cut(box((0, 0, 0), (10, 10, 10)), cylinder((5, 5, -1), (0, 0, 1), 2.0, 12.0))

    assert g.volume(cut) == pytest.approx(1000.0 - math.pi * 4.0 * 10.0, rel=1e-6)


def test_common_volume_of_overlapping_and_touching_boxes() -> None:
    a = box((0, 0, 0), (10, 10, 10))

    assert g.common_volume(a, box((5, 5, 5), (10, 10, 10))) == pytest.approx(125.0)
    assert g.common_volume(a, box((10, 0, 0), (10, 10, 10))) == pytest.approx(0.0, abs=1e-9)


def test_settle_accepts_a_single_solid_and_refuses_an_empty_or_split_result() -> None:
    solid = box((0, 0, 0), (1, 1, 1))
    assert g.volume(g.settle(solid, "p", "pad")) == pytest.approx(1.0)

    split = g.fuse_raw(solid, box((5, 5, 5), (1, 1, 1)))
    with pytest.raises(DesignOpFailedError) as raised:
        g.settle(split, "p", "pad")
    assert raised.value.reason == "invalid_shape"
    assert raised.value.op_id == "p"


def test_face_normal_is_outward_for_every_face_of_a_box() -> None:
    shape = box((0, 0, 0), (2, 4, 6))

    normals = sorted(tuple(round(c) for c in g.face_normal(f)) for f in g.faces_of(shape))

    assert normals == sorted([(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)])


def test_interior_point_avoids_a_hole_at_the_centroid() -> None:
    plate = drilled(box((0, 0, 0), (40, 30, 5)), (20, 15, -1), (0, 0, 1), 6.0, 7.0)
    top = next(f for f in g.faces_of(plate) if g.face_normal(f)[2] > 0.9)

    x, y, z = g.interior_point(top)

    assert z == pytest.approx(5.0)
    assert math.hypot(x - 20, y - 15) > 6.0
    assert 0 < x < 40
    assert 0 < y < 30


def test_edge_midpoint_and_tangent() -> None:
    shape = box((0, 0, 0), (10, 10, 10))
    edge = next(e for e in g.edges_of(shape) if g.distance_to(e, (5, 0, 0)) < 1e-6)

    assert g.edge_midpoint(edge) == pytest.approx((5, 0, 0), abs=1e-6)
    assert g.parallel_angle_deg(g.edge_tangent_near(edge, (5, 0, 0)), (1, 0, 0)) < 1e-6


def test_transformed_applies_a_row_major_matrix() -> None:
    moved = g.transformed(
        box((0, 0, 0), (1, 1, 1)), (1, 0, 0, 10, 0, 1, 0, 20, 0, 0, 1, 30, 0, 0, 0, 1)
    )

    low, _high = g.bbox(moved)
    assert low == pytest.approx((10, 20, 30), abs=1e-6)


def test_prism_taper_narrows_in_the_extrusion_direction() -> None:
    base = g.rect_face((0, 0, 0), (1, 0, 0), (0, 1, 0), 10.0, 10.0)

    straight = g.prism(base, (0, 0, 1), 5.0, 0.0)
    drafted = g.prism(base, (0, 0, 1), 5.0, 10.0)

    assert g.volume(straight) == pytest.approx(500.0)
    side_end = 10.0 - 2.0 * 5.0 * math.tan(math.radians(10.0))
    expected = 5.0 / 3.0 * (100.0 + side_end**2 + 10.0 * side_end)
    assert g.volume(drafted) == pytest.approx(expected, rel=1e-4)
    assert g.bbox(drafted)[1][2] == pytest.approx(5.0, abs=1e-4)


def test_vertices_centroid_outline_and_boundary_membership() -> None:
    plate = drilled(box((0, 0, 0), (40, 30, 5)), (20, 15, -1), (0, 0, 1), 3.0, 7.0)
    top = next(f for f in g.faces_of(plate) if g.face_normal(f)[2] > 0.9)

    assert len(g.vertices_of(box((0, 0, 0), (1, 1, 1)))) == 8
    assert g.face_centroid(top) == pytest.approx((20, 15, 5), abs=1e-6)
    assert not g.point_in_face(top, (20, 15, 5))  # in the opening
    assert g.point_in_face(g.outline_face(top), (20, 15, 5))
    assert not g.point_in_face(top, (0, 15, 5))  # on the rim: strict
    assert g.point_in_face(top, (0, 15, 5), boundary=True)


def test_settle_refuses_a_null_shape() -> None:
    from OCP.TopoDS import TopoDS_Shape

    with pytest.raises(DesignOpFailedError) as raised:
        g.settle(TopoDS_Shape(), "p", "pad")

    assert raised.value.reason == "recompute_failed"


def test_a_failed_boolean_raises_when_a_gate_reads_it(monkeypatch: pytest.MonkeyPatch) -> None:
    # SOLUSDEV-332 Phase 4: the fit gate fails closed, as the FreeCAD add-on does.
    class Failed:
        def __getattr__(self, _name: str) -> Any:
            return lambda *_a: False

    monkeypatch.setattr(g, "BRepAlgoAPI_Common", Failed)
    a = box((0, 0, 0), (10, 10, 10))
    assert g.common_volume(a, a) == 0.0
    with pytest.raises(DesignOpFailedError):
        g.common_volume(a, a, strict=True)
