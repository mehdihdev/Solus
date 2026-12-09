"""Compilation of the assembly ops `insert` and `mate` (ADR-047.8, docs/api/onshape-design.md
sections 3.1 and 5).

`insert` posts one instance of the plan body's part. `mate` posts the moving instance's relative
transform (the preview's `MateMove`, exactly as given: no extra reads), then a mate feature whose
two implicit mate connectors are queried by the anchor points the preview resolved. The moving
connector's point is carried by that same transform, because the mate is posted after the move and
Onshape evaluates the query on the instance where it now sits (unverified, risk R1b).
"""

from __future__ import annotations

from collections.abc import Callable, Collection

from solus_contracts.design.models import Insert, Mate, PlanValidationError

from solus_api.connectors.onshape import element_base_path
from solus_api.connectors.onshape_design_features import (
    envelope,
    instance_body,
    mate_feature,
    move_body,
)
from solus_api.connectors.onshape_design_queries import Inference, occurrence_query
from solus_api.connectors.onshape_design_sketch import local_anchor
from solus_api.connectors.onshape_design_steps import DesignTarget, Ids, Step
from solus_api.design.types import Anchor, LocalBuild, MateMove, Transform, Vec3


def assembly_base(target: DesignTarget) -> str:
    """The Assembly's endpoint prefix; a plan with assembly ops needs `assembly_id`."""
    if target.assembly_id is None:
        raise PlanValidationError("$.assembly_id", "missing_field")
    return element_base_path(
        "assemblies", target.document_id, target.workspace_id, target.assembly_id
    )


def insert_step(
    index: int, op: Insert, target: DesignTarget, part_for: Callable[[Ids], str]
) -> Step:
    base = assembly_base(target)

    def build(ids: Ids) -> dict[str, object]:
        return instance_body(target, part_for(ids), ids)

    return Step(
        key=op.id,
        op_id=op.id,
        op="insert",
        kind="instance",
        surface="assembly",
        path=f"{base}/instances",
        build=build,
        body_id=op.body,
    )


def _carried(transform: Transform, point: Vec3) -> Vec3:
    """`point` after a row-major 4x4 rigid transform (millimetres)."""
    x, y, z = point
    return (
        transform[0] * x + transform[1] * y + transform[2] * z + transform[3],
        transform[4] * x + transform[5] * y + transform[6] * z + transform[7],
        transform[8] * x + transform[9] * y + transform[10] * z + transform[11],
    )


def _inference(anchor: Anchor) -> Inference:
    return "CENTER" if anchor.kind == "cylinder" else "CENTROID"


def _move_for(local: LocalBuild, mate_id: str) -> MateMove:
    for move in local.mate_moves:
        if move.mate == mate_id:
            return move
    raise ValueError("the local build has no move for a mate op")


def _require_inserted(inserted: Collection[str], instance: str | None, path: str) -> None:
    if instance is not None and instance not in inserted:
        raise PlanValidationError(path, "bad_value")


def mate_steps(
    index: int, op: Mate, local: LocalBuild, target: DesignTarget, inserted: Collection[str]
) -> list[Step]:
    """The move step and the mate step of one `mate` op."""
    path = f"$.ops[{index}]"
    base = assembly_base(target)
    moving = op.moving.instance
    assert moving is not None  # a moving side always names an instance (contract)
    _require_inserted(inserted, moving, f"{path}.moving.instance")
    _require_inserted(inserted, op.fixed.instance, f"{path}.fixed.instance")
    move = _move_for(local, op.id)
    moving_anchor = local_anchor(local, f"{path}.moving.face")
    fixed_anchor = local_anchor(local, f"{path}.fixed.face")
    moved_point = _carried(move.transform, moving_anchor.point)

    def build_move(ids: Ids) -> dict[str, object]:
        return move_body(ids.instance(moving), move.transform)

    def build_mate(ids: Ids) -> dict[str, object]:
        fixed_path = (ids.instance(op.fixed.instance),) if op.fixed.instance else ()
        connectors = [
            occurrence_query((ids.instance(moving),), _inference(moving_anchor), moved_point),
            occurrence_query(fixed_path, _inference(fixed_anchor), fixed_anchor.point),
        ]
        return envelope(ids, mate_feature(f"{op.kind} mate", op.kind, connectors, op.offset_mm))

    move_step = Step(
        key=f"{op.id}.move",
        op_id=op.id,
        op="mate",
        kind="move",
        surface="assembly",
        path=f"{base}/occurrencetransforms",
        build=build_move,
    )
    mate_step = Step(
        key=op.id,
        op_id=op.id,
        op="mate",
        kind="mate",
        surface="assembly",
        path=f"{base}/features",
        build=build_mate,
    )
    return [move_step, mate_step]
