"""Fastener holes and hex nut recesses recognised from face tuples (FreeCAD `recognize.py` port)."""

from __future__ import annotations

import math

import pytest
from solus_api.design import occ_recognize as r

Vec = tuple[float, float, float]


def _bore(
    radius: float, *, concave: bool = True, sweep: float = 2 * math.pi, at: Vec = (0, 0, 0)
) -> r.Bore:
    top = (at[0] + radius, at[1], at[2] + 6.0)
    bottom = (at[0] + radius, at[1], at[2] - 6.0)
    return r.Bore(
        axis_point=at,
        axis=(0, 0, 1),
        radius=radius,
        vertices=(top, bottom),
        concave=concave,
        sweep_rad=sweep,
    )


def _hex_walls(across: float, height: float = 3.0) -> list[r.Wall]:
    walls = []
    for k in range(6):
        theta = math.radians(60 * k)
        out = (math.cos(theta), math.sin(theta), 0.0)
        tangent = (-out[1], out[0], 0.0)
        side = across / math.sqrt(3.0) / 2.0
        centroid = (out[0] * across / 2, out[1] * across / 2, height / 2)
        vertices = tuple(
            (
                out[0] * across / 2 + tangent[0] * s,
                out[1] * across / 2 + tangent[1] * s,
                z,
            )
            for s in (-side, side)
            for z in (0.0, height)
        )
        walls.append(r.Wall(normal=(-out[0], -out[1], 0.0), centroid=centroid, vertices=vertices))
    return walls


def test_a_full_concave_bore_is_a_hole() -> None:
    (hole,) = r.holes([_bore(1.6)])

    assert hole["diameter_mm"] == pytest.approx(3.2)
    assert hole["axis"] == [0.0, 0.0, 1.0]
    assert hole["center"] == pytest.approx([0, 0, 0])
    assert hole["depth_mm"] == pytest.approx(12.0)


def test_split_halves_of_one_bore_merge_into_one_hole() -> None:
    halves = [_bore(1.6, sweep=math.pi), _bore(1.6, sweep=math.pi)]

    assert len(r.holes(halves)) == 1


def test_bosses_oversize_bores_and_short_arcs_are_not_holes() -> None:
    assert r.holes([_bore(1.6, concave=False)]) == []
    assert r.holes([_bore(10.0)]) == []
    assert r.holes([_bore(1.6, sweep=math.pi / 2)]) == []


def test_holes_are_sorted_and_bounded() -> None:
    many = [_bore(1.5, at=(10.0 * i, 0, 0)) for i in range(50)]

    found = r.holes([_bore(3.0, at=(500, 0, 0)), *many])

    assert len(found) == r.MAX_HOLES
    assert found[0]["diameter_mm"] == pytest.approx(3.0)


def test_six_walls_around_an_axis_are_a_hex_recess() -> None:
    (recess,) = r.hex_recesses(_hex_walls(5.5))

    assert recess["across_flats_mm"] == pytest.approx(5.5)
    assert recess["axis"] == [0.0, 0.0, 1.0]
    assert recess["center"] == pytest.approx([0, 0, 1.5])


def test_four_walls_or_a_wrong_size_are_not_a_hex_recess() -> None:
    assert r.hex_recesses(_hex_walls(5.5)[:4]) == []
    assert r.hex_recesses(_hex_walls(20.0)) == []
    assert r.hex_recesses([]) == []
