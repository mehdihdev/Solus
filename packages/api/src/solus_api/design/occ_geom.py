"""OpenCascade helpers for the local design preview (ADR-047.2, docs/api/onshape-design.md 4).

Plain tuples in, plain tuples out for vectors; OCP shapes only where a shape is the point. Pure:
no files, no network, no logging of geometry. Every boolean is cleaned (coplanar faces merged) so
selectors see the faces a CAD user would see, and every op result is settled into one valid solid.
"""

from __future__ import annotations

import math
from typing import Any

from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeEdge,
    BRepBuilderAPI_MakeFace,
    BRepBuilderAPI_MakePolygon,
    BRepBuilderAPI_MakeVertex,
)
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepClass import BRepClass_FaceClassifier
from OCP.BRepExtrema import BRepExtrema_DistShapeShape, BRepExtrema_IsOnEdge
from OCP.BRepGProp import BRepGProp, BRepGProp_Face
from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
from OCP.BRepTools import BRepTools
from OCP.gp import gp_Pnt, gp_Pnt2d, gp_Trsf, gp_Vec
from OCP.GProp import GProp_GProps
from OCP.LocOpe import LocOpe_DPrism
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.TopAbs import (
    TopAbs_EDGE,
    TopAbs_FACE,
    TopAbs_IN,
    TopAbs_ON,
    TopAbs_SOLID,
    TopAbs_VERTEX,
    TopAbs_WIRE,
)
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Compound
from OCP.TopTools import TopTools_IndexedMapOfShape, TopTools_ListOfShape

from solus_api.design.types import DesignOpFailedError, Vec3

#: A solid whose volume is at most this is empty (mm^3).
MIN_SOLID_MM3 = 1.0e-9
_BOUNDARY_SAMPLES = (0.1, 0.3, 0.5, 0.7, 0.9)
_ON_FACE_TOLERANCE = 1.0e-7


# --- vectors -------------------------------------------------------------------------------


def add(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def scale(a: Vec3, k: float) -> Vec3:
    return (a[0] * k, a[1] * k, a[2] * k)


def dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Vec3, b: Vec3) -> Vec3:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def norm(a: Vec3) -> float:
    return math.sqrt(dot(a, a))


def unit(a: Vec3) -> Vec3:
    length = norm(a)
    return scale(a, 1.0 / length) if length > 0.0 else (0.0, 0.0, 0.0)


def angle_deg(a: Vec3, b: Vec3) -> float:
    cosine = dot(unit(a), unit(b))
    return math.degrees(math.acos(max(-1.0, min(1.0, cosine))))


def parallel_angle_deg(a: Vec3, b: Vec3) -> float:
    angle = angle_deg(a, b)
    return min(angle, 180.0 - angle)


def _pnt(v: Vec3) -> Any:
    return gp_Pnt(v[0], v[1], v[2])


def _tup(p: Any) -> Vec3:
    return (float(p.X()), float(p.Y()), float(p.Z()))


# --- entities and measures -----------------------------------------------------------------


def _unique(shape: Any, kind: Any) -> list[Any]:
    seen = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, seen)
    return [seen.FindKey(i) for i in range(1, seen.Extent() + 1)]


def faces_of(shape: Any) -> list[Any]:
    return [TopoDS.Face_s(f) for f in _unique(shape, TopAbs_FACE)]


def edges_of(shape: Any) -> list[Any]:
    return [TopoDS.Edge_s(e) for e in _unique(shape, TopAbs_EDGE)]


def vertices_of(shape: Any) -> tuple[Vec3, ...]:
    return tuple(_tup(BRep_Tool.Pnt_s(TopoDS.Vertex_s(v))) for v in _unique(shape, TopAbs_VERTEX))


def solids_of(shape: Any) -> list[Any]:
    return [TopoDS.Solid_s(s) for s in _unique(shape, TopAbs_SOLID)]


def volume(shape: Any) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return float(props.Mass())


def bbox(shape: Any) -> tuple[Vec3, Vec3]:
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    x0, y0, z0, x1, y1, z1 = box.Get()
    return (x0, y0, z0), (x1, y1, z1)


def area(shape: Any) -> float:
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, props)
    return float(props.Mass())


def face_centroid(face: Any) -> Vec3:
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    return _tup(props.CentreOfMass())


