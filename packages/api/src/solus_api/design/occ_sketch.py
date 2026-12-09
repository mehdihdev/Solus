"""Sketch frames and profile solids for the local preview (docs/api/onshape-design.md 1 and 4.2).

A plane support uses the Onshape plane table; a face support uses `occ_select.face_frame`.
Geometry is built as given: lines, arcs, circles, rects and slots become edges in the frame, loose
edges are chained into closed loops, every closed loop becomes a planar face, and loops nested
inside others are holes (even-odd), so a profile extrudes the way a CAD user draws it.
"""

from __future__ import annotations

import math
from typing import Any

from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeEdge,
    BRepBuilderAPI_MakeFace,
    BRepBuilderAPI_MakeWire,
)
from OCP.gp import gp_Ax2, gp_Circ, gp_Dir, gp_Pnt
from solus_contracts.design import models as m

from solus_api.design import occ_geom as g
from solus_api.design.types import Frame, Vec3

#: plane -> (u, v, normal) in the Part Studio frame (docs/api/onshape-design.md section 1).
_PLANES: dict[str, tuple[Vec3, Vec3, Vec3]] = {
    "XY": ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
    "XZ": ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, -1.0, 0.0)),
    "YZ": ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)),
}
JOIN_TOLERANCE_MM = 1.0e-6

Edge = tuple[Any, Vec3, Vec3]  # (edge, start point, end point)


class ProfileError(ValueError):
    """The sketch has no closed profile to extrude (or a loop OpenCascade cannot face)."""


def plane_frame(plane: str, offset_mm: float) -> Frame:
    u, v, n = _PLANES[plane]
    return Frame(origin=g.scale(n, offset_mm), u=u, v=v, n=n)


def lift(frame: Frame, point: tuple[float, float]) -> Vec3:
    """Sketch coordinates to the global frame: `origin + x*u + y*v`."""
    return g.add(g.add(frame.origin, g.scale(frame.u, point[0])), g.scale(frame.v, point[1]))


def _circle(frame: Frame, centre: tuple[float, float], radius: float) -> Any:
    at = lift(frame, centre)
    placement = gp_Ax2(gp_Pnt(*at), gp_Dir(*frame.n), gp_Dir(*frame.u))
    return gp_Circ(placement, radius)


def _arc(frame: Frame, centre: tuple[float, float], radius: float, a0: float, a1: float) -> Edge:
    circle = _circle(frame, centre, radius)
    edge = BRepBuilderAPI_MakeEdge(circle, math.radians(a0), math.radians(a1)).Edge()
    start = _on_circle(frame, centre, radius, a0)
    return edge, start, _on_circle(frame, centre, radius, a1)


def _on_circle(frame: Frame, centre: tuple[float, float], radius: float, degrees: float) -> Vec3:
    angle = math.radians(degrees)
    return lift(frame, (centre[0] + radius * math.cos(angle), centre[1] + radius * math.sin(angle)))


def _line(frame: Frame, start: tuple[float, float], end: tuple[float, float]) -> Edge:
    a, b = lift(frame, start), lift(frame, end)
    return g.make_edge_line(a, b), a, b


def _wire(edges: list[Edge]) -> Any:
    builder = BRepBuilderAPI_MakeWire()
    for edge, _a, _b in edges:
        builder.Add(edge)
    if not builder.IsDone():
        raise ProfileError("wire_failed")
    return builder.Wire()


def _rect_wire(frame: Frame, item: m.Rect) -> Any:
    x0, y0 = item.origin
    x1, y1 = x0 + item.width, y0 + item.height
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    return _wire([_line(frame, corners[i], corners[(i + 1) % 4]) for i in range(4)])


