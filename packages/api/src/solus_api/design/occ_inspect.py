"""`onshape.inspect_part_studio` on the stored export (docs/api/onshape-design.md section 2).

Per part: name, volume, bounding box, mounting features (fastener holes, hex nut recesses) and
planar faces largest first. Pure and read-only: work is bounded (faces considered per part are
capped) and a malformed export raises `occ_step.StepError`. Part names are untrusted text; the
caller escapes and length-bounds them.
"""

from __future__ import annotations

from typing import Any

from OCP.BRepGProp import BRepGProp_Face
from OCP.gp import gp_Pnt, gp_Vec

from solus_api.design import occ_geom as g
from solus_api.design import occ_recognize as rec
from solus_api.design import occ_select, occ_step
from solus_api.design.types import Vec3

MAX_PLANAR_FACES = 24
#: Faces considered per part for ranking and recognition (security: bound the work).
MAX_FACES_CONSIDERED = 2000
MAX_RECOGNITION_FACES = 600
MAX_WALL_AREA_MM2 = 200.0
MAX_BORE_RADIUS_MM = 4.0
_DECIMALS = 3


def _round(values: Vec3) -> list[float]:
    return [round(float(v), _DECIMALS) + 0.0 for v in values]


def bore_face(face: Any) -> rec.Bore:
    origin, axis, radius = occ_select.cylinder_axis(face)
    surface = BRepGProp_Face(face)
    u0, u1, v0, v1 = surface.Bounds()
    on_face, normal = gp_Pnt(), gp_Vec()
    surface.Normal((u0 + u1) / 2.0, (v0 + v1) / 2.0, on_face, normal)
    offset = g.sub(origin, (on_face.X(), on_face.Y(), on_face.Z()))
    toward_axis = g.sub(offset, g.scale(axis, g.dot(offset, axis)))
    outward: Vec3 = (normal.X(), normal.Y(), normal.Z())
    return rec.Bore(
        axis_point=origin,
        axis=axis,
        radius=radius,
        vertices=g.vertices_of(face),
        concave=g.dot(outward, toward_axis) > 0.0,
        sweep_rad=float(u1 - u0),
    )


def _wall(face: Any) -> rec.Wall:
    return rec.Wall(
        normal=g.face_normal(face), centroid=g.face_centroid(face), vertices=g.vertices_of(face)
    )


def _features(planar: list[Any], cylinders: list[Any]) -> list[dict[str, Any]]:
    walls = [f for f in planar if g.area(f) <= MAX_WALL_AREA_MM2][:MAX_RECOGNITION_FACES]
    bores = [f for f in cylinders if occ_select.cylinder_axis(f)[2] <= MAX_BORE_RADIUS_MM]
    found = rec.holes([bore_face(f) for f in bores[:MAX_RECOGNITION_FACES]])
    return [*found, *rec.hex_recesses([_wall(f) for f in walls])]


def _planar_entries(planar: list[Any]) -> list[dict[str, Any]]:
    ranked = sorted(((g.area(f), f) for f in planar), key=lambda item: -item[0])
    return [
        {
            "normal": _round(g.face_normal(f)),
            "point": _round(g.interior_point(f)),
            "area_mm2": round(area, _DECIMALS),
        }
        for area, f in ranked[:MAX_PLANAR_FACES]
    ]


def _describe(part: occ_step.StepPart) -> dict[str, Any]:
    faces = g.faces_of(part.shape)[:MAX_FACES_CONSIDERED]
    planar = [f for f in faces if occ_select.is_planar(f)]
    cylinders = [f for f in faces if occ_select.is_cylindrical(f)]
    low, high = g.bbox(part.shape)
    return {
        "name": part.name,
        "volume_mm3": round(g.volume(part.shape), _DECIMALS),
        "bbox_mm": {"min": _round(low), "max": _round(high)},
        "features": _features(planar, cylinders),
        "planar_faces": _planar_entries(planar),
    }


def inspect_parts(step_text: str) -> list[dict[str, Any]]:
    """Every part of the export described for SOL, features first, then planar faces."""
    return [_describe(part) for part in occ_step.read_parts(step_text)]