def point_in_face(face: Any, point: Vec3, *, boundary: bool = False) -> bool:
    """Whether `point` (on the face's plane) lies inside the face, openings excluded; the rim
    counts only with `boundary=True`."""
    state = BRepClass_FaceClassifier(face, _pnt(point), _ON_FACE_TOLERANCE).State()
    return bool(state == TopAbs_IN or (boundary and state == TopAbs_ON))


def outline_face(face: Any) -> Any:
    """The face with its openings filled: bounded by the outer wire only."""
    return BRepBuilderAPI_MakeFace(BRepTools.OuterWire_s(face), True).Face()


def distance_to(shape: Any, point: Vec3) -> float:
    probe = BRepBuilderAPI_MakeVertex(_pnt(point)).Vertex()
    measure = BRepExtrema_DistShapeShape(probe, shape)
    return float(measure.Value()) if measure.IsDone() else math.inf


def face_normal(face: Any) -> Vec3:
    """The outward unit normal of `face` at the middle of its parameter range."""
    surface = BRepGProp_Face(face)
    u0, u1, v0, v1 = surface.Bounds()
    point, normal = gp_Pnt(), gp_Vec()
    surface.Normal((u0 + u1) / 2.0, (v0 + v1) / 2.0, point, normal)
    return unit((normal.X(), normal.Y(), normal.Z()))


def face_point(face: Any) -> Vec3:
    """A point on the face's surface at the middle of its parameter range."""
    surface = BRepGProp_Face(face)
    u0, u1, v0, v1 = surface.Bounds()
    point, normal = gp_Pnt(), gp_Vec()
    surface.Normal((u0 + u1) / 2.0, (v0 + v1) / 2.0, point, normal)
    return _tup(point)


def _wire_compound(face: Any) -> Any:
    compound = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(compound)
    walk = TopExp_Explorer(face, TopAbs_WIRE)
    while walk.More():
        builder.Add(compound, walk.Current())
        walk.Next()
    return compound


def interior_point(face: Any) -> Vec3:
    """A point strictly inside the face (not in one of its openings), as far from its boundary as
    a coarse parameter grid finds. It lies on no other face and no edge of the solid."""
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    surface = BRepAdaptor_Surface(face, True)
    outline = _wire_compound(face)
    best: tuple[float, Vec3] | None = None
    for fu in _BOUNDARY_SAMPLES:
        for fv in _BOUNDARY_SAMPLES:
            u, v = u0 + (u1 - u0) * fu, v0 + (v1 - v0) * fv
            state = BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), _ON_FACE_TOLERANCE).State()
            if state != TopAbs_IN:
                continue
            point = _tup(surface.Value(u, v))
            margin = distance_to(outline, point)
            if best is None or margin > best[0]:
                best = (margin, point)
    return best[1] if best is not None else face_point(face)


def edge_midpoint(edge: Any) -> Vec3:
    curve = BRepAdaptor_Curve(edge)
    return _tup(curve.Value((curve.FirstParameter() + curve.LastParameter()) / 2.0))


def _nearest_parameter(edge: Any, measure: Any, curve: Any) -> float:
    """The curve parameter of the point of `edge` the measure found nearest."""
    if not measure.IsDone():
        return float(curve.FirstParameter())
    if measure.SupportTypeShape2(1) == BRepExtrema_IsOnEdge:
        return float(measure.ParOnEdgeS2(1)[0])
    nearest = measure.PointOnShape2(1)  # an end vertex: the end of the curve closest to it
    ends = [curve.FirstParameter(), curve.LastParameter()]
    return float(min(ends, key=lambda t: nearest.Distance(curve.Value(t))))


def edge_tangent_near(edge: Any, point: Vec3) -> Vec3:
    """The unit tangent of `edge` at the point of it nearest to `point` (sign unspecified)."""
    measure = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(_pnt(point)).Vertex(), edge)
    curve = BRepAdaptor_Curve(edge)
    at, direction = gp_Pnt(), gp_Vec()
    curve.D1(_nearest_parameter(edge, measure, curve), at, direction)
    return unit((direction.X(), direction.Y(), direction.Z()))


def edge_center_and_length(edge: Any) -> tuple[Vec3, float]:
    props = GProp_GProps()
    BRepGProp.LinearProperties_s(edge, props)
    return _tup(props.CentreOfMass()), float(props.Mass())


# --- booleans ------------------------------------------------------------------------------


