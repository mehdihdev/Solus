"""`place_footprints`: move, rotate and flip named footprints; nothing else about them changes."""

import math
from typing import Any

from solus.development.board_common import original_board
from solus.development.board_courtyard import first_overlap
from solus.development.board_inputs import (
    batch,
    board_reference,
    coordinate,
    exact_keys,
    quarter_turn,
    shown_reference,
)
from solus.development.board_model import FootprintView, footprints, outline_bounds
from solus.development.board_router import pad_shape
from solus.development.board_structural import replace_board_nodes
from solus.development.common import finish, format_number
from solus.development.footprint_transform import place_footprint
from solus.development.models import DevelopmentError
from solus.development.plan import MutationPlan

_KEYS = {"reference", "x_mm", "y_mm", "rotation_deg", "side"}


def _pose(x: float, y: float, rotation: float, side: str) -> str:
    return f"({format_number(x)}, {format_number(y)}) {format_number(rotation)} deg {side}"


def _kept(view: FootprintView) -> tuple[Any, ...]:
    pads = sorted((p.number, p.net or "", p.identity or "") for p in view.pads)
    return (view.reference, view.identity, view.library_id, view.value, pads)


def _past_the_edge(board: bytes, placed: list[FootprintView]) -> list[dict[str, Any]]:
    """A row for each part with a pad over the outline: said, not refused, since an edge
    connector is meant to be there."""
    bounds = outline_bounds(board)
    if bounds is None:
        return []
    rows = []
    for view in placed:
        over = [
            pad.number
            for pad in view.pads
            for left, top, right, bottom in [pad_shape(pad).box(0.0)]
            if left < bounds[0] or top < bounds[1] or right > bounds[2] or bottom > bounds[3]
        ]
        if over:
            after = f"{len(over)} of its pads reach past the board outline"
            rows.append({"label": f"Edge {view.reference}", "before": None, "after": after})
    return rows


def place_footprints(
    board_path: str,
    expected_fingerprint: str,
    placements: list[dict[str, Any]],
    dry_run: bool = False,
) -> dict[str, Any]:
    path, original = original_board(board_path, expected_fingerprint)
    items = batch(placements)
    views = footprints(original)
    replacements: dict[str, bytes] = {}
    normalized: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    for item in items:
        spec = exact_keys(item, _KEYS)
        reference = board_reference(spec["reference"])
        if any(entry["reference"] == reference for entry in normalized):
            raise DevelopmentError("ambiguous_target")
        view = views.get(reference)
        if view is None:
            raise DevelopmentError("reference_not_found")
        x, y = coordinate(spec["x_mm"]), coordinate(spec["y_mm"])
        rotation, side = quarter_turn(spec["rotation_deg"]), spec["side"]
        if (x, y, rotation, side) != (view.x_mm, view.y_mm, view.rotation_deg, view.side):
            replacements[view.identity] = place_footprint(
                original[view.start : view.end], x, y, rotation, side
            )
        normalized.append(
            {"reference": reference, "x_mm": x, "y_mm": y, "rotation_deg": rotation, "side": side}
        )
        rows.append(
            {
                "label": f"Place {reference}",
                "before": _pose(view.x_mm, view.y_mm, view.rotation_deg, view.side),
                "after": _pose(x, y, rotation, side),
            }
        )
    proposed = replace_board_nodes(original, replacements) if replacements else original
    after = footprints(proposed)
    if any(_kept(views[e["reference"]]) != _kept(after[e["reference"]]) for e in normalized):
        raise DevelopmentError("guard_failed")
    clash = first_overlap(proposed, replacements)
    if clash is not None:
        apart = math.ceil(clash.by_mm * 100) / 100
        raise DevelopmentError(
            "courtyards_overlap",
            f"{shown_reference(clash.first)} and {shown_reference(clash.second)}, "
            f"by {format_number(apart)} mm",
        )
    rows += _past_the_edge(proposed, [after[entry["reference"]] for entry in normalized])
    operation = {"operation": "place_footprints", "placements": normalized}
    return finish(MutationPlan.build(path, original, proposed, operation, rows), dry_run, [])
