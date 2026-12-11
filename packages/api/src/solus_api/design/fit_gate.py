"""A design that cannot be screwed onto the part it sits on never reaches a card (SOLUSDEV-332).

The dry runs (FreeCAD add-on and the local OpenCascade preview) report `hole_blocked`,
`not_fastened` and `interference_present`; every build route refuses a plan carrying one, before
any card is parked, and tells SOL how to fix it. The FreeCAD add-on also refuses to commit one.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from solus_api.agent.preview_refusal import PreviewRefusal
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.design.occ_fit import blocking

MAX_LISTED: Final = 6
FIX: Final = (
    "Read metrics.fit in the design.dry_run result: sit the new part flush on the existing part "
    "without entering it, put each of its screw holes on a hole of the existing part "
    "(part_holes center_mm, and keep the same spacing), use the part's covered holes rather than "
    "covering them, then dry-run again before building."
)


def misfit_message(warnings: Sequence[str]) -> str | None:
    """The refusal for a plan whose dry run says it does not fit, or None when it fits."""
    found = blocking(warnings)
    if not found:
        return None
    listed = ", ".join(found[:MAX_LISTED]) + (", ..." if len(found) > MAX_LISTED else "")
    return f"The design does not fit the part it sits on ({listed}); nothing was shown. {FIX}"


def refuse_misfit(warnings: Sequence[str]) -> None:
    message = misfit_message(warnings)
    if message is not None:
        raise PreviewRefusal(message, code=ToolErrorCode.INVALID_ARGS)
