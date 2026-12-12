"""Read-only inspection (API doc section 2): documents, STEP files, measurements and clearance.

Objects are looked up by exact `Name` (never evaluated). Output is bounded: objects, faces and
labels are capped so no unbounded document content reaches the model. Nothing here mutates a
document; a STEP file is read with `Part.read`, which touches no open document."""

from __future__ import annotations

from typing import Any

from . import args, documents, fc, paths, protocol, recognize, selectors, state

MAX_OBJECTS_DEFAULT = 200
MAX_OBJECTS_LIMIT = 500
MAX_LABEL = 120
MAX_STEP_BYTES = 50 * 1024 * 1024
MAX_PLANAR_FACES = 100
MAX_CYLINDRICAL_FACES = 50
MAX_CLEARANCE_PAIRS = 120
#: Recognition inputs (security review): faces small enough to be a nut-pocket wall or a fastener
#: bore, at most this many of each kind.
MAX_RECOGNITION_FACES = 600
MAX_WALL_AREA_MM2 = 200.0
MAX_BORE_RADIUS_MM = 4.0
_MEASURES = ("bbox", "volume", "area", "center_of_mass", "distance")


def _object_entry(obj: Any) -> dict[str, Any]:
    placement = getattr(obj, "Placement", None)
    shape = state.shape_of(obj)
    parent = obj.getParentGeoFeatureGroup()
    is_sketch = obj.TypeId == "Sketcher::SketchObject"
    return {
        "name": obj.Name,
        "label": str(obj.Label)[:MAX_LABEL],
        "type_id": obj.TypeId,
        "visible": bool(getattr(obj, "Visibility", True)),
        "placement": _placement_block(placement),
        "shape": state.shape_summary(shape) if shape is not None else None,
        "sketch": _sketch_block(obj) if is_sketch else None,
        "parent": parent.Name if parent is not None else None,
    }


def _placement_block(placement: Any) -> dict[str, Any]:
    if placement is None:
        return {"position_mm": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, 1.0], "angle_deg": 0.0}
    axis = placement.Rotation.Axis
    return {
        "position_mm": state.xyz(placement.Base),
        "axis": state.xyz(axis),
        "angle_deg": float(placement.Rotation.Angle) * 180.0 / 3.141592653589793,
    }


def _sketch_block(sketch: Any) -> dict[str, Any]:
    sketch.solve()
    return {
        "dof": int(sketch.DoF),
        "geometry_count": int(sketch.GeometryCount),
        "constraint_count": int(sketch.ConstraintCount),
    }


def inspect_document(params: dict[str, Any], deadline: protocol.Deadline) -> dict[str, Any]:
    args.check_keys(params, ("document",), ("max_objects",))
    name = args.doc_name(params)
    limit = args.integer(params, "max_objects", 1, MAX_OBJECTS_LIMIT, MAX_OBJECTS_DEFAULT)
    doc = documents.open_document(name)
    objects = list(doc.Objects)
    return {
        "document": name,
        "fingerprint": state.document_fingerprint(doc),
        "truncated": len(objects) > limit,
        "objects": [_object_entry(obj) for obj in objects[:limit]],
    }


# --- STEP ----------------------------------------------------------------------------------


def _planar_entry(face: Any) -> dict[str, Any]:
    return {
        "normal": state.xyz(selectors.face_normal(face)),
        "centroid_mm": state.xyz(face.CenterOfMass),
        "area_mm2": float(face.Area),
    }


def _cylinder_entry(face: Any) -> dict[str, Any]:
    surface = face.Surface
    return {
        "axis_point_mm": state.xyz(surface.Center),
        "axis": state.xyz(surface.Axis),
        "radius_mm": float(surface.Radius),
        "area_mm2": float(face.Area),
    }


def _point(vector: Any) -> recognize.Vec:
    return (float(vector.x), float(vector.y), float(vector.z))


def _wall(face: Any) -> recognize.PlanarFace:
    return recognize.PlanarFace(
        normal=_point(selectors.face_normal(face)),
        centroid=_point(face.CenterOfMass),
        vertices=tuple(_point(v.Point) for v in face.Vertexes),
    )


def bore_face(face: Any) -> recognize.CylinderFace:
    surface = face.Surface
    u0, u1, v0, v1 = face.ParameterRange
    u, v = (u0 + u1) / 2, (v0 + v1) / 2
    on_face, normal = face.valueAt(u, v), face.normalAt(u, v)
    axis = surface.Axis
    offset = surface.Center - on_face
    toward_axis = offset - axis * offset.dot(axis)
    return recognize.CylinderFace(
        axis_point=_point(surface.Center),
        axis=_point(axis),
        radius=float(surface.Radius),
        vertices=tuple(_point(v.Point) for v in face.Vertexes),
        concave=normal.dot(toward_axis) > 0,
        sweep_rad=float(u1 - u0),
    )


def _features(
    planar: list[Any], cylinders: list[Any], deadline: protocol.Deadline
) -> dict[str, Any]:
    """Holes and hex nut recesses from the small faces a fastener feature is made of; bounded and
    deadline-checked (security review: the matching is quadratic in faces)."""

    def check() -> None:
        deadline.check(op="inspect_step")

    walls = [f for f in planar if float(f.Area) <= MAX_WALL_AREA_MM2]
    bores = [f for f in cylinders if float(f.Surface.Radius) <= MAX_BORE_RADIUS_MM]
    found_holes = recognize.holes([bore_face(f) for f in bores[:MAX_RECOGNITION_FACES]], check)
    return {
        "holes": found_holes,
        "hex_recesses": recognize.hex_recesses(
            [_wall(f) for f in walls[:MAX_RECOGNITION_FACES]], found_holes, check
        ),
        "truncated": len(walls) > MAX_RECOGNITION_FACES or len(bores) > MAX_RECOGNITION_FACES,
    }


