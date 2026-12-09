"""Mounting features recognised from a part's faces: fastener holes and hexagonal nut recesses.

A raw list of planar and cylindrical faces does not say "two M3 hex-nut recesses, 8.1 mm apart";
SOL needs that to design against a real part (live SOLUSDEV-331 finding on the SO-101 wrist).
Pure geometry on plain tuples (stdlib only), so it is unit-tested without FreeCAD; `inspect.py`
extracts the tuples from FreeCAD faces.

Conventions: a face normal is the solid's outward normal, so the walls of a pocket and the wall of
a hole face INTO the void (toward the feature's axis). Bosses and hex prisms that stick out face
away and are not reported.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

Vec = tuple[float, float, float]

MAX_HOLES = 40
MAX_HEX_RECESSES = 20
#: Bounds on the quadratic work (security review): candidate wall pairs kept.
MAX_WALL_PAIRS = 2000
#: Called in every outer loop; raises once the call's deadline has passed.
Check = Callable[[], None]


def _no_check() -> None:
    return None


#: Fastener-sized holes only (mm diameter); larger bores are bearings, shafts and cut-outs.
HOLE_DIAMETER_RANGE = (1.0, 7.0)
#: Across-flats of the hex pockets worth reporting (mm): M2 nuts up to oversized M4 pockets.
ACROSS_FLATS_RANGE = (3.0, 9.0)
#: ISO 4032 nut across-flats (mm); a printed pocket is nominal to +0.8 mm.
_NUT_ACROSS_FLATS = ((4.0, "M2 nut"), (5.0, "M2.5 nut"), (5.5, "M3 nut"), (7.0, "M4 nut"))
_POCKET_OVERSIZE = (-0.05, 0.8)
#: Clearance-hole diameters (mm) per fastener, ISO 273 fine to coarse plus print slack.
_CLEARANCE = (
    (1.9, 2.6, "M2 clearance"),
    (2.6, 3.1, "M2.5 clearance"),
    (3.1, 3.8, "M3 clearance"),
    (3.9, 4.9, "M4 clearance"),
)
_PARALLEL = 0.999
_SIXTY = 0.5
_ANGLE_TOL = 0.02
_SAME_POINT_MM = 0.3
_SAME_SIZE_MM = 0.3
_ON_AXIS_MM = 0.3
_COAXIAL_MM = 0.05
_SAME_RADIUS_MM = 0.01
#: A hole wraps most of its circle (live SO-101 holes: 270 deg where they meet another feature);
#: a concave fillet wraps 90-180 deg.
_HOLE_MIN_SWEEP = 1.25 * math.pi
_DECIMALS = 3


@dataclass(frozen=True)
class PlanarFace:
    normal: Vec
    centroid: Vec
    vertices: tuple[Vec, ...]


@dataclass(frozen=True)
class CylinderFace:
    axis_point: Vec
    axis: Vec
    radius: float
    vertices: tuple[Vec, ...]
    concave: bool  # the wall faces its axis: a hole, not a boss
    sweep_rad: float = 2 * math.pi  # how much of the circle this face wraps


# --- vector helpers ------------------------------------------------------------------------


def _minus(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _plus(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _times(a: Sequence[float], k: float) -> Vec:
    return (a[0] * k, a[1] * k, a[2] * k)


def _inner(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _outer(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _direction(a: Sequence[float]) -> Vec:
    length = math.sqrt(_inner(a, a))
    return _times(a, 1.0 / length) if length > 0 else (0.0, 0.0, 0.0)


def _off_line(point: Sequence[float], line_point: Vec, axis: Vec) -> float:
    offset = _minus(point, line_point)
    off = _minus(offset, _times(axis, _inner(offset, axis)))
    return math.sqrt(_inner(off, off))


def _axial_span(vertices: Sequence[Vec], origin: Vec, axis: Vec) -> tuple[float, float]:
    ts = [_inner(_minus(v, origin), axis) for v in vertices] or [0.0]
    return min(ts), max(ts)


def _mm(values: Sequence[float]) -> list[float]:
    return [round(float(v), _DECIMALS) + 0.0 for v in values]


def _fastener_for(value: float, table: Sequence[tuple[float, float, str]]) -> str | None:
    return next((name for low, high, name in table if low <= value < high), None)


# --- holes ---------------------------------------------------------------------------------


def _same_cylinder(a: CylinderFace, b: CylinderFace) -> bool:
    return (
        abs(_inner(_direction(a.axis), _direction(b.axis))) > _PARALLEL
        and abs(a.radius - b.radius) < _SAME_RADIUS_MM
        and _off_line(b.axis_point, a.axis_point, _direction(a.axis)) < _COAXIAL_MM
    )


def holes(cylinders: Sequence[CylinderFace], check: Check = _no_check) -> list[dict[str, Any]]:
    """Fastener-sized holes: split cylinder faces merged, bosses dropped, at most MAX_HOLES."""
    low, high = HOLE_DIAMETER_RANGE
    groups: list[list[CylinderFace]] = []
    for face in cylinders:
        check()
        if not face.concave or not low <= 2 * face.radius <= high:
            continue
        group = next((g for g in groups if _same_cylinder(g[0], face)), None)
        if group is None:
            groups.append([face])
        else:
            group.append(face)
    full = [g for g in groups if sum(face.sweep_rad for face in g) >= _HOLE_MIN_SWEEP]
    out = [_hole_entry(group) for group in full]
    out.sort(key=lambda h: (h["diameter_mm"], h["center_mm"]))
    return out[:MAX_HOLES]


def _hole_entry(group: Sequence[CylinderFace]) -> dict[str, Any]:
    first = group[0]
    axis = _direction(first.axis)
    t0, t1 = _axial_span([v for face in group for v in face.vertices], first.axis_point, axis)
    center = _plus(first.axis_point, _times(axis, (t0 + t1) / 2))
    diameter = 2 * first.radius
    return {
        "center_mm": _mm(center),
        "axis": _mm(axis),
        "diameter_mm": round(diameter, _DECIMALS),
        "depth_mm": round(t1 - t0, _DECIMALS),
        "fits": _fastener_for(diameter, _CLEARANCE),
    }


# --- hex recesses --------------------------------------------------------------------------


@dataclass(frozen=True)
class _WallPair:
    normal: Vec
    midpoint: Vec
    across: float
    faces: tuple[PlanarFace, PlanarFace]


def _opposite_walls(faces: Sequence[PlanarFace], check: Check = _no_check) -> list[_WallPair]:
    low, high = ACROSS_FLATS_RANGE
    pairs: list[_WallPair] = []
    for i, a in enumerate(faces):
        check()
        if len(pairs) >= MAX_WALL_PAIRS:
            break
        na = _direction(a.normal)
        for b in faces[i + 1 :]:
            if _inner(na, _direction(b.normal)) > -_PARALLEL:
                continue
            across = _inner(_minus(b.centroid, a.centroid), na)  # > 0: both walls face the void
            if low <= across <= high:
                midpoint = _times(_plus(a.centroid, b.centroid), 0.5)
                pairs.append(_WallPair(na, midpoint, across, (a, b)))
    return pairs[:MAX_WALL_PAIRS]


def _at_sixty(a: _WallPair, b: _WallPair) -> bool:
    return abs(abs(_inner(a.normal, b.normal)) - _SIXTY) < _ANGLE_TOL


def _together(a: _WallPair, b: _WallPair) -> bool:
    gap = _minus(a.midpoint, b.midpoint)
    return (
        math.sqrt(_inner(gap, gap)) < _SAME_POINT_MM
        and abs(a.across - b.across) < _SAME_SIZE_MM
        and _at_sixty(a, b)
    )


def _hexagons(
    pairs: Sequence[_WallPair], check: Check = _no_check
) -> list[tuple[_WallPair, _WallPair, _WallPair]]:
    used: set[int] = set()
    found: list[tuple[_WallPair, _WallPair, _WallPair]] = []
    for i, a in enumerate(pairs):
        check()
        if i in used:
            continue
        mates = [j for j, b in enumerate(pairs) if j not in used and j != i and _together(a, b)]
        third = next(
            ((j, k) for j in mates for k in mates if k > j and _at_sixty(pairs[j], pairs[k])),
            None,
        )
        if third is None:
            continue
        j, k = third
        used.update((i, j, k))
        found.append((a, pairs[j], pairs[k]))
    return found


def _nut(across: float) -> str | None:
    lo, hi = _POCKET_OVERSIZE
    gaps = [(across - nominal, name) for nominal, name in _NUT_ACROSS_FLATS]
    fitting = [(gap, name) for gap, name in gaps if lo <= gap <= hi]
    return min(fitting)[1] if fitting else None


def _canonical(axis: Vec) -> Vec:
    """One sign per axis line, so a recess reads the same whichever wall pair came first."""
    for component in (axis[2], axis[1], axis[0]):
        if abs(component) > 1e-9:
            return axis if component > 0 else _times(axis, -1.0)
    return axis


def _coaxial_hole(center: Vec, axis: Vec, hole_list: Sequence[dict[str, Any]]) -> float | None:
    for hole in hole_list:
        hole_axis = _direction(hole["axis"])
        if abs(_inner(axis, hole_axis)) > _PARALLEL:
            if _off_line(hole["center_mm"], center, axis) < _ON_AXIS_MM:
                return float(hole["diameter_mm"])
    return None


def _hex_entry(
    hexagon: tuple[_WallPair, _WallPair, _WallPair], hole_list: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    a, b, c = hexagon
    axis = _canonical(_direction(_outer(a.normal, b.normal)))
    middle = _times(_plus(_plus(a.midpoint, b.midpoint), c.midpoint), 1 / 3)
    walls = [v for pair in hexagon for face in pair.faces for v in face.vertices]
    t0, t1 = _axial_span(walls, middle, axis)
    center = _plus(middle, _times(axis, (t0 + t1) / 2))
    across = (a.across + b.across + c.across) / 3
    return {
        "center_mm": _mm(center),
        "axis": _mm(axis),
        "across_flats_mm": round(across, _DECIMALS),
        "depth_mm": round(t1 - t0, _DECIMALS),
        "fits": _nut(across),
        "through_hole_diameter_mm": _coaxial_hole(center, axis, hole_list),
    }


def hex_recesses(
    faces: Sequence[PlanarFace],
    hole_list: Sequence[dict[str, Any]] = (),
    check: Check = _no_check,
) -> list[dict[str, Any]]:
    """Hexagonal pockets: three opposite wall pairs 60 degrees apart around one axis."""
    pairs = _opposite_walls(faces, check)
    found = [_hex_entry(h, hole_list) for h in _hexagons(pairs, check)]
    found.sort(key=lambda r: r["center_mm"])
    return found[:MAX_HEX_RECESSES]
