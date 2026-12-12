"""Result rows for the approval card, rendered by the fork from numbers only.

The add-on returns metrics and fixed-vocabulary warnings; the text the human reads is composed
here from templates (docs/api/freecad-development.md s6), so add-on or design text never reaches
the card unescaped.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any, Final

from solus_contracts.design.models import MAX_ROWS
from solus_contracts.design.rows import Row, append_rows, clean_text, format_number

from .errors import FreeCADToolError

NAME_LIMIT: Final = 40
MAX_LISTED_PAIRS: Final = 3
_WARNING: Final = re.compile(r"^([a-z_]{1,40})(?::([a-z][a-z0-9_]{0,31}))?$")
_FIXED_WARNINGS: Final = {
    "interference_present": "Warning: the result has interfering solids",
    "overwrites_existing_file": "Warning: overwrites an existing file",
}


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


def _bad() -> FreeCADToolError:
    return FreeCADToolError("op_failed", {"reason": "bad_reply"})


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise _bad()
    return float(value)


def _name(value: Any) -> str:
    return clean_text(value if isinstance(value, str) else "?", NAME_LIMIT)


def _pairs_text(interference: Mapping[str, Any]) -> str:
    count = interference.get("count")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise _bad()
    if count == 0:
        return "Interference: none"
    pairs = interference.get("pairs")
    listed = [p for p in pairs if isinstance(p, Mapping)] if isinstance(pairs, list) else []
    shown = [
        f"{_name(p.get('a'))} / {_name(p.get('b'))}, "
        f"{format_number(_number(p.get('volume_mm3')))} mm^3"
        for p in listed[:MAX_LISTED_PAIRS]
    ]
    noun = "pair" if count == 1 else "pairs"
    more = "; ..." if count > len(shown) else ""
    return f"Interference: {count} {noun} ({'; '.join(shown)}{more})"


def _sketch_rows(sketches: Any) -> list[tuple[str, str]]:
    if not isinstance(sketches, list):
        return []
    rows: list[tuple[str, str]] = []
    for sketch in sketches:
        if not isinstance(sketch, Mapping):
            raise _bad()
        label = f"Sketch {_name(sketch.get('id'))}"
        if sketch.get("fully_constrained") is True:
            rows.append(("result", f"{label}: fully constrained"))
        else:
            dof = sketch.get("dof")
            left = f"{dof} degrees of freedom left" if isinstance(dof, int) else "not constrained"
            rows.append(("result", f"{label}: {left}"))
    return rows


def _warning_rows(warnings: Any) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    fit_rows: list[tuple[str, str]] = []
    for item in warnings if isinstance(warnings, list) else []:
        match = _WARNING.match(item) if isinstance(item, str) else None
        if match is None:
            continue
        code, subject = match.groups()
        if code in _FIXED_WARNINGS and subject is None:
            rows.append(("warning", _FIXED_WARNINGS[code]))
        elif code == "sketch_underconstrained" and subject:
            rows.append(("warning", f"Warning: sketch {subject} is not fully constrained"))
        elif code in _FIT_WARNINGS and subject:
            fit_rows.append(("warning", _FIT_WARNINGS[code].format(subject)))
    # SOLUSDEV-332 Phase 4 L6: many bodies never push the card past its row cap.
    extra = len(fit_rows) - MAX_FIT_WARNING_ROWS
    if extra > 0:
        fit_rows = [*fit_rows[:MAX_FIT_WARNING_ROWS], ("warning", f"and {extra} more fit warnings")]
    return rows + fit_rows


def result_rows(metrics: Any, warnings: Any) -> list[tuple[str, str]]:
    """Bounding box, volume, interference, sketches, then warnings."""
    if not isinstance(metrics, Mapping):
        raise _bad()
    rows: list[tuple[str, str]] = []
    bbox = metrics.get("bbox_mm")
    if isinstance(bbox, Mapping) and isinstance(bbox.get("size"), list):
        sizes = [format_number(_number(v)) for v in bbox["size"]]
        rows.append(("result", f"Bounding box {' x '.join(sizes)} mm"))
    if metrics.get("volume_mm3") is not None:
        rows.append(("result", f"Volume {format_number(_number(metrics['volume_mm3']))} mm^3"))
    interference = metrics.get("interference")
    if isinstance(interference, Mapping):
        rows.append(("result", _pairs_text(interference)))
    rows += _fit_rows(metrics.get("fit"))
    return [*rows, *_sketch_rows(metrics.get("sketches")), *_warning_rows(warnings)]


def card_rows(plan_rows: tuple[Row, ...], metrics: Any, warnings: Any) -> tuple[Row, ...]:
    """Plan rows plus result rows within the 40-row cap; many sketches collapse to one summary
    row rather than being cut (a plan too big to review in full does not run)."""
    extra = result_rows(metrics, warnings)
    if len(plan_rows) + len(extra) > MAX_ROWS:
        sketches = [r for r in extra if r[1].startswith("Sketch ")]
        loose = sum("fully constrained" not in text for _kind, text in sketches)
        summary = ("result", f"Sketches: {len(sketches)} total, {loose} not fully constrained")
        extra = [r for r in extra if r not in sketches]
        extra.insert(min(3, len(extra)), summary)
    return append_rows(plan_rows, extra)


def row_dicts(rows: tuple[Row, ...]) -> list[dict[str, Any]]:
    return [{"n": row.n, "kind": row.kind, "text": row.text} for row in rows]


_FIXED_LABELS: Final = {
    "document": "Document",
    "save": "Save",
    "result": "Check",
    "warning": "Warning",
}


def preview_rows(rows: tuple[Row, ...]) -> list[dict[str, Any]]:
    """The same rows in the bridge's complete-preview contract, {label, before, after}: what the
    API's approval gate reads (the KiCad and machine forks speak it too). An op row that wraps
    onto the next lines (they start with two spaces) keeps its step label."""
    out: list[dict[str, Any]] = []
    step = 0
    for row in rows:
        if row.kind == "op":
            continued = row.text.startswith("  ") and step > 0
            step += 0 if continued else 1
            label = f"Step {step} (cont.)" if continued else f"Step {step}"
        else:
            label = _FIXED_LABELS.get(row.kind, "Note")
        out.append({"label": label, "before": None, "after": row.text})
    return out
