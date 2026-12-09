"""The plan `place` op: move a whole body by mating one of its faces to a target (API doc 3.5).

Order of application (so the result is exactly what the card promised): rotate the body so the
moving face's outward normal is anti-parallel to the target normal; translate so the face's
selector point lands on the target point; rotate by `rotation_deg` about the target normal through
that point; translate by `offset_mm` along the target normal; translate by `shift_mm`. The body's
placement is set (non-parametric)."""

from __future__ import annotations

from typing import Any

from . import fc, selectors, state
from ._ops import models
from .context import BuildContext
from .sketch import plane_frame


def _target(ctx: BuildContext, op: models.Place) -> tuple[Any, Any]:
    """`(point, outward normal)` the moving face is mated to."""
    target = op.target
    if isinstance(target, models.PlaneRef):
        origin, _u, _v, normal = plane_frame(target.plane, target.offset_mm)
        return origin, normal
    selector = target.face
    assert selector.of is not None  # the validator requires `of` on a place target
    shape = state.world_shape(ctx.objects[selector.of])
    if shape is None:
        raise selectors.SelectorError(selectors.REASON_NO_MATCH)
    face = selectors.resolve_face(shape, selector.normal, selector.near)
    return fc.App.Vector(*selector.near), selectors.face_normal(face)


def mating_placement(
    moving_normal: Any,
    moving_point: Any,
    target_point: Any,
    target_normal: Any,
    op: models.Place,
) -> Any:
    """The global Placement that carries the body through the five steps above."""
    app = fc.App
    flip = app.Vector(-target_normal.x, -target_normal.y, -target_normal.z)
    turn = app.Rotation(moving_normal, flip)
    first = app.Placement(target_point - turn.multVec(moving_point), turn)
    spin = app.Placement(
        app.Vector(0, 0, 0), app.Rotation(target_normal, op.rotation_deg), target_point
    )
    lift = app.Vector(
        *(c * op.offset_mm for c in (target_normal.x, target_normal.y, target_normal.z))
    )
    move = app.Placement(lift + app.Vector(*op.shift_mm), app.Rotation())
    return move.multiply(spin).multiply(first)


def build_place(ctx: BuildContext, op: models.Place) -> None:
    body = ctx.body(op.body)
    face = selectors.resolve_face(ctx.solid(op.face.of, op.body), op.face.normal, op.face.near)
    target_point, target_normal = _target(ctx, op)
    placement = mating_placement(
        selectors.face_normal(face), fc.App.Vector(*op.face.near), target_point, target_normal, op
    )
    body.Placement = placement.multiply(body.Placement)
    ctx.doc.recompute()
    ctx.objects[op.id] = body
    ctx.owner[op.id] = op.body
