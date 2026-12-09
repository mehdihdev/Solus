"""Building a plan `sketch` op: support, Sketcher geometry, constraints, solve (API doc 3.5).

Sketch frames follow the doc: plane XY is `(x, y)` with normal +Z, XZ is `(x, z)` with normal -Y,
YZ is `(y, z)` with normal +X; a face support uses `selectors.face_frame`. Coordinates in a plan
are sketch-local millimetres."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from . import fc, protocol, selectors
from ._ops import models
from .context import BuildContext

#: global (origin direction, u, v, normal) of each named plane; origin = offset * normal.
_PLANES: dict[str, tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...]]] = {
    "XY": ((1, 0, 0), (0, 1, 0), (0, 0, 1)),
    "XZ": ((1, 0, 0), (0, 0, 1), (0, -1, 0)),
    "YZ": ((0, 1, 0), (0, 0, 1), (1, 0, 0)),
}
_ORIGIN_ROLES = {"XY": "XY_Plane", "XZ": "XZ_Plane", "YZ": "YZ_Plane"}
_START, _END, _CENTER = 1, 2, 3
_ZERO_MM = 1.0e-9
_AXIS_H, _AXIS_V = -1, -2  # Sketcher's built-in axes


@dataclass
class Geo:
    """Where a plan geometry item lives in the Sketcher: line indices and named points."""

    lines: dict[str, int] = field(default_factory=dict)
    points: dict[str, tuple[int, int]] = field(default_factory=dict)
    whole: int | None = None
    every: list[int] = field(default_factory=list)


def placement_from_frame(origin: Any, u: Any, v: Any, n: Any) -> Any:
    """A global Placement whose local axes are `u`, `v`, `n` at `origin`."""
    matrix = fc.App.Matrix(
        u.x, v.x, n.x, origin.x, u.y, v.y, n.y, origin.y, u.z, v.z, n.z, origin.z, 0, 0, 0, 1
    )
    return fc.App.Placement(matrix)


def place_on_frame(sketch: Any, body: Any, frame: tuple[Any, Any, Any, Any]) -> None:
    """Position `sketch` on a global frame, expressed in its body's local coordinates."""
    sketch.MapMode = "Deactivated"
    sketch.Placement = body.Placement.inverse().multiply(placement_from_frame(*frame))


def plane_frame(plane: str, offset_mm: float) -> tuple[Any, Any, Any, Any]:
    u, v, n = (fc.App.Vector(*axis) for axis in _PLANES[plane])
    origin = fc.App.Vector(n.x * offset_mm, n.y * offset_mm, n.z * offset_mm)
    return origin, u, v, n


def _attach(ctx: BuildContext, sketch: Any, body: Any, op: models.Sketch) -> None:
    support = op.support
    if isinstance(support, models.PlaneRef) and body.Placement.isIdentity():
        origin = next(
            o for o in body.Origin.OriginFeatures if o.Role == _ORIGIN_ROLES[support.plane]
        )
        sketch.AttachmentSupport = [(origin, "")]
        sketch.MapMode = "FlatFace"
        sketch.AttachmentOffset = fc.App.Placement(
            fc.App.Vector(0, 0, support.offset_mm), fc.App.Rotation()
        )
        return
    if isinstance(support, models.PlaneRef):
        frame = plane_frame(support.plane, support.offset_mm)
    else:
        face = selectors.resolve_face(
            ctx.solid(support.face.of, op.body), support.face.normal, support.face.near
        )
        frame = selectors.face_frame(face)
    place_on_frame(sketch, body, frame)


# --- geometry ------------------------------------------------------------------------------


def _pt(point: tuple[float, float]) -> Any:
    return fc.App.Vector(point[0], point[1], 0)


def _circle(center: tuple[float, float], radius: float) -> Any:
    return fc.Part.Circle(_pt(center), fc.App.Vector(0, 0, 1), radius)


def _add_line(sketch: Any, start: tuple[float, float], end: tuple[float, float]) -> int:
    return int(sketch.addGeometry(fc.Part.LineSegment(_pt(start), _pt(end))))


def _add_arc(sketch: Any, center: tuple[float, float], radius: float, a0: float, a1: float) -> int:
    arc = fc.Part.ArcOfCircle(_circle(center, radius), math.radians(a0), math.radians(a1))
    return int(sketch.addGeometry(arc))


