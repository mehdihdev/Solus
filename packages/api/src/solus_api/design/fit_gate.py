"""A design that cannot be screwed onto the part it sits on never reaches a card (SOLUSDEV-332).

The dry runs (FreeCAD add-on and the local OpenCascade preview) report `enters_part`,
`hole_blocked`, `not_fastened` and `fit_unchecked` (`occ_fit.blocking`); every build route refuses
a plan carrying one, before any card is parked, and tells SOL how to fix it. The FreeCAD add-on
also refuses to commit one. Interference between parts that already exist is not refused.
Warnings come from the companion: only well-formed ones are echoed (Phase 4 L2).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from solus_api.agent.preview_refusal import PreviewRefusal
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.design.occ_fit import blocking

MAX_LISTED: Final = 3
#: Errors reach the model cut at 512 characters; the fix must survive whole.
MESSAGE_MAX: Final = 512
_WELL_FORMED: Final = re.compile(r"[a-z_]{1,24}:[A-Za-z0-9_][A-Za-z0-9_.-]{0,39}")
FIX: Final = (
    "Read metrics.fit in the design.dry_run result: sit the new part flush on the existing part, "
    "never inside it; put each screw hole on a hole of that part (part_holes center_mm, same "
    "spacing) and use the holes it covers; then dry-run again before building."
)


def misfit_message(warnings: Sequence[str]) -> str | None:
    """The refusal for a plan whose dry run says it does not fit, or None when it fits."""
    found = blocking(warnings)
    if not found:
        return None
    shown = [w for w in dict.fromkeys(found) if _WELL_FORMED.fullmatch(w)][:MAX_LISTED]
    listed = ", ".join(shown) + (", ..." if len(found) > len(shown) else "")
    return f"The design does not fit the part it sits on ({listed}). Nothing was shown. {FIX}"


def refuse_misfit(warnings: Sequence[str]) -> None:
    message = misfit_message(warnings)
    if message is not None:
        raise PreviewRefusal(message, code=ToolErrorCode.INVALID_ARGS)
