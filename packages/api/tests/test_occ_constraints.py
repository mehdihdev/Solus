"""Sketch constraints are CHECKED on the given coordinates, not solved (Onshape plan 4.2)."""

from __future__ import annotations

import pytest
from solus_api.design import occ_constraints as c
from solus_contracts.design import models as m


def _sketch(geometry: tuple[m.Geometry, ...], *constraints: m.Constraint) -> m.Sketch:
    return m.Sketch(
        id="s",
        body="b",
        support=m.PlaneRef(plane="XY"),
        geometry=geometry,
        constraints=tuple(constraints),
    )


LINE = m.Line(id="l1", start=(0, 0), end=(10, 0))
SLANT = m.Line(id="l2", start=(0, 0), end=(10, 10))
UP = m.Line(id="l3", start=(0, 0), end=(0, 5))
RECT = m.Rect(id="r1", origin=(1, 2), width=20, height=10)
CIRCLE = m.Circle(id="c1", center=(5, 5), radius=3.0)
CIRCLE2 = m.Circle(id="c2", center=(11, 5), radius=3.0)
ARC = m.Arc(id="a1", center=(0, 0), radius=5.0, start_deg=0.0, end_deg=90.0)
SLOT = m.Slot(id="t1", center=(0, 0), length=20.0, width=4.0, angle_deg=0.0)


def _k(kind: str, *refs: str, value: float | None = None) -> m.Constraint:
    return m.Constraint(kind=kind, refs=tuple(refs), value=value)


SATISFIED = [
    ((LINE, UP), _k("horizontal", "l1")),
    ((LINE, UP), _k("vertical", "l3")),
    ((RECT,), _k("horizontal", "r1.bottom")),
    ((RECT,), _k("vertical", "r1.left")),
    ((LINE, UP), _k("coincident", "l1.start", "l3.start")),
    ((LINE, UP), _k("perpendicular", "l1", "l3")),
    ((LINE, m.Line(id="l4", start=(0, 3), end=(10, 3))), _k("parallel", "l1", "l4")),
    ((LINE, m.Line(id="l4", start=(0, 3), end=(7, 3))), _k("equal", "l1", "l1")),
    ((CIRCLE, CIRCLE2), _k("equal", "c1", "c2")),
    ((CIRCLE, ARC), _k("radius", "c1", value=3.0)),
    ((CIRCLE,), _k("diameter", "c1", value=6.0)),
    ((LINE,), _k("length", "l1", value=10.0)),
    ((RECT,), _k("length", "r1.right", value=10.0)),
    ((LINE, UP), _k("distance_x", "l1.start", "l1.end", value=10.0)),
    ((LINE, UP), _k("distance_y", "l3.start", "l3.end", value=5.0)),
    ((LINE, SLANT), _k("angle", "l1", "l2", value=45.0)),
    ((LINE, UP), _k("angle", "l1", "l3", value=90.0)),
    ((LINE,), _k("fix", "l1.start")),
    ((CIRCLE, CIRCLE2), _k("tangent", "c1", "c2")),
    ((LINE, m.Circle(id="c3", center=(5, 3), radius=3.0)), _k("tangent", "l1", "c3")),
    ((SLOT,), _k("coincident", "t1.start", "t1.start")),
]

VIOLATED = [
    ((LINE, SLANT), _k("horizontal", "l2")),
    ((LINE, SLANT), _k("vertical", "l2")),
    ((LINE, SLANT), _k("coincident", "l1.end", "l2.end")),
    ((LINE, SLANT), _k("perpendicular", "l1", "l2")),
    ((LINE, SLANT), _k("parallel", "l1", "l2")),
    ((LINE, SLANT), _k("equal", "l1", "l2")),
    ((CIRCLE, ARC), _k("equal", "c1", "a1")),
    ((CIRCLE,), _k("radius", "c1", value=3.5)),
    ((CIRCLE,), _k("diameter", "c1", value=3.0)),
    ((LINE,), _k("length", "l1", value=10.001)),
    ((RECT,), _k("length", "r1.bottom", value=10.0)),
    ((LINE, UP), _k("distance_x", "l1.start", "l1.end", value=9.0)),
    ((LINE, UP), _k("distance_y", "l3.start", "l3.end", value=4.0)),
    ((LINE, SLANT), _k("angle", "l1", "l2", value=30.0)),
    ((CIRCLE, ARC), _k("tangent", "c1", "a1")),
    ((CIRCLE, m.Circle(id="c4", center=(50, 5), radius=3.0)), _k("tangent", "c1", "c4")),
]


@pytest.mark.parametrize(("geometry", "constraint"), SATISFIED)
def test_a_satisfied_constraint_passes(
    geometry: tuple[m.Geometry, ...], constraint: m.Constraint
) -> None:
    result = c.check(_sketch(geometry, constraint))

    assert result.violated is None
    assert result.unchecked is False


@pytest.mark.parametrize(("geometry", "constraint"), VIOLATED)
def test_a_violated_constraint_is_reported_by_index(
    geometry: tuple[m.Geometry, ...], constraint: m.Constraint
) -> None:
    ok = _k("horizontal", "l1")
    geometry = (LINE, *[g for g in geometry if g.id != "l1"])

    result = c.check(_sketch(geometry, ok, constraint))

    assert result.violated == 1


def test_tolerance_is_a_micrometre() -> None:
    nearly = m.Line(id="n", start=(0, 0), end=(10, 5.0e-7))
    far = m.Line(id="f", start=(0, 0), end=(10, 5.0e-5))

    assert c.check(_sketch((nearly,), _k("horizontal", "n"))).violated is None
    assert c.check(_sketch((far,), _k("horizontal", "f"))).violated == 0


def test_a_combination_that_cannot_be_evaluated_is_unchecked_not_failed() -> None:
    result = c.check(_sketch((SLOT, LINE), _k("tangent", "t1", "l1")))

    assert result.violated is None
    assert result.unchecked is True


def test_no_constraints_is_trivially_checked() -> None:
    result = c.check(_sketch((LINE,)))

    assert result.violated is None
    assert result.unchecked is False
