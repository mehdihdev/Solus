"""SOLUSDEV-331 - mounting features recognised from a STEP's faces (live finding: SOL could not find
"the two M3 hex-nut recesses" on the SO-101 wrist from raw planar/cylindrical face lists, so it
asked the user to open the file). Pure geometry on plain tuples: no FreeCAD needed here."""

import math

import pytest

from ..solus.addon.SolusFreeCAD import recognize as rz


def _hex_faces(
    center: tuple[float, float, float], across_flats: float, depth: float, *, phase_deg: float = 0
) -> list[rz.PlanarFace]:
    """The six inward-facing walls of a hexagonal pocket whose axis is +Z, opening at z=top."""
    cx, cy, cz = center
    apothem = across_flats / 2
    faces = []
    for k in range(6):
        angle = math.radians(phase_deg + 60 * k)
        out = (math.cos(angle), math.sin(angle), 0.0)
        # A pocket wall's outward (material-to-void) normal points INTO the pocket: toward the axis.
        normal = (-out[0], -out[1], 0.0)
        mid = (cx + apothem * out[0], cy + apothem * out[1], cz)
        side = (-out[1], out[0], 0.0)
        half = apothem / math.sqrt(3)
        vertices = [
            (mid[0] + s * half * side[0], mid[1] + s * half * side[1], cz + h)
            for s in (-1, 1)
            for h in (0.0, depth)
        ]
        faces.append(
            rz.PlanarFace(
                normal=normal, centroid=(mid[0], mid[1], cz + depth / 2), vertices=tuple(vertices)
            )
        )
    return faces


def _hole(
    point: tuple[float, float, float], radius: float, z0: float, z1: float, *, concave: bool = True
) -> rz.CylinderFace:
    vertices = ((point[0] + radius, point[1], z0), (point[0] + radius, point[1], z1))
    return rz.CylinderFace(
        axis_point=point, axis=(0.0, 0.0, 1.0), radius=radius, vertices=vertices, concave=concave
    )


def test_a_hexagonal_pocket_is_one_recess_with_its_center_axis_and_size() -> None:
    walls = _hex_faces((10.0, 5.0, 2.0), 5.6, 2.5, phase_deg=15)

    (recess,) = rz.hex_recesses(walls)

    assert recess["center_mm"] == pytest.approx([10.0, 5.0, 3.25], abs=1e-6)
    assert [abs(v) for v in recess["axis"]] == pytest.approx([0, 0, 1], abs=1e-6)
    assert recess["across_flats_mm"] == pytest.approx(5.6, abs=1e-6)
    assert recess["depth_mm"] == pytest.approx(2.5, abs=1e-6)
    assert recess["fits"] == "M3 nut"


@pytest.mark.parametrize(("af", "nut"), [(4.0, "M2 nut"), (5.0, "M2.5 nut"), (7.0, "M4 nut")])
def test_the_nut_size_is_named_from_across_flats(af: float, nut: str) -> None:
    (recess,) = rz.hex_recesses(_hex_faces((0, 0, 0), af + 0.3, 3))

    assert recess["fits"] == nut


def test_two_recesses_are_two_and_stray_faces_are_ignored() -> None:
    stray = rz.PlanarFace(
        normal=(0.0, 0.0, 1.0), centroid=(50.0, 50.0, 0.0), vertices=((49, 49, 0), (51, 51, 0))
    )
    faces = [*_hex_faces((0, 0, 0), 5.5, 3), *_hex_faces((0, 8.1, 0), 5.5, 3), stray]

    recesses = rz.hex_recesses(faces)

    assert sorted(r["center_mm"][1] for r in recesses) == pytest.approx([0.0, 8.1], abs=1e-6)


def test_a_square_pocket_is_not_a_hex_recess() -> None:
    walls = [
        rz.PlanarFace(
            normal=n,
            centroid=(-2.75 * n[0], -2.75 * n[1], 1.5),
            vertices=((-2.75 * n[0], -2.75 * n[1], 0), (-2.75 * n[0], -2.75 * n[1], 3)),
        )
        for n in ((1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, -1.0, 0.0))
    ]

    assert rz.hex_recesses(walls) == []


