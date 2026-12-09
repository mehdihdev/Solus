"""Faces and edges resolved from GEOMETRY, never from ids (ADR-045.5, ADR-047.4).

The rules are the FreeCAD add-on's (`docs/api/freecad-development.md` 3.4), ported to OCP: a face
is chosen by its outward normal and the nearest point, an edge by the nearest point and an
optional direction; absence and ambiguity are errors, never a best guess. The resolved entity also
yields the anchor the Onshape compiler queries by: an interior face point or an edge midpoint.
"""

from __future__ import annotations

from typing import Any

from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane

from solus_api.design import occ_geom as g
from solus_api.design.types import Anchor, Frame, Vec3

FACE_NORMAL_TOLERANCE_DEG = 5.0
FACE_MAX_DISTANCE_MM = 1.0
AMBIGUITY_MM = 0.01
EDGE_PARALLEL_TOLERANCE_DEG = 5.0
EDGE_MATCH_MM = 1.0e-4
NEAR_AXIS_DEG = 5.0
AXIS_MATCH_MM = 1.0e-4

REASON_NO_MATCH = "selector_no_match"
REASON_AMBIGUOUS = "selector_ambiguous"


class SelectorError(Exception):
    """A selector matched nothing or more than one thing; `reason` is the `op_failed` reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _surface_type(face: Any) -> Any:
    return BRepAdaptor_Surface(face, False).GetType()


def is_planar(face: Any) -> bool:
    return bool(_surface_type(face) == GeomAbs_Plane)


def is_cylindrical(face: Any) -> bool:
    return bool(_surface_type(face) == GeomAbs_Cylinder)


def cylinder_axis(face: Any) -> tuple[Vec3, Vec3, float]:
    """`(point on the axis, unit axis direction, radius)` of a cylindrical face."""
    cylinder = BRepAdaptor_Surface(face, False).Cylinder()
    axis = cylinder.Axis()
    location, direction = axis.Location(), axis.Direction()
    return (
        (location.X(), location.Y(), location.Z()),
        (direction.X(), direction.Y(), direction.Z()),
        float(cylinder.Radius()),
    )


def _nearest(scored: list[tuple[float, Any]]) -> tuple[float, Any, float | None]:
    scored.sort(key=lambda item: item[0])
    gap = scored[1][0] - scored[0][0] if len(scored) > 1 else None
    return scored[0][0], scored[0][1], gap


def resolve_face(shape: Any, normal: Vec3, near: Vec3) -> Any:
    """The planar face of `shape` whose outward normal is within 5 degrees of `normal` and that
    is nearest to `near` (within 1 mm)."""
    scored = [
        (g.distance_to(face, near), face)
        for face in g.faces_of(shape)
        if is_planar(face) and g.angle_deg(g.face_normal(face), normal) <= FACE_NORMAL_TOLERANCE_DEG
    ]
    if not scored:
        raise SelectorError(REASON_NO_MATCH)
    distance, face, gap = _nearest(scored)
    if distance > FACE_MAX_DISTANCE_MM:
        raise SelectorError(REASON_NO_MATCH)
    if gap is not None and gap <= AMBIGUITY_MM:
        raise SelectorError(REASON_AMBIGUOUS)
    return face


def _same_cylinder(a: Any, b: Any) -> bool:
    (pa, da, ra), (pb, db, rb) = cylinder_axis(a), cylinder_axis(b)
    off = g.sub(pb, pa)
    lateral = g.norm(g.sub(off, g.scale(da, g.dot(off, da))))
    return (
        g.parallel_angle_deg(da, db) < FACE_NORMAL_TOLERANCE_DEG
        and abs(ra - rb) <= AXIS_MATCH_MM
        and lateral <= AXIS_MATCH_MM
    )


def resolve_cylinder(shape: Any, axis: Vec3, near: Vec3) -> Any:
    """The cylindrical face of `shape` whose axis is within 5 degrees of `axis` and that is
    nearest to `near` (within 1 mm of the face, or of its axis); coaxial halves of one split hole
    count as one face (the mate selector for `revolute` and `cylindrical`)."""
    scored = [
        (g.distance_to(face, near), face)
        for face in g.faces_of(shape)
        if is_cylindrical(face)
        and g.parallel_angle_deg(cylinder_axis(face)[1], axis) <= FACE_NORMAL_TOLERANCE_DEG
    ]
    scored = [
        item for item in scored if item[0] <= FACE_MAX_DISTANCE_MM + cylinder_axis(item[1])[2]
    ]
    if not scored:
        raise SelectorError(REASON_NO_MATCH)
    scored.sort(key=lambda item: item[0])
    best = scored[0]
    for rival in scored[1:]:
        if rival[0] - best[0] > AMBIGUITY_MM:
            break
        if not _same_cylinder(best[1], rival[1]):
            raise SelectorError(REASON_AMBIGUOUS)
    return best[1]


def _qualifies(edge: Any, near: Vec3, direction: Vec3 | None, within_mm: float) -> bool:
    if g.distance_to(edge, near) > within_mm:
        return False
    if direction is None:
        return True
    tangent = g.edge_tangent_near(edge, near)
    return g.parallel_angle_deg(tangent, direction) <= EDGE_PARALLEL_TOLERANCE_DEG


def resolve_edge(shape: Any, near: Vec3, direction: Vec3 | None, within_mm: float) -> Any:
    """The single edge of `shape` within `within_mm` of `near` (and parallel to `direction`)."""
    hits = [e for e in g.edges_of(shape) if _qualifies(e, near, direction, within_mm)]
    if not hits:
        raise SelectorError(REASON_NO_MATCH)
    if len(hits) > 1:
        raise SelectorError(REASON_AMBIGUOUS)
    return hits[0]


def match_edge(edge: Any, shape: Any) -> Any:
    """The edge of `shape` that coincides with `edge` (same length and centre)."""
    centre, length = g.edge_center_and_length(edge)
    for candidate in g.edges_of(shape):
        other_centre, other_length = g.edge_center_and_length(candidate)
        if g.norm(g.sub(centre, other_centre)) <= EDGE_MATCH_MM and (
            abs(length - other_length) <= EDGE_MATCH_MM
        ):
            return candidate
    raise SelectorError(REASON_NO_MATCH)


def plane_point(face: Any, near: Vec3) -> Vec3:
    """`near` projected onto the plane of a planar face: the selector's resolved point."""
    normal = g.face_normal(face)
    offset = g.dot(g.sub(near, g.face_point(face)), normal)
    return g.sub(near, g.scale(normal, offset))


