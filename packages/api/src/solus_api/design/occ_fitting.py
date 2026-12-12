"""The fit of each new body on the existing parts in the local OpenCascade preview (SOLUSDEV-332,
the Onshape API route): the faces where a new body sits flush on a part and the fastener holes of
both, judged by `occ_fit` exactly as the FreeCAD add-on judges them. Pure and bounded: only parts
and holes near a new body are read (bounding boxes first); parts, faces, probes and time are
capped, and a check cut short is reported `fit_unchecked` (blocking), never passed silently
(SOLUSDEV-332 Phase 4). No geometry is logged."""

from __future__ import annotations

import functools
import time
from collections.abc import Callable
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
#: Parts near one new body that are judged; more and the check is `fit_unchecked`.
MAX_PARTS = 50
#: Point-in-solid probes per report, over all bodies and parts.
MAX_PROBES = 20_000
#: Seconds of fit work per report, well inside the OCC process's 120 s kill.
MAX_SECONDS = 30.0
MAX_BODIES_LISTED = 2
#: Characters of a part name shown (STEP product names: untrusted).
NAME_MAX = 60
_NEAR_MM = 1.0
TOUCH_MM = occ_fit.ON_FACE_MM
_INSIDE_TOL = 1.0e-4
#: Less than this much of the new body inside a part is a touching face, not a misfit (mm^3).
ENTERS_MIN_MM3 = 1.0e-3
_SAME_PLANE_MM = 0.01
_PARALLEL = 0.999


class _OutOfBudgetError(Exception):
    """The probe or time budget ran out: the fit is reported unchecked."""


class _Budget:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._until = clock() + MAX_SECONDS
        self._left = MAX_PROBES

    def __call__(self, probes: int = 0) -> None:
        self._left -= probes
        if self._left < 0 or self._clock() > self._until:
            raise _OutOfBudgetError


def _near(a: tuple[Vec3, Vec3], b: tuple[Vec3, Vec3], margin: float) -> bool:
    (alo, ahi), (blo, bhi) = a, b
    return all(alo[i] <= bhi[i] + margin and blo[i] <= ahi[i] + margin for i in range(3))


def _clean(name: str) -> str:
    text = "".join(ch if ch.isprintable() else " " for ch in name)
    return " ".join(text.split())[:NAME_MAX] or "part"


def _inside(shape: Any, point: Vec3) -> bool:
    classifier = BRepClass3d_SolidClassifier(shape, gp_Pnt(*point), _INSIDE_TOL)
    return bool(classifier.State() == TopAbs_IN)


def _holes(
    shape: Any, near: tuple[Vec3, Vec3], check: _Budget
) -> tuple[list[dict[str, Any]], bool]:
    """The holes within `near` (a bounding box), and whether all of them were read."""
    check()
    bores = [
        f
        for f in g.faces_of(shape)
        if occ_select.is_cylindrical(f)
        and occ_select.cylinder_axis(f)[2] <= MAX_BORE_RADIUS_MM
        and _near(g.bbox(f), near, _NEAR_MM)
    ]
    found = rec.holes([bore_face(f) for f in bores[:MAX_RECOGNITION_FACES]])
    complete = len(bores) <= MAX_RECOGNITION_FACES and len(found) < rec.MAX_HOLES
    # The add-on's hole shape, which `occ_fit` reads (this recogniser says `center`).
    holes = [
        {
            "center_mm": h["center"],
            "axis": h["axis"],
            "diameter_mm": h["diameter_mm"],
            "depth_mm": h["depth_mm"],
            "fits": None,
        }
        for h in found
    ]
    return holes, complete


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


def _face_contact(face: Any, part: str, part_shape: Any, check: _Budget) -> occ_fit.Contact | None:
    check(GRID * GRID)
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


def _contacts(body: Any, parts: dict[str, Any], check: _Budget) -> list[occ_fit.Contact]:
    planar = [f for f in g.faces_of(body) if occ_select.is_planar(f)]
    if len(planar) > MAX_FACES_PER_BODY:
        raise _OutOfBudgetError
    found = []
    for name, part in parts.items():
        check()
        if _touches(body, part):
            found += [c for f in planar if (c := _face_contact(f, name, part, check)) is not None]
    return _merge(found)


def _entered(body: Any, parts: dict[str, Any], check: _Budget) -> list[str]:
    """The existing parts the new body is partly inside (the parts are already near it; a
    failed boolean raises rather than reading as no overlap)."""
    found = []
    for name, part in parts.items():
        check()
        if g.common_volume(body, part, strict=True) > ENTERS_MIN_MM3:
            found.append(name)
    return found


def _scene(state: BuildState) -> tuple[dict[str, Any], dict[str, Any]]:
    """`(new bodies by op id, existing parts by unique name)`: the assembly when the plan inserts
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
        base = _clean(name)
        for shape in shapes:
            key, n = base, 1
            while key in parts:
                n += 1
                key = f"{base} ({n})"
            parts[key] = shape
    return new, parts


def _never(*_args: Any) -> bool:
    return False


def _assess(body_id: str, shape: Any, parts: dict[str, Any], check: _Budget) -> dict[str, Any]:
    unchecked = occ_fit.assess(body_id, (), [], {}, _never, _never, has_parts=True, complete=False)
    box = g.bbox(shape)
    near = {n: p for n, p in parts.items() if _near(box, g.bbox(p), _NEAR_MM)}
    if len(near) > MAX_PARTS:
        return unchecked
    try:
        contacts = _contacts(shape, near, check)
        holes_of: dict[str, list[dict[str, Any]]] = {}
        all_holes = True
        for c in contacts:
            if c.part not in holes_of:
                holes_of[c.part], read_all = _holes(near[c.part], box, check)
                all_holes = all_holes and read_all
        own, read_own = _holes(shape, box, check)
        check(len(contacts) * 2 * len(own) + sum(map(len, holes_of.values())))
        return occ_fit.assess(
            body_id,
            contacts,
            own,
            holes_of,
            lambda part, p: _inside(near[part], p),
            functools.partial(_inside, shape),
            has_parts=bool(parts),
            entered=_entered(shape, near, check),
            all_holes=all_holes and read_own,
        )
    except _OutOfBudgetError:
        return unchecked


def report(state: BuildState, *, clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """`{bodies: [occ_fit.assess(...) per new body, at most MAX_BODIES_LISTED], warnings: [...]}`
    for the preview as built (the warnings of every new body)."""
    new, parts = _scene(state)
    check = _Budget(clock)
    bodies, warnings = [], []
    for body_id, shape in new.items():
        assessed = _assess(body_id, shape, parts, check)
        bodies.append(assessed)
        warnings += assessed["warnings"]
    return {"bodies": bodies[:MAX_BODIES_LISTED], "warnings": warnings}