def _line_geo(sketch: Any, item: models.Line) -> Geo:
    index = _add_line(sketch, item.start, item.end)
    return Geo(points={"start": (index, _START), "end": (index, _END)}, whole=index, every=[index])


def _arc_geo(sketch: Any, item: models.Arc) -> Geo:
    index = _add_arc(
        sketch, item.center, item.radius, item.start_deg, item.start_deg + item.sweep_deg
    )
    points = {"start": (index, _START), "end": (index, _END), "center": (index, _CENTER)}
    return Geo(points=points, whole=index, every=[index])


def _circle_geo(sketch: Any, item: models.Circle) -> Geo:
    index = int(sketch.addGeometry(_circle(item.center, item.radius)))
    return Geo(points={"center": (index, _CENTER)}, whole=index, every=[index])


def _rect_geo(sketch: Any, item: models.Rect) -> Geo:
    x0, y0 = item.origin
    x1, y1 = x0 + item.width, y0 + item.height
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    index = [_add_line(sketch, corners[i], corners[(i + 1) % 4]) for i in range(4)]
    bottom, right, top, left = index
    for i in range(4):
        sketch.addConstraint(
            fc.Sketcher.Constraint("Coincident", index[i], _END, index[(i + 1) % 4], _START)
        )
    for line in (bottom, top):
        sketch.addConstraint(fc.Sketcher.Constraint("Horizontal", line))
    for line in (right, left):
        sketch.addConstraint(fc.Sketcher.Constraint("Vertical", line))
    return Geo(
        lines={"bottom": bottom, "right": right, "top": top, "left": left},
        points={
            "bl": (bottom, _START),
            "br": (bottom, _END),
            "tr": (right, _END),
            "tl": (top, _END),
        },
        every=index,
    )


def _slot_geo(sketch: Any, item: models.Slot) -> Geo:
    radius = item.width / 2.0
    half = item.length / 2.0 - radius
    theta = math.radians(item.angle_deg)
    d = (math.cos(theta), math.sin(theta))
    n = (-d[1], d[0])
    c = item.center
    p1 = (c[0] - d[0] * half, c[1] - d[1] * half)
    p2 = (c[0] + d[0] * half, c[1] + d[1] * half)
    offset = (n[0] * radius, n[1] * radius)
    top = _add_line(
        sketch, (p1[0] + offset[0], p1[1] + offset[1]), (p2[0] + offset[0], p2[1] + offset[1])
    )
    bottom = _add_line(
        sketch, (p1[0] - offset[0], p1[1] - offset[1]), (p2[0] - offset[0], p2[1] - offset[1])
    )
    a1 = _add_arc(sketch, p1, radius, item.angle_deg + 90.0, item.angle_deg + 270.0)
    a2 = _add_arc(sketch, p2, radius, item.angle_deg - 90.0, item.angle_deg + 90.0)
    joints = [
        (top, _START, a1, _START),
        (bottom, _START, a1, _END),
        (bottom, _END, a2, _START),
        (top, _END, a2, _END),
    ]
    for first, first_pos, second, second_pos in joints:
        sketch.addConstraint(
            fc.Sketcher.Constraint("Tangent", first, first_pos, second, second_pos)
        )
    sketch.addConstraint(fc.Sketcher.Constraint("Equal", a1, a2))
    centre = int(sketch.addGeometry(fc.Part.Point(_pt(c)), True))
    sketch.addConstraint(fc.Sketcher.Constraint("Symmetric", a1, _CENTER, a2, _CENTER, centre, 1))
    return Geo(
        points={"start": (a1, _CENTER), "end": (a2, _CENTER), "center": (centre, 1)},
        every=[top, bottom, a1, a2],
    )


_BUILDERS: dict[type, Any] = {
    models.Line: _line_geo,
    models.Arc: _arc_geo,
    models.Circle: _circle_geo,
    models.Rect: _rect_geo,
    models.Slot: _slot_geo,
}


# --- constraints ---------------------------------------------------------------------------


def _point(geo: dict[str, Geo], ref: str) -> tuple[int, int]:
    name, _, part = ref.partition(".")
    return geo[name].points[part]


def _geometry_index(geo: dict[str, Geo], ref: str) -> int:
    name, _, part = ref.partition(".")
    item = geo[name]
    return (
        item.lines[part] if part else int(item.whole if item.whole is not None else item.every[0])
    )