def test_a_hole_reports_its_diameter_depth_and_fastener() -> None:
    (hole,) = rz.holes([_hole((3.0, 4.0, 0.0), 1.7, 0.0, 6.0)])

    assert hole["diameter_mm"] == pytest.approx(3.4)
    assert hole["depth_mm"] == pytest.approx(6.0)
    assert hole["center_mm"] == pytest.approx([3.0, 4.0, 3.0])
    assert hole["fits"] == "M3 clearance"


def test_a_split_cylinder_is_one_hole_and_a_boss_is_not_a_hole() -> None:
    halves = [_hole((0, 0, 0), 1.0, 0, 4), _hole((0, 0, 0), 1.0, 0, 4)]
    boss = _hole((20, 0, 0), 1.0, 0, 4, concave=False)

    found = rz.holes([*halves, boss])

    assert len(found) == 1 and found[0]["diameter_mm"] == pytest.approx(2.0)
    assert found[0]["fits"] == "M2 clearance"


def test_a_recess_names_the_hole_on_its_axis() -> None:
    walls = _hex_faces((0, 0, 0), 5.6, 2.5)
    hole = rz.holes([_hole((0, 0, -4), 1.7, -4, 0)])

    (recess,) = rz.hex_recesses(walls, hole)

    assert recess["through_hole_diameter_mm"] == pytest.approx(3.4)


def test_large_bores_are_not_listed_as_fastener_holes() -> None:
    assert rz.holes([_hole((0, 0, 0), 12.0, 0, 5)]) == []


def test_output_is_capped() -> None:
    many = [_hole((float(i) * 10, 0, 0), 1.7, 0, 3) for i in range(rz.MAX_HOLES + 5)]

    assert len(rz.holes(many)) == rz.MAX_HOLES


def test_a_concave_fillet_is_not_a_hole() -> None:
    """Live finding on the SO-101 wrist: rounded inside edges are concave cylinder patches; a hole
    wraps (nearly) the whole circle, a fillet a quarter of it."""
    fillet = rz.CylinderFace(
        axis_point=(0.0, 0.0, 0.0),
        axis=(0.0, 1.0, 0.0),
        radius=0.75,
        vertices=((0.75, 0.0, 0.0), (0.75, 20.0, 0.0)),
        concave=True,
        sweep_rad=math.pi / 2,
    )
    halves = [
        rz.CylinderFace(
            (5.0, 0.0, 0.0),
            (0.0, 0.0, 1.0),
            1.7,
            ((6.7, 0, 0), (6.7, 0, 3)),
            True,
            sweep_rad=math.pi,
        )
        for _ in range(2)
    ]

    found = rz.holes([fillet, *halves])

    assert [h["diameter_mm"] for h in found] == [pytest.approx(3.4)]


def test_recognition_checks_the_deadline_in_its_loops() -> None:
    """Security review: recognition is quadratic in faces, so it must stop at the call's deadline
    instead of tying up FreeCAD's GUI thread on a hostile STEP."""

    class ExpiredError(Exception):
        pass

    calls = {"n": 0}

    def check() -> None:
        calls["n"] += 1
        if calls["n"] > 3:
            raise ExpiredError

    walls = [face for i in range(10) for face in _hex_faces((float(i) * 20, 0, 0), 5.6, 3)]
    with pytest.raises(ExpiredError):
        rz.hex_recesses(walls, check=check)
    calls["n"] = 0
    with pytest.raises(ExpiredError):
        rz.holes([_hole((float(i) * 10, 0, 0), 1.7, 0, 3) for i in range(10)], check=check)


def test_wall_pairs_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rz, "MAX_WALL_PAIRS", 30)
    walls = [face for i in range(20) for face in _hex_faces((i * 20.0, 0, 0), 5.6, 3)]

    assert len(rz._opposite_walls(walls)) == 30
