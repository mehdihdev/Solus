"""Which plan ops each CAD design tool supports (ADR-047.7/8, docs/api/onshape-design.md
section 3). A plan with any other op is `invalid_plan` `unsupported_op` at `ops[i].op`, checked
before anything else runs, so no tool ever half-builds a plan it cannot finish."""

from __future__ import annotations

from types import MappingProxyType
from typing import Final

from .models import ASSEMBLY_OP_NAMES, OP_NAMES, DesignPlan, PlanValidationError

__all__ = ["SUPPORTED_OPS", "check_supported"]

_PART_OPS: Final = frozenset(OP_NAMES) - frozenset(ASSEMBLY_OP_NAMES)

SUPPORTED_OPS: Final = MappingProxyType(
    {
        "freecad": _PART_OPS,
        # Onshape saves every change; STEP import and `place` have no one-call equivalent
        # (a sketch on a face places geometry; assemblies use `mate`).
        "onshape": frozenset(OP_NAMES) - {"import_step", "place", "save"},
    }
)


def check_supported(plan: DesignPlan, tool: str) -> None:
    """Raise `unsupported_op` at the first op `tool` cannot build (an unknown tool builds none)."""
    supported = SUPPORTED_OPS.get(tool, frozenset())
    for index, op in enumerate(plan.ops):
        if op.OP not in supported:
            raise PlanValidationError(f"$.ops[{index}].op", "unsupported_op")
