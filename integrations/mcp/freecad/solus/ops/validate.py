"""Strict validation: an untrusted dict becomes a `DesignPlan` or raises `PlanValidationError`.

Fail-fast, one stable issue (`path`, `code`) per failure, never user text. Rules
(`docs/api/freecad-development.md` section 3): unknown fields rejected at every level; numbers must
be real, finite and inside their bounds (inclusive); references point only backwards at the right
kind of op; a plan that cannot be previewed in the row budget is refused, not truncated.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Sequence
from typing import Any

from .models import (
    BODY_OPS,
    CONSTRAINT_KINDS,
    COORD_MAX,
    DIM_MAX,
    DIM_MIN,
    DIMENSIONAL_KINDS,
    GEOMETRY_PARTS,
    GEOMETRY_TYPES,
    MAX_CONSTRAINTS,
    MAX_EDGES,
    MAX_GEOMETRY,
    MAX_GEOMETRY_ID,
    MAX_ID,
    MAX_LABEL,
    MAX_NAME,
    MAX_OPS,
    MAX_PATH,
    MAX_PLAN_BYTES,
    MAX_POSITIONS,
    OP_NAMES,
    PAD_DIRECTIONS,
    PLANES,
    POCKET_DIRECTIONS,
    RECT_EDGES,
    ROTATION_MAX_DEG,
    SCHEMA_VERSION,
    SOLID_OPS,
    TAPER_MAX_DEG,
    VECTOR_MAX,
    VECTOR_MIN_LENGTH,
    WITHIN_DEFAULT_MM,
    WITHIN_MAX_MM,
    WITHIN_MIN_MM,
    Arc,
    Body,
    Chamfer,
    Circle,
    Constraint,
    Counterbore,
    DesignPlan,
    EdgeSelector,
    FaceRef,
    FaceSelector,
    Fillet,
    Geometry,
    Hole,
    ImportStep,
    Issue,
    Line,
    Op,
    Pad,
    Place,
    PlaneRef,
    PlanValidationError,
    Pocket,
    Rect,
    Save,
    Sketch,
    Slot,
    Vec2,
    Vec3,
)
from .rows import clean_text

__all__ = [
    "Issue",
    "PlanValidationError",
    "check_document_target",
    "check_workspace_path",
    "parse_plan",
    "validate_plan",
]

_ID = re.compile(rf"^[a-z][a-z0-9_]{{0,{MAX_ID - 1}}}$")
_GEOMETRY_ID = re.compile(rf"^[a-z][a-z0-9_]{{0,{MAX_GEOMETRY_ID - 1}}}$")
_DOC_NAME = re.compile(rf"^[A-Za-z][A-Za-z0-9_]{{0,{MAX_NAME - 1}}}$")
_DRIVE = re.compile(r"^[A-Za-z]:")
_MISSING: Any = object()
_ALLOWED_WHITESPACE = "\t\n\r"
_STEP_SUFFIXES = (".step", ".stp")
_FCSTD_SUFFIXES = (".fcstd",)
_POINT_PARTS = ("start", "end", "center", "bl", "br", "tr", "tl")


def _fail(path: str, code: str) -> PlanValidationError:
    return PlanValidationError(path, code)


# --- primitive readers ---------------------------------------------------------------------


def _number(value: Any, path: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _fail(path, "wrong_type")
    try:
        number = float(value)
    except OverflowError:
        raise _fail(path, "not_finite") from None
    if not math.isfinite(number):
        raise _fail(path, "not_finite")
    if number < low or number > high:
        raise _fail(path, "out_of_range")
    return number + 0.0  # -0.0 -> 0.0


def _text(value: Any, path: str, max_len: int, *, min_len: int = 1) -> str:
    if not isinstance(value, str):
        raise _fail(path, "wrong_type")
    if len(value) > max_len:
        raise _fail(path, "string_too_long")
    if len(value) < min_len:
        raise _fail(path, "out_of_range")
    for char in value:
        code = ord(char)
        bad_control = (code < 0x20 and char not in _ALLOWED_WHITESPACE) or code == 0x7F
        if bad_control or 0xD800 <= code <= 0xDFFF:
            raise _fail(path, "bad_text")
    return value


def _shown_exactly(value: str) -> bool:
    """True when the approval card shows `value` unchanged. Paths and object names reach FreeCAD,
    so a value the row renderer would rewrite (format/control/private-use characters, quotes,
    repeated or edge whitespace) is refused: what the user approves is what is used."""
    return clean_text(value, len(value) + 1) == value


def _matching(value: Any, path: str, pattern: re.Pattern[str], max_len: int) -> str:
    text = _text(value, path, max_len)
    if pattern.match(text) is None:
        raise _fail(path, "bad_value")
    return text


def check_workspace_path(value: object, path: str = "path", suffixes: Sequence[str] = ()) -> str:
    """A workspace-relative path: no absolute, drive, backslash, NUL, empty/dot/dotdot segment."""
    if not isinstance(value, str):
        raise _fail(path, "wrong_type")
    if len(value) > MAX_PATH:
        raise _fail(path, "string_too_long")
    if not value or value.startswith("/") or value.endswith("/") or "\\" in value:
        raise _fail(path, "bad_path")
    if _DRIVE.match(value) or any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise _fail(path, "bad_path")
    for segment in value.split("/"):
        if segment.strip(" .") == "":  # empty, '.', '..', '...', '. .' (Windows trims these)
            raise _fail(path, "bad_path")
    if suffixes and not value.lower().endswith(tuple(suffixes)):
        raise _fail(path, "bad_path")
    if not all(_shown_exactly(segment) for segment in value.split("/")):
        raise _fail(path, "bad_path")
    return value


class _Obj:
    """A JSON object being read: tracks which keys were consumed so strays are rejected.

    An explicit JSON `null` counts as absent (the round-trip form of an optional field).
    """

    def __init__(self, data: Any, path: str) -> None:
        if not isinstance(data, dict):
            raise _fail(path, "wrong_type")
        for key in data:
            if not isinstance(key, str):
                raise _fail(f"{path}.{key}", "unknown_field")
        self.data: dict[str, Any] = data
        self.path = path
        self._seen: set[str] = set()

    def at(self, key: str) -> str:
        return f"{self.path}.{key}"

    def has(self, key: str) -> bool:
        return self.data.get(key) is not None

    def optional(self, key: str) -> Any:
        """The raw value, or None when absent or null (marks the key as read)."""
        self._seen.add(key)
        return self.data.get(key)

    def raw(self, key: str) -> Any:
        """A required value of any type (the caller type-checks it)."""
        value = self.optional(key)
        if value is None:
            raise _fail(self.at(key), "missing_field")
        return value

    def number(self, key: str, low: float, high: float) -> float:
        return _number(self.raw(key), self.at(key), low, high)

    def number_or(self, key: str, low: float, high: float, default: float) -> float:
        value = self.optional(key)
        return default if value is None else _number(value, self.at(key), low, high)

    def dim(self, key: str) -> float:
        return self.number(key, DIM_MIN, DIM_MAX)

    def dim_or_none(self, key: str) -> float | None:
        value = self.optional(key)
        return None if value is None else _number(value, self.at(key), DIM_MIN, DIM_MAX)

    def text(self, key: str, max_len: int) -> str:
        """A name or title: shown on the card exactly as FreeCAD will use it."""
        value = _text(self.raw(key), self.at(key), max_len)
        if not _shown_exactly(value):
            raise _fail(self.at(key), "bad_text")
        return value

    def label(self) -> str | None:
        value = self.optional("label")
        return None if value is None else _text(value, self.at("label"), MAX_LABEL)

    def boolean_or(self, key: str, default: bool) -> bool:
        value = self.optional(key)
        if value is None:
            return default
        if not isinstance(value, bool):
            raise _fail(self.at(key), "wrong_type")
        return value

    def enum(self, key: str, choices: Sequence[str]) -> str:
        return self._choice(self.raw(key), key, choices)

    def enum_or(self, key: str, choices: Sequence[str], default: str) -> str:
        value = self.optional(key)
        return default if value is None else self._choice(value, key, choices)

    def _choice(self, value: Any, key: str, choices: Sequence[str]) -> str:
        if not isinstance(value, str):
            raise _fail(self.at(key), "wrong_type")
        if value not in choices:
            raise _fail(self.at(key), "bad_value")
        return value

    def coords(self, key: str, size: int) -> tuple[float, ...]:
        return _vector(self.raw(key), self.at(key), size, COORD_MAX)

    def coords_or(self, key: str, size: int, default: tuple[float, ...]) -> tuple[float, ...]:
        value = self.optional(key)
        return default if value is None else _vector(value, self.at(key), size, COORD_MAX)

    def direction(self, key: str) -> Vec3:
        return self._unit_ish(self.raw(key), key)

    def direction_or_none(self, key: str) -> Vec3 | None:
        value = self.optional(key)
        return None if value is None else self._unit_ish(value, key)

    def _unit_ish(self, value: Any, key: str) -> Vec3:
        x, y, z = _vector(value, self.at(key), 3, VECTOR_MAX)
        if math.hypot(x, y, z) < VECTOR_MIN_LENGTH:
            raise _fail(self.at(key), "out_of_range")
        return (x, y, z)

    def items(
        self, key: str, minimum: int, maximum: int, *, too_many: str = "too_many_items"
    ) -> list[Any]:
        value = self.raw(key)
        if not isinstance(value, (list, tuple)):
            raise _fail(self.at(key), "wrong_type")
        if len(value) > maximum:
            raise _fail(self.at(key), too_many)
        if len(value) < minimum:
            raise _fail(self.at(key), "out_of_range")
        return list(value)

    def finish(self) -> None:
        for key in self.data:
            if key not in self._seen:
                raise _fail(self.at(key), "unknown_field")


def _vector(value: Any, path: str, size: int, limit: float) -> tuple[float, ...]:
    if not isinstance(value, (list, tuple)) or len(value) != size:
        raise _fail(path, "wrong_type")
    return tuple(_number(item, f"{path}[{i}]", -limit, limit) for i, item in enumerate(value))


def _coord2(obj: _Obj, key: str) -> Vec2:
    x, y = obj.coords(key, 2)
    return (x, y)


def _coord3(obj: _Obj, key: str) -> Vec3:
    x, y, z = obj.coords(key, 3)
    return (x, y, z)


# --- selectors -----------------------------------------------------------------------------


def _optional_of(obj: _Obj) -> str | None:
    value = obj.optional("of")
    return None if value is None else _matching(value, obj.at("of"), _ID, MAX_ID)


def _face_selector(data: Any, path: str, *, of_required: bool = False) -> FaceSelector:
    obj = _Obj(data, path)
    normal = obj.direction("normal")
    near = _coord3(obj, "near")
    if of_required:
        obj.raw("of")
    of = _optional_of(obj)
    obj.finish()
    return FaceSelector(normal=normal, near=near, of=of)


def _edge_selector(data: Any, path: str) -> EdgeSelector:
    obj = _Obj(data, path)
    near = _coord3(obj, "near")
    direction = obj.direction_or_none("direction")
    within = obj.number_or("within_mm", WITHIN_MIN_MM, WITHIN_MAX_MM, WITHIN_DEFAULT_MM)
    of = _optional_of(obj)
    obj.finish()
    return EdgeSelector(near=near, direction=direction, within_mm=within, of=of)


def _edges(obj: _Obj) -> tuple[EdgeSelector, ...]:
    entries = obj.items("edges", 1, MAX_EDGES)
    return tuple(_edge_selector(item, f"{obj.at('edges')}[{i}]") for i, item in enumerate(entries))


def _plane_or_face(obj: _Obj, *, face_of_required: bool) -> PlaneRef | FaceRef:
    """`support`/`target`: exactly one of `plane` (+ `offset_mm`) or `face`."""
    has_plane, has_face = obj.has("plane"), obj.has("face")
    if has_plane and has_face:
        raise _fail(obj.path, "conflicting_fields")
    if not has_plane and not has_face:
        raise _fail(obj.path, "missing_field")
    if has_face:
        face = _face_selector(obj.raw("face"), obj.at("face"), of_required=face_of_required)
        obj.finish()
        return FaceRef(face=face)
    plane = obj.enum("plane", PLANES)
    offset = obj.number_or("offset_mm", -COORD_MAX, COORD_MAX, 0.0)
    obj.finish()
    return PlaneRef(plane=plane, offset_mm=offset)


# --- sketch geometry -----------------------------------------------------------------------


def _line(obj: _Obj, ident: str) -> Geometry:
    start, end = _coord2(obj, "start"), _coord2(obj, "end")
    if math.hypot(end[0] - start[0], end[1] - start[1]) < DIM_MIN:
        raise _fail(obj.path, "bad_geometry")
    return Line(id=ident, start=start, end=end)


def _arc(obj: _Obj, ident: str) -> Geometry:
    center = _coord2(obj, "center")
    radius = obj.dim("radius")
    start = obj.number("start_deg", -ROTATION_MAX_DEG, ROTATION_MAX_DEG)
    end = obj.number("end_deg", -ROTATION_MAX_DEG, ROTATION_MAX_DEG)
    arc = Arc(id=ident, center=center, radius=radius, start_deg=start, end_deg=end)
    if arc.sweep_deg < 1e-9:
        raise _fail(obj.path, "bad_geometry")
    return arc


def _circle(obj: _Obj, ident: str) -> Geometry:
    return Circle(id=ident, center=_coord2(obj, "center"), radius=obj.dim("radius"))


def _rect(obj: _Obj, ident: str) -> Geometry:
    return Rect(
        id=ident, origin=_coord2(obj, "origin"), width=obj.dim("width"), height=obj.dim("height")
    )


def _slot(obj: _Obj, ident: str) -> Geometry:
    center = _coord2(obj, "center")
    length, width = obj.dim("length"), obj.dim("width")
    angle = obj.number_or("angle_deg", -ROTATION_MAX_DEG, ROTATION_MAX_DEG, 0.0)
    if length <= width:
        raise _fail(obj.path, "bad_geometry")
    return Slot(id=ident, center=center, length=length, width=width, angle_deg=angle)


_GEOMETRY_READERS: dict[str, Callable[[_Obj, str], Geometry]] = {
    "line": _line,
    "arc": _arc,
    "circle": _circle,
    "rect": _rect,
    "slot": _slot,
}


def _explicit_geometry_ids(entries: list[Any], path: str) -> set[str]:
    """The ids given explicitly (validated and unique), so auto ids can skip them."""
    used: set[str] = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict) or entry.get("id") is None:
            continue
        item_path = f"{path}[{index}].id"
        ident = _matching(entry["id"], item_path, _GEOMETRY_ID, MAX_GEOMETRY_ID)
        if ident in used:
            raise _fail(item_path, "duplicate_id")
        used.add(ident)
    return used


def _geometry(obj: _Obj) -> tuple[Geometry, ...]:
    entries = obj.items("geometry", 1, MAX_GEOMETRY)
    base = obj.at("geometry")
    used = _explicit_geometry_ids(entries, base)
    counter = 0
    result: list[Geometry] = []
    for index, entry in enumerate(entries):
        item = _Obj(entry, f"{base}[{index}]")
        kind = item.enum("type", GEOMETRY_TYPES)
        explicit = item.optional("id")
        if explicit is None:
            counter += 1
            while f"g{counter}" in used:
                counter += 1
            ident = f"g{counter}"
        else:
            ident = explicit
        result.append(_GEOMETRY_READERS[kind](item, ident))
        item.finish()
    return tuple(result)


# --- constraints ---------------------------------------------------------------------------

_LINE_LIKE = ("line", "rect_edge")


def _classify(ref: str, geometry: dict[str, Geometry], path: str) -> str:
    """The category a ref resolves to: `point`, `line`, `arc`, `circle`, `rect`, `slot`."""
    name, _, part = ref.partition(".")
    if "." in part or (ref.endswith(".") and not part):
        raise _fail(path, "bad_constraint")
    item = geometry.get(name)
    if item is None:
        raise _fail(path, "bad_constraint")
    kind = type(item).TYPE
    if not part:
        return kind
    if part not in GEOMETRY_PARTS[kind]:
        raise _fail(path, "bad_constraint")
    return "line" if part in RECT_EDGES else "point"


def _check_arity(kind: str, categories: list[str], path: str) -> None:
    line_like = all(c == "line" for c in categories)
    rules: dict[str, bool] = {
        "coincident": len(categories) == 2 and all(c == "point" for c in categories),
        "horizontal": (len(categories) == 1 and line_like)
        or (len(categories) == 2 and all(c == "point" for c in categories)),
        "parallel": len(categories) == 2 and line_like,
        "equal": len(categories) == 2
        and (line_like or all(c in ("arc", "circle") for c in categories)),
        "tangent": len(categories) == 2 and all(c in ("line", "arc", "circle") for c in categories),
        "fix": len(categories) == 1
        and categories[0] in ("point", "line", "arc", "circle", "rect", "slot"),
        "radius": len(categories) == 1 and categories[0] in ("arc", "circle"),
        "length": len(categories) == 1 and line_like,
        "distance_x": len(categories) == 2 and all(c == "point" for c in categories),
        "angle": len(categories) == 2 and line_like,
    }
    rules["vertical"] = rules["horizontal"]
    rules["perpendicular"] = rules["parallel"]
    rules["diameter"] = rules["radius"]
    rules["distance_y"] = rules["distance_x"]
    if not rules[kind]:
        raise _fail(path, "bad_constraint")


def _constraint_value(obj: _Obj, kind: str) -> float | None:
    if kind not in DIMENSIONAL_KINDS:
        if obj.has("value"):
            raise _fail(obj.at("value"), "bad_constraint")
        obj.optional("value")
        return None
    if kind in ("distance_x", "distance_y"):
        return obj.number("value", -COORD_MAX, COORD_MAX)
    if kind == "angle":
        value = obj.number("value", 0.0, 360.0)
        if value <= 0.0 or value >= 360.0:
            raise _fail(obj.at("value"), "out_of_range")
        return value
    return obj.dim("value")


def _constraint(data: Any, path: str, geometry: dict[str, Geometry]) -> Constraint:
    obj = _Obj(data, path)
    kind = obj.enum("kind", CONSTRAINT_KINDS)
    refs_raw = obj.raw("refs")
    if not isinstance(refs_raw, (list, tuple)):
        raise _fail(obj.at("refs"), "wrong_type")
    if not 1 <= len(refs_raw) <= 2:
        raise _fail(obj.at("refs"), "bad_constraint")
    refs = tuple(
        _text(ref, f"{obj.at('refs')}[{i}]", MAX_GEOMETRY_ID * 2 + 1)
        for i, ref in enumerate(refs_raw)
    )
    categories = [_classify(ref, geometry, f"{obj.at('refs')}[{i}]") for i, ref in enumerate(refs)]
    _check_arity(kind, categories, obj.at("refs"))
    value = _constraint_value(obj, kind)
    obj.finish()
    return Constraint(kind=kind, refs=refs, value=value)


def _constraints(obj: _Obj, geometry: tuple[Geometry, ...]) -> tuple[Constraint, ...]:
    if not obj.has("constraints"):
        obj.optional("constraints")
        return ()
    entries = obj.items("constraints", 0, MAX_CONSTRAINTS)
    by_id = {item.id: item for item in geometry}
    base = obj.at("constraints")
    return tuple(_constraint(entry, f"{base}[{i}]", by_id) for i, entry in enumerate(entries))


# --- ops -----------------------------------------------------------------------------------


def _exclusive_depth(obj: _Obj) -> tuple[float | None, bool]:
    """`depth_mm` XOR `through_all: true` (a `through_all: false` counts as absent)."""
    through = obj.boolean_or("through_all", False)
    depth = obj.dim_or_none("depth_mm")
    if through and depth is not None:
        raise _fail(obj.path, "conflicting_fields")
    if not through and depth is None:
        raise _fail(obj.path, "missing_field")
    return depth, through


def _body_op(obj: _Obj, ident: str) -> Op:
    return Body(
        id=ident,
        name=obj.text("name", MAX_NAME),
        existing=obj.boolean_or("existing", False),
        label=obj.label(),
    )


def _import_step(obj: _Obj, ident: str) -> Op:
    path = check_workspace_path(obj.raw("path"), obj.at("path"), _STEP_SUFFIXES)
    return ImportStep(id=ident, path=path, name=obj.text("name", MAX_NAME), label=obj.label())


def _sketch_op(obj: _Obj, ident: str) -> Op:
    body = _matching(obj.raw("body"), obj.at("body"), _ID, MAX_ID)
    support = _plane_or_face(_Obj(obj.raw("support"), obj.at("support")), face_of_required=False)
    geometry = _geometry(obj)
    constraints = _constraints(obj, geometry)
    return Sketch(
        id=ident,
        body=body,
        support=support,
        geometry=geometry,
        constraints=constraints,
        require_fully_constrained=obj.boolean_or("require_fully_constrained", False),
        label=obj.label(),
    )


def _pad(obj: _Obj, ident: str) -> Op:
    return Pad(
        id=ident,
        sketch=_matching(obj.raw("sketch"), obj.at("sketch"), _ID, MAX_ID),
        length_mm=obj.dim("length_mm"),
        direction=obj.enum_or("direction", PAD_DIRECTIONS, "normal"),
        taper_deg=obj.number_or("taper_deg", -TAPER_MAX_DEG, TAPER_MAX_DEG, 0.0),
        label=obj.label(),
    )


def _pocket(obj: _Obj, ident: str) -> Op:
    sketch = _matching(obj.raw("sketch"), obj.at("sketch"), _ID, MAX_ID)
    depth, through = _exclusive_depth(obj)
    return Pocket(
        id=ident,
        sketch=sketch,
        depth_mm=depth,
        through_all=through,
        direction=obj.enum_or("direction", POCKET_DIRECTIONS, "into"),
        label=obj.label(),
    )


def _counterbore(obj: _Obj, hole_diameter: float, blind_depth: float | None) -> Counterbore | None:
    if not obj.has("counterbore"):
        obj.optional("counterbore")
        return None
    inner = _Obj(obj.raw("counterbore"), obj.at("counterbore"))
    diameter, depth = inner.dim("diameter_mm"), inner.dim("depth_mm")
    inner.finish()
    if diameter <= hole_diameter:
        raise _fail(inner.at("diameter_mm"), "bad_geometry")
    if blind_depth is not None and depth >= blind_depth:
        raise _fail(inner.at("depth_mm"), "bad_geometry")
    return Counterbore(diameter_mm=diameter, depth_mm=depth)


def _hole(obj: _Obj, ident: str) -> Op:
    body = _matching(obj.raw("body"), obj.at("body"), _ID, MAX_ID)
    face = _face_selector(obj.raw("face"), obj.at("face"))
    entries = obj.items("positions", 1, MAX_POSITIONS)
    positions = tuple(
        _point3(entry, f"{obj.at('positions')}[{i}]") for i, entry in enumerate(entries)
    )
    diameter = obj.dim("diameter_mm")
    depth, through = _exclusive_depth(obj)
    counterbore = _counterbore(obj, diameter, depth)
    return Hole(
        id=ident,
        body=body,
        face=face,
        positions=positions,
        diameter_mm=diameter,
        depth_mm=depth,
        through_all=through,
        counterbore=counterbore,
        label=obj.label(),
    )


def _triple(values: tuple[float, ...]) -> Vec3:
    x, y, z = values
    return (x, y, z)


def _point3(value: Any, path: str) -> Vec3:
    return _triple(_vector(value, path, 3, COORD_MAX))


def _fillet(obj: _Obj, ident: str) -> Op:
    return Fillet(
        id=ident,
        body=_matching(obj.raw("body"), obj.at("body"), _ID, MAX_ID),
        edges=_edges(obj),
        radius_mm=obj.dim("radius_mm"),
        label=obj.label(),
    )


def _chamfer(obj: _Obj, ident: str) -> Op:
    return Chamfer(
        id=ident,
        body=_matching(obj.raw("body"), obj.at("body"), _ID, MAX_ID),
        edges=_edges(obj),
        size_mm=obj.dim("size_mm"),
        label=obj.label(),
    )


def _place(obj: _Obj, ident: str) -> Op:
    body = _matching(obj.raw("body"), obj.at("body"), _ID, MAX_ID)
    face = _face_selector(obj.raw("face"), obj.at("face"))
    target = _plane_or_face(_Obj(obj.raw("target"), obj.at("target")), face_of_required=True)
    return Place(
        id=ident,
        body=body,
        face=face,
        target=target,
        offset_mm=obj.number_or("offset_mm", -COORD_MAX, COORD_MAX, 0.0),
        shift_mm=_triple(obj.coords_or("shift_mm", 3, (0.0, 0.0, 0.0))),
        rotation_deg=obj.number_or("rotation_deg", -ROTATION_MAX_DEG, ROTATION_MAX_DEG, 0.0),
        label=obj.label(),
    )


def _save(obj: _Obj, ident: str) -> Op:
    raw = obj.optional("path")
    path = None if raw is None else check_workspace_path(raw, obj.at("path"), _FCSTD_SUFFIXES)
    return Save(id=ident, path=path, label=obj.label())


_OP_READERS: dict[str, Callable[[_Obj, str], Op]] = {
    "body": _body_op,
    "import_step": _import_step,
    "sketch": _sketch_op,
    "pad": _pad,
    "pocket": _pocket,
    "hole": _hole,
    "fillet": _fillet,
    "chamfer": _chamfer,
    "place": _place,
    "save": _save,
}


def _read_op(data: Any, path: str) -> Op:
    obj = _Obj(data, path)
    name = obj.raw("op")
    if not isinstance(name, str):
        raise _fail(obj.at("op"), "wrong_type")
    reader = _OP_READERS.get(name)
    if reader is None or name not in OP_NAMES:
        raise _fail(obj.at("op"), "unknown_op")
    ident = _matching(obj.raw("id"), obj.at("id"), _ID, MAX_ID)
    op = reader(obj, ident)
    obj.finish()
    return op


# --- references ----------------------------------------------------------------------------


class _ReferenceChecker:
    """Ids are unique and every reference names an EARLIER op of the right kind, so a plan is
    acyclic by construction. A selector's `of` must belong to the op's own body lineage (except a
    place target, which must belong to a DIFFERENT body); `save` is last."""

    def __init__(self, ops: tuple[Op, ...]) -> None:
        self._ops = ops
        self._position: dict[str, int] = {}
        for index, op in enumerate(ops):
            if op.id in self._position:
                raise _fail(f"$.ops[{index}].id", "duplicate_id")
            self._position[op.id] = index
        self._lineage: dict[str, str] = {}

    def run(self) -> None:
        for index, op in enumerate(self._ops):
            self._check(op, index, f"$.ops[{index}]")

    def _check(self, op: Op, index: int, base: str) -> None:
        if isinstance(op, BODY_OPS):
            self._lineage[op.id] = op.id
        elif isinstance(op, Sketch):
            self._sketch(op, index, base)
        elif isinstance(op, (Pad, Pocket)):
            sketch = self._resolve(op.sketch, f"{base}.sketch", index, (Sketch,))
            self._lineage[op.id] = self._lineage[sketch.id]
        elif isinstance(op, Save):
            if index != len(self._ops) - 1:
                raise _fail(base, "save_not_last")
        else:
            self._body_feature(op, index, base)

    def _resolve(self, ref: str, path: str, index: int, kinds: tuple[type, ...]) -> Op:
        found = self._position.get(ref)
        if found is None:
            raise _fail(path, "dangling_reference")
        if found >= index:
            raise _fail(path, "forward_reference")
        target = self._ops[found]
        if not isinstance(target, kinds):
            raise _fail(path, "wrong_reference_kind")
        return target

    def _check_of(
        self, selector: FaceSelector | EdgeSelector, path: str, index: int, body: str
    ) -> None:
        if selector.of is None:
            return
        self._resolve(selector.of, f"{path}.of", index, SOLID_OPS)
        if self._lineage.get(selector.of) != body:
            raise _fail(f"{path}.of", "wrong_reference_kind")

    def _sketch(self, op: Sketch, index: int, base: str) -> None:
        self._resolve(op.body, f"{base}.body", index, BODY_OPS)
        if isinstance(op.support, FaceRef):
            self._check_of(op.support.face, f"{base}.support.face", index, op.body)
        self._lineage[op.id] = op.body

    def _body_feature(self, op: Hole | Fillet | Chamfer | Place, index: int, base: str) -> None:
        self._resolve(op.body, f"{base}.body", index, BODY_OPS)
        self._lineage[op.id] = op.body
        if isinstance(op, (Hole, Place)):
            self._check_of(op.face, f"{base}.face", index, op.body)
        else:
            for edge_index, edge in enumerate(op.edges):
                self._check_of(edge, f"{base}.edges[{edge_index}]", index, op.body)
        if isinstance(op, Place) and isinstance(op.target, FaceRef):
            self._place_target(op, op.target, index, base)

    def _place_target(self, op: Place, target: FaceRef, index: int, base: str) -> None:
        ref = target.face.of
        path = f"{base}.target.face.of"
        if ref is None:  # the parser requires it; fail closed regardless
            raise _fail(path, "missing_field")
        self._resolve(ref, path, index, SOLID_OPS)
        if self._lineage.get(ref) == op.body:
            raise _fail(path, "wrong_reference_kind")


# --- entry points --------------------------------------------------------------------------


def _check_size(data: Any) -> None:
    try:
        size = len(json.dumps(data, separators=(",", ":"), ensure_ascii=True))
    except (TypeError, ValueError, RecursionError, OverflowError):
        raise _fail("$", "wrong_type") from None
    if size > MAX_PLAN_BYTES:
        raise _fail("$", "plan_too_large")


def parse_plan(data: object) -> DesignPlan:
    """Validate an untrusted dict (the plan JSON) and return the frozen `DesignPlan`."""
    _check_size(data)
    root = _Obj(data, "$")
    version = root.raw("schema_version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise _fail("$.schema_version", "wrong_type")
    if version != SCHEMA_VERSION:
        raise _fail("$.schema_version", "bad_value")
    title = root.text("title", MAX_LABEL)
    document = _matching(root.raw("document"), "$.document", _DOC_NAME, MAX_NAME)
    entries = root.items("ops", 1, MAX_OPS, too_many="too_many_ops")
    ops = tuple(_read_op(entry, f"$.ops[{i}]") for i, entry in enumerate(entries))
    root.finish()
    _ReferenceChecker(ops).run()
    plan = DesignPlan(schema_version=version, title=title, document=document, ops=ops)
    _check_preview_fits(plan)
    return plan


def validate_plan(plan: DesignPlan) -> DesignPlan:
    """Re-validate an already-built plan (round-trips through the strict parser)."""
    return parse_plan(plan.to_dict())


def check_document_target(plan: DesignPlan, *, document_exists: bool) -> None:
    """Rules that need to know whether the target document exists: a `save` without a path
    needs a document that already has a workspace file."""
    if document_exists:
        return
    for index, op in enumerate(plan.ops):
        if isinstance(op, Save) and op.path is None:
            raise _fail(f"$.ops[{index}].path", "save_needs_path")


def _check_preview_fits(plan: DesignPlan) -> None:
    from .rows import render_plan_rows  # local: keeps the import graph acyclic

    render_plan_rows(plan, document_exists=None)  # raises `preview_too_large` past the budget
