"""Frozen dataclasses for the DesignPlan IR, plus every documented limit as a named constant.

Units: millimetres and degrees. Right-handed, Z up. Everything is immutable (tuples, frozen
dataclasses). `to_dict()` gives the plain-JSON form with every default materialised; the strict
parser in `validate.py` is the only way an untrusted dict becomes one of these.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, fields, is_dataclass
from typing import Any, ClassVar

SCHEMA_VERSION = 1

# --- limits (docs/api/freecad-development.md sections 3.2 and 7) ---------------------------
MAX_OPS = 60
MAX_GEOMETRY = 64
MAX_CONSTRAINTS = 128
MAX_POSITIONS = 32
#: The fork's private export folder inside a workspace; the add-on writes artifacts only there.
ARTIFACT_DIR_NAME = "solus-artifacts"
MAX_EDGES = 16
MAX_PLAN_BYTES = 128 * 1024
DIM_MIN = 0.01
DIM_MAX = 2000.0
COORD_MAX = 2000.0
VECTOR_MAX = 1.0e6
VECTOR_MIN_LENGTH = 1.0e-6
MAX_LABEL = 120
MAX_NAME = 64
MAX_PATH = 512
MAX_ID = 32
MAX_GEOMETRY_ID = 16
TAPER_MAX_DEG = 45.0
ROTATION_MAX_DEG = 360.0
WITHIN_MIN_MM = 0.01
WITHIN_MAX_MM = 50.0
WITHIN_DEFAULT_MM = 1.0

# --- preview rows (section 6) --------------------------------------------------------------
MAX_ROWS = 40
RESULT_ROW_RESERVE = 6
MAX_PLAN_ROWS = MAX_ROWS - RESULT_ROW_RESERVE
ROW_TEXT_MAX = 160
ROW_LABEL_MAX = 60

# --- vocabularies --------------------------------------------------------------------------
PLANES = ("XY", "XZ", "YZ")
PAD_DIRECTIONS = ("normal", "reversed", "symmetric")
POCKET_DIRECTIONS = ("into", "symmetric")
GEOMETRY_TYPES = ("line", "arc", "circle", "rect", "slot")
OP_NAMES = (
    "body",
    "import_step",
    "sketch",
    "pad",
    "pocket",
    "hole",
    "fillet",
    "chamfer",
    "place",
    "save",
    "insert",
    "mate",
)
#: Assembly ops (ADR-047.8): after every part op, in the assembly frame.
ASSEMBLY_OP_NAMES = ("insert", "mate")
MATE_KINDS = ("fastened", "revolute", "slider", "cylindrical", "planar")
MATE_OFFSET_MAX = 2000.0
#: Which parts of each sketch geometry a constraint ref may name (`g1.start`).
GEOMETRY_PARTS: dict[str, tuple[str, ...]] = {
    "line": ("start", "end"),
    "arc": ("start", "end", "center"),
    "circle": ("center",),
    "rect": ("bl", "br", "tr", "tl", "bottom", "right", "top", "left"),
    "slot": ("start", "end", "center"),
}
RECT_EDGES = ("bottom", "right", "top", "left")
CONSTRAINT_KINDS = (
    "coincident",
    "horizontal",
    "vertical",
    "parallel",
    "perpendicular",
    "equal",
    "tangent",
    "fix",
    "radius",
    "diameter",
    "length",
    "distance_x",
    "distance_y",
    "angle",
)
#: Constraint kinds that carry a numeric `value` (all others forbid one).
DIMENSIONAL_KINDS = frozenset({"radius", "diameter", "length", "distance_x", "distance_y", "angle"})

Vec2 = tuple[float, float]
Vec3 = tuple[float, float, float]


# --- errors --------------------------------------------------------------------------------
@dataclass(frozen=True)
class Issue:
    """One validation finding: a JSON-path-like `path` and a stable `code` (never user text)."""

    path: str
    code: str


class PlanValidationError(ValueError):
    """A plan or argument failed validation (error code `invalid_plan`; nothing ran)."""

    def __init__(self, path: str, code: str) -> None:
        super().__init__(f"invalid_plan: {code} at {path}")
        self.issues: tuple[Issue, ...] = (Issue(path=path, code=code),)

    def to_details(self) -> dict[str, Any]:
        return {"issues": [{"path": i.path, "code": i.code} for i in self.issues]}


# --- selectors -----------------------------------------------------------------------------
@dataclass(frozen=True, kw_only=True)
class FaceSelector:
    normal: Vec3
    near: Vec3
    of: str | None = None


@dataclass(frozen=True, kw_only=True)
class EdgeSelector:
    near: Vec3
    direction: Vec3 | None = None
    within_mm: float = WITHIN_DEFAULT_MM
    of: str | None = None


# --- sketch geometry -----------------------------------------------------------------------
@dataclass(frozen=True, kw_only=True)
class Line:
    TYPE: ClassVar[str] = "line"
    id: str
    start: Vec2
    end: Vec2


@dataclass(frozen=True, kw_only=True)
class Arc:
    TYPE: ClassVar[str] = "arc"
    id: str
    center: Vec2
    radius: float
    start_deg: float
    end_deg: float

    @property
    def sweep_deg(self) -> float:
        """Counter-clockwise sweep from start to end, in (0, 360)."""
        return (self.end_deg - self.start_deg) % 360.0


@dataclass(frozen=True, kw_only=True)
class Circle:
    TYPE: ClassVar[str] = "circle"
    id: str
    center: Vec2
    radius: float


@dataclass(frozen=True, kw_only=True)
class Rect:
    TYPE: ClassVar[str] = "rect"
    id: str
    origin: Vec2
    width: float
    height: float


@dataclass(frozen=True, kw_only=True)
class Slot:
    TYPE: ClassVar[str] = "slot"
    id: str
    center: Vec2
    length: float
    width: float
    angle_deg: float = 0.0


Geometry = Line | Arc | Circle | Rect | Slot


@dataclass(frozen=True, kw_only=True)
class Constraint:
    kind: str
    refs: tuple[str, ...]
    value: float | None = None


# --- support and target references ---------------------------------------------------------
@dataclass(frozen=True, kw_only=True)
class PlaneRef:
    plane: str
    offset_mm: float = 0.0


@dataclass(frozen=True, kw_only=True)
class FaceRef:
    face: FaceSelector


@dataclass(frozen=True, kw_only=True)
class Counterbore:
    diameter_mm: float
    depth_mm: float


# --- ops -----------------------------------------------------------------------------------
@dataclass(frozen=True, kw_only=True)
class Body:
    OP: ClassVar[str] = "body"
    id: str
    name: str
    existing: bool = False
    label: str | None = None


@dataclass(frozen=True, kw_only=True)
class ImportStep:
    OP: ClassVar[str] = "import_step"
    id: str
    path: str
    name: str
    label: str | None = None


@dataclass(frozen=True, kw_only=True)
class Sketch:
    OP: ClassVar[str] = "sketch"
    id: str
    body: str
    support: PlaneRef | FaceRef
    geometry: tuple[Geometry, ...]
    constraints: tuple[Constraint, ...] = ()
    require_fully_constrained: bool = False
    label: str | None = None


@dataclass(frozen=True, kw_only=True)
class Pad:
    OP: ClassVar[str] = "pad"
    id: str
    sketch: str
    length_mm: float
    direction: str = "normal"
    taper_deg: float = 0.0
    label: str | None = None


@dataclass(frozen=True, kw_only=True)
class Pocket:
    OP: ClassVar[str] = "pocket"
    id: str
    sketch: str
    depth_mm: float | None = None
    through_all: bool = False
    direction: str = "into"
    label: str | None = None


@dataclass(frozen=True, kw_only=True)
class Hole:
    OP: ClassVar[str] = "hole"
    id: str
    body: str
    face: FaceSelector
    positions: tuple[Vec3, ...]
    diameter_mm: float
    depth_mm: float | None = None
    through_all: bool = False
    counterbore: Counterbore | None = None
    label: str | None = None


@dataclass(frozen=True, kw_only=True)
class Fillet:
    OP: ClassVar[str] = "fillet"
    id: str
    body: str
    edges: tuple[EdgeSelector, ...]
    radius_mm: float
    label: str | None = None


@dataclass(frozen=True, kw_only=True)
class Chamfer:
    OP: ClassVar[str] = "chamfer"
    id: str
    body: str
    edges: tuple[EdgeSelector, ...]
    size_mm: float
    label: str | None = None


@dataclass(frozen=True, kw_only=True)
class Place:
    OP: ClassVar[str] = "place"
    id: str
    body: str
    face: FaceSelector
    target: PlaneRef | FaceRef
    offset_mm: float = 0.0
    shift_mm: Vec3 = (0.0, 0.0, 0.0)
    rotation_deg: float = 0.0
    label: str | None = None


@dataclass(frozen=True, kw_only=True)
class Save:
    OP: ClassVar[str] = "save"
    id: str
    path: str | None = None
    label: str | None = None


@dataclass(frozen=True, kw_only=True)
class Insert:
    """An assembly instance of a plan body's part (ADR-047.8)."""

    OP: ClassVar[str] = "insert"
    id: str
    body: str
    label: str | None = None


