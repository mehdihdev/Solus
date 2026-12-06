"""Building the plan's solid ops with PartDesign: body, import_step, pad, pocket, hole, fillet and
chamfer. Every op recomputes and checks the result is a valid shape before the next one runs.

`hole` is built as a pocketed circle sketch (plus a second pocket for a counterbore): the one
construction that behaves the same for a through-all and a blind hole on any planar face."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from . import fc, paths, protocol, selectors, state
from ._ops import models
from .context import BuildContext
from .sketch import place_on_frame

MAX_STEP_BYTES = 50 * 1024 * 1024
VOLUME_EPS_MM3 = 1.0e-6
INSIDE_TOLERANCE_MM = 1.0e-6
RIM_SAMPLES = 24
THROUGH_ALL = 1
BODY_LABEL = "Body"


def settle(ctx: BuildContext, obj: Any, op: models.Op) -> Any:
    """Recompute and require `obj` to be valid with a valid, non-empty shape."""
    ctx.doc.recompute()
    if not obj.isValid():
        raise protocol.op_failed("recompute_failed", op_id=op.id, op=op.OP)
    shape = state.shape_of(obj)
    if shape is None or not shape.isValid() or shape.Volume <= 0.0:
        raise protocol.op_failed("invalid_shape", op_id=op.id, op=op.OP)
    return shape


def _tip_volume(body: Any) -> float:
    shape = state.shape_of(body)
    return float(shape.Volume) if shape is not None else 0.0


# --- bodies --------------------------------------------------------------------------------


def build_body(ctx: BuildContext, op: models.Body) -> None:
    if op.existing:
        found = [
            obj
            for obj in ctx.doc.Objects
            if obj.TypeId == state.BODY_TYPE and op.name in (obj.Name, obj.Label)
        ]
        if not found:
            raise protocol.AddonError(protocol.CODE_OBJECT_NOT_FOUND)
        if len(found) > 1:  # two bodies share that Name/Label: never guess which one to edit
            raise protocol.op_failed("selector_ambiguous")
        body = found[0]
    else:
        body = ctx.doc.addObject(state.BODY_TYPE, BODY_LABEL)
        body.Label = op.name
    ctx.bodies[op.id] = body
    ctx.objects[op.id] = body


def build_import_step(ctx: BuildContext, op: models.ImportStep) -> None:
    source = paths.existing_file(
        ctx.workspace, op.path, (".step", ".stp"), max_bytes=MAX_STEP_BYTES
    )
    shape = _read_step(source, op)
    carrier = ctx.doc.addObject("Part::Feature", "ImportedShape")
    carrier.Shape = shape
    carrier.Label = f"{op.name} (import)"
    body = ctx.doc.addObject(state.BODY_TYPE, BODY_LABEL)
    body.Label = op.name
    base = body.newObject("PartDesign::FeatureBase", "ImportedBase")
    base.BaseFeature = carrier
    settle(ctx, base, op)
    ctx.bodies[op.id] = body
    ctx.objects[op.id] = body


def _read_step(source: Path, op: models.ImportStep) -> Any:
    try:
        shape = fc.Part.read(str(source))
    except Exception as error:  # noqa: BLE001 - OCC raises its own types for a bad file
        fc.App.Console.PrintWarning(f"[Solus] STEP import failed: {type(error).__name__}\n")
        raise protocol.op_failed("step_import_failed", op_id=op.id, op=op.OP) from None
    solids = list(shape.Solids)
    if not solids:
        raise protocol.op_failed("step_import_failed", op_id=op.id, op=op.OP)
    return solids[0] if len(solids) == 1 else solids[0].fuse(solids[1:])


# --- pad and pocket ------------------------------------------------------------------------


def build_pad(ctx: BuildContext, op: models.Pad) -> None:
    body_id = ctx.owner[op.sketch]
    body = ctx.body(body_id)
    pad = body.newObject("PartDesign::Pad", "Pad")
    pad.Label = op.label or op.id
    pad.Profile = ctx.objects[op.sketch]
    pad.Type = 0
    pad.Length = op.length_mm
    pad.Reversed = op.direction == "reversed"
    pad.Midplane = op.direction == "symmetric"
    if op.taper_deg:
        pad.TaperAngle = op.taper_deg
    settle(ctx, pad, op)
    ctx.register_feature(op.id, body_id, pad)


def _pocket(
    ctx: BuildContext, body: Any, sketch: Any, op: models.Op, label: str, **how: Any
) -> Any:
    """One PartDesign Pocket on `sketch` that must remove material."""
    before = _tip_volume(body)
    pocket = body.newObject("PartDesign::Pocket", "Pocket")
    pocket.Label = label
    pocket.Profile = sketch
    if how["through_all"]:
        pocket.Type = THROUGH_ALL
    else:
        pocket.Type = 0
        pocket.Length = how["depth_mm"]
    pocket.Midplane = how.get("symmetric", False)
    shape = settle(ctx, pocket, op)
    if shape.Volume >= before - VOLUME_EPS_MM3:
        raise protocol.op_failed("invalid_shape", op_id=op.id, op=op.OP)
    return pocket


def build_pocket(ctx: BuildContext, op: models.Pocket) -> None:
    body_id = ctx.owner[op.sketch]
    pocket = _pocket(
        ctx,
        ctx.body(body_id),
        ctx.objects[op.sketch],
        op,
        op.label or op.id,
        through_all=op.through_all,
        depth_mm=op.depth_mm,
        symmetric=op.direction == "symmetric",
    )
    ctx.register_feature(op.id, body_id, pocket)


# --- hole ----------------------------------------------------------------------------------


def _local_point(point: Any, frame: tuple[Any, Any, Any, Any]) -> tuple[Any, tuple[float, float]]:
    """`point` projected onto the frame's plane, and its `(u, v)` coordinates there."""
    origin, u, v, n = frame
    offset = point - origin
    lifted = offset.dot(n)
    flat = point - fc.App.Vector(n.x * lifted, n.y * lifted, n.z * lifted)
    return flat, (float(offset.dot(u)), float(offset.dot(v)))


