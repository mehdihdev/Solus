"""The fit of each new body on the existing parts of a built document (SOLUSDEV-332): FreeCAD
finds the faces where a new body sits flush on a part and the fastener holes of both; `fit` judges
them. Read-only and bounded: faces sampled per body, parts considered and points probed are
capped, and the deadline is checked per part."""

from __future__ import annotations

import functools
from typing import Any

from . import fc, fit, protocol, recognize, selectors, state
from ._ops import models
from .context import BuildContext
from .inspect import MAX_BORE_RADIUS_MM, MAX_RECOGNITION_FACES, bore_face

#: Sample points per contact-face axis (a 5 x 5 grid over the face's parameter range).
GRID = 5
MAX_FACES_PER_BODY = 200
MAX_PARTS = 50
#: A body this far from a part does not sit on it (mm).
TOUCH_MM = fit.ON_FACE_MM
_INSIDE_TOL = 1.0e-4
#: Less than this much of the new body inside a part is a touching face, not a misfit (mm^3).
ENTERS_MIN_MM3 = 1.0e-3
_SAME_PLANE_MM = 0.01
_PARALLEL = 0.999


def _inside(shape: Any, point: fit.Vec) -> bool:
    return bool(shape.isInside(fc.vector(*point), _INSIDE_TOL, True))


def _point(vector: Any) -> fit.Vec:
    return (float(vector.x), float(vector.y), float(vector.z))


def _holes(shape: Any) -> list[dict[str, Any]]:
    bores = [
        f
        for f in shape.Faces
        if isinstance(f.Surface, fc.Part.Cylinder) and float(f.Surface.Radius) <= MAX_BORE_RADIUS_MM
    ]
    return recognize.holes([bore_face(f) for f in bores[:MAX_RECOGNITION_FACES]])


def _samples(face: Any) -> list[Any]:
    u0, u1, v0, v1 = face.ParameterRange
    points = []
    for i in range(GRID):
        for j in range(GRID):
            u = u0 + (u1 - u0) * (i + 0.5) / GRID
            v = v0 + (v1 - v0) * (j + 0.5) / GRID
            point = face.valueAt(u, v)
            if face.isInside(point, _INSIDE_TOL, True):
                points.append(point)
    return points


def _face_contact(face: Any, part: str, part_shape: Any) -> fit.Contact | None:
    normal = selectors.face_normal(face)
    points = _samples(face)
    if not points:
        return None
    hits = [p for p in points if part_shape.isInside(p + normal * fit.PROBE_MM, _INSIDE_TOL, True)]
    if not hits:
        return None
    area = float(face.Area) * len(hits) / len(points)
    return fit.Contact(part=part, point=_point(hits[0]), normal=_point(normal), area_mm2=area)


def _merge(contacts: list[fit.Contact]) -> list[fit.Contact]:
    """One contact per part and plane: a face split by a hole or a groove is still one face."""
    merged: list[fit.Contact] = []
    for c in contacts:
        twin = next(
            (
                i
                for i, m in enumerate(merged)
                if m.part == c.part
                and fit._dot(m.normal, c.normal) > _PARALLEL
                and abs(fit._dot(fit._sub(c.point, m.point), m.normal)) < _SAME_PLANE_MM
            ),
            None,
        )
        if twin is None:
            merged.append(c)
        else:
            m = merged[twin]
            merged[twin] = fit.Contact(m.part, m.point, m.normal, m.area_mm2 + c.area_mm2)
    return sorted(merged, key=lambda c: -c.area_mm2)


def _touches(body_shape: Any, part_shape: Any) -> bool:
    box = body_shape.BoundBox
    box.enlarge(TOUCH_MM * 2)
    if not box.intersect(part_shape.BoundBox):
        return False
    return float(body_shape.distToShape(part_shape)[0]) <= TOUCH_MM


def _contacts(body_shape: Any, parts: dict[str, Any], check: Any) -> list[fit.Contact]:
    planar = [f for f in body_shape.Faces if selectors.is_planar(f)][:MAX_FACES_PER_BODY]
    found = []
    for name, part_shape in parts.items():
        check()
        if not _touches(body_shape, part_shape):
            continue
        found += [c for f in planar if (c := _face_contact(f, name, part_shape)) is not None]
    return _merge(found)


def _entered(body_shape: Any, parts: dict[str, Any], check: Any) -> list[str]:
    """The existing parts the new body is partly inside (live: a plate sunk 1.2 mm into the
    SO-101 wrist)."""
    found = []
    for name, part_shape in parts.items():
        check()
        if state.common_volume(body_shape, part_shape) > ENTERS_MIN_MM3:
            found.append(name)
    return found


def _new_bodies(ctx: BuildContext) -> dict[str, Any]:
    return {
        op.id: ctx.bodies[op.id]
        for op in ctx.plan.ops
        if isinstance(op, models.Body) and not op.existing and op.id in ctx.bodies
    }


def report(ctx: BuildContext) -> dict[str, Any]:
    """`{bodies: [fit.assess(...) per new body], warnings: [...]}` for the document as built."""
    new = _new_bodies(ctx)
    new_names = {body.Name for body in new.values()}
    parts: dict[str, Any] = {}
    for obj, shape in state.solid_objects(ctx.doc):
        if obj.Name not in new_names and len(parts) < MAX_PARTS:
            parts.setdefault(str(obj.Label)[:120], shape)

    def check() -> None:
        ctx.deadline.check(op="fit")

    bodies, warnings = [], []
    holes_of: dict[str, list[dict[str, Any]]] = {}
    for op_id, body in new.items():
        shape = state.world_shape(body)
        if shape is None or not shape.Solids:
            continue
        contacts = _contacts(shape, parts, check)
        for c in contacts:
            if c.part not in holes_of:
                holes_of[c.part] = _holes(parts[c.part])
        assessed = fit.assess(
            op_id,
            contacts,
            _holes(shape),
            holes_of,
            lambda part, p: _inside(parts[part], p),
            functools.partial(_inside, shape),
            has_parts=bool(parts),
            entered=_entered(shape, parts, check),
        )
        bodies.append(assessed)
        warnings += assessed["warnings"]
    return {"bodies": bodies, "warnings": warnings}


def refuse_misfit(ctx: BuildContext) -> None:
    """A real build commits nothing a dry run would say cannot be screwed on as designed."""
    blocked = fit.blocking(report(ctx)["warnings"])
    if blocked:
        error = protocol.op_failed("fit_failed", op="fit")
        error.details["warnings"] = blocked[: fit.MAX_HOLES_LISTED]
        raise error