def _by_area(faces: list[Any]) -> list[Any]:
    return sorted(faces, key=lambda face: -float(face.Area))


def inspect_step(params: dict[str, Any], deadline: protocol.Deadline) -> dict[str, Any]:
    args.check_keys(params, ("workspace", "path"))
    workspace = args.string(params, "workspace")
    relative = args.string(params, "path")
    source = paths.existing_file(workspace, relative, (".step", ".stp"), max_bytes=MAX_STEP_BYTES)
    try:
        shape = fc.Part.read(str(source))
    except Exception:  # noqa: BLE001 - OCC raises its own types for a bad file
        raise protocol.op_failed("step_import_failed", op="inspect_step") from None
    planar = _by_area([f for f in shape.Faces if selectors.is_planar(f)])
    cylinders = _by_area([f for f in shape.Faces if isinstance(f.Surface, fc.Part.Cylinder)])
    # Recognised features first, raw face lists last: SOL reads a tool result through a size
    # cap, so what it most needs must come before the bulk (live SOLUSDEV-331 finding).
    return {
        "path": relative,
        "bbox_mm": state.bbox_min_max(shape),
        "volume_mm3": float(shape.Volume),
        "area_mm2": float(shape.Area),
        "solid_count": len(shape.Solids),
        "face_count": len(shape.Faces),
        "features": _features(planar, cylinders, deadline),
        "truncated": {
            "planar_faces": len(planar) > MAX_PLANAR_FACES,
            "cylindrical_faces": len(cylinders) > MAX_CYLINDRICAL_FACES,
        },
        "cylindrical_faces": [_cylinder_entry(f) for f in cylinders[:MAX_CYLINDRICAL_FACES]],
        "planar_faces": [_planar_entry(f) for f in planar[:MAX_PLANAR_FACES]],
    }


# --- measure and clearance -----------------------------------------------------------------


def _object(doc: Any, name: str) -> Any:
    obj = doc.getObject(name)
    if obj is None:
        raise protocol.AddonError(protocol.CODE_OBJECT_NOT_FOUND)
    return obj


def _shape(doc: Any, name: str) -> Any:
    shape = state.world_shape(_object(doc, name))
    if shape is None:
        raise protocol.AddonError(protocol.CODE_NOT_A_SOLID)
    return shape


def _distance(first: Any, second: Any) -> dict[str, Any]:
    try:
        minimum, points, _info = first.distToShape(second)
    except Exception:  # noqa: BLE001 - OCC raises its own types
        raise protocol.op_failed("invalid_shape", op="measure") from None
    return {
        "min_distance_mm": float(minimum),
        "closest_points_mm": [state.xyz(points[0][0]), state.xyz(points[0][1])],
    }


def _value(what: str, shape: Any, other: Any | None) -> Any:
    if what == "bbox":
        return state.bbox_with_size(shape)
    if what == "area":
        return float(shape.Area)
    if what == "center_of_mass":
        return state.xyz(shape.CenterOfMass)
    if what == "distance":
        return _distance(shape, other)
    if not shape.Solids:
        raise protocol.AddonError(protocol.CODE_NOT_A_SOLID)
    return float(shape.Volume)


def measure(params: dict[str, Any], deadline: protocol.Deadline) -> dict[str, Any]:
    args.check_keys(params, ("document", "what", "object"), ("other",))
    name = args.doc_name(params)
    what = args.choice(params, "what", _MEASURES)
    object_name = args.object_name(params, "object")
    if (what == "distance") != ("other" in params):
        raise args.invalid("$.other", "conflicting_fields")
    doc = documents.open_document(name)
    shape = _shape(doc, object_name)
    other_name = args.object_name(params, "other") if what == "distance" else None
    other = _shape(doc, other_name) if other_name is not None else None
    result: dict[str, Any] = {
        "document": name,
        "what": what,
        "object": object_name,
        "value": _value(what, shape, other),
    }
    if other_name is not None:
        result["other"] = other_name
    return result


def _status(distance: float, volume: float, minimum: float) -> str:
    if volume > state.INTERFERENCE_MIN_MM3:
        return "interfering"
    if distance <= 0.0:
        return "touching"
    return "below_min" if distance <= minimum else "clear"


def _pair(doc: Any, a: str, b: str, minimum: float) -> dict[str, Any]:
    first, second = _shape(doc, a), _shape(doc, b)
    measured = _distance(first, second)
    volume = state.common_volume(first, second)
    return {
        "a": a,
        "b": b,
        **measured,
        "interference_volume_mm3": volume,
        "status": _status(measured["min_distance_mm"], volume, minimum),
    }


def check_clearance(params: dict[str, Any], deadline: protocol.Deadline) -> dict[str, Any]:
    args.check_keys(params, ("document", "objects"), ("min_clearance_mm",))
    name = args.doc_name(params)
    names = args.string_list(params, "objects", 2, 16, unique=True)
    minimum = args.number(params, "min_clearance_mm", 0.0, 100.0, 0.0)
    doc = documents.open_document(name)
    pairs = []
    for index, a in enumerate(names):
        for b in names[index + 1 :]:
            deadline.check(op="check_clearance")
            pairs.append(_pair(doc, a, b, minimum))
    return {
        "document": name,
        "pairs": pairs,
        "any_interference": any(pair["status"] == "interfering" for pair in pairs),
    }
