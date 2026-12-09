"""insert and mate on OCP shapes (docs/api/onshape-design.md 3.1, ADR-047.8).

Everything is in the assembly frame, each instance under its current transform. A planar mate
turns the moving face's outward normal to oppose the fixed face's, makes the two selector points
coincide and offsets along the fixed normal. `revolute` and `cylindrical` mates resolve to
cylindrical faces and make the axes coaxial, the two selector points sharing an axial position
(the offset is then along the fixed axis). The move is emitted as a row-major 4x4 for the
compiler, which re-derives it from the posted instance.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from solus_contracts.design import models as m

from solus_api.design import occ_geom as g
from solus_api.design import occ_select
from solus_api.design.occ_state import BuildState, Instance
from solus_api.design.types import Anchor, DesignOpFailedError, MateMove, Transform, Vec3

CYLINDRICAL_KINDS = frozenset({"revolute", "cylindrical"})
_PARALLEL_EPS = 1.0e-9

Matrix3 = tuple[Vec3, Vec3, Vec3]


@dataclass(frozen=True)
class _Seat:
    """Where one side of a mate sits: a point on the face (or axis) and a direction."""

    point: Vec3
    direction: Vec3


def run_insert(state: BuildState, op: m.Insert) -> None:
    tip = state.tips.get(op.body)
    if tip is None:
        raise DesignOpFailedError(op.id, op.OP, "invalid_shape")
    state.instances[op.id] = Instance(body=op.body, name=state.names[op.body], shape=tip)


def _rotation_between(a: Vec3, b: Vec3) -> Matrix3:
    """The smallest rotation taking unit `a` to unit `b` (a half turn about a perpendicular axis
    when they are opposed)."""
    c = g.dot(a, b)
    if c < -1.0 + _PARALLEL_EPS:
        seed: Vec3 = (1.0, 0.0, 0.0) if abs(a[0]) < 0.9 else (0.0, 1.0, 0.0)
        p = g.unit(g.cross(a, seed))
        return tuple(  # type: ignore[return-value]
            tuple(2.0 * p[i] * p[j] - (1.0 if i == j else 0.0) for j in range(3)) for i in range(3)
        )
    v = g.cross(a, b)
    skew = ((0.0, -v[2], v[1]), (v[2], 0.0, -v[0]), (-v[1], v[0], 0.0))
    k = 1.0 / (1.0 + c)
    return tuple(  # type: ignore[return-value]
        tuple(
            (1.0 if i == j else 0.0)
            + skew[i][j]
            + k * sum(skew[i][t] * skew[t][j] for t in range(3))
            for j in range(3)
        )
        for i in range(3)
    )


def _apply(rotation: Matrix3, v: Vec3) -> Vec3:
    return (g.dot(rotation[0], v), g.dot(rotation[1], v), g.dot(rotation[2], v))


def _transform(rotation: Matrix3, shift: Vec3) -> Transform:
    return tuple(
        value for row, offset in zip(rotation, shift, strict=True) for value in (*row, offset)
    ) + (0.0, 0.0, 0.0, 1.0)


def _fixed_shape(state: BuildState, op: m.Mate) -> tuple[Any, str]:
    side = op.fixed
    if side.instance is not None:
        instance = state.instances.get(side.instance)
        if instance is None:
            raise DesignOpFailedError(op.id, op.OP, "object_not_found")
        return instance.shape, instance.body
    found = state.assembly.get(side.part or "", [])
    if not found:
        raise DesignOpFailedError(op.id, op.OP, "object_not_found")
    if len(found) > 1:
        raise DesignOpFailedError(op.id, op.OP, "selector_ambiguous")
    return found[0], f"part:{side.part}"


def _seat(state: BuildState, op: m.Mate, which: str, shape: Any, body: str) -> tuple[_Seat, Anchor]:
    selector = getattr(op, which).face
    tail = f".{which}.face"
    with state.guard(op.id, op.OP, tail):
        if op.kind in CYLINDRICAL_KINDS:
            face = occ_select.resolve_cylinder(shape, selector.normal, selector.near)
        else:
            face = occ_select.resolve_face(shape, selector.normal, selector.near)
    if op.kind in CYLINDRICAL_KINDS:
        origin, axis, _radius = occ_select.cylinder_axis(face)
        along = g.dot(g.sub(selector.near, origin), axis)
        seat = _Seat(g.add(origin, g.scale(axis, along)), g.unit(axis))
        return seat, occ_select.cylinder_anchor(face, body)
    seat = _Seat(occ_select.plane_point(face, selector.near), g.face_normal(face))
    return seat, occ_select.face_anchor(face, body)


def _alignment(op: m.Mate, moving: _Seat, fixed: _Seat) -> Transform:
    if op.kind in CYLINDRICAL_KINDS:
        facing = (
            fixed.direction
            if g.dot(moving.direction, fixed.direction) >= 0.0
            else (g.scale(fixed.direction, -1.0))
        )
    else:
        facing = g.scale(fixed.direction, -1.0)
    rotation = _rotation_between(moving.direction, facing)
    target = g.add(fixed.point, g.scale(fixed.direction, op.offset_mm))
    return _transform(rotation, g.sub(target, _apply(rotation, moving.point)))


def run_mate(state: BuildState, op: m.Mate) -> None:
    mover = state.instances.get(op.moving.instance or "")
    if mover is None:
        raise DesignOpFailedError(op.id, op.OP, "object_not_found")
    fixed_shape, fixed_body = _fixed_shape(state, op)
    moving_seat, moving_anchor = _seat(state, op, "moving", mover.shape, mover.body)
    fixed_seat, fixed_anchor = _seat(state, op, "fixed", fixed_shape, fixed_body)
    transform = _alignment(op, moving_seat, fixed_seat)
    state.anchors[state.path(op.id, ".moving.face")] = moving_anchor
    state.anchors[state.path(op.id, ".fixed.face")] = fixed_anchor
    mover.shape = g.transformed(mover.shape, transform)
    state.moves.append(MateMove(mate=op.id, instance=op.moving.instance or "", transform=transform))


RUNNERS: dict[type, Callable[[BuildState, Any], None]] = {
    m.Insert: run_insert,
    m.Mate: run_mate,
}
