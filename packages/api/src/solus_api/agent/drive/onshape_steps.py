"""The steps SOL's drive loop follows to build a checked plan in Onshape's UI (SOLUSDEV-332).

A plan is dry-run against local STEP files (`design.dry_run`, cad freecad). To build onto an
existing part, it sketches on a plane lying on that part's face *in the STEP file's frame*. In
Onshape the part sits where the model places it, so a sketch in a plan with reference imports is
told as "sketch on that part's face" with the profile relative to its rectangle, never the local
plane or coordinates. A sketch and the extrude that consumes it are one step (one look at the
screen for the whole feature); a body is no step of its own (Onshape makes the part at the
extrude, which names it); an optional library material is one last step.

Every name here is model-written plan text: cleaned to one bounded line with no angle brackets
before it reaches the loop's `<step>` fence (executor `_unfenced` is the second guard).
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import replace
from pathlib import PurePosixPath
from typing import Final

from solus_contracts.design.models import (
    Body,
    Circle,
    DesignPlan,
    ImportStep,
    Op,
    Pad,
    PlaneRef,
    Pocket,
    Rect,
    Sketch,
)
from solus_contracts.design.rows import clean_text, format_number, render_plan_rows

#: Onshape Material Library search terms SOL may assign (typed into the library's search box).
#: A fixed list, so the only text a material step types is Solus-written.
MATERIALS: Final = (
    "PLA",
    "ABS",
    "PETG",
    "Nylon",
    "TPU",
    "Polycarbonate",
    "Acrylic",
    "Aluminum",
    "Steel",
    "Stainless Steel",
    "Brass",
    "Copper",
    "Titanium",
)
#: One plan step's text for the loop.
STEP_MAX: Final = 2000
_NAME_MAX: Final = 64
#: Budget units: a sketch+extrude is drawn, dimensioned, extruded and named; a material is a
#: menu, a search and a pick. Other ops count one each (executor `Budget.for_plan`).
_SKETCH_UNITS: Final = 2
#: Live 2026-12-10: drawing and dimensioning one shape took about two units of actions.
_SHAPE_UNITS: Final = 2
_MATERIAL_UNITS: Final = 2
#: Live 2026-12-11: the first step filters, right-clicks, hides the other instances, clears the
#: filter, searches, picks, sets the origin and checks; the last inserts, checks, right-clicks
#: and shows all instances: about 14 actions.
_CONTEXT_UNITS: Final = 4


def _name(text: str) -> str:
    return clean_text(text, _NAME_MAX).replace("<", "‹").replace(">", "›")


def step_name(text: str) -> str:
    """A name exactly as a step reads it out (for checks that must see the same string)."""
    return _name(text)


def anchor_names(plan: DesignPlan) -> tuple[str, ...]:
    """The existing parts a plan is built onto: its reference STEP imports, by file stem.

    SOL's own op name is only a label; an imported assembly names each part after the file it
    came from (``Wrist_Roll_Follower_SO101.step`` -> ``Wrist_Roll_Follower_SO101 v10:1``)."""
    return tuple(
        _name(PurePosixPath(op.path.replace("\\", "/")).stem or op.name)
        for op in plan.ops
        if isinstance(op, ImportStep)
    )


def _n(value: float) -> str:
    return format_number(value)


def _relative_profile(sketch: Sketch) -> str | None:
    """The profile relative to its first rectangle's centre, or None without a rectangle."""
    rect = next((g for g in sketch.geometry if isinstance(g, Rect)), None)
    if rect is None:
        return None
    cx, cy = rect.origin[0] + rect.width / 2, rect.origin[1] + rect.height / 2
    holes = [g for g in sketch.geometry if g is not rect]
    circles = [g for g in holes if isinstance(g, Circle)]
    if len(circles) != len(holes):
        return None  # geometry this phrasing does not cover keeps the exact values
    parts = [f"a {_n(rect.width)} x {_n(rect.height)} mm rectangle (centre-point rectangle)"]
    parts += [
        f"a {_n(c.radius * 2)} mm hole at ({_n(c.center[0] - cx)}, {_n(c.center[1] - cy)})"
        for c in circles
    ]
    if circles:
        parts[-1] += (
            f" mm from the rectangle's centre (first number along the {_n(rect.width)} mm side)"
        )
    if len(circles) == 2:
        (ax, ay), (bx, by) = circles[0].center, circles[1].center
        parts.append(f"so the two holes are {_n(math.hypot(bx - ax, by - ay))} mm apart")
    return "; ".join(parts) + _recipe(rect.width)


