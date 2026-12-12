"""The approval card of an Onshape design build (docs/api/onshape-design.md section 2).

Plan rows from the shared contract (`render_plan_rows`), then result rows composed here from the
local preview's numbers and fixed-vocabulary warnings, then the two Onshape rows: the preview is
local and the build's API call estimate. Text from the customer's CAD (part names in interference
pairs) is cleaned and bounded; nothing else reaches the card but numbers and templates.

The same rows in `{label, before, after}` form are the complete preview the approval gate binds:
the real run re-renders them and must match exactly (`require_matching_preview`).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from solus_contracts.design.models import MAX_ROWS, DesignPlan
from solus_contracts.design.rows import (
    Row,
    append_rows,
    clean_text,
    format_number,
    render_plan_rows,
)

NAME_LIMIT: Final = 40
MAX_LISTED_PAIRS: Final = 3
LOCAL_ROW: Final = "Previewed locally (OpenCascade); Onshape result checked after the build"
_WARNING_RE: Final = re.compile(r"^([a-z_]{1,40})(?::([A-Za-z0-9_-]{1,64}))?$")
_FIXED_WARNINGS: Final = {
    "interference_present": "Warning: the result has interfering solids",
    "interference_truncated": "Warning: interference was only partly checked (large model)",
}
_LABELS: Final = {"document": "Document", "result": "Check", "warning": "Warning"}


#: SOLUSDEV-332: how a new body sits on the existing part (the add-on's `fit` vocabulary).
_FIT_WARNINGS: Final = {
    "enters_part": "Warning: {} is partly inside an existing part",
    "fit_unchecked": "Warning: how {} fits the parts it sits on could not be checked",
    "fit_partial": "Note: {} sits on a part with more holes than were read",
    "hole_blocked": "Warning: a screw hole of {} meets solid material on the part it sits on",
    "not_fastened": (
        "Warning: {} covers the mounting holes of the part it sits on, with no hole lined up on one"
    ),
    "no_fastener_holes": "Warning: {} uses none of the mounting holes on the face it sits on",
    "not_touching": "Warning: {} does not sit on any existing part",
}
MAX_FIT_ROWS: Final = 2
MAX_FIT_WARNING_ROWS: Final = 4


def _statuses(holes: Any) -> list[Any]:
    return (
        [h.get("status") for h in holes if isinstance(h, Mapping)]
        if isinstance(holes, list)
        else []
    )


def _fit_text(body: Mapping[str, Any], contact: Mapping[str, Any]) -> str:
    ours, theirs = _statuses(contact.get("holes")), _statuses(contact.get("part_holes"))
    text = (
        f"Fit: {_name(body.get('body'))} on {_name(contact.get('part'))}: "
        f"{ours.count('aligned')} of {len(ours)} screw holes line up"
    )
    blocked, covered = ours.count("blocked"), theirs.count("covered")
    if blocked:
        text += f", {blocked} {'meets' if blocked == 1 else 'meet'} solid material"
    if covered:
        text += f", covers {covered} of its holes"
    return text


def _mappings(value: Any) -> list[Mapping[str, Any]]:
    return [item for item in value if isinstance(item, Mapping)] if isinstance(value, list) else []


def _fit_rows(fit: Any) -> list[tuple[str, str]]:
    bodies = _mappings(fit.get("bodies")) if isinstance(fit, Mapping) else []
    rows = [
        ("result", _fit_text(body, contact))
        for body in bodies
        for contact in _mappings(body.get("contacts"))
    ]
    return rows[:MAX_FIT_ROWS]


def _name(value: Any) -> str:
    return clean_text(value if isinstance(value, str) else "?", NAME_LIMIT)


def _number(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return "?"
    return format_number(float(value))


def _pairs_text(interference: Mapping[str, Any]) -> str:
    count = interference.get("count")
    count = count if isinstance(count, int) and not isinstance(count, bool) else 0
    if count == 0:
        return "Interference: none"
    pairs = interference.get("pairs")
    listed = [p for p in pairs if isinstance(p, Mapping)] if isinstance(pairs, list) else []
    shown = [
        f"{clean_text(str(p.get('a', '?')), NAME_LIMIT)} / "
        f"{clean_text(str(p.get('b', '?')), NAME_LIMIT)}, {_number(p.get('volume_mm3'))} mm^3"
        for p in listed[:MAX_LISTED_PAIRS]
    ]
    noun = "pair" if count == 1 else "pairs"
    more = "; ..." if count > len(shown) else ""
    return f"Interference: {count} {noun} ({'; '.join(shown)}{more})"


def _sketch_rows(sketches: Any) -> list[tuple[str, str]]:
    rows = []
    for sketch in sketches if isinstance(sketches, list) else []:
        if not isinstance(sketch, Mapping):
            continue
        label = f"Sketch {clean_text(str(sketch.get('id', '?')), NAME_LIMIT)}"
        state = (
            "fully constrained" if sketch.get("fully_constrained") is True else "solved by Onshape"
        )
        rows.append(("result", f"{label}: {state}"))
    return rows


def _warning_rows(warnings: Sequence[str]) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    fit_rows: list[tuple[str, str]] = []
    for item in warnings:
        match = _WARNING_RE.match(item)
        if match is None:
            continue
        code, subject = match.groups()
        if code in _FIXED_WARNINGS and subject is None:
            rows.append(("warning", _FIXED_WARNINGS[code]))
        elif code == "sketch_underconstrained" and subject:
            rows.append(("warning", f"Warning: sketch {subject} is not fully constrained"))
        elif code == "sketch_not_checked" and subject:
            rows.append(("warning", f"Warning: sketch {subject} constraints not checked locally"))
        elif code in _FIT_WARNINGS and subject:
            fit_rows.append(("warning", _FIT_WARNINGS[code].format(subject)))
    # SOLUSDEV-332 Phase 4 L6: many bodies never push the card past its row cap.
    extra = len(fit_rows) - MAX_FIT_WARNING_ROWS
    if extra > 0:
        fit_rows = [*fit_rows[:MAX_FIT_WARNING_ROWS], ("warning", f"and {extra} more fit warnings")]
    return rows + fit_rows


def result_rows(
    metrics: Mapping[str, Any], warnings: Sequence[str], call_estimate: int
) -> list[tuple[str, str]]:
    """Bounding box, volume, interference, sketches, warnings, then the two Onshape rows."""
    rows: list[tuple[str, str]] = []
    bbox = metrics.get("bbox_mm")
    if isinstance(bbox, Mapping) and isinstance(bbox.get("size"), list):
        rows.append(("result", f"Bounding box {' x '.join(_number(v) for v in bbox['size'])} mm"))
    if metrics.get("volume_mm3") is not None:
        rows.append(("result", f"Volume {_number(metrics['volume_mm3'])} mm^3"))
    interference = metrics.get("interference")
    if isinstance(interference, Mapping):
        rows.append(("result", _pairs_text(interference)))
    rows += _fit_rows(metrics.get("fit"))
    onshape = [
        ("result", LOCAL_ROW),
        ("result", f"Onshape API calls for this build: about {call_estimate}"),
    ]
    return [*rows, *_sketch_rows(metrics.get("sketches")), *_warning_rows(warnings), *onshape]


def card_rows(
    plan: DesignPlan, metrics: Mapping[str, Any], warnings: Sequence[str], call_estimate: int
) -> tuple[Row, ...]:
    """Plan rows plus result rows within the 40-row cap; many sketches collapse to one row."""
    plan_rows = render_plan_rows(plan, document_exists=True)
    extra = result_rows(metrics, warnings, call_estimate)
    if len(plan_rows) + len(extra) > MAX_ROWS:
        sketches = [r for r in extra if r[1].startswith("Sketch ")]
        summary = ("result", f"Sketches: {len(sketches)} total, solved by Onshape")
        extra = [r for r in extra if r not in sketches]
        extra.insert(min(3, len(extra)), summary)
    return append_rows(plan_rows, extra)


def row_dicts(rows: Sequence[Row]) -> list[dict[str, Any]]:
    return [{"n": row.n, "kind": row.kind, "text": row.text} for row in rows]


def preview_rows(rows: Sequence[Row]) -> list[dict[str, Any]]:
    """The rows as the approval gate's complete preview, `{label, before, after}`."""
    out: list[dict[str, Any]] = []
    step = 0
    for row in rows:
        if row.kind == "op":
            continued = row.text.startswith("  ") and step > 0
            step += 0 if continued else 1
            label = f"Step {step} (cont.)" if continued else f"Step {step}"
        else:
            label = _LABELS.get(row.kind, "Note")
        out.append({"label": label, "before": None, "after": row.text})
    return out


__all__ = ["LOCAL_ROW", "card_rows", "preview_rows", "result_rows", "row_dicts"]
