"""Mounting features recognised from a part's faces: fastener holes and hex nut recesses.

A raw list of planar and cylindrical faces does not say "a 3.2 mm hole" or "an M3 hex-nut recess
5.5 mm across"; SOL needs that to design against a real part. This is the FreeCAD add-on's
recogniser (`SolusFreeCAD/recognize.py`), ported onto plain tuples so it is tested without OCP.

Conventions: a face normal is the solid's outward normal, so the walls of a pocket and the wall of
a hole face INTO the void (toward the feature's axis). Bosses and prisms that stick out face away
and are not reported.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from solus_api.design import occ_geom as g
from solus_api.design.types import Vec3

MAX_HOLES = 40
MAX_HEX_RECESSES = 20
#: Bound on the quadratic wall matching (candidate wall pairs kept).
MAX_WALL_PAIRS = 2000
#: Fastener-sized holes only (mm diameter); larger bores are bearings, shafts and cut-outs.
HOLE_DIAMETER_RANGE = (1.0, 7.0)
#: Across-flats of the hex pockets worth reporting (mm): M2 nuts up to oversized M4 pockets.
ACROSS_FLATS_RANGE = (3.0, 9.0)
_PARALLEL = 0.999
_SIXTY = 0.5
_ANGLE_TOL = 0.02
_SAME_POINT_MM = 0.3
_SAME_SIZE_MM = 0.3
_COAXIAL_MM = 0.05
_SAME_RADIUS_MM = 0.01
#: A hole wraps most of its circle; a concave fillet wraps 90-180 degrees.
_HOLE_MIN_SWEEP = 1.25 * math.pi
_DECIMALS = 3


@dataclass(frozen=True)
class Wall:
    normal: Vec3
    centroid: Vec3
    vertices: tuple[Vec3, ...]


@dataclass(frozen=True)
class Bore:
    axis_point: Vec3
    axis: Vec3
    radius: float
    vertices: tuple[Vec3, ...]
    concave: bool  # the wall faces its axis: a hole, not a boss
    sweep_rad: float = 2 * math.pi


def _round(values: Sequence[float]) -> list[float]:
    return [round(float(v), _DECIMALS) + 0.0 for v in values]


def _canonical(axis: Vec3) -> Vec3:
    """One sign per axis line, so a feature reads the same whichever face came first."""
    for component in (axis[2], axis[1], axis[0]):
        if abs(component) > 1e-9:
            return axis if component > 0 else g.scale(axis, -1.0)
    return axis


def _span(vertices: Sequence[Vec3], origin: Vec3, axis: Vec3) -> tuple[float, float]:
    ts = [g.dot(g.sub(v, origin), axis) for v in vertices] or [0.0]
    return min(ts), max(ts)


def _same_cylinder(a: Bore, b: Bore) -> bool:
    axis = g.unit(a.axis)
    off = g.sub(b.axis_point, a.axis_point)
    lateral = g.norm(g.sub(off, g.scale(axis, g.dot(off, axis))))
    return (
        abs(g.dot(axis, g.unit(b.axis))) > _PARALLEL
        and abs(a.radius - b.radius) < _SAME_RADIUS_MM
        and lateral < _COAXIAL_MM
    )


def _hole_entry(group: Sequence[Bore]) -> dict[str, Any]:
    first = group[0]
    axis = _canonical(g.unit(first.axis))
    t0, t1 = _span([v for bore in group for v in bore.vertices], first.axis_point, axis)
    centre = g.add(first.axis_point, g.scale(axis, (t0 + t1) / 2.0))
    return {
        "kind": "hole",
        "diameter_mm": round(2.0 * first.radius, _DECIMALS),
        "axis": _round(axis),
        "center": _round(centre),
        "depth_mm": round(t1 - t0, _DECIMALS),
    }


def holes(bores: Sequence[Bore]) -> list[dict[str, Any]]:
    """Fastener-sized holes: split cylinder faces merged, bosses dropped, at most MAX_HOLES."""
    low, high = HOLE_DIAMETER_RANGE
    groups: list[list[Bore]] = []
    for bore in bores:
        if not bore.concave or not low <= 2.0 * bore.radius <= high:
            continue
        group = next((x for x in groups if _same_cylinder(x[0], bore)), None)
        if group is None:
            groups.append([bore])
        else:
            group.append(bore)
    whole = [x for x in groups if sum(b.sweep_rad for b in x) >= _HOLE_MIN_SWEEP]
    found = [_hole_entry(x) for x in whole]
    found.sort(key=lambda h: (h["diameter_mm"], h["center"]))
    return found[:MAX_HOLES]


@dataclass(frozen=True)
class _Pair:
    normal: Vec3
    midpoint: Vec3
    across: float
    vertices: tuple[Vec3, ...]


def _opposite_walls(walls: Sequence[Wall]) -> list[_Pair]:
    low, high = ACROSS_FLATS_RANGE
    pairs: list[_Pair] = []
    for i, a in enumerate(walls):
        if len(pairs) >= MAX_WALL_PAIRS:
            break
        na = g.unit(a.normal)
        for b in walls[i + 1 :]:
            if g.dot(na, g.unit(b.normal)) > -_PARALLEL:
                continue
            across = g.dot(g.sub(b.centroid, a.centroid), na)  # > 0: both walls face the void
            if low <= across <= high:
                middle = g.scale(g.add(a.centroid, b.centroid), 0.5)
                pairs.append(_Pair(na, middle, across, (*a.vertices, *b.vertices)))
    return pairs[:MAX_WALL_PAIRS]


def _at_sixty(a: _Pair, b: _Pair) -> bool:
    return abs(abs(g.dot(a.normal, b.normal)) - _SIXTY) < _ANGLE_TOL


def _together(a: _Pair, b: _Pair) -> bool:
    return (
        g.norm(g.sub(a.midpoint, b.midpoint)) < _SAME_POINT_MM
        and abs(a.across - b.across) < _SAME_SIZE_MM
        and _at_sixty(a, b)
    )


def _hexagons(pairs: Sequence[_Pair]) -> list[tuple[_Pair, _Pair, _Pair]]:
    used: set[int] = set()
    found: list[tuple[_Pair, _Pair, _Pair]] = []
    for i, a in enumerate(pairs):
        if i in used:
            continue
        mates = [j for j, b in enumerate(pairs) if j not in used and j != i and _together(a, b)]
        third = next(
            ((j, k) for j in mates for k in mates if k > j and _at_sixty(pairs[j], pairs[k])), None
        )
        if third is None:
            continue
        used.update((i, *third))
        found.append((a, pairs[third[0]], pairs[third[1]]))
    return found


def _hex_entry(hexagon: tuple[_Pair, _Pair, _Pair]) -> dict[str, Any]:
    a, b, c = hexagon
    axis = _canonical(g.unit(g.cross(a.normal, b.normal)))
    middle = g.scale(g.add(g.add(a.midpoint, b.midpoint), c.midpoint), 1.0 / 3.0)
    t0, t1 = _span([v for pair in hexagon for v in pair.vertices], middle, axis)
    return {
        "kind": "hex_recess",
        "across_flats_mm": round((a.across + b.across + c.across) / 3.0, _DECIMALS),
        "axis": _round(axis),
        "center": _round(g.add(middle, g.scale(axis, (t0 + t1) / 2.0))),
    }


def hex_recesses(walls: Sequence[Wall]) -> list[dict[str, Any]]:
    """Hexagonal pockets: three opposite wall pairs 60 degrees apart around one axis."""
    found = [_hex_entry(h) for h in _hexagons(_opposite_walls(walls))]
    found.sort(key=lambda r: r["center"])
    return found[:MAX_HEX_RECESSES]
