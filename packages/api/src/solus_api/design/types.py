"""The interface between the local OpenCascade preview and the Onshape compiler (ADR-047.2/5,
docs/api/onshape-design.md sections 4 and 5).

`build_local` (in `solus_api.design.occ`) turns a validated plan plus the stored STEP exports into
a `LocalBuild`. The compiler (`solus_api.connectors.onshape_design`) reads only this: where every
selector resolved (`anchors`), the frame every sketch and hole was drawn in (`frames`), and how
every mate moves its instance (`mate_moves`). Everything is millimetres in the Part Studio frame
(the assembly frame for mate selectors), immutable, and free of OCC objects, so it can be
compared, logged by shape and serialised.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Final, Literal

Vec3 = tuple[float, float, float]
#: Row-major 4x4 homogeneous transform in millimetres (16 numbers).
Transform = tuple[float, ...]

#: The JSON path of a selector inside the plan, exactly as validation errors name it:
#: `$.ops[3].support.face`, `$.ops[5].face`, `$.ops[6].edges[1]`, `$.ops[8].moving.face`.
SelectorPath = str

IDENTITY: Final[Transform] = (1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0)


@dataclass(frozen=True, kw_only=True)
class Anchor:
    """Where one selector resolved. `point` lies on the selected entity and on no other face or
    edge of its body (an interior face point, or an edge midpoint), so a `qContainsPoint` query
    picks exactly it. `body` is the plan body id (or `part:<name>` for an existing assembly part)
    the entity belongs to."""

    kind: Literal["plane", "cylinder", "edge"]
    point: Vec3
    body: str
    #: outward normal of a planar face; None otherwise
    normal: Vec3 | None = None
    #: cylinder axis or edge tangent (unit); None for a plane
    axis: Vec3 | None = None
    #: cylinder radius; None otherwise
    radius_mm: float | None = None


@dataclass(frozen=True, kw_only=True)
class Frame:
    """A sketch frame: plan sketch coordinates (x, y) map to `origin + x*u + y*v`; `n` = u x v."""

    origin: Vec3
    u: Vec3
    v: Vec3
    n: Vec3


@dataclass(frozen=True, kw_only=True)
class MateMove:
    """The rigid move the preview applied to a `mate`'s moving instance (from its current pose to
    the mated pose), in the assembly frame."""

    mate: str
    instance: str
    transform: Transform


@dataclass(frozen=True, kw_only=True)
class LocalBuild:
    """The preview result. `metrics` has the FreeCAD dry-run shape (`bbox_mm`, `volume_mm3`,
    `bodies`, `sketches` with `dof: None`, `interference`); `warnings` the fixed vocabulary."""

    metrics: Mapping[str, Any]
    warnings: tuple[str, ...] = ()
    anchors: Mapping[SelectorPath, Anchor] = field(default_factory=lambda: MappingProxyType({}))
    #: sketch op id and hole op id -> the frame it was drawn in
    frames: Mapping[str, Frame] = field(default_factory=lambda: MappingProxyType({}))
    mate_moves: tuple[MateMove, ...] = ()


class DesignOpFailedError(Exception):
    """A plan op failed in the local build: `op_failed` with this op id and fixed reason (the
    FreeCAD reason vocabulary plus `sketch_inconsistent`). `path` optionally names the failing
    position or constraint (`$.ops[4].positions[1]`). Never carries geometry or names."""

    def __init__(self, op_id: str, op: str, reason: str, path: str | None = None) -> None:
        super().__init__(f"op_failed: {reason} at {op_id}")
        self.op_id = op_id
        self.op = op
        self.reason = reason
        self.path = path

    def __reduce__(self) -> tuple[Any, ...]:
        """Survive the local preview's worker-process boundary (design/occ_process.py)."""
        return (type(self), (self.op_id, self.op, self.reason, self.path))

    def to_details(self) -> dict[str, Any]:
        details: dict[str, Any] = {"op_id": self.op_id, "op": self.op, "reason": self.reason}
        if self.path is not None:
            details["path"] = self.path
        details["committed"] = False
        return details