def _solid_only(shape: Any) -> Any:
    found = solids_of(shape)
    return found[0] if len(found) == 1 else shape


def clean(shape: Any) -> Any:
    """Merge coplanar and co-cylindrical faces, so one flat surface is one face."""
    unify = ShapeUpgrade_UnifySameDomain(shape, True, True, True)
    unify.Build()
    return unify.Shape()


def fuse_raw(a: Any, b: Any) -> Any:
    return BRepAlgoAPI_Fuse(a, b).Shape()


def fuse(a: Any, b: Any) -> Any:
    return _solid_only(clean(fuse_raw(a, b)))


def cut(a: Any, b: Any) -> Any:
    return _solid_only(clean(BRepAlgoAPI_Cut(a, b).Shape()))


def compound(shapes: list[Any]) -> Any:
    whole = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(whole)
    for shape in shapes:
        builder.Add(whole, shape)
    return whole


#: Live SOLUSDEV-332 finding (FreeCAD, same OCCT boolean): an exact common of a plate sunk into
#: the SO-101 wrist came back empty when their holes were coaxial; a fuzzy one is right.
BOOLEAN_FUZZ_MM = 1.0e-3


def common_volume(a: Any, b: Any, *, strict: bool = False) -> float:
    """The volume a and b share; `strict` (a gate reads it): a failed boolean raises
    `invalid_shape`, as the FreeCAD add-on does, instead of reading as no overlap."""
    arguments, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
    arguments.Append(a)
    tools.Append(b)
    common = BRepAlgoAPI_Common()
    common.SetArguments(arguments)
    common.SetTools(tools)
    common.SetFuzzyValue(BOOLEAN_FUZZ_MM)
    common.Build()
    if not common.IsDone():
        if strict:
            raise DesignOpFailedError("fit", "fit", "invalid_shape")
        return 0.0
    return max(volume(common.Shape()), 0.0)


def settle(shape: Any, op_id: str, op: str) -> Any:
    """`shape` as the one valid, non-empty solid an op must leave behind."""
    if shape.IsNull() or not BRepCheck_Analyzer(shape).IsValid():
        raise DesignOpFailedError(op_id, op, "recompute_failed")
    if len(solids_of(shape)) != 1 or volume(shape) <= MIN_SOLID_MM3:
        raise DesignOpFailedError(op_id, op, "invalid_shape")
    return solids_of(shape)[0]


# --- construction --------------------------------------------------------------------------


def moved(shape: Any, offset: Vec3) -> Any:
    shift = gp_Trsf()
    shift.SetTranslation(gp_Vec(*offset))
    return shape.Moved(TopLoc_Location(shift))


def transformed(shape: Any, matrix: tuple[float, ...]) -> Any:
    """`shape` under a row-major 4x4 rigid transform."""
    placement = gp_Trsf()
    placement.SetValues(*matrix[:12])
    return shape.Moved(TopLoc_Location(placement))


def rect_face(origin: Vec3, u: Vec3, v: Vec3, width: float, height: float) -> Any:
    corners = [origin, add(origin, scale(u, width))]
    corners += [add(corners[1], scale(v, height)), add(origin, scale(v, height))]
    polygon = BRepBuilderAPI_MakePolygon()
    for corner in corners:
        polygon.Add(_pnt(corner))
    polygon.Close()
    return BRepBuilderAPI_MakeFace(polygon.Wire(), True).Face()


def make_edge_line(start: Vec3, end: Vec3) -> Any:
    return BRepBuilderAPI_MakeEdge(_pnt(start), _pnt(end)).Edge()


def prism(face: Any, direction: Vec3, length: float, taper_deg: float) -> Any:
    """`face` swept `length` along unit `direction`; a positive `taper_deg` narrows it that way."""
    face = TopoDS.Face_s(face)  # a moved or reversed face is a bare shape to OCP until cast
    if abs(taper_deg) > 0.0:
        flat = face if dot(face_normal(face), direction) >= 0.0 else TopoDS.Face_s(face.Reversed())
        slant = length / math.cos(math.radians(taper_deg))
        solid = LocOpe_DPrism(flat, slant, math.radians(taper_deg)).Shape()
    else:
        solid = BRepPrimAPI_MakePrism(face, gp_Vec(*scale(direction, length))).Shape()
    return solid if volume(solid) >= 0.0 else solid.Reversed()
