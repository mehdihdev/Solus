"""Readers for the assembly ops `insert` and `mate` (ADR-047.8, docs/api/onshape-design.md
section 3.1), split from `validate` so the parser stays under the project's file-size cap.

They read through `validate`'s strict object reader, imported when a reader runs (by then
`validate` is fully loaded), so this module adds no import cycle.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .models import (
    MATE_KINDS,
    MATE_OFFSET_MAX,
    MAX_ID,
    MAX_NAME,
    FaceSelector,
    Insert,
    Mate,
    MateSide,
    Op,
    PlanValidationError,
)

if TYPE_CHECKING:
    from .validate import _Obj

__all__ = ["read_insert", "read_mate"]


def _face_without_of(data: Any, path: str) -> FaceSelector:
    """An assembly-frame selector: an `of` would name a Part Studio solid, so it is refused."""
    from .validate import _face_selector

    if isinstance(data, dict) and data.get("of") is not None:
        raise PlanValidationError(f"{path}.of", "unknown_field")
    return _face_selector(data, path)


def _side(obj: _Obj, key: str, *, part_allowed: bool) -> MateSide:
    from .validate import _ID, _matching, _Obj

    side = _Obj(obj.raw(key), obj.at(key))
    has_instance, has_part = side.has("instance"), side.has("part")
    if has_part and not part_allowed:
        raise PlanValidationError(side.at("part"), "unknown_field")
    side.optional("instance")  # an explicit null is the round-trip form of "absent"
    side.optional("part")
    if has_instance and has_part:
        raise PlanValidationError(side.path, "conflicting_fields")
    if not (has_instance or has_part):
        raise PlanValidationError(side.path, "missing_field")
    instance = part = None
    if has_instance:
        instance = _matching(side.raw("instance"), side.at("instance"), _ID, MAX_ID)
    else:
        part = side.text("part", MAX_NAME)
    face = _face_without_of(side.raw("face"), side.at("face"))
    side.finish()
    return MateSide(instance=instance, part=part, face=face)


def read_insert(obj: _Obj, ident: str) -> Op:
    from .validate import _ID, _matching

    body = _matching(obj.raw("body"), obj.at("body"), _ID, MAX_ID)
    return Insert(id=ident, body=body, label=obj.label())


def read_mate(obj: _Obj, ident: str) -> Op:
    kind = obj.raw("kind")
    if kind not in MATE_KINDS:
        raise PlanValidationError(obj.at("kind"), "bad_value")
    return Mate(
        id=ident,
        kind=kind,
        moving=_side(obj, "moving", part_allowed=False),
        fixed=_side(obj, "fixed", part_allowed=True),
        offset_mm=obj.number_or("offset_mm", -MATE_OFFSET_MAX, MATE_OFFSET_MAX, 0.0),
        label=obj.label(),
    )
