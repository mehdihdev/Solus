"""The fit of each new body on the existing parts of a built document (SOLUSDEV-332): FreeCAD
finds the faces where a new body sits flush on a part and the fastener holes of both; `fit` judges
them. Read-only and bounded: only parts and holes near a new body are read (bounding boxes
first), parts, faces and probes are capped, and the deadline is checked inside every loop. A
check cut short by a cap is reported (`fit_unchecked`, blocking), never passed silently
(SOLUSDEV-332 Phase 4)."""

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
#: Parts near one new body that are judged; more and the check is `fit_unchecked`.
MAX_PARTS = 50
#: Point-in-solid probes per report, over all bodies and parts.
MAX_PROBES = 20_000
MAX_BODIES_LISTED = 2
#: Characters of a part label shown (labels come from STEP product names: untrusted).
NAME_MAX = 60
#: How far around a new body the part's holes are read (mm).
_NEAR_MM = 1.0
#: A body this far from a part does not sit on it (mm).
TOUCH_MM = fit.ON_FACE_MM
_INSIDE_TOL = 1.0e-4
#: Less than this much of the new body inside a part is a touching face, not a misfit (mm^3).
ENTERS_MIN_MM3 = 1.0e-3
_SAME_PLANE_MM = 0.01
_PARALLEL = 0.999


class _OutOfBudgetError(Exception):
    """The probe budget ran out: the fit is reported unchecked."""


class _Budget:
    def __init__(self, ctx: BuildContext) -> None:
        self._ctx = ctx
        self._left = MAX_PROBES

    def __call__(self, probes: int = 0) -> None:
        self._ctx.deadline.check(op="fit")
        self._left -= probes
        if self._left < 0:
            raise _OutOfBudgetError


def _inside(shape: Any, point: fit.Vec) -> bool:
    return bool(shape.isInside(fc.vector(*point), _INSIDE_TOL, True))


def _near(box: Any, other: Any, margin: float) -> bool:
    grown = fc.App.BoundBox(box)
    grown.enlarge(margin)
    return bool(grown.intersect(other))


def _label(obj: Any, taken: dict[str, Any]) -> str:
    """A unique, one-line, bounded name for a part (two parts may share a label)."""
    text = "".join(ch if ch.isprintable() else " " for ch in str(obj.Label))
    base = " ".join(text.split())[:NAME_MAX] or str(obj.Name)
    name, n = base, 1
    while name in taken:
        n += 1
        name = f"{base} ({n})"
    return name


def _point(vector: Any) -> fit.Vec:
    return (float(vector.x), float(vector.y), float(vector.z))


def _holes(shape: Any, near: Any, check: _Budget) -> tuple[list[dict[str, Any]], bool]:
    """The part's holes within `near` (a bounding box), and whether all of them were read."""
    check()
    bores = [
        f
        for f in shape.Faces
        if isinstance(f.Surface, fc.Part.Cylinder)
        and float(f.Surface.Radius) <= MAX_BORE_RADIUS_MM
        and _near(f.BoundBox, near, _NEAR_MM)
    ]
    found = recognize.holes([bore_face(f) for f in bores[:MAX_RECOGNITION_FACES]], check)
    return found, len(bores) <= MAX_RECOGNITION_FACES and len(found) < recognize.MAX_HOLES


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


def _face_contact(face: Any, part: str, part_shape: Any, check: _Budget) -> fit.Contact | None:
    check(GRID * GRID)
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


def _contacts(body_shape: Any, parts: dict[str, Any], check: _Budget) -> list[fit.Contact]:
    planar = [f for f in body_shape.Faces if selectors.is_planar(f)]
    if len(planar) > MAX_FACES_PER_BODY:
        raise _OutOfBudgetError
    found = []
    for name, part_shape in parts.items():
        check()
        if not _touches(body_shape, part_shape):
            continue
        found += [c for f in planar if (c := _face_contact(f, name, part_shape, check)) is not None]
    return _merge(found)


def _entered(body_shape: Any, parts: dict[str, Any], check: _Budget) -> list[str]:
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


def _parts_near(ctx: BuildContext, shape: Any, new_names: set[str]) -> dict[str, Any] | None:
    """The existing solids whose bounding box reaches the new body, keyed by a unique label;
    None when there are more than MAX_PARTS of them."""
    parts: dict[str, Any] = {}
    for obj, part_shape in state.solid_objects(ctx.doc):
        if obj.Name in new_names or not _near(shape.BoundBox, part_shape.BoundBox, _NEAR_MM):
            continue
        if len(parts) == MAX_PARTS:
            return None
        parts[_label(obj, parts)] = part_shape
    return parts


def _assess(
    ctx: BuildContext, op_id: str, shape: Any, new_names: set[str], check: _Budget
) -> dict[str, Any]:
    unchecked = fit.assess(
        op_id, (), [], {}, _inside_none, _inside_none, has_parts=True, complete=False
    )
    parts = _parts_near(ctx, shape, new_names)
    if parts is None:
        return unchecked
    has_parts = len(state.solid_objects(ctx.doc)) > len(new_names)
    try:
        contacts = _contacts(shape, parts, check)
        holes_of: dict[str, list[dict[str, Any]]] = {}
        all_holes = True
        for c in contacts:
            if c.part not in holes_of:
                holes_of[c.part], read_all = _holes(parts[c.part], shape.BoundBox, check)
                all_holes = all_holes and read_all
        own, read_own = _holes(shape, shape.BoundBox, check)
        check(len(contacts) * 2 * len(own) + sum(map(len, holes_of.values())))
        return fit.assess(
            op_id,
            contacts,
            own,
            holes_of,
            lambda part, p: _inside(parts[part], p),
            functools.partial(_inside, shape),
            has_parts=has_parts,
            entered=_entered(shape, parts, check),
            all_holes=all_holes and read_own,
        )
    except _OutOfBudgetError:
        return unchecked


def _inside_none(*_args: Any) -> bool:
    return False


def report(ctx: BuildContext) -> dict[str, Any]:
    """`{bodies: [fit.assess(...) per new body, at most MAX_BODIES_LISTED], warnings: [...]}`
    for the document as built (the warnings of every new body)."""
    new = _new_bodies(ctx)
    new_names = {body.Name for body in new.values()}
    check = _Budget(ctx)
    bodies, warnings = [], []
    for op_id, body in new.items():
        shape = state.world_shape(body)
        if shape is None or not shape.Solids:
            continue
        assessed = _assess(ctx, op_id, shape, new_names, check)
        bodies.append(assessed)
        warnings += assessed["warnings"]
    return {"bodies": bodies[:MAX_BODIES_LISTED], "warnings": warnings}


def refuse_misfit(ctx: BuildContext) -> dict[str, Any]:
    """A real build commits nothing a dry run would say cannot be screwed on as designed; the
    report is returned so the result reuses it (no second pass after the commit)."""
    found = report(ctx)
    blocked = fit.blocking(found["warnings"])
    if blocked:
        error = protocol.op_failed("fit_failed", op="fit")
        error.details["warnings"] = blocked[: fit.MAX_HOLES_LISTED]
        raise error
    return found
