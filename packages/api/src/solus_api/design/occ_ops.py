"""body, sketch, pad and pocket on OCP shapes (docs/api/freecad-development.md 3.5 semantics,
docs/api/onshape-design.md 4.3). `hole`, `fillet` and `chamfer` are in `occ_dress`."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from solus_contracts.design import models as m

from solus_api.design import occ_constraints, occ_select, occ_sketch
from solus_api.design import occ_geom as g
from solus_api.design.occ_state import BuildState
from solus_api.design.types import DesignOpFailedError, Frame, Vec3

#: A pocket through all reaches this far past the body's far corner.
THROUGH_MARGIN_MM = 1.0
VOLUME_EPS_MM3 = 1.0e-6


def run_body(state: BuildState, op: m.Body) -> None:
    state.names[op.id] = op.name
    if not op.existing:
        return
    found = state.parts.get(op.name, [])
    if not found:
        raise DesignOpFailedError(op.id, op.OP, "object_not_found")
    if len(found) > 1:  # two parts share that name: never guess which one to edit
        raise DesignOpFailedError(op.id, op.OP, "selector_ambiguous")
    state.edited[op.id] = op.name
    state.record(op.id, op.id, found[0])


def _frame_of(state: BuildState, op: m.Sketch) -> Frame:
    support = op.support
    if isinstance(support, m.PlaneRef):
        return occ_sketch.plane_frame(support.plane, support.offset_mm)
    with state.guard(op.id, op.OP, ".support.face"):
        shape = state.solid(support.face.of, op.body, op_id=op.id, op=op.OP)
        face = occ_select.resolve_face(shape, support.face.normal, support.face.near)
    state.anchors[state.path(op.id, ".support.face")] = occ_select.face_anchor(face, op.body)
    return occ_select.face_frame(face)


def run_sketch(state: BuildState, op: m.Sketch) -> None:
    frame = _frame_of(state, op)
    checked = occ_constraints.check(op)
    if checked.violated is not None:
        path = state.path(op.id, f".constraints[{checked.violated}]")
        raise DesignOpFailedError(op.id, op.OP, "sketch_inconsistent", path)
    state.frames[op.id] = frame
    state.sketches[op.id] = op
    state.owner[op.id] = op.body
    # DOF is never counted (Onshape solves the sketch), so "fully constrained" is never proven.
    state.sketch_metrics.append({"id": op.id, "dof": None, "fully_constrained": False})
    if op.require_fully_constrained:
        state.warnings.append(f"sketch_underconstrained:{op.id}")
    if checked.unchecked:
        state.warnings.append(f"sketch_not_checked:{op.id}")


def _profile(state: BuildState, op: m.Pad | m.Pocket) -> list[Any]:
    try:
        return occ_sketch.profile_faces(state.sketches[op.sketch], state.frames[op.sketch])
    except occ_sketch.ProfileError:
        raise DesignOpFailedError(op.id, op.OP, "recompute_failed") from None


def run_pad(state: BuildState, op: m.Pad) -> None:
    body = state.owner[op.sketch]
    frame = state.frames[op.sketch]
    if op.taper_deg != 0.0 and op.direction == "symmetric":
        raise DesignOpFailedError(op.id, op.OP, "recompute_failed")  # no drafted midplane pad
    sign = -1.0 if op.direction == "reversed" else 1.0
    start = g.scale(frame.n, -op.length_mm / 2.0) if op.direction == "symmetric" else (0, 0, 0)
    try:
        tool = occ_sketch.extrude_profile(
            _profile(state, op), g.scale(frame.n, sign), op.length_mm, op.taper_deg, start
        )
        tip = state.tips.get(body)
        state.record(
            op.id, body, g.settle(tool if tip is None else g.fuse(tip, tool), op.id, op.OP)
        )
    except DesignOpFailedError:
        raise
    except Exception:  # OCCT raises bare Standard_Failure subclasses on a degenerate sweep
        raise DesignOpFailedError(op.id, op.OP, "recompute_failed") from None


def _reach(tip: Any, frame: Frame) -> float:
    """How far the body extends from the sketch plane along +/-n, plus the margin."""
    low, high = g.bbox(tip)
    corners: list[Vec3] = [
        (x, y, z) for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2])
    ]
    far = max(abs(g.dot(g.sub(corner, frame.origin), frame.n)) for corner in corners)
    return far + THROUGH_MARGIN_MM


def _pocket_extent(op: m.Pocket, tip: Any, frame: Frame) -> tuple[float, Vec3]:
    """`(length, start shift)` of the cutting prism that sweeps along -n."""
    depth = op.depth_mm if op.depth_mm is not None else _reach(tip, frame)
    if op.direction == "symmetric":
        if op.depth_mm is None:
            depth *= 2.0
        return depth, g.scale(frame.n, depth / 2.0)
    return depth, (0, 0, 0)


def run_pocket(state: BuildState, op: m.Pocket) -> None:
    body = state.owner[op.sketch]
    frame = state.frames[op.sketch]
    tip = state.solid(None, body, op_id=op.id, op=op.OP)
    length, start = _pocket_extent(op, tip, frame)
    try:
        tool = occ_sketch.extrude_profile(
            _profile(state, op), g.scale(frame.n, -1.0), length, 0.0, start
        )
        result = g.settle(g.cut(tip, tool), op.id, op.OP)
    except DesignOpFailedError:
        raise
    except Exception:
        raise DesignOpFailedError(op.id, op.OP, "recompute_failed") from None
    if g.volume(result) >= g.volume(tip) - VOLUME_EPS_MM3:  # the pocket must remove material
        raise DesignOpFailedError(op.id, op.OP, "invalid_shape")
    state.record(op.id, body, result)


RUNNERS: dict[type, Callable[[BuildState, Any], None]] = {
    m.Body: run_body,
    m.Sketch: run_sketch,
    m.Pad: run_pad,
    m.Pocket: run_pocket,
}