#: Live 2026-12-10: a drive spent its budget re-trying a dimension Onshape refused.
#: Live 2026-12-10 (again): the document showed inches, and placing each hole by dimension
#: used the rest of the budget.
def _recipe(width_mm: float) -> str:
    inches = format_number(round(width_mm / 25.4, 3))
    return (
        f". Type every value with its unit ({_n(width_mm)} mm, not {_n(width_mm)}): the "
        f"document may show inches, so {_n(width_mm)} mm reads {inches} in, which is right. "
        "Dimension each shape as you draw it: right after the rectangle's second click, "
        "type its first side and press Enter, then its second side and press Enter; right after "
        "each circle, type its diameter and press Enter. Use the Dimension tool only once, for "
        "the distance between the holes; place the rest by eye. If Onshape "
        "refuses a dimension, skip it and go on"
    )


def _exact(plan: DesignPlan, ops: Sequence[Op]) -> str:
    alone = replace(plan, ops=tuple(ops))
    text = " ".join(row.text for row in render_plan_rows(alone) if row.kind != "document")
    values = json.dumps([op_dict for op_dict in alone.to_dict()["ops"]], separators=(",", ":"))
    return f"{text}. Exact values: {values}"


def _in_context(anchor: str) -> str:
    """Live 2026-12-11: in an assembly a part sits where the assembly puts it, and only a Part
    Studio in its context shows it there; the import's own parts studio does not. Amid every
    other transparent instance the part could not be told apart, so the rest are hidden first."""
    return (
        "The open tab is the assembly; build in a new Part Studio in its context, never in "
        "another existing tab. In the Instances list's filter box type "
        f'"{anchor}", right-click the matching instance and pick Hide other instances, so only '
        "it shows, then clear the filter. Click Search tools at the top right, type context, "
        "pick Create Part Studio in context, click Origin at the top of the Instances list, then "
        "click the green check. A new Part Studio tab opens with only that part shown as "
        "transparent context"
    )


_INSERT: Final = (
    "Put the new part into the assembly: click Insert and go to assembly in the bar above the "
    "model, check that the new part is the one selected in the dialog, then click the green "
    "check. The assembly opens with the new part in place; do not move it. Last, right-click "
    "any instance in the Instances list and pick Show all instances, so the whole model shows "
    "again"
)


def _onto_part(sketch: Sketch, pad: Pad, anchor: str, *, in_assembly: bool) -> str | None:
    profile = _relative_profile(sketch)
    if profile is None:
        return None
    find = (
        f'In this Part Studio in context, "{anchor}" is the only part shown, transparent. '
        "Click its flat face that the "
        if in_assembly
        else "Find the existing part the goal names: in the Parts list its name starts with "
        f'"{anchor}" (selecting it there highlights it on the model). Click its flat face that the '
    )
    return (
        find
        + "goal names, on the model (not the Top, Front or Right plane), and start a sketch on it; "
        "if no face matches exactly, use the largest flat face on that side (the new part may "
        "overhang it, so do not stop because it is smaller). "
        "Draw, centred on that "
        f"face: {profile}. Finish the sketch. Then extrude the region inside the rectangle (not "
        f'the holes) {_n(pad.length_mm)} mm as a NEW part, away from "{anchor}" so the new part '
        "sits on that face: click Extrude, choose New (not Add), keep only the sketch region in "
        "the selection box and remove every other entry with its x, type the depth with its "
        "unit, flip the direction arrow if the preview goes into the part, then click the "
        "green check"
    )