def _slot_wire(frame: Frame, item: m.Slot) -> Any:
    radius = item.width / 2.0
    half = item.length / 2.0 - radius
    theta = math.radians(item.angle_deg)
    d, n = (math.cos(theta), math.sin(theta)), (-math.sin(theta), math.cos(theta))
    c = item.center
    p1 = (c[0] - d[0] * half, c[1] - d[1] * half)
    p2 = (c[0] + d[0] * half, c[1] + d[1] * half)
    off = (n[0] * radius, n[1] * radius)
    top = _line(frame, (p1[0] + off[0], p1[1] + off[1]), (p2[0] + off[0], p2[1] + off[1]))
    cap2 = _arc(frame, p2, radius, item.angle_deg - 90.0, item.angle_deg + 90.0)
    bottom = _line(frame, (p2[0] - off[0], p2[1] - off[1]), (p1[0] - off[0], p1[1] - off[1]))
    cap1 = _arc(frame, p1, radius, item.angle_deg + 90.0, item.angle_deg + 270.0)
    return _wire([top, cap2, bottom, cap1])


def _same(a: Vec3, b: Vec3) -> bool:
    return g.norm(g.sub(a, b)) <= JOIN_TOLERANCE_MM


def _chain(loose: list[Edge]) -> list[Any]:
    """Closed loops from loose edges joined end to end (either way round)."""
    pending, loops = list(loose), []
    while pending:
        chain = [pending.pop(0)]
        head, tail = chain[0][1], chain[0][2]
        while not _same(head, tail):
            link = next((e for e in pending if any(_same(tail, p) for p in (e[1], e[2]))), None)
            if link is None:
                raise ProfileError("open_profile")
            pending.remove(link)
            chain.append(link)
            tail = link[2] if _same(tail, link[1]) else link[1]
        loops.append(_wire(chain))
    return loops


def _loops(sketch: m.Sketch, frame: Frame) -> list[Any]:
    wires: list[Any] = []
    loose: list[Edge] = []
    for item in sketch.geometry:
        if isinstance(item, m.Rect):
            wires.append(_rect_wire(frame, item))
        elif isinstance(item, m.Slot):
            wires.append(_slot_wire(frame, item))
        elif isinstance(item, m.Circle):
            edge = BRepBuilderAPI_MakeEdge(_circle(frame, item.center, item.radius)).Edge()
            wires.append(_wire([(edge, (0.0,) * 3, (0.0,) * 3)]))
        elif isinstance(item, m.Arc):
            loose.append(
                _arc(
                    frame, item.center, item.radius, item.start_deg, item.start_deg + item.sweep_deg
                )
            )
        else:
            loose.append(_line(frame, item.start, item.end))
    return [*wires, *_chain(loose)]


def profile_faces(sketch: m.Sketch, frame: Frame) -> list[Any]:
    """One planar face per closed loop of `sketch`, drawn in `frame`."""
    faces = []
    for wire in _loops(sketch, frame):
        maker = BRepBuilderAPI_MakeFace(wire, True)
        if not maker.IsDone():
            raise ProfileError("face_failed")
        faces.append(maker.Face())
    if not faces:
        raise ProfileError("empty_profile")
    return faces


def _depths(faces: list[Any]) -> list[int]:
    """How many larger loops contain each loop: even depth is material, odd is a hole."""
    areas = [g.area(f) for f in faces]
    samples = [g.edge_midpoint(g.edges_of(f)[0]) for f in faces]
    return [
        sum(
            1
            for j, other in enumerate(faces)
            if j != i and areas[j] > areas[i] and g.point_in_face(other, samples[i])
        )
        for i in range(len(faces))
    ]


def extrude_profile(
    faces: list[Any], direction: Vec3, length: float, taper_deg: float, start: Vec3 = (0, 0, 0)
) -> Any:
    """The even-odd union of the loops' prisms: `length` along unit `direction` from the sketch
    plane (shifted by `start`), nested loops cut out, a positive taper narrowing the sweep."""
    depths = _depths(faces)
    result: Any = None
    for depth, face in sorted(zip(depths, faces, strict=True), key=lambda pair: pair[0]):
        flat = g.moved(face, start)
        solid = g.prism(flat, direction, length, taper_deg)
        if result is None:
            result = solid
        else:
            result = g.fuse(result, solid) if depth % 2 == 0 else g.cut(result, solid)
    return result
