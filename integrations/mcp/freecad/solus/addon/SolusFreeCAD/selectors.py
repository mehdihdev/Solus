"""Faces and edges resolved from GEOMETRY, never from indices the model supplies (ADR-045.5,
API doc section 3.4).

A face is chosen by its outward normal and the nearest point; an edge by the nearest point and an
optional direction. Ambiguity and absence are errors, never a silent best guess. The indices these
functions return come from FreeCAD's own enumeration of the shape being edited, at the moment of
the call; they never leave this process."""

from __future__ import annotations

import math
from typing import Any

from . import fc

FACE_NORMAL_TOLERANCE_DEG = 5.0
FACE_MAX_DISTANCE_MM = 1.0
AMBIGUITY_MM = 0.01
EDGE_PARALLEL_TOLERANCE_DEG = 5.0
EDGE_MATCH_MM = 1.0e-4
NEAR_AXIS_DEG = 5.0

REASON_NO_MATCH = "selector_no_match"
REASON_AMBIGUOUS = "selector_ambiguous"


class SelectorError(Exception):
    """A selector matched nothing or more than one thing. `reason` is the `op_failed` reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _unit(vector: Any) -> Any:
    unit = fc.App.Vector(vector.x, vector.y, vector.z)
    unit.normalize()
    return unit


def _angle_deg(a: Any, b: Any) -> float:
    return math.degrees(float(a.getAngle(b)))


def _parallel_angle_deg(a: Any, b: Any) -> float:
    angle = _angle_deg(a, b)
    return min(angle, 180.0 - angle)


def is_planar(face: Any) -> bool:
    return isinstance(face.Surface, fc.Part.Plane)


def face_normal(face: Any) -> Any:
    """The OUTWARD unit normal of a planar face (orientation aware)."""
    u, v = face.Surface.parameter(face.CenterOfMass)
    return _unit(face.normalAt(u, v))


def point_distance(shape: Any, point: Any) -> float:
    return float(shape.distToShape(fc.Part.Vertex(point))[0])


def resolve_face(
    shape: Any, normal: tuple[float, float, float], near: tuple[float, float, float]
) -> Any:
    """The planar face of `shape` whose outward normal is within 5 degrees of `normal` and that is
    nearest to `near` (within 1 mm); `SelectorError` when none, or two are indistinguishable."""
    wanted = fc.App.Vector(*normal)
    point = fc.App.Vector(*near)
    scored: list[tuple[float, Any]] = []
    for face in shape.Faces:
        if is_planar(face) and _angle_deg(face_normal(face), wanted) <= FACE_NORMAL_TOLERANCE_DEG:
            scored.append((point_distance(face, point), face))
    if not scored:
        raise SelectorError(REASON_NO_MATCH)
    scored.sort(key=lambda item: item[0])
    if scored[0][0] > FACE_MAX_DISTANCE_MM:
        raise SelectorError(REASON_NO_MATCH)
    if len(scored) > 1 and scored[1][0] - scored[0][0] <= AMBIGUITY_MM:
        raise SelectorError(REASON_AMBIGUOUS)
    return scored[0][1]


def _tangent_near(edge: Any, point: Any) -> Any | None:
    try:
        nearest = edge.distToShape(fc.Part.Vertex(point))[1][0][0]
        parameter = edge.Curve.parameter(nearest)
        low, high = edge.FirstParameter, edge.LastParameter
        return edge.tangentAt(min(max(parameter, low), high))
    except Exception:  # noqa: BLE001 - degenerate edges have no tangent; treated as no match
        return None


def _edge_qualifies(edge: Any, point: Any, direction: Any | None, within_mm: float) -> bool:
    if point_distance(edge, point) > within_mm:
        return False
    if direction is None:
        return True
    tangent = _tangent_near(edge, point)
    return tangent is not None and _parallel_angle_deg(tangent, direction) <= (
        EDGE_PARALLEL_TOLERANCE_DEG
    )


def resolve_edge(
    shape: Any,
    near: tuple[float, float, float],
    direction: tuple[float, float, float] | None,
    within_mm: float,
) -> int:
    """Zero-based index into `shape.Edges` of the single edge within `within_mm` of `near` (and
    parallel to `direction` when given)."""
    point = fc.App.Vector(*near)
    wanted = fc.App.Vector(*direction) if direction is not None else None
    hits = [
        index
        for index, edge in enumerate(shape.Edges)
        if _edge_qualifies(edge, point, wanted, within_mm)
    ]
    if not hits:
        raise SelectorError(REASON_NO_MATCH)
    if len(hits) > 1:
        raise SelectorError(REASON_AMBIGUOUS)
    return hits[0]


def match_edge(edge: Any, shape: Any) -> int:
    """Index of the edge of `shape` that coincides with `edge` (same length and centre)."""
    for index, candidate in enumerate(shape.Edges):
        close = (candidate.CenterOfMass - edge.CenterOfMass).Length <= EDGE_MATCH_MM
        if close and abs(candidate.Length - edge.Length) <= EDGE_MATCH_MM:
            return index
    raise SelectorError(REASON_NO_MATCH)


def face_frame(face: Any) -> tuple[Any, Any, Any, Any]:
    """`(origin, u, v, n)` of a sketch drawn on `face` (API doc section 3.5, `sketch`): the origin
    is the global origin projected onto the face plane, `u` the global +X projected onto the plane
    (global +Y when the normal is within 5 degrees of +/-X), `v = n x u`, `n` the outward normal."""
    normal = face_normal(face)
    anchor = face.CenterOfMass
    distance = anchor.dot(normal)
    origin = fc.App.Vector(normal.x * distance, normal.y * distance, normal.z * distance)
    axis = fc.App.Vector(1, 0, 0)
    if _parallel_angle_deg(normal, axis) <= NEAR_AXIS_DEG:
        axis = fc.App.Vector(0, 1, 0)
    lift = axis.dot(normal)
    projected = fc.App.Vector(
        axis.x - normal.x * lift, axis.y - normal.y * lift, axis.z - normal.z * lift
    )
    across = _unit(projected)
    return origin, across, _unit(normal.cross(across)), normal
