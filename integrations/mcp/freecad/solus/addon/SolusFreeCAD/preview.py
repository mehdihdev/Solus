"""Result metrics and the result rows of the approval card (API doc sections 2 and 6)."""

from __future__ import annotations

from typing import Any

from . import fc, fitting, state
from ._ops import models, rows
from .context import BuildContext

#: Result and warning rows share `RESULT_ROW_RESERVE` lines after the plan rows.


def metrics(ctx: BuildContext, *, fit: dict[str, Any] | None = None) -> dict[str, Any]:
    """bbox, volume, per-body figures, sketch DOF, interference and fit of the document as built
    (`fit`: a report already made for this build, reused)."""
    solids = state.solid_objects(ctx.doc)
    zero = [0.0, 0.0, 0.0]
    box = {"min": zero, "max": zero, "size": zero}
    if solids:
        merged = fc.App.BoundBox(solids[0][1].BoundBox)
        for _obj, shape in solids[1:]:
            merged.add(shape.BoundBox)
        lo, hi = [merged.XMin, merged.YMin, merged.ZMin], [merged.XMax, merged.YMax, merged.ZMax]
        box = {"min": lo, "max": hi, "size": [b - a for a, b in zip(lo, hi, strict=True)]}
    bodies = []
    for op_id, body in ctx.bodies.items():
        shape = state.shape_of(body)
        bodies.append(
            {
                "id": op_id,
                "name": body.Name,
                "volume_mm3": float(shape.Volume) if shape is not None else 0.0,
                "bbox_mm": state.bbox_min_max(shape)
                if shape is not None
                else {"min": zero, "max": zero},
            }
        )
    return {
        "bbox_mm": box,
        "volume_mm3": float(sum(shape.Volume for _obj, shape in solids)),
        "bodies": bodies,
        "sketches": list(ctx.sketches),
        "interference": state.interference(ctx.doc),
        "fit": fit if fit is not None else fitting.report(ctx),
    }


def warnings(result: dict[str, Any], *, overwrites_existing_file: bool) -> list[str]:
    found = [f"sketch_underconstrained:{s['id']}" for s in result["sketches"] if s["dof"] > 0]
    if result["interference"]["count"] > 0:
        found.append("interference_present")
    found += result["fit"]["warnings"]
    if overwrites_existing_file:
        found.append("overwrites_existing_file")
    return found


def _interference_text(interference: dict[str, Any]) -> str:
    count = interference["count"]
    if count == 0:
        return "Interference: none"
    listed = "; ".join(
        f"{p['a']} / {p['b']}, {rows.format_number(p['volume_mm3'])} mm^3"
        for p in interference["pairs"][:2]
    )
    noun = "pair" if count == 1 else "pairs"
    return f"Interference: {count} {noun} ({listed})"


def _fit_text(fit_report: dict[str, Any]) -> str | None:
    """One line on how the new bodies sit on the existing parts (SOLUSDEV-332)."""
    lines = []
    for body in fit_report["bodies"]:
        for contact in body["contacts"][:2]:
            ours = [h["status"] for h in contact["holes"]]
            theirs = [h["status"] for h in contact["part_holes"]]
            lines.append(
                f"{body['body']} on {contact['part']}: {ours.count('aligned')} of {len(ours)} "
                f"holes line up, {ours.count('blocked')} meet solid material, "
                f"{theirs.count('covered')} of its holes covered"
            )
        if not body["contacts"] and body["warnings"]:
            lines.append(f"{body['body']} touches no existing part")
    return ("Fit: " + "; ".join(lines[:2])) if lines else None


def _sketch_rows(sketches: list[dict[str, Any]], budget: int) -> list[tuple[str, str]]:
    lines = [
        (
            "result",
            f"Sketch {s['id']}: fully constrained"
            if s["dof"] == 0
            else f"Sketch {s['id']}: {s['dof']} degrees of freedom left",
        )
        for s in sorted(sketches, key=lambda s: s["dof"] == 0)
    ]
    if len(lines) <= budget:
        return lines
    kept = max(budget - 1, 0)
    return [*lines[:kept], ("result", f"and {len(lines) - kept} more sketches")][:budget]


def result_rows(result: dict[str, Any], *, overwrites_existing_file: bool) -> list[tuple[str, str]]:
    """At most `RESULT_ROW_RESERVE` rows: bbox, volume, interference, sketches, then warnings."""
    size = result["bbox_mm"]["size"]
    extra = [
        ("result", "Bounding box " + " x ".join(rows.format_number(v) for v in size) + " mm"),
        ("result", f"Volume {rows.format_number(result['volume_mm3'])} mm^3"),
        ("result", _interference_text(result["interference"])),
    ]
    fit_line = _fit_text(result["fit"]) if "fit" in result else None
    if fit_line is not None:
        extra.append(("result", fit_line))
    warn = (
        [("warning", "Warning: this save overwrites the document's own file")]
        if overwrites_existing_file
        else []
    )
    budget = models.RESULT_ROW_RESERVE - len(extra) - len(warn)
    return [*extra, *_sketch_rows(result["sketches"], budget), *warn]
