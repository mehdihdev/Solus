"""SOLUSDEV-332: a design that cannot be screwed onto the part it sits on never reaches a card."""

from __future__ import annotations

import pytest
from solus_api.agent.preview_refusal import PreviewRefusal
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.design import fit_gate


def test_a_fitting_design_passes() -> None:
    # interference between parts that already exist (a screw in its thread) is not a misfit
    fit_gate.refuse_misfit(
        [
            "sketch_underconstrained:s",
            "no_fastener_holes:p",
            "not_touching:p",
            "interference_present",
        ]
    )


@pytest.mark.parametrize(
    "warning", ["hole_blocked:plate", "not_fastened:plate", "enters_part:plate"]
)
def test_a_misfit_is_refused_with_how_to_fix_it(warning: str) -> None:
    with pytest.raises(PreviewRefusal) as raised:
        fit_gate.refuse_misfit([warning, "sketch_underconstrained:s"])
    message = raised.value.safe_message
    assert warning in message and "sketch_underconstrained" not in message
    assert "metrics.fit" in message and "design.dry_run" in message
    assert raised.value.code == ToolErrorCode.INVALID_ARGS


def test_the_listed_warnings_are_bounded() -> None:
    with pytest.raises(PreviewRefusal) as raised:
        fit_gate.refuse_misfit([f"hole_blocked:b{i}" for i in range(50)])
    assert len(raised.value.safe_message) < 700
