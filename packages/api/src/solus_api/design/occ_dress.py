"""hole, fillet and chamfer on OCP shapes (docs/api/freecad-development.md 3.5, onshape-design.md
4.3). A hole is a cylinder cut per position (plus a wider, shallower one for a counterbore), with
the FreeCAD placement checks; fillet and chamfer use OpenCascade's own on the resolved edges."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from OCP.BRepFilletAPI import BRepFilletAPI_MakeChamfer, BRepFilletAPI_MakeFillet
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from solus_contracts.design import models as m

from solus_api.design import occ_geom as g
from solus_api.design import occ_select
from solus_api.design.occ_state import BuildState
from solus_api.design.types import DesignOpFailedError, Frame, Vec3

RIM_SAMPLES = 24
THROUGH_MARGIN_MM = 1.0
VOLUME_EPS_MM3 = 1.0e-6

REASON_OUTSIDE = "position_outside_face"
REASON_OPENING = "position_in_face_opening"
REASON_CROSSES = "hole_crosses_face_edge"


def _flat(point: Vec3, frame: Frame) -> Vec3:
    """`point` projected onto the plane of `frame`."""
    return g.sub(point, g.scale(frame.n, g.dot(g.sub(point, frame.origin), frame.n)))


def _point_miss(face: Any, outline: Any, point: Vec3) -> str | None:
    if g.point_in_face(face, point, boundary=True):
        return None
    return REASON_OPENING if g.point_in_face(outline, point, boundary=True) else REASON_OUTSIDE


def _placement_miss(face: Any, frame: Frame, centre: Vec3, radius: float) -> str | None:
    """None when the whole hole of `radius` around `centre` lies on the face. Else the centre's
    own miss, or (centre on the face) whether the rim cuts into an opening or over the edge."""
    outline = g.outline_face(face)
    miss = _point_miss(face, outline, centre)
    if miss is not None:
        return miss
    for k in range(RIM_SAMPLES):
        angle = 2.0 * math.pi * k / RIM_SAMPLES
        around = g.add(
            g.scale(frame.u, radius * math.cos(angle)), g.scale(frame.v, radius * math.sin(angle))
        )
        miss = _point_miss(face, outline, g.add(centre, around))
        if miss is not None:
            return REASON_CROSSES if miss == REASON_OUTSIDE else miss
    return None


def _cylinder(centre: Vec3, frame: Frame, radius: float, depth: float) -> Any:
    """A cylinder starting on the face plane at `centre`, running into the material (-n)."""
    axis = gp_Ax2(gp_Pnt(*centre), gp_Dir(*g.scale(frame.n, -1.0)))
    return BRepPrimAPI_MakeCylinder(axis, radius, depth).Shape()


def _cut_cylinders(
    op: m.Hole, tip: Any, centres: list[Vec3], frame: Frame, diameter: float, depth: float
) -> Any:
    tools = g.compound([_cylinder(c, frame, diameter / 2.0, depth) for c in centres])
    result = g.settle(g.cut(tip, tools), op.id, op.OP)
    if g.volume(result) >= g.volume(tip) - VOLUME_EPS_MM3:
        raise DesignOpFailedError(op.id, op.OP, "invalid_shape")
    return result


def _hole_centres(state: BuildState, op: m.Hole, face: Any, frame: Frame) -> list[Vec3]:
    radius = max(op.diameter_mm, op.counterbore.diameter_mm if op.counterbore else 0.0) / 2.0
    centres = []
    for index, position in enumerate(op.positions):
        centre = _flat(position, frame)
        miss = _placement_miss(face, frame, centre, radius)
        if miss is not None:
            raise DesignOpFailedError(op.id, op.OP, miss, state.path(op.id, f".positions[{index}]"))
        centres.append(centre)
    return centres


def _through_depth(tip: Any) -> float:
    low, high = g.bbox(tip)
    return g.norm(g.sub(high, low)) + THROUGH_MARGIN_MM


def run_hole(state: BuildState, op: m.Hole) -> None:
    with state.guard(op.id, op.OP, ".face"):
        shape = state.solid(op.face.of, op.body, op_id=op.id, op=op.OP)
        face = occ_select.resolve_face(shape, op.face.normal, op.face.near)
    state.anchors[state.path(op.id, ".face")] = occ_select.face_anchor(face, op.body)
    frame = occ_select.face_frame(face)
    state.frames[op.id] = frame
    centres = _hole_centres(state, op, face, frame)
    tip = state.solid(None, op.body, op_id=op.id, op=op.OP)
    try:
        depth = op.depth_mm if op.depth_mm is not None else _through_depth(tip)
        result = _cut_cylinders(op, tip, centres, frame, op.diameter_mm, depth)
        if op.counterbore is not None:
            bore = op.counterbore
            result = _cut_cylinders(op, result, centres, frame, bore.diameter_mm, bore.depth_mm)
    except DesignOpFailedError:
        raise
    except Exception:  # OCCT raises bare Standard_Failure subclasses on a degenerate cut
        raise DesignOpFailedError(op.id, op.OP, "recompute_failed") from None
    state.record(op.id, op.body, result)


def _resolve_edges(state: BuildState, op: m.Fillet | m.Chamfer, tip: Any) -> list[Any]:
    """The distinct edges of `tip` the selectors name; each selector's anchor is recorded."""
    found: list[Any] = []
    for index, selector in enumerate(op.edges):
        tail = f".edges[{index}]"
        with state.guard(op.id, op.OP, tail):
            shape = (
                tip
                if selector.of is None
                else state.solid(selector.of, op.body, op_id=op.id, op=op.OP)
            )
            edge = occ_select.resolve_edge(
                shape, selector.near, selector.direction, selector.within_mm
            )
            if shape is not tip:
                edge = occ_select.match_edge(edge, tip)
        state.anchors[state.path(op.id, tail)] = occ_select.edge_anchor(edge, op.body)
        if not any(edge.IsSame(other) for other in found):
            found.append(edge)
    return found


def _dress(state: BuildState, op: m.Fillet | m.Chamfer, size: float, maker: Any) -> None:
    tip = state.solid(None, op.body, op_id=op.id, op=op.OP)
    edges = _resolve_edges(state, op, tip)
    try:
        builder = maker(tip)
        for edge in edges:
            builder.Add(size, edge)
        builder.Build()
        if not builder.IsDone():
            raise DesignOpFailedError(op.id, op.OP, "recompute_failed")
        result = g.settle(builder.Shape(), op.id, op.OP)
    except DesignOpFailedError:
        raise
    except Exception:  # OCCT raises bare Standard_Failure subclasses on an impossible blend
        raise DesignOpFailedError(op.id, op.OP, "recompute_failed") from None
    state.record(op.id, op.body, result)


def run_fillet(state: BuildState, op: m.Fillet) -> None:
    _dress(state, op, op.radius_mm, BRepFilletAPI_MakeFillet)


def run_chamfer(state: BuildState, op: m.Chamfer) -> None:
    _dress(state, op, op.size_mm, BRepFilletAPI_MakeChamfer)


RUNNERS: dict[type, Callable[[BuildState, Any], None]] = {
    m.Hole: run_hole,
    m.Fillet: run_fillet,
    m.Chamfer: run_chamfer,
}
