"""The fit of each new body on the existing parts in the local OpenCascade preview (SOLUSDEV-332,
the Onshape API route): the faces where a new body sits flush on a part and the fastener holes of
both, judged by `occ_fit` exactly as the FreeCAD add-on judges them. Pure and bounded: faces
sampled per body, parts considered and points probed are capped; no geometry is logged."""

from __future__ import annotations

import functools
from typing import Any

from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepTools import BRepTools
from OCP.gp import gp_Pnt
from OCP.TopAbs import TopAbs_IN
from solus_contracts.design import models as m

from solus_api.design import occ_fit, occ_select
from solus_api.design import occ_geom as g
from solus_api.design import occ_recognize as rec
from solus_api.design.occ_inspect import MAX_BORE_RADIUS_MM, MAX_RECOGNITION_FACES, bore_face
from solus_api.design.occ_state import BuildState
from solus_api.design.types import Vec3

#: Sample points per contact-face axis (a 5 x 5 grid over the face's parameter range).
GRID = 5
MAX_FACES_PER_BODY = 200
MAX_PARTS = 50
TOUCH_MM = occ_fit.ON_FACE_MM
_INSIDE_TOL = 1.0e-4
#: Less than this much of the new body inside a part is a touching face, not a misfit (mm^3).
ENTERS_MIN_MM3 = 1.0e-3
_SAME_PLANE_MM = 0.01
_PARALLEL = 0.999


def _inside(shape: Any, point: Vec3) -> bool:
    classifier = BRepClass3d_SolidClassifier(shape, gp_Pnt(*point), _INSIDE_TOL)
    return bool(classifier.State() == TopAbs_IN)


def _holes(shape: Any) -> list[dict[str, Any]]:
    bores = [
        f
        for f in g.faces_of(shape)
        if occ_select.is_cylindrical(f) and occ_select.cylinder_axis(f)[2] <= MAX_BORE_RADIUS_MM
    ]
    found = rec.holes([bore_face(f) for f in bores[:MAX_RECOGNITION_FACES]])
    # The add-on's hole shape, which `occ_fit` reads (this recogniser says `center`).
    return [
        {
            "center_mm": h["center"],
            "axis": h["axis"],
            "diameter_mm": h["diameter_mm"],
            "depth_mm": h["depth_mm"],
            "fits": None,
        }
        for h in found
    ]


def _samples(face: Any) -> list[Vec3]:
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    surface = BRepAdaptor_Surface(face, True)
    points = []
    for i in range(GRID):
        for j in range(GRID):
            at = surface.Value(u0 + (u1 - u0) * (i + 0.5) / GRID, v0 + (v1 - v0) * (j + 0.5) / GRID)
            point = (at.X(), at.Y(), at.Z())
            if g.point_in_face(face, point):
                points.append(point)
    return points


def _face_contact(face: Any, part: str, part_shape: Any) -> occ_fit.Contact | None:
    normal = g.face_normal(face)
    points = _samples(face)
    hits = [p for p in points if _inside(part_shape, g.add(p, g.scale(normal, occ_fit.PROBE_MM)))]
    if not hits:
        return None
    area = g.area(face) * len(hits) / len(points)
    return occ_fit.Contact(part=part, point=hits[0], normal=normal, area_mm2=area)


def _merge(contacts: list[occ_fit.Contact]) -> list[occ_fit.Contact]:
    """One contact per part and plane: a face split by a hole or a groove is still one face."""
    merged: list[occ_fit.Contact] = []
    for c in contacts:
        twin = next(
            (
                i
                for i, k in enumerate(merged)
                if k.part == c.part
                and g.dot(k.normal, c.normal) > _PARALLEL
                and abs(g.dot(g.sub(c.point, k.point), k.normal)) < _SAME_PLANE_MM
            ),
            None,
        )
        if twin is None:
            merged.append(c)
        else:
            k = merged[twin]
            merged[twin] = occ_fit.Contact(k.part, k.point, k.normal, k.area_mm2 + c.area_mm2)
    return sorted(merged, key=lambda c: -c.area_mm2)


def _touches(body: Any, part: Any) -> bool:
    (alo, ahi), (blo, bhi) = g.bbox(body), g.bbox(part)
    if any(alo[i] > bhi[i] + TOUCH_MM or blo[i] > ahi[i] + TOUCH_MM for i in range(3)):
        return False
    measure = BRepExtrema_DistShapeShape(body, part)
    return bool(measure.IsDone()) and float(measure.Value()) <= TOUCH_MM


def _contacts(body: Any, parts: dict[str, Any]) -> list[occ_fit.Contact]:
    planar = [f for f in g.faces_of(body) if occ_select.is_planar(f)][:MAX_FACES_PER_BODY]
    found = []
    for name, part in parts.items():
        if _touches(body, part):
            found += [c for f in planar if (c := _face_contact(f, name, part)) is not None]
    return _merge(found)


def _entered(body: Any, parts: dict[str, Any]) -> list[str]:
    """The existing parts the new body is partly inside (bounding boxes first: a boolean per
    nearby part only)."""
    (alo, ahi) = g.bbox(body)
    found = []
    for name, part in parts.items():
        (blo, bhi) = g.bbox(part)
        if any(alo[i] > bhi[i] or blo[i] > ahi[i] for i in range(3)):
            continue
        if g.common_volume(body, part) > ENTERS_MIN_MM3:
            found.append(name)
    return found


def _scene(state: BuildState) -> tuple[dict[str, Any], dict[str, Any]]:
    """`(new bodies by op id, existing parts by name)`: the assembly when the plan inserts
    instances, else the Part Studio (the parts a body edits are not existing parts)."""
    if state.instances:
        new = {i.body: i.shape for i in state.instances.values()}
        pool = state.assembly
    else:
        fresh = {op.id for op in state.plan.ops if isinstance(op, m.Body) and not op.existing}
        new = {b: shape for b, shape in state.tips.items() if b in fresh}
        edited = set(state.edited.values())
        pool = {n: s for n, s in state.parts.items() if n not in edited}
    parts: dict[str, Any] = {}
    for name, shapes in pool.items():
        for index, shape in enumerate(shapes):
            if len(parts) < MAX_PARTS:
                parts[name if index == 0 else f"{name} ({index + 1})"] = shape
    return new, parts


def report(state: BuildState) -> dict[str, Any]:
    """`{bodies: [occ_fit.assess(...) per new body], warnings: [...]}` for the preview as built."""
    new, parts = _scene(state)
    bodies, warnings = [], []
    holes_of: dict[str, list[dict[str, Any]]] = {}
    for body_id, shape in new.items():
        contacts = _contacts(shape, parts)
        for c in contacts:
            if c.part not in holes_of:
                holes_of[c.part] = _holes(parts[c.part])
        assessed = occ_fit.assess(
            body_id,
            contacts,
            _holes(shape),
            holes_of,
            lambda part, p: _inside(parts[part], p),
            functools.partial(_inside, shape),
            has_parts=bool(parts),
            entered=_entered(shape, parts),
        )
        bodies.append(assessed)
        warnings += assessed["warnings"]
    return {"bodies": bodies, "warnings": warnings}
