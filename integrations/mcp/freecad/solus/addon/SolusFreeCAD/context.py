"""The state of one build: the document being edited and which FreeCAD object each plan op made."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import protocol, state
from ._ops import models
from .selectors import SelectorError


@dataclass
class BuildContext:
    doc: Any
    workspace: str
    plan: models.DesignPlan
    deadline: protocol.Deadline
    #: op id -> the FreeCAD object it produced (a Body, a sketch or the last feature).
    objects: dict[str, Any] = field(default_factory=dict)
    #: body-defining op id -> Body object.
    bodies: dict[str, Any] = field(default_factory=dict)
    #: sketch/feature op id -> id of the body op it belongs to.
    owner: dict[str, str] = field(default_factory=dict)
    sketches: list[dict[str, Any]] = field(default_factory=list)

    def body(self, body_id: str) -> Any:
        return self.bodies[body_id]

    def solid(self, of: str | None, body_id: str) -> Any:
        """The world-frame shape a selector `of` names (the body's tip when `of` is omitted)."""
        shape = state.world_shape(self.objects[of] if of is not None else self.bodies[body_id])
        if shape is None or not shape.Solids:
            raise SelectorError("selector_no_match")
        return shape

    def register_feature(self, op_id: str, body_id: str, obj: Any) -> None:
        self.objects[op_id] = obj
        self.owner[op_id] = body_id
