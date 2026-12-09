"""Sketch constraints checked, not solved (docs/api/onshape-design.md 4.2).

Onshape's own solver would move geometry away from what the approval card shows, so the preview
evaluates every constraint on the coordinates as given (1e-6 mm, 1e-4 degrees). A violated one
fails the op (`sketch_inconsistent`); one this module cannot evaluate is reported `unchecked`.
Degrees of freedom are never counted.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from solus_contracts.design import models as m

LENGTH_TOLERANCE_MM = 1.0e-6
ANGLE_TOLERANCE_DEG = 1.0e-4

Point = tuple[float, float]
#: A resolved ref: ("point", (x, y)), ("line", (start, end)) or ("circle", (center, radius)).
Ref = tuple[str, Any]


@dataclass(frozen=True)
class CheckResult:
    """`violated` is the index of the first violated constraint (None when all hold);
    `unchecked` is true when some constraint could not be evaluated."""

    violated: int | None
    unchecked: bool


class _UncheckedError(Exception):
    """This constraint/ref combination has no evaluation here."""


def _polar(center: Point, radius: float, degrees: float) -> Point:
    angle = math.radians(degrees)
    return (center[0] + radius * math.cos(angle), center[1] + radius * math.sin(angle))


def _rect_parts(item: m.Rect) -> dict[str, Ref]:
    x0, y0 = item.origin
    x1, y1 = x0 + item.width, y0 + item.height
    bl, br, tr, tl = (x0, y0), (x1, y0), (x1, y1), (x0, y1)
    return {
        "bl": ("point", bl),
        "br": ("point", br),
        "tr": ("point", tr),
        "tl": ("point", tl),
        "bottom": ("line", (bl, br)),
        "right": ("line", (br, tr)),
        "top": ("line", (tr, tl)),
        "left": ("line", (tl, bl)),
    }


def _slot_parts(item: m.Slot) -> dict[str, Ref]:
    half = item.length / 2.0 - item.width / 2.0
    start = _polar(item.center, -half, item.angle_deg)
    end = _polar(item.center, half, item.angle_deg)
    return {
        "start": ("point", start),
        "end": ("point", end),
        "center": ("point", item.center),
    }


def _parts(item: m.Geometry) -> tuple[Ref | None, dict[str, Ref]]:
    """`(whole, named parts)` of one geometry item."""
    if isinstance(item, m.Line):
        return ("line", (item.start, item.end)), {
            "start": ("point", item.start),
            "end": ("point", item.end),
        }
    if isinstance(item, m.Arc):
        start = _polar(item.center, item.radius, item.start_deg)
        end = _polar(item.center, item.radius, item.start_deg + item.sweep_deg)
        parts: dict[str, Ref] = {
            "start": ("point", start),
            "end": ("point", end),
            "center": ("point", item.center),
        }
        return ("circle", (item.center, item.radius)), parts
    if isinstance(item, m.Circle):
        return ("circle", (item.center, item.radius)), {"center": ("point", item.center)}
    if isinstance(item, m.Rect):
        return None, _rect_parts(item)
    return None, _slot_parts(item)


def _resolve(table: dict[str, tuple[Ref | None, dict[str, Ref]]], ref: str) -> Ref:
    name, _, part = ref.partition(".")
    whole, parts = table[name]
    found = parts.get(part) if part else whole
    if found is None:
        raise _UncheckedError
    return found


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= LENGTH_TOLERANCE_MM


def _direction(line: tuple[Point, Point]) -> Point:
    return (line[1][0] - line[0][0], line[1][1] - line[0][1])


def _length(line: tuple[Point, Point]) -> float:
    return math.hypot(*_direction(line))


def _expect(refs: list[Ref], kinds: tuple[str, ...]) -> list[Any]:
    if len(refs) != len(kinds) or any(r[0] != k for r, k in zip(refs, kinds, strict=True)):
        raise _UncheckedError
    return [r[1] for r in refs]


def _axis_aligned(refs: list[Ref], axis: int) -> bool:
    """`horizontal` (axis 1: equal y) or `vertical` (axis 0: equal x) for a line or two points."""
    if len(refs) == 1:
        (line,) = _expect(refs, ("line",))
        return _close(line[0][axis], line[1][axis])
    first, second = _expect(refs, ("point", "point"))
    return _close(first[axis], second[axis])


def _angle_between(a: Point, b: Point) -> float:
    """Counter-clockwise angle from `a` to `b` in [0, 360) degrees."""
    return math.degrees(math.atan2(a[0] * b[1] - a[1] * b[0], a[0] * b[0] + a[1] * b[1])) % 360.0


def _lines_angle(refs: list[Ref]) -> float:
    first, second = _expect(refs, ("line", "line"))
    return _angle_between(_direction(first), _direction(second))


def _angle_matches(actual: float, wanted: float) -> bool:
    gap = abs(actual - wanted) % 360.0
    return min(gap, 360.0 - gap) <= ANGLE_TOLERANCE_DEG


def _parallel(refs: list[Ref]) -> bool:
    angle = _lines_angle(refs)
    return min(angle % 180.0, 180.0 - angle % 180.0) <= ANGLE_TOLERANCE_DEG


def _perpendicular(refs: list[Ref]) -> bool:
    return _angle_matches(_lines_angle(refs) % 180.0, 90.0)


def _equal(refs: list[Ref]) -> bool:
    if all(r[0] == "line" for r in refs) and len(refs) == 2:
        return _close(_length(refs[0][1]), _length(refs[1][1]))
    first, second = _expect(refs, ("circle", "circle"))
    return _close(first[1], second[1])


def _line_circle_gap(line: tuple[Point, Point], circle: tuple[Point, float]) -> float:
    (x0, y0), (x1, y1) = line
    dx, dy = x1 - x0, y1 - y0
    span = math.hypot(dx, dy)
    centre_offset = abs(dx * (circle[0][1] - y0) - dy * (circle[0][0] - x0)) / span
    return abs(centre_offset - circle[1])


def _tangent(refs: list[Ref]) -> bool:
    kinds = tuple(r[0] for r in refs)
    if kinds == ("circle", "circle"):
        (c1, r1), (c2, r2) = _expect(refs, kinds)
        gap = math.hypot(c1[0] - c2[0], c1[1] - c2[1])
        return _close(gap, r1 + r2) or _close(gap, abs(r1 - r2))
    ordered = sorted(refs, key=lambda r: r[0] != "line")
    line, circle = _expect(ordered, ("line", "circle"))
    return _line_circle_gap(line, circle) <= LENGTH_TOLERANCE_MM


def _value(constraint: m.Constraint) -> float:
    if constraint.value is None:
        raise _UncheckedError
    return constraint.value


def _delta(refs: list[Ref], axis: int) -> float:
    first, second = _expect(refs, ("point", "point"))
    return float(second[axis] - first[axis])


_CHECKS: dict[str, Callable[[list[Ref], m.Constraint], bool]] = {
    "coincident": lambda r, c: math.dist(*_expect(r, ("point", "point"))) <= LENGTH_TOLERANCE_MM,
    "horizontal": lambda r, c: _axis_aligned(r, 1),
    "vertical": lambda r, c: _axis_aligned(r, 0),
    "parallel": lambda r, c: _parallel(r),
    "perpendicular": lambda r, c: _perpendicular(r),
    "equal": lambda r, c: _equal(r),
    "tangent": lambda r, c: _tangent(r),
    "fix": lambda r, c: True,
    "radius": lambda r, c: _close(_expect(r, ("circle",))[0][1], _value(c)),
    "diameter": lambda r, c: _close(2.0 * _expect(r, ("circle",))[0][1], _value(c)),
    "length": lambda r, c: _close(_length(_expect(r, ("line",))[0]), _value(c)),
    "distance_x": lambda r, c: _close(_delta(r, 0), _value(c)),
    "distance_y": lambda r, c: _close(_delta(r, 1), _value(c)),
    "angle": lambda r, c: _angle_matches(_lines_angle(r), _value(c)),
}


def _holds(table: dict[str, tuple[Ref | None, dict[str, Ref]]], constraint: m.Constraint) -> bool:
    refs = [_resolve(table, ref) for ref in constraint.refs]
    return _CHECKS[constraint.kind](refs, constraint)


def check(sketch: m.Sketch) -> CheckResult:
    """Evaluate every constraint of `sketch` on its given coordinates, in order."""
    table = {item.id: _parts(item) for item in sketch.geometry}
    violated: int | None = None
    unchecked = False
    for index, constraint in enumerate(sketch.constraints):
        try:
            holds = _holds(table, constraint)
        except (_UncheckedError, KeyError, ZeroDivisionError):
            unchecked = True
            continue
        if not holds and violated is None:
            violated = index
    return CheckResult(violated=violated, unchecked=unchecked)
