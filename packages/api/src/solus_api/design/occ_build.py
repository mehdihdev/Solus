"""The local OpenCascade preview of a design plan (ADR-047.2, docs/api/onshape-design.md 4).

`build_local` trial-builds a CAD DesignPlan on the synced STEP export of an Onshape Part Studio
(and, for assembly ops, of its Assembly) so SOL gets the bounding box, volume and interference
before any Onshape API call, and the compiler gets where every selector resolved (`anchors`), the
frame every sketch and hole was drawn in (`frames`) and how every mate moves its instance.

Pure: plan and STEP text in, an immutable `LocalBuild` out; no network, no database, no logging of
geometry or names. An export that cannot be read raises `occ_step.StepError` (the caller reports
`export_unavailable`); a failing op raises `DesignOpFailedError` (`op_failed`, nothing committed).
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Any

from solus_contracts.design import models as m

from solus_api.design import occ_dress, occ_fitting, occ_mate, occ_metrics, occ_ops, occ_step
from solus_api.design.occ_state import BuildState
from solus_api.design.types import DesignOpFailedError, LocalBuild

REASON_UNSUPPORTED_OP = "unsupported_op"
WARNING_INTERFERENCE = "interference_present"

_RUNNERS = {**occ_ops.RUNNERS, **occ_dress.RUNNERS, **occ_mate.RUNNERS}


def _named(step_text: str | None) -> list[tuple[str, Any]]:
    if not step_text:
        return []
    return [(part.name, part.shape) for part in occ_step.read_parts(step_text)]


def _run(state: BuildState, op: m.Op) -> None:
    runner = _RUNNERS.get(type(op))
    if runner is None:  # import_step, place and save are never passed for Onshape
        raise DesignOpFailedError(op.id, op.OP, REASON_UNSUPPORTED_OP)
    try:
        runner(state, op)
    except DesignOpFailedError:
        raise
    except Exception:  # OCCT raises bare Standard_Failure subclasses; never leak their text
        raise DesignOpFailedError(op.id, op.OP, "recompute_failed") from None


def build_local(
    plan: m.DesignPlan, part_studio_step: str, assembly_step: str | None = None
) -> LocalBuild:
    """Trial-build `plan` on the Part Studio export (and the Assembly export for assembly ops)."""
    state = BuildState.create(plan, _named(part_studio_step), _named(assembly_step))
    for op in plan.ops:
        _run(state, op)
    fit = occ_fitting.report(state)
    result = {**occ_metrics.metrics(state), "fit": fit}
    warnings = [*state.warnings]
    if result["interference"]["count"] > 0:
        warnings.append(WARNING_INTERFERENCE)
    warnings += fit["warnings"]
    return LocalBuild(
        metrics=MappingProxyType(result),
        warnings=tuple(warnings),
        anchors=MappingProxyType(dict(state.anchors)),
        frames=MappingProxyType(dict(state.frames)),
        mate_moves=tuple(state.moves),
    )
