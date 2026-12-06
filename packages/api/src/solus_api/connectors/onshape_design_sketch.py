"""Sketch planes and sketch geometry for compiled design plans (docs/api/onshape-design.md
sections 1 and 5).

A plan sketch lives in a plan frame: the plane table of section 1, or, for a face support, the
frame the local preview drew it in (`LocalBuild.frames`). Onshape's own face frames are never
relied on: a face whose normal is within 0.01 degrees of an axis is replaced by the matching
default plane (offset if needed) and the geometry is carried across with a rigid 2D map
(`PlaneMap`). Everything is millimetres in, metres out (the units of the existing encoders).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final

from solus_contracts.design.models import (
    Arc,
    Circle,
    Geometry,
    Line,
    PlanValidationError,
    Rect,
    Slot,
)

from solus_api.connectors.onshape_sketch_general import (
    _circle_geometry,
    _segment_arc,
    _segment_line,
)
from solus_api.design.types import Anchor, Frame, LocalBuild

Vec2 = tuple[float, float]
Vec3 = tuple[float, float, float]

#: A face normal must be this close to an axis to be sketched on (docs section 5).
AXIS_TOLERANCE_DEG: Final = 0.01
_AXIS_COS: Final = math.cos(math.radians(AXIS_TOLERANCE_DEG))
_MM_PER_M: Final = 1000.0


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


@dataclass(frozen=True)
class PlaneFrame:
    """A default sketch plane: the sketch x and y axes and the normal, in the Part Studio frame."""

    name: str
    u: Vec3
    v: Vec3
    n: Vec3


#: docs/api/onshape-design.md section 1 (Top, Front, Right). Pinned live by T9.
PLANE_FRAMES: Final = MappingProxyType(
    {
        "XY": PlaneFrame("XY", (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
        "XZ": PlaneFrame("XZ", (1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, -1.0, 0.0)),
        "YZ": PlaneFrame("YZ", (0.0, 1.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)),
    }
)


def plane_for_normal(normal: Vec3, path: str) -> PlaneFrame:
    """The default plane parallel to a face with this normal, or `unsupported_support` at `path`
    when the normal is not within 0.01 degrees of +-X, +-Y or +-Z."""
    length = math.sqrt(_dot(normal, normal))
    if length > 0:
        unit = (normal[0] / length, normal[1] / length, normal[2] / length)
        for plane in PLANE_FRAMES.values():
            if abs(_dot(unit, plane.n)) >= _AXIS_COS:
                return plane
    raise PlanValidationError(path, "unsupported_support")


def plane_offset(plane: PlaneFrame, origin: Vec3) -> float:
    """How far (signed, along the plane's normal) a parallel plane through `origin` sits."""
    return _dot(plane.n, origin)


def project(point: Vec3, plane: PlaneFrame) -> Vec2:
    """A Part Studio point in the plane's sketch coordinates."""
    return (_dot(point, plane.u), _dot(point, plane.v))


@dataclass(frozen=True)
class PlaneMap:
    """The rigid 2D map from one sketch frame's coordinates to a default plane's: `[[a, b],
    [c, d]] (x, y) + (tx, ty)`. A mirrored frame (determinant -1, a face seen from behind) turns
    a counter-clockwise arc clockwise, so arcs are re-expressed rather than re-used."""

    a: float = 1.0
    b: float = 0.0
    c: float = 0.0
    d: float = 1.0
    tx: float = 0.0
    ty: float = 0.0

    @classmethod
    def identity(cls) -> PlaneMap:
        return cls()

    @classmethod
    def from_frame(cls, frame: Frame, plane: PlaneFrame) -> PlaneMap:
        return cls(
            a=_dot(frame.u, plane.u),
            b=_dot(frame.v, plane.u),
            c=_dot(frame.u, plane.v),
            d=_dot(frame.v, plane.v),
            tx=_dot(frame.origin, plane.u),
            ty=_dot(frame.origin, plane.v),
        )

    @property
    def mirrored(self) -> bool:
        return self.a * self.d - self.b * self.c < 0

    def point(self, p: Vec2) -> Vec2:
        return (self.a * p[0] + self.b * p[1] + self.tx, self.c * p[0] + self.d * p[1] + self.ty)

    def angle(self, theta: float) -> float:
        """The direction of the mapped unit vector at angle `theta`."""
        x, y = math.cos(theta), math.sin(theta)
        return math.atan2(self.c * x + self.d * y, self.a * x + self.b * y)


# --- primitives in the sketch frame (mm, radians) ------------------------------------------
@dataclass(frozen=True)
class _LinePrim:
    start: Vec2
    end: Vec2


@dataclass(frozen=True)
class _ArcPrim:
    center: Vec2
    radius: float
    start: float  # counter-clockwise from here...
    sweep: float  # ...by this much


@dataclass(frozen=True)
class _CirclePrim:
    center: Vec2
    radius: float


_Prim = _LinePrim | _ArcPrim | _CirclePrim


def _rect_prims(rect: Rect) -> list[_Prim]:
    x, y = rect.origin
    corners = [(x, y), (x + rect.width, y), (x + rect.width, y + rect.height), (x, y + rect.height)]
    return [_LinePrim(corners[i], corners[(i + 1) % 4]) for i in range(4)]


def _slot_prims(slot: Slot) -> list[_Prim]:
    """`length` is end to end (caps included): the cap centres sit (length - width) / 2 out."""
    angle = math.radians(slot.angle_deg)
    d = (math.cos(angle), math.sin(angle))
    n = (-d[1], d[0])
    r, reach = slot.width / 2, (slot.length - slot.width) / 2
    cx, cy = slot.center
    a = (cx - d[0] * reach, cy - d[1] * reach)
    b = (cx + d[0] * reach, cy + d[1] * reach)

    def off(p: Vec2, k: float) -> Vec2:
        return (p[0] + k * r * n[0], p[1] + k * r * n[1])

    return [
        _LinePrim(off(a, -1), off(b, -1)),
        _ArcPrim(b, r, angle - math.pi / 2, math.pi),
        _LinePrim(off(b, 1), off(a, 1)),
        _ArcPrim(a, r, angle + math.pi / 2, math.pi),
    ]


def _primitives(geometry: Geometry) -> list[_Prim]:
    if isinstance(geometry, Line):
        return [_LinePrim(geometry.start, geometry.end)]
    if isinstance(geometry, Arc):
        start = math.radians(geometry.start_deg)
        return [_ArcPrim(geometry.center, geometry.radius, start, math.radians(geometry.sweep_deg))]
    if isinstance(geometry, Circle):
        return [_CirclePrim(geometry.center, geometry.radius)]
    if isinstance(geometry, Rect):
        return _rect_prims(geometry)
    return _slot_prims(geometry)


def _mapped(prim: _Prim, mapping: PlaneMap) -> _Prim:
    if isinstance(prim, _LinePrim):
        return _LinePrim(mapping.point(prim.start), mapping.point(prim.end))
    if isinstance(prim, _CirclePrim):
        return _CirclePrim(mapping.point(prim.center), prim.radius)
    first = prim.start + prim.sweep if mapping.mirrored else prim.start
    return _ArcPrim(mapping.point(prim.center), prim.radius, mapping.angle(first), prim.sweep)


def _metres(p: Vec2) -> tuple[float, float]:
    return (p[0] / _MM_PER_M, p[1] / _MM_PER_M)


def _entity(prim: _Prim, entity_id: str) -> dict[str, Any]:
    if isinstance(prim, _LinePrim):
        return _segment_line(entity_id, _metres(prim.start), _metres(prim.end))
    radius = prim.radius / _MM_PER_M
    if isinstance(prim, _ArcPrim):
        end = prim.start + prim.sweep
        return _segment_arc(entity_id, _metres(prim.center), radius, (1, 0), prim.start, end)
    return {
        "btType": "BTMSketchCurve-4",
        "isConstruction": False,
        "entityId": entity_id,
        "centerId": f"{entity_id}.center",
        "geometry": _circle_geometry(_metres(prim.center), radius, (1, 0)),
    }


def sketch_entities(geometry: Sequence[Geometry], mapping: PlaneMap) -> list[dict[str, Any]]:
    """The `BTMSketch-151` entities for plan geometry drawn in a frame that `mapping` carries
    onto the sketch plane. Entity ids are `e1`, `e2`, ... (unique within the sketch)."""
    prims = [_mapped(p, mapping) for g in geometry for p in _primitives(g)]
    return [_entity(prim, f"e{index}") for index, prim in enumerate(prims, start=1)]


@dataclass(frozen=True)
class SketchSite:
    """Where a sketch lives: a default plane (+ optional offset plane step), the map from its
    plan frame onto that plane, and the plan frame's outward normal in the Part Studio."""

    plane: PlaneFrame
    plane_key: str | None
    mapping: PlaneMap
    normal: Vec3


def opposite_direction(site: SketchSite, *, forward: bool) -> bool:
    """Whether an extrude along (`forward`) or against the sketch frame's normal runs against the
    default plane's own normal, i.e. needs `oppositeDirection`."""
    wanted = site.normal if forward else (-site.normal[0], -site.normal[1], -site.normal[2])
    return _dot(wanted, site.plane.n) < 0


def local_frame(local: LocalBuild, op_id: str) -> Frame:
    """The frame the local preview drew a sketch or hole in."""
    try:
        return local.frames[op_id]
    except KeyError:
        raise ValueError("the local build has no frame for a sketch or hole op") from None


def local_anchor(local: LocalBuild, path: str) -> Anchor:
    """Where a selector (named by its JSON path in the plan) resolved in the local preview."""
    try:
        return local.anchors[path]
    except KeyError:
        raise ValueError(f"the local build has no anchor for the selector at {path}") from None
