"""Preview rows: the plan rendered as at most 40 human-readable lines with concrete dimensions.

The approval card shows these rows (ADR-046.2). Rendering never silently drops anything: long
text wraps onto continuation rows, and a plan that cannot fit the budget fails with
`preview_too_large` so a human is never asked to approve what they could not read. Text that came
from the plan (labels, names, paths) is data: control and format characters are stripped, it is
single-line, and labels are truncated to `ROW_LABEL_MAX` characters.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .models import (
    MAX_PLAN_ROWS,
    MAX_ROWS,
    ROW_LABEL_MAX,
    ROW_TEXT_MAX,
    Arc,
    Body,
    Chamfer,
    Circle,
    Constraint,
    DesignPlan,
    EdgeSelector,
    FaceRef,
    FaceSelector,
    Fillet,
    Geometry,
    Hole,
    ImportStep,
    Insert,
    Line,
    Mate,
    MateSide,
    Op,
    Pad,
    Place,
    PlaneRef,
    PlanValidationError,
    Pocket,
    Rect,
    Sketch,
    Vec3,
)

ROW_KINDS = frozenset({"document", "op", "result", "save", "warning"})
_CONTINUATION = "  "
_ELLIPSIS = "…"


@dataclass(frozen=True, kw_only=True)
class Row:
    n: int
    kind: str
    text: str


# --- text helpers --------------------------------------------------------------------------


def format_number(value: float) -> str:
    """Up to 3 decimals, trailing zeros removed: `40`, `2.5`, `0.125`; `-0` is `0`."""
    text = f"{round(value, 3):.3f}".rstrip("0").rstrip(".")
    return "0" if text in {"", "-", "-0"} else text


def clean_text(text: str, limit: int) -> str:
    """One bounded line: format characters removed, other control/separator characters become
    spaces, double quotes become single quotes, whitespace collapsed, truncated with an ellipsis."""
    out: list[str] = []
    for char in text:
        category = unicodedata.category(char)
        if category == "Cf":
            continue
        if category in {"Zl", "Zp"} or category.startswith("C"):
            out.append(" ")
        else:
            out.append("'" if char == '"' else char)
    collapsed = " ".join("".join(out).split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: max(limit - 1, 0)].rstrip() + _ELLIPSIS


def _chunks(atom: str, width: int) -> Iterable[str]:
    for start in range(0, len(atom), width):
        yield atom[start : start + width]


def _pack(atoms: Sequence[str]) -> list[str]:
    """Greedy-pack atoms (joined by single spaces) into lines of at most ROW_TEXT_MAX characters.
    Continuation lines are indented. An atom longer than a line is split, never cut."""
    lines: list[str] = []
    line = ""
    for atom in atoms:
        pieces = [atom] if len(atom) <= ROW_TEXT_MAX else list(_chunks(atom, ROW_TEXT_MAX - 2))
        for piece in pieces:
            candidate = piece if not line else f"{line} {piece}"
            if len(candidate) <= ROW_TEXT_MAX:
                line = candidate
                continue
            if line:
                lines.append(line)
            line = _CONTINUATION + piece
    if line:
        lines.append(line)
    return lines


def _comma(clauses: Sequence[str]) -> list[str]:
    return [f"{c}," for c in clauses[:-1]] + list(clauses[-1:])


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _n(value: float) -> str:
    return format_number(value)


def _xy(point: tuple[float, float]) -> str:
    return f"({_n(point[0])}, {_n(point[1])})"


def _xyz(vector: Vec3) -> str:
    return " ".join(_n(c) for c in vector)


def _name(text: str) -> str:
    return f'"{clean_text(text, ROW_TEXT_MAX)}"'


# --- descriptions --------------------------------------------------------------------------


def _face(selector: FaceSelector) -> str:
    text = f"face (normal {_xyz(selector.normal)} near {_xyz(selector.near)})"
    return f"{text} of {selector.of}" if selector.of else text


def _ref(reference: PlaneRef | FaceRef, *, onto: bool = False) -> str:
    if isinstance(reference, FaceRef):
        return _face(reference.face)
    if onto:
        return f"{reference.plane} plane" + (
            f" at {_n(reference.offset_mm)} mm" if reference.offset_mm else ""
        )
    return f"{reference.plane} plane" + (
        f" offset {_n(reference.offset_mm)} mm" if reference.offset_mm else ""
    )


def _geometry(item: Geometry) -> str:
    if isinstance(item, Line):
        return f"line {_xy(item.start)} to {_xy(item.end)}"
    if isinstance(item, Arc):
        return (
            f"arc radius {_n(item.radius)} mm center {_xy(item.center)} "
            f"from {_n(item.start_deg)} to {_n(item.end_deg)} deg"
        )
    if isinstance(item, Circle):
        return f"circle diameter {_n(item.radius * 2)} mm at {_xy(item.center)}"
    if isinstance(item, Rect):
        return f"rectangle {_n(item.width)} x {_n(item.height)} mm at {_xy(item.origin)}"
    angle = f" angle {_n(item.angle_deg)} deg" if item.angle_deg else ""
    return f"slot {_n(item.length)} x {_n(item.width)} mm at {_xy(item.center)}{angle}"


def _dimension(constraint: Constraint) -> str:
    refs, value = constraint.refs, constraint.value or 0.0
    kind = constraint.kind
    if kind in {"radius", "diameter", "length"}:
        return f"{kind} {refs[0]} = {_n(value)} mm"
    if kind in {"distance_x", "distance_y"}:
        return f"{kind} {refs[0]} to {refs[1]} = {_n(value)} mm"
    return f"angle {refs[0]} to {refs[1]} = {_n(value)} deg"


def _sketch_items(sketch: Sketch) -> list[str]:
    items = [_geometry(item) for item in sketch.geometry]
    dimensional = [c for c in sketch.constraints if c.value is not None]
    items += [_dimension(c) for c in dimensional]
    geometric = len(sketch.constraints) - len(dimensional)
    if geometric:
        items.append(_plural(geometric, "geometric constraint"))
    return items


def _sketch_atoms(sketch: Sketch) -> list[str]:
    atoms = [f"Sketch on {_ref(sketch.support)}"]
    items = _sketch_items(sketch)
    for index, item in enumerate(items):
        opening = "(" if index == 0 else ""
        closing = ")" if index == len(items) - 1 else ","
        atoms.append(f"{opening}{item}{closing}")
    return atoms


def _depth(depth: float | None, through_all: bool) -> str:
    return "through all" if through_all else f"{_n(depth or 0.0)} mm"


def _consumer(op: Pad | Pocket, *, merged: bool) -> str:
    if isinstance(op, Pad):
        text = f"pad {_n(op.length_mm)} mm"
        text += f" {op.direction}" if op.direction != "normal" else ""
        text += f" taper {_n(op.taper_deg)} deg" if op.taper_deg else ""
    else:
        text = f"pocket {_depth(op.depth_mm, op.through_all)}"
        text += " symmetric" if op.direction == "symmetric" else ""
    if merged:
        return f"then {text}"
    return text[0].upper() + text[1:]


def _hole_atoms(op: Hole) -> list[str]:
    head = (
        f"Hole diameter {_n(op.diameter_mm)} mm {_hole_depth(op)} at "
        f"{_plural(len(op.positions), 'position')} on {_face(op.face)}"
    )
    if op.counterbore is None:
        return [head]
    bore = op.counterbore
    return _comma(
        [head, f"counterbore diameter {_n(bore.diameter_mm)} mm depth {_n(bore.depth_mm)} mm"]
    )


def _hole_depth(op: Hole) -> str:
    return "through all" if op.through_all else f"depth {_n(op.depth_mm or 0.0)} mm"


def _edge_count(edges: tuple[EdgeSelector, ...]) -> str:
    return _plural(len(edges), "edge")


def _place_atoms(op: Place, body_names: dict[str, str]) -> list[str]:
    name = body_names.get(op.body, op.body)
    first = f"Place body {_name(name)} {_face(op.face)}"
    rest = [f"onto {_ref(op.target, onto=True)}"]
    if op.offset_mm:
        rest.append(f"offset {_n(op.offset_mm)} mm")
    if any(op.shift_mm):
        rest.append(f"shift ({', '.join(_n(c) for c in op.shift_mm)})")
    if op.rotation_deg:
        rest.append(f"rotate {_n(op.rotation_deg)} deg")
    return [first, *_comma(rest)]


_MATE_VERBS = {
    "fastened": "Fasten",
    "revolute": "Hinge",
    "slider": "Slide",
    "cylindrical": "Cylindrical mate",
    "planar": "Planar mate",
}


def _side(side: MateSide, names: dict[str, str]) -> str:
    name = side.part if side.part is not None else names.get(side.instance or "", "")
    return f"{_name(name)} {_face(side.face)}"


def _mate_atoms(op: Mate, names: dict[str, str]) -> list[str]:
    first = f"{_MATE_VERBS[op.kind]} {_side(op.moving, names)}"
    rest = [f"to {_side(op.fixed, names)}"]
    if op.offset_mm:
        rest.append(f"gap {_n(op.offset_mm)} mm")
    return [first, *_comma(rest)]


def _assembly_atoms(op: Insert | Mate, names: dict[str, str]) -> list[str]:
    if isinstance(op, Insert):
        return [f"Insert {_name(names.get(op.body, op.body))} into the assembly"]
    return _mate_atoms(op, names)


def _label(op: Op) -> list[str]:
    if op.label is None:
        return []
    cleaned = clean_text(op.label, ROW_LABEL_MAX)
    return [f'"{cleaned}":'] if cleaned else []


def _op_atoms(op: Op, body_names: dict[str, str]) -> tuple[str, list[str]]:
    """The (kind, atoms) of a standalone op row."""
    if isinstance(op, Body):
        verb = "Continue body" if op.existing else "Body"
        return "op", [f"{verb} {_name(op.name)}"]
    if isinstance(op, ImportStep):
        path = clean_text(op.path, ROW_TEXT_MAX * 4)
        return "op", [f"Import {path}", f"as body {_name(op.name)}"]
    if isinstance(op, Sketch):
        return "op", _sketch_atoms(op)
    if isinstance(op, (Pad, Pocket)):
        return "op", [_consumer(op, merged=False)]
    if isinstance(op, Hole):
        return "op", _hole_atoms(op)
    if isinstance(op, Fillet):
        return "op", [f"Fillet radius {_n(op.radius_mm)} mm on {_edge_count(op.edges)}"]
    if isinstance(op, Chamfer):
        return "op", [f"Chamfer {_n(op.size_mm)} mm on {_edge_count(op.edges)}"]
    if isinstance(op, Place):
        return "op", _place_atoms(op, body_names)
    if isinstance(op, (Insert, Mate)):
        return "op", _assembly_atoms(op, body_names)
    save = (
        "Save in place" if op.path is None else f"Save to {clean_text(op.path, ROW_TEXT_MAX * 4)}"
    )
    return "save", [save]


# --- public --------------------------------------------------------------------------------


def _document_text(plan: DesignPlan, document_exists: bool | None) -> str:
    verb = (
        "Document"
        if document_exists is None
        else ("Edit document" if document_exists else "New document")
    )
    return f"{verb} {clean_text(plan.document, ROW_TEXT_MAX)}"


def _entries(plan: DesignPlan) -> list[tuple[str, list[str]]]:
    """(kind, atoms) per row group; a sketch directly followed by its pad/pocket is one group."""
    body_names = {op.id: op.name for op in plan.ops if isinstance(op, (Body, ImportStep))}
    # An inserted instance reads as its body's name (ids never reach the card).
    body_names.update(
        {op.id: body_names.get(op.body, op.body) for op in plan.ops if isinstance(op, Insert)}
    )
    entries: list[tuple[str, list[str]]] = []
    ops = plan.ops
    index = 0
    while index < len(ops):
        op = ops[index]
        following = ops[index + 1] if index + 1 < len(ops) else None
        if (
            isinstance(op, Sketch)
            and isinstance(following, (Pad, Pocket))
            and following.sketch == op.id
        ):
            labels = _label(op) or _label(following)
            entries.append(("op", [*labels, *_sketch_atoms(op), _consumer(following, merged=True)]))
            index += 2
            continue
        kind, atoms = _op_atoms(op, body_names)
        entries.append((kind, [*_label(op), *atoms]))
        index += 1
    return entries


def render_plan_rows(plan: DesignPlan, *, document_exists: bool | None = None) -> tuple[Row, ...]:
    """The plan part of the card: a document row, then one row per op (long ones wrap onto
    continuation rows). Raises `PlanValidationError('preview_too_large')` past `MAX_PLAN_ROWS`."""
    texts: list[tuple[str, str]] = [("document", _document_text(plan, document_exists))]
    for kind, atoms in _entries(plan):
        texts.extend((kind, line) for line in _pack(atoms))
    if len(texts) > MAX_PLAN_ROWS:
        raise PlanValidationError("$.ops", "preview_too_large")
    return tuple(Row(n=i + 1, kind=kind, text=text) for i, (kind, text) in enumerate(texts))


def append_rows(rows: Sequence[Row], extra: Iterable[tuple[str, str]]) -> tuple[Row, ...]:
    """Add result/warning rows after the plan rows (numbered on, cleaned, capped at MAX_ROWS)."""
    combined = list(rows)
    for kind, text in extra:
        if kind not in ROW_KINDS:
            raise ValueError(f"unknown row kind {kind!r}")
        combined.append(Row(n=len(combined) + 1, kind=kind, text=clean_text(text, ROW_TEXT_MAX)))
    if len(combined) > MAX_ROWS:
        raise PlanValidationError("$.rows", "preview_too_large")
    return tuple(combined)
