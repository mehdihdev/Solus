"""Plan reference rules (docs/api/freecad-development.md section 3.3): split from `validate` so
the parser stays under the project's file-size cap."""

from __future__ import annotations

from .models import (
    BODY_OPS,
    SOLID_OPS,
    Chamfer,
    EdgeSelector,
    FaceRef,
    FaceSelector,
    Fillet,
    Hole,
    Op,
    Pad,
    Place,
    PlanValidationError,
    Pocket,
    Save,
    Sketch,
)

__all__ = ["ReferenceChecker"]


def _fail(path: str, code: str) -> PlanValidationError:
    return PlanValidationError(path, code)


class ReferenceChecker:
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