def face_frame(face: Any) -> Frame:
    """The sketch frame of a face (FreeCAD `face_frame`): origin = the global origin projected
    onto the face plane, `u` = global +X projected onto it (+Y within 5 degrees of +/-X),
    `v = n x u`."""
    normal = g.face_normal(face)
    origin = g.scale(normal, g.dot(g.face_point(face), normal))
    axis: Vec3 = (1.0, 0.0, 0.0)
    if g.parallel_angle_deg(normal, axis) <= NEAR_AXIS_DEG:
        axis = (0.0, 1.0, 0.0)
    across = g.unit(g.sub(axis, g.scale(normal, g.dot(axis, normal))))
    return Frame(origin=origin, u=across, v=g.unit(g.cross(normal, across)), n=normal)


def face_anchor(face: Any, body: str) -> Anchor:
    return Anchor(kind="plane", point=g.interior_point(face), body=body, normal=g.face_normal(face))


def cylinder_anchor(face: Any, body: str) -> Anchor:
    _point, axis, radius = cylinder_axis(face)
    return Anchor(
        kind="cylinder",
        point=g.interior_point(face),
        body=body,
        axis=g.unit(axis),
        radius_mm=radius,
    )


def edge_anchor(edge: Any, body: str) -> Anchor:
    midpoint = g.edge_midpoint(edge)
    return Anchor(
        kind="edge",
        point=midpoint,
        body=body,
        axis=g.edge_tangent_near(edge, midpoint),
    )
