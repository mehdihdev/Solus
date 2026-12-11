"""Reading real documents: shape summaries, the document state description and its fingerprint
(API doc section 9), the solids of a document and the interference between them.

Every function here only READS; nothing mutates a document."""

from __future__ import annotations

from typing import Any

from . import protocol
from ._ops import fingerprint

INTERFERENCE_MIN_MM3 = 1.0e-6
#: Live SOLUSDEV-332 finding: an exact boolean of a plate sunk into the SO-101 wrist came back
#: EMPTY when the plate's holes were coaxial with the wrist's (coincident cylinders), so 317 mm^3
#: of interference read as none. A fuzzy boolean at this tolerance (mm) gets it right.
BOOLEAN_FUZZ_MM = 1.0e-3
MAX_INTERFERENCE_PAIRS_LISTED = 20
BODY_TYPE = "PartDesign::Body"
PART_DESIGN_FEATURE = "PartDesign::Feature"


def shape_of(obj: Any) -> Any | None:
    """`obj.Shape` as stored (body-local for a feature inside a Body), or None when it has none."""
    shape = getattr(obj, "Shape", None)
    if shape is None or shape.isNull():
        return None
    return shape


def world_shape(obj: Any) -> Any | None:
    """The object's shape in global coordinates (a feature's shape is in its Body's frame)."""
    shape = shape_of(obj)
    if shape is None:
        return None
    parent = obj.getParentGeoFeatureGroup()
    if parent is None or parent.TypeId != BODY_TYPE:
        return shape
    moved = shape.copy()
    moved.Placement = parent.Placement.multiply(shape.Placement)
    return moved


def xyz(vector: Any) -> list[float]:
    return [float(vector.x), float(vector.y), float(vector.z)]


def bbox_min_max(shape: Any) -> dict[str, list[float]]:
    box = shape.BoundBox
    return {"min": [box.XMin, box.YMin, box.ZMin], "max": [box.XMax, box.YMax, box.ZMax]}


def bbox_with_size(shape: Any) -> dict[str, list[float]]:
    box = bbox_min_max(shape)
    box["size"] = [hi - lo for lo, hi in zip(box["min"], box["max"], strict=True)]
    return box


def shape_summary(shape: Any) -> dict[str, Any]:
    """The `shape` block of `inspect_document`."""
    return {
        "bbox_mm": bbox_min_max(shape),
        "volume_mm3": float(shape.Volume),
        "area_mm2": float(shape.Area),
        "solid_count": len(shape.Solids),
        "face_count": len(shape.Faces),
        "edge_count": len(shape.Edges),
        "is_valid": bool(shape.isValid()),
    }


def placement_list(placement: Any) -> list[float]:
    """`[x, y, z, qx, qy, qz, qw]`."""
    base = placement.Base
    qx, qy, qz, qw = placement.Rotation.Q
    return [base.x, base.y, base.z, qx, qy, qz, qw]


def _state_shape(obj: Any) -> dict[str, Any] | None:
    shape = shape_of(obj)
    if shape is None:
        return None
    box = shape.BoundBox
    return {
        "volume_mm3": float(shape.Volume),
        "bbox_mm": [box.XMin, box.YMin, box.ZMin, box.XMax, box.YMax, box.ZMax],
        "faces": len(shape.Faces),
        "edges": len(shape.Edges),
    }


def state_description(doc: Any) -> dict[str, Any]:
    """The document state of API doc section 9. Visibility, camera, selection, file path, the
    modified flag, timestamps and undo state are deliberately absent."""
    objects = []
    for obj in doc.Objects:
        placement = getattr(obj, "Placement", None)
        objects.append(
            {
                "name": obj.Name,
                "type_id": obj.TypeId,
                "label": obj.Label,
                "placement": placement_list(placement)
                if placement is not None
                else [0.0] * 6 + [1.0],
                "shape": _state_shape(obj),
            }
        )
    return {"v": fingerprint.STATE_VERSION, "name": doc.Name, "objects": objects}


def document_fingerprint(doc: Any) -> str:
    return str(fingerprint.state_fingerprint(state_description(doc)))


# --- solids and interference ---------------------------------------------------------------


def solid_objects(doc: Any) -> list[tuple[Any, Any]]:
    """`(object, global shape)` for each standalone solid: every Body, and free Part solids that
    nothing else consumes. Features inside a Body and sketches are not listed."""
    found: list[tuple[Any, Any]] = []
    for obj in doc.Objects:
        shape = world_shape(obj)
        if shape is None or not shape.Solids:
            continue
        if obj.TypeId == BODY_TYPE:
            found.append((obj, shape))
        elif (
            obj.getParentGeoFeatureGroup() is None
            and not obj.InList
            and not obj.isDerivedFrom(PART_DESIGN_FEATURE)
        ):
            found.append((obj, shape))
    return found


def common_volume(a: Any, b: Any) -> float:
    """Volume of the intersection of two shapes; a failed boolean is `op_failed`, never zero."""
    box_a, box_b = a.BoundBox, b.BoundBox
    if not box_a.intersect(box_b):
        return 0.0
    try:
        return float(a.common(b, BOOLEAN_FUZZ_MM).Volume)
    except Exception:  # noqa: BLE001 - OCC raises its own exception types
        raise protocol.op_failed("invalid_shape") from None


def interference(doc: Any) -> dict[str, Any]:
    """`{count, pairs:[{a, b, volume_mm3}]}` between the standalone solids of the document."""
    solids = solid_objects(doc)
    pairs: list[dict[str, Any]] = []
    count = 0
    for index, (first, first_shape) in enumerate(solids):
        for second, second_shape in solids[index + 1 :]:
            volume = common_volume(first_shape, second_shape)
            if volume <= INTERFERENCE_MIN_MM3:
                continue
            count += 1
            if len(pairs) < MAX_INTERFERENCE_PAIRS_LISTED:
                pairs.append({"a": first.Name, "b": second.Name, "volume_mm3": volume})
    return {"count": count, "pairs": pairs}
