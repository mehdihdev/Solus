"""`set_board_outline`: an Edge.Cuts rectangle and M2 mounting holes, previewed and gated."""

from typing import Any

from solus.development import board_common
from solus.development.board_common import free_references, original_board
from solus.development.board_inputs import coordinate, exact_keys, size_mm
from solus.development.board_model import edge_cut_nodes, footprints
from solus.development.board_structural import board_document, insert_board_nodes
from solus.development.common import entity_uuid, finish, format_number
from solus.development.footprint_transform import embed_footprint
from solus.development.models import DevelopmentError
from solus.development.plan import MutationPlan

HOLE_FOOTPRINT = "MountingHole:MountingHole_2.2mm_M2"
HOLE_RADIUS_MM = 1.1
MAX_HOLES = 4
MAX_SIDE_MM = 500.0
EDGE_WIDTH_MM = 0.05


def _hole_offsets(holes: Any, width: float, height: float) -> list[tuple[float, float]]:
    if not isinstance(holes, list) or len(holes) > MAX_HOLES:
        raise DevelopmentError("unsupported_value")
    offsets = []
    for hole in holes:
        point = exact_keys(hole, {"x_mm", "y_mm"})
        x, y = size_mm(point["x_mm"], 0, MAX_SIDE_MM), size_mm(point["y_mm"], 0, MAX_SIDE_MM)
        inside = HOLE_RADIUS_MM <= x <= width - HOLE_RADIUS_MM
        if not inside or not HOLE_RADIUS_MM <= y <= height - HOLE_RADIUS_MM:
            raise DevelopmentError("invalid_geometry")
        offsets.append((x, y))
    if len(set(offsets)) != len(offsets):
        raise DevelopmentError("invalid_geometry")
    return offsets


def set_board_outline(
    board_path: str,
    expected_fingerprint: str,
    origin: dict[str, Any],
    width_mm: float,
    height_mm: float,
    mounting_holes: list[dict[str, Any]],
    dry_run: bool = False,
) -> dict[str, Any]:
    path, original = original_board(board_path, expected_fingerprint)
    corner = exact_keys(origin, {"x_mm", "y_mm"})
    x0, y0 = coordinate(corner["x_mm"]), coordinate(corner["y_mm"])
    width, height = size_mm(width_mm, 1, MAX_SIDE_MM), size_mm(height_mm, 1, MAX_SIDE_MM)
    offsets = _hole_offsets(mounting_holes, width, height)
    x1, y1 = coordinate(round(x0 + width, 4)), coordinate(round(y0 + height, 4))
    holes = [(coordinate(round(x0 + x, 4)), coordinate(round(y0 + y, 4))) for x, y in offsets]
    if edge_cut_nodes(board_document(original)):
        raise DevelopmentError("already_exists")
    taken = footprints(original)
    operation = {
        "operation": "set_board_outline",
        "origin": {"x_mm": x0, "y_mm": y0},
        "width_mm": width,
        "height_mm": height,
        "holes": [{"x_mm": x, "y_mm": y} for x, y in offsets],
    }
    definition = board_common.footprint_resolver().resolve(HOLE_FOOTPRINT) if holes else None
    rect_id = entity_uuid(path, original, operation, "outline")
    rect = (
        f"(gr_rect (start {format_number(x0)} {format_number(y0)})"
        f" (end {format_number(x1)} {format_number(y1)})"
        f" (stroke (width {format_number(EDGE_WIDTH_MM)}) (type solid)) (fill no)"
        f' (layer "Edge.Cuts") (uuid "{rect_id}"))'
    ).encode()
    nodes = [rect]
    created: list[dict[str, Any]] = [{"kind": "outline", "uuid": rect_id}]
    rows = [
        {
            "label": "Board outline",
            "before": None,
            "after": f"{format_number(width)} x {format_number(height)} mm at "
            f"({format_number(x0)}, {format_number(y0)})",
        }
    ]
    references = free_references("H", taken, len(holes))
    for reference, (x, y) in zip(references, holes, strict=True):
        identity = entity_uuid(path, original, operation, f"hole:{reference}")
        assert definition is not None
        nodes.append(
            embed_footprint(
                definition,
                reference=reference,
                value=None,
                identity=identity,
                x_mm=x,
                y_mm=y,
                nets={},
                board_only=True,
            )
        )
        created.append({"kind": "footprint", "reference": reference, "uuid": identity})
        rows.append(
            {
                "label": f"Mounting hole {reference}",
                "before": None,
                "after": f"({format_number(x)}, {format_number(y)}) mm, {HOLE_FOOTPRINT}",
            }
        )
    proposed = insert_board_nodes(original, nodes)
    return finish(MutationPlan.build(path, original, proposed, operation, rows), dry_run, created)