def _feature(
    plan: DesignPlan,
    sketch: Sketch,
    consumer: Pad | Pocket,
    anchors: Sequence[str],
    names: dict[str, str],
    *,
    in_assembly: bool,
) -> tuple[str, str | None]:
    """The step, and the new part's name when the rename is left for the end. Only a plan
    with exactly one reference part says which part to build on; with more, the sketch's
    part is not known here, so the step gives exact values instead."""
    if len(anchors) == 1 and isinstance(sketch.support, PlaneRef) and isinstance(consumer, Pad):
        told = _onto_part(sketch, consumer, anchors[0], in_assembly=in_assembly)
        if told is not None:
            # Live 2026-12-10: the budget ran out after the sketch; the name is the step to lose.
            return told, names.get(sketch.body)
    text = _exact(plan, (sketch, consumer))
    if isinstance(consumer, Pad) and sketch.body in names:
        text += f'. Name the new part "{names[sketch.body]}"'
    return text, None


def plan_names(plan: DesignPlan) -> tuple[str, ...]:
    """Every name or label a plan's steps can read out: its reference parts, and each op's."""
    labels = (
        text
        for op in plan.ops
        for text in (getattr(op, "name", None), getattr(op, "label", None))
        if isinstance(text, str)
    )
    return (*anchor_names(plan), *labels)


def _new_parts(plan: DesignPlan) -> dict[str, str]:
    return {
        op.id: _name(op.label or op.name)
        for op in plan.ops
        if isinstance(op, Body) and not op.existing
    }


def plan_steps(
    plan: DesignPlan,
    *,
    anchors: Sequence[str] = (),
    material: str | None = None,
    in_assembly: bool = False,
) -> list[str]:
    """The loop's steps for a plan of build ops (`build_ops`), built onto `anchors`; with
    `in_assembly`, in a new Part Studio in the open assembly's context, inserted back last."""
    if in_assembly and len(anchors) != 1:
        raise ValueError("an assembly build is onto one existing part; name exactly one")
    names = _new_parts(plan)
    steps: list[str] = [_in_context(anchors[0])] if in_assembly else []
    renames: list[str] = []
    ops = list(plan.ops)
    index = 0
    while index < len(ops):
        op = ops[index]
        following = ops[index + 1] if index + 1 < len(ops) else None
        if isinstance(op, Body):
            index += 1
            continue
        if (
            isinstance(op, Sketch)
            and isinstance(following, (Pad, Pocket))
            and (following.sketch == op.id)
        ):
            text, later = _feature(plan, op, following, anchors, names, in_assembly=in_assembly)
            steps.append(text)
            renames += [later] if later else []
            index += 2
            continue
        steps.append(_exact(plan, (op,)))
        index += 1
    if material is not None:
        if not names:
            raise ValueError(
                "a material is assigned to a part the plan builds; this one builds none"
            )
        named = [f'"{n}"' for n in names.values() if n not in renames]
        parts = ", ".join(named) or "the new part (the one this step built)"
        steps.append(
            f'Assign the material "{material}" to {parts}: right-click the part in the Parts '
            f'list, choose Assign material, search the Onshape Material Library for "{material}", '
            "pick the matching material and confirm with the check mark"
        )
    steps += [
        f'Rename the new part to "{name}": in the Parts list, right-click the part this step '
        "built, choose Rename, type the name and press Enter"
        for name in renames
    ]
    steps += [_INSERT] if in_assembly else []
    if any(len(step) > STEP_MAX for step in steps):
        # A cut step would drop its exact values or its last instruction: refuse instead.
        raise ValueError("a step of this plan is too long for one browser step; split the plan")
    return steps


def step_units(plan: DesignPlan, *, material: str | None = None, in_assembly: bool = False) -> int:
    """How much work a plan is, for its drive budget (executor `Budget.for_plan`)."""
    units = 0
    for op in plan.ops:
        if isinstance(op, Body):
            continue
        units += (
            _SKETCH_UNITS + _SHAPE_UNITS * len(op.geometry)
            if isinstance(op, Sketch)
            else (0 if isinstance(op, (Pad, Pocket)) else 1)
        )
    return (
        units
        + (_MATERIAL_UNITS if material is not None else 0)
        + (_CONTEXT_UNITS if in_assembly else 0)
    )