def _hole_sketch(
    body: Any,
    op: models.Hole,
    name: str,
    frame: Any,
    centres: list[Any],
    r: float,
) -> Any:
    sketch = body.newObject("Sketcher::SketchObject", "Sketch")
    sketch.Label = f"{op.id}_{name}"
    place_on_frame(sketch, body, frame)
    for u, v in centres:
        sketch.addGeometry(fc.Part.Circle(fc.App.Vector(u, v, 0), fc.App.Vector(0, 0, 1), r))
    return sketch


def _point_miss(face: Any, outline: Any, point: Any) -> str | None:
    if face.isInside(point, INSIDE_TOLERANCE_MM, True):
        return None
    if outline.isInside(point, INSIDE_TOLERANCE_MM, True):
        return "position_in_face_opening"
    return "position_outside_face"


def _placement_miss(face: Any, frame: Any, flat: Any, radius: float) -> str | None:
    """None when the whole hole of `radius` around `flat` lies on the face. Else the centre's own
    miss (in one of the face's openings, such as an existing hole breaking through it, or off the
    face), or, for a centre on the face, whether its rim cuts into an opening or crosses the face
    edge (live finding: SOL centred a hole on the end of the SO-101 jaw's flat face)."""
    outline = fc.Part.Face(face.OuterWire)
    centre = _point_miss(face, outline, flat)
    if centre is not None:
        return centre
    _origin, u, v, _n = frame
    for k in range(RIM_SAMPLES):
        angle = 2.0 * math.pi * k / RIM_SAMPLES
        du, dv = radius * math.cos(angle), radius * math.sin(angle)
        rim = flat + fc.App.Vector(u.x * du + v.x * dv, u.y * du + v.y * dv, u.z * du + v.z * dv)
        miss = _point_miss(face, outline, rim)
        if miss is not None:
            return "hole_crosses_face_edge" if miss == "position_outside_face" else miss
    return None


def build_hole(ctx: BuildContext, op: models.Hole) -> None:
    body = ctx.body(op.body)
    face = selectors.resolve_face(ctx.solid(op.face.of, op.body), op.face.normal, op.face.near)
    frame = selectors.face_frame(face)
    radius = max(op.diameter_mm, op.counterbore.diameter_mm if op.counterbore else 0.0) / 2.0
    centres = []
    for index, position in enumerate(op.positions):
        flat, local = _local_point(fc.App.Vector(*position), frame)
        miss = _placement_miss(face, frame, flat, radius)
        if miss is not None:
            raise protocol.op_failed(miss, op_id=op.id, op=op.OP, position=index)
        centres.append(local)
    sketch = _hole_sketch(body, op, "hole", frame, centres, op.diameter_mm / 2.0)
    last = _pocket(
        ctx, body, sketch, op, f"{op.id}_hole", through_all=op.through_all, depth_mm=op.depth_mm
    )
    if op.counterbore is not None:
        bore = op.counterbore
        wide = _hole_sketch(body, op, "bore", frame, centres, bore.diameter_mm / 2.0)
        last = _pocket(
            ctx, body, wide, op, f"{op.id}_bore", through_all=False, depth_mm=bore.depth_mm
        )
    ctx.register_feature(op.id, op.body, last)


# --- fillet and chamfer --------------------------------------------------------------------


def _edge_names(ctx: BuildContext, op: models.Fillet | models.Chamfer, tip: Any) -> list[str]:
    tip_shape = state.world_shape(tip)
    if tip_shape is None:
        raise selectors.SelectorError(selectors.REASON_NO_MATCH)
    indices: set[int] = set()
    for selector in op.edges:
        shape = tip_shape if selector.of is None else ctx.solid(selector.of, op.body)
        index = selectors.resolve_edge(shape, selector.near, selector.direction, selector.within_mm)
        if shape is not tip_shape:
            index = selectors.match_edge(shape.Edges[index], tip_shape)
        indices.add(index)
    return [f"Edge{index + 1}" for index in sorted(indices)]


def _dress_up(
    ctx: BuildContext, op: models.Fillet | models.Chamfer, kind: str, **sizes: float
) -> None:
    body = ctx.body(op.body)
    tip = body.Tip
    if tip is None:
        raise protocol.op_failed("selector_no_match", op_id=op.id, op=op.OP)
    names = _edge_names(ctx, op, tip)
    feature = body.newObject(kind, kind.rsplit("::", 1)[1])
    feature.Label = op.label or op.id
    feature.Base = (tip, names)
    for prop, value in sizes.items():
        setattr(feature, prop, value)
    settle(ctx, feature, op)
    ctx.register_feature(op.id, op.body, feature)


def build_fillet(ctx: BuildContext, op: models.Fillet) -> None:
    _dress_up(ctx, op, "PartDesign::Fillet", Radius=op.radius_mm)


def build_chamfer(ctx: BuildContext, op: models.Chamfer) -> None:
    _dress_up(ctx, op, "PartDesign::Chamfer", Size=op.size_mm)