def _is_point_ref(geo: dict[str, Geo], ref: str) -> bool:
    name, _, part = ref.partition(".")
    return bool(part) and part in geo[name].points


def _make(kind: str, *args: Any) -> Any:
    return fc.Sketcher.Constraint(kind, *args)


def _flat(geo: dict[str, Geo], refs: tuple[str, ...]) -> list[int]:
    return [value for ref in refs for value in _point(geo, ref)]


def _horizontal_or_vertical(name: str, geo: dict[str, Geo], c: models.Constraint) -> list[Any]:
    if len(c.refs) == 1:
        return [_make(name, _geometry_index(geo, c.refs[0]))]
    return [_make(name, *_flat(geo, c.refs))]


def _fix(sketch: Any, geo: dict[str, Geo], c: models.Constraint) -> list[Any]:
    ref = c.refs[0]
    if not _is_point_ref(geo, ref):
        name = ref.partition(".")[0]
        return [_make("Block", index) for index in geo[name].every]
    index, pos = _point(geo, ref)
    point = sketch.getPoint(index, pos)
    out: list[Any] = []
    for value, axis, kind in ((point.x, _AXIS_V, "DistanceX"), (point.y, _AXIS_H, "DistanceY")):
        if abs(value) < _ZERO_MM:
            out.append(_make("PointOnObject", index, pos, axis))
        else:
            out.append(_make(kind, _AXIS_H, _START, index, pos, value))
    return out


def _axis_distance(kind: str, geo: dict[str, Geo], c: models.Constraint) -> list[Any]:
    assert c.value is not None
    if abs(c.value) < _ZERO_MM:
        same = "Vertical" if kind == "DistanceX" else "Horizontal"
        return [_make(same, *_flat(geo, c.refs))]
    return [_make(kind, *_flat(geo, c.refs), c.value)]


def _constraints_for(sketch: Any, geo: dict[str, Geo], c: models.Constraint) -> list[Any]:
    kind, value = c.kind, c.value
    lines = [_geometry_index(geo, r) for r in c.refs if not _is_point_ref(geo, r)]
    table: dict[str, Any] = {
        "coincident": lambda: [_make("Coincident", *_flat(geo, c.refs))],
        "horizontal": lambda: _horizontal_or_vertical("Horizontal", geo, c),
        "vertical": lambda: _horizontal_or_vertical("Vertical", geo, c),
        "parallel": lambda: [_make("Parallel", *lines)],
        "perpendicular": lambda: [_make("Perpendicular", *lines)],
        "equal": lambda: [_make("Equal", *lines)],
        "tangent": lambda: [_make("Tangent", *lines)],
        "fix": lambda: _fix(sketch, geo, c),
        "radius": lambda: [_make("Radius", lines[0], value)],
        "diameter": lambda: [_make("Diameter", lines[0], value)],
        "length": lambda: [_make("Distance", lines[0], value)],
        "distance_x": lambda: _axis_distance("DistanceX", geo, c),
        "distance_y": lambda: _axis_distance("DistanceY", geo, c),
        "angle": lambda: [_make("Angle", lines[0], lines[1], math.radians(value or 0.0))],
    }
    result: list[Any] = table[kind]()
    return result


# --- the op --------------------------------------------------------------------------------


def build_sketch(ctx: BuildContext, op: models.Sketch) -> Any:
    """Create the sketch inside its body, solve it and record its degrees of freedom."""
    body = ctx.body(op.body)
    sketch = body.newObject("Sketcher::SketchObject", "Sketch")
    sketch.Label = op.label or op.id
    _attach(ctx, sketch, body, op)
    geo = {item.id: _BUILDERS[type(item)](sketch, item) for item in op.geometry}
    for constraint in op.constraints:
        for built in _constraints_for(sketch, geo, constraint):
            sketch.addConstraint(built)
    if sketch.solve() != 0:
        raise protocol.op_failed("solver_failed", op_id=op.id, op=op.OP)
    dof = int(sketch.DoF)
    if op.require_fully_constrained and dof > 0:
        raise protocol.op_failed("sketch_underconstrained", op_id=op.id, op=op.OP)
    ctx.sketches.append({"id": op.id, "dof": dof, "fully_constrained": dof == 0})
    ctx.register_feature(op.id, op.body, sketch)
    return sketch