@dataclass(frozen=True, kw_only=True)
class MateSide:
    """One side of a mate: an instance this plan inserted, or (fixed side only) an existing part
    of the assembly by name. The selector is in the assembly frame, so it has no `of`."""

    instance: str | None = None
    part: str | None = None
    face: FaceSelector


@dataclass(frozen=True, kw_only=True)
class Mate:
    OP: ClassVar[str] = "mate"
    id: str
    kind: str
    moving: MateSide
    fixed: MateSide
    offset_mm: float = 0.0
    label: str | None = None


Op = (
    Body
    | ImportStep
    | Sketch
    | Pad
    | Pocket
    | Hole
    | Fillet
    | Chamfer
    | Place
    | Save
    | Insert
    | Mate
)

#: Ops that define a body id (the `body` field of later ops must name one).
BODY_OPS = (Body, ImportStep)
#: Ops whose result is a solid a selector's `of` may name.
SOLID_OPS = (Body, ImportStep, Pad, Pocket, Hole, Fillet, Chamfer, Place)


@dataclass(frozen=True, kw_only=True)
class DesignPlan:
    schema_version: int
    title: str
    document: str
    ops: tuple[Op, ...]

    def to_dict(self) -> dict[str, Any]:
        """Plain JSON form: every default materialised, tuples as lists, floats as floats."""
        return _dump(self)  # type: ignore[no-any-return]


def _dump(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        out: dict[str, Any] = {}
        discriminator = getattr(value, "OP", None)
        if discriminator is not None:
            out["op"] = discriminator
        discriminator = getattr(value, "TYPE", None)
        if discriminator is not None:
            out["type"] = discriminator
        for field in fields(value):
            out[field.name] = _dump(getattr(value, field.name))
        return out
    if isinstance(value, (tuple, list)):
        return [_dump(item) for item in value]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return value
