"""`add_tracks`: same-net routes between two pads through explicit 0/45/90 degree waypoints.

A route starts on a copper layer of its start pad, may change layer at a waypoint marked
`via` (a 0.6/0.3 mm via), and must finish on a layer its end pad has. Pads of different nets,
unconnected pads and any other segment angle are refused; clearance is left to the DRC.
"""

import math
from dataclasses import dataclass
from typing import Any

from solus.development.board_common import original_board
from solus.development.board_inputs import (
    MAX_BATCH,
    batch,
    board_reference,
    coordinate,
    exact_keys,
    pad_number,
    size_mm,
)
from solus.development.board_model import COPPER, FootprintView, PadView, footprints
from solus.development.board_structural import insert_board_nodes
from solus.development.common import entity_uuid, finish, format_number, quoted
from solus.development.models import DevelopmentError
from solus.development.plan import MutationPlan

DEFAULT_WIDTH_MM = 0.2
WIDTH_RANGE_MM = (0.1, 2.0)
VIA_SIZE_MM = 0.6
VIA_DRILL_MM = 0.3
MAX_WAYPOINTS = 16
_TOLERANCE = 1e-6
_ROUTE_KEYS = {"start", "end", "waypoints"}
_OPTIONAL = frozenset({"width_mm", "layer"})


@dataclass(frozen=True)
class Waypoint:
    x_mm: float
    y_mm: float
    via: bool


def _pad(views: dict[str, FootprintView], spec: Any) -> tuple[PadView, str]:
    entry = exact_keys(spec, {"reference", "pad"})
    reference, number = board_reference(entry["reference"]), pad_number(entry["pad"])
    view = views.get(reference)
    if view is None:
        raise DevelopmentError("reference_not_found")
    matches = [pad for pad in view.pads if pad.number == number]
    if not matches:
        raise DevelopmentError("not_found")
    if len(matches) > 1:
        raise DevelopmentError("ambiguous_target")
    return matches[0], f"{reference}.{number}"


def _waypoints(raw: Any) -> list[Waypoint]:
    if not isinstance(raw, list) or len(raw) > MAX_WAYPOINTS:
        raise DevelopmentError("unsupported_value")
    result = []
    for item in raw:
        entry = exact_keys(item, {"x_mm", "y_mm"}, frozenset({"via"}))
        via = entry.get("via", False)
        if type(via) is not bool:
            raise DevelopmentError("unsupported_value")
        result.append(Waypoint(coordinate(entry["x_mm"]), coordinate(entry["y_mm"]), via))
    return result


def _direction(a: tuple[float, float], b: tuple[float, float]) -> None:
    dx, dy = abs(b[0] - a[0]), abs(b[1] - a[1])
    if math.hypot(dx, dy) < _TOLERANCE:
        raise DevelopmentError("invalid_geometry")
    if not (dx < _TOLERANCE or dy < _TOLERANCE or abs(dx - dy) < _TOLERANCE):
        raise DevelopmentError("invalid_geometry")


def _start_layer(pad: PadView, wanted: Any) -> str:
    if not pad.copper_layers:
        raise DevelopmentError("invalid_geometry")
    if wanted is None:
        return pad.copper_layers[0]
    if wanted not in pad.copper_layers:
        raise DevelopmentError("invalid_geometry")
    return str(wanted)


def _other(layer: str) -> str:
    return COPPER[1] if layer == COPPER[0] else COPPER[0]


def _segment(
    a: tuple[float, float], b: tuple[float, float], width: float, layer: str, net: str, uid: str
) -> bytes:
    head = (
        f"(segment (start {format_number(a[0])} {format_number(a[1])})"
        f" (end {format_number(b[0])} {format_number(b[1])}) (width {format_number(width)})"
        f' (layer "{layer}") (net '
    )
    return head.encode() + quoted(net) + f') (uuid "{uid}"))'.encode()


def _via(at: tuple[float, float], net: str, uid: str) -> bytes:
    head = (
        f"(via (at {format_number(at[0])} {format_number(at[1])})"
        f" (size {format_number(VIA_SIZE_MM)}) (drill {format_number(VIA_DRILL_MM)})"
        f' (layers "F.Cu" "B.Cu") (net '
    )
    return head.encode() + quoted(net) + f') (uuid "{uid}"))'.encode()


@dataclass(frozen=True)
class _Context:
    views: dict[str, FootprintView]
    path: str
    original: bytes
    operation: dict[str, Any]


@dataclass(frozen=True)
class _Built:
    nodes: list[bytes]
    created: list[dict[str, Any]]
    row: dict[str, Any]


def _route(context: _Context, spec: Any, index: int) -> _Built:
    entry = exact_keys(spec, _ROUTE_KEYS, _OPTIONAL)
    start, start_label = _pad(context.views, entry["start"])
    end, end_label = _pad(context.views, entry["end"])
    if start_label == end_label or start.net is None or start.net != end.net:
        raise DevelopmentError("invalid_geometry")
    width = size_mm(entry.get("width_mm", DEFAULT_WIDTH_MM), *WIDTH_RANGE_MM)
    layer = _start_layer(start, entry.get("layer"))
    waypoints = _waypoints(entry["waypoints"])
    ends = [(w.x_mm, w.y_mm) for w in waypoints]
    points = [(start.x_mm, start.y_mm), *ends, (end.x_mm, end.y_mm)]
    nodes: list[bytes] = []
    created: list[dict[str, Any]] = []
    vias = 0
    length = 0.0

    def identity(role: str) -> str:
        return entity_uuid(
            context.path, context.original, context.operation, f"route{index}:{role}"
        )

    for step in range(len(points) - 1):
        a, b = points[step], points[step + 1]
        _direction(a, b)
        length += math.hypot(b[0] - a[0], b[1] - a[1])
        segment_id = identity(f"segment{step}")
        nodes.append(_segment(a, b, width, layer, start.net, segment_id))
        created.append({"kind": "segment", "uuid": segment_id})
        if step < len(waypoints) and waypoints[step].via:
            via_id = identity(f"via{step}")
            nodes.append(_via(b, start.net, via_id))
            created.append({"kind": "via", "uuid": via_id})
            layer, vias = _other(layer), vias + 1
    if layer not in end.copper_layers:
        raise DevelopmentError("invalid_geometry")
    row = {
        "label": f"Route {start_label} to {end_label}",
        "before": None,
        "after": f"net {start.net}, {format_number(width)} mm, {len(points) - 1} segments, "
        f"{vias} vias, {format_number(round(length, 3))} mm",
    }
    return _Built(nodes, created, row)


def add_tracks(
    board_path: str,
    expected_fingerprint: str,
    routes: list[dict[str, Any]],
    dry_run: bool = False,
) -> dict[str, Any]:
    path, original = original_board(board_path, expected_fingerprint)
    specs = batch(routes, MAX_BATCH)
    operation = {"operation": "add_tracks", "routes": specs}
    context = _Context(footprints(original), path, original, operation)
    nodes: list[bytes] = []
    created: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    for index, spec in enumerate(specs):
        built = _route(context, spec, index)
        nodes += built.nodes
        created += built.created
        rows.append(built.row)
    proposed = insert_board_nodes(original, nodes)
    return finish(MutationPlan.build(path, original, proposed, operation, rows), dry_run, created)
