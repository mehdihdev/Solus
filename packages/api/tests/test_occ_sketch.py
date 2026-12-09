"""Sketch frames and profile solids of the local preview (Onshape plan 1 and 4.2)."""

from __future__ import annotations

import math

import pytest
from solus_api.design import occ_geom as g
from solus_api.design import occ_sketch as sk
from solus_api.design.types import Frame
from solus_contracts.design import models as m


def _sketch(*geometry: m.Geometry) -> m.Sketch:
    return m.Sketch(id="s", body="b", support=m.PlaneRef(plane="XY"), geometry=geometry)


def _extrude(*geometry: m.Geometry, length: float = 5.0, taper: float = 0.0) -> object:
    frame = sk.plane_frame("XY", 0.0)
    faces = sk.profile_faces(_sketch(*geometry), frame)
    return sk.extrude_profile(faces, frame.n, length, taper)


@pytest.mark.parametrize(
    ("plane", "u", "v", "n"),
    [
        ("XY", (1, 0, 0), (0, 1, 0), (0, 0, 1)),
        ("XZ", (1, 0, 0), (0, 0, 1), (0, -1, 0)),
        ("YZ", (0, 1, 0), (0, 0, 1), (1, 0, 0)),
    ],
)
def test_plane_table_axes_and_offset_along_the_normal(
    plane: str, u: tuple[float, ...], v: tuple[float, ...], n: tuple[float, ...]
) -> None:
    frame = sk.plane_frame(plane, 3.0)

    assert (frame.u, frame.v, frame.n) == (u, v, n)
    assert frame.origin == tuple(3.0 * c for c in n)


def test_sketch_point_one_two_lands_where_the_table_says() -> None:
    assert sk.lift(sk.plane_frame("XY", 0.0), (1, 2)) == (1.0, 2.0, 0.0)
    assert sk.lift(sk.plane_frame("XZ", 0.0), (1, 2)) == (1.0, 0.0, 2.0)
    assert sk.lift(sk.plane_frame("YZ", 0.0), (1, 2)) == (0.0, 1.0, 2.0)


def test_rect_circle_and_slot_profiles_have_their_areas() -> None:
    rect = _extrude(m.Rect(id="r", origin=(0, 0), width=10, height=4))
    disc = _extrude(m.Circle(id="c", center=(0, 0), radius=2.0))
    slot = _extrude(m.Slot(id="t", center=(0, 0), length=20.0, width=4.0))

    assert g.volume(rect) == pytest.approx(200.0)
    assert g.volume(disc) == pytest.approx(math.pi * 4.0 * 5.0, rel=1e-9)
    assert g.volume(slot) == pytest.approx((16.0 * 4.0 + math.pi * 4.0) * 5.0, rel=1e-9)


def test_loose_lines_and_an_arc_are_chained_into_a_closed_profile() -> None:
    half_disc = _extrude(
        m.Arc(id="a", center=(0, 0), radius=5.0, start_deg=0.0, end_deg=180.0),
        m.Line(id="l", start=(-5, 0), end=(5, 0)),
    )
    triangle = _extrude(
        m.Line(id="l1", start=(0, 0), end=(10, 0)),
        m.Line(id="l3", start=(0, 10), end=(0, 0)),
        m.Line(id="l2", start=(10, 0), end=(0, 10)),
    )

    assert g.volume(half_disc) == pytest.approx(math.pi * 25.0 / 2.0 * 5.0, rel=1e-9)
    assert g.volume(triangle) == pytest.approx(50.0 * 5.0)


def test_a_profile_inside_another_is_a_hole() -> None:
    plate = _extrude(
        m.Rect(id="r", origin=(0, 0), width=20, height=20),
        m.Circle(id="c", center=(10, 10), radius=3.0),
    )

    assert g.volume(plate) == pytest.approx((400.0 - math.pi * 9.0) * 5.0, rel=1e-9)


def test_an_open_profile_is_refused() -> None:
    frame = sk.plane_frame("XY", 0.0)

    with pytest.raises(sk.ProfileError):
        sk.profile_faces(_sketch(m.Line(id="l", start=(0, 0), end=(5, 0))), frame)


def test_extrusion_follows_the_direction_and_offset() -> None:
    frame = Frame(origin=(0, 0, 0), u=(1, 0, 0), v=(0, 1, 0), n=(0, 0, 1))
    faces = sk.profile_faces(_sketch(m.Rect(id="r", origin=(0, 0), width=2, height=2)), frame)

    down = sk.extrude_profile(faces, (0, 0, -1), 4.0, 0.0)
    lifted = sk.extrude_profile(faces, (0, 0, 1), 4.0, 0.0, start=(0, 0, 10))

    assert g.bbox(down)[0][2] == pytest.approx(-4.0, abs=1e-6)
    assert g.bbox(lifted)[0][2] == pytest.approx(10.0, abs=1e-6)


def test_taper_narrows_the_profile() -> None:
    plain = _extrude(m.Rect(id="r", origin=(0, 0), width=10, height=10))
    drafted = _extrude(m.Rect(id="r", origin=(0, 0), width=10, height=10), taper=5.0)

    assert g.volume(drafted) < g.volume(plain)
