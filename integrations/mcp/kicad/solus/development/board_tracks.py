"""`add_tracks`: same-net routes between two pads, found by Solus or through given waypoints.

A route starts on a copper layer of its start pad, may change layer at a waypoint marked
`via` (a 0.6/0.3 mm via), and must finish on a layer its end pad has. Pads of different nets,
unconnected pads and any other segment angle are refused. A route without `waypoints` is found by
`board_router`. One that touches another net's copper is refused, and nothing is written: these
tools cannot take a track away again. Clearance along given waypoints is left to the DRC.
"""

import json
import math
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from solus.development.board_common import original_board
from solus.development.board_inputs import (
    MAX_BATCH,
    MAX_COORDINATE_MM,
    batch,
    board_reference,
    coordinate,
    exact_keys,
    pad_number,
    size_mm,
)
from solus.development.board_model import COPPER, FootprintView, PadView, footprints
from solus.development.board_router import (
    Shape,
    board_copper,
    board_grid,
    find_path,
    touches,
    track,
    via,
)
from solus.development.board_structural import insert_board_nodes
from solus.development.commit import read_project
from solus.development.common import entity_uuid, finish, format_number, quoted, workspace
from solus.development.models import DevelopmentError
from solus.development.plan import MutationPlan

DEFAULT_WIDTH_MM = 0.2
WIDTH_RANGE_MM = (0.1, 2.0)
VIA_SIZE_MM = 0.6
VIA_DRILL_MM = 0.3
MAX_WAYPOINTS = 16
_TOLERANCE = 1e-6
#: KiCad's own minimum, for a project that sets none.
DEFAULT_MINIMUM_MM = 0.2
_ROUTE_KEYS = {"start", "end"}
_OPTIONAL = frozenset({"width_mm", "layer", "waypoints"})
#: How often the routes are tried in a new order after one of them found no way through.
_TRIES = 8
#: How long one call may search: its preview is lost when the cloud has waited 10 seconds.
SEARCH_S = 5.0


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


def segment_node(
    a: tuple[float, float], b: tuple[float, float], width: float, layer: str, net: str, uid: str
) -> bytes:
    head = (
        f"(segment (start {format_number(a[0])} {format_number(a[1])})"
        f" (end {format_number(b[0])} {format_number(b[1])}) (width {format_number(width)})"
        f' (layer "{layer}") (net '
    )
    return head.encode() + quoted(net) + f') (uuid "{uid}"))'.encode()


def via_node(at: tuple[float, float], net: str, uid: str) -> bytes:
    head = (
        f"(via (at {format_number(at[0])} {format_number(at[1])})"
        f" (size {format_number(VIA_SIZE_MM)}) (drill {format_number(VIA_DRILL_MM)})"
        f' (layers "F.Cu" "B.Cu") (net '
    )
    return head.encode() + quoted(net) + f') (uuid "{uid}"))'.encode()


@dataclass(frozen=True)
class _Route:
    """One asked-for route, checked against the board but not laid yet."""

    index: int
    start: PadView
    end: PadView
    label: str
    width: float
    layers: tuple[str, ...]
    waypoints: tuple[Waypoint, ...] | None

    @property
    def net(self) -> str:
        return self.start.net or ""


@dataclass(frozen=True)
class _Laid:
    """A route's copper: segments in order, and where it changes layer."""

    pieces: tuple[Shape, ...]

    @property
    def vias(self) -> int:
        return sum(piece.start == piece.end for piece in self.pieces)

    @property
    def length(self) -> float:
        return sum(math.dist(piece.start, piece.end) for piece in self.pieces)


def _asked(views: dict[str, FootprintView], spec: Any, index: int) -> _Route:
    entry = exact_keys(spec, _ROUTE_KEYS, _OPTIONAL)
    start, start_label = _pad(views, entry["start"])
    end, end_label = _pad(views, entry["end"])
    if start_label == end_label or start.net is None or start.net != end.net:
        raise DevelopmentError("invalid_geometry")
    if not all(0 <= at <= MAX_COORDINATE_MM for pad in (start, end) for at in (pad.x_mm, pad.y_mm)):
        raise DevelopmentError("invalid_geometry")
    width = size_mm(entry.get("width_mm", DEFAULT_WIDTH_MM), *WIDTH_RANGE_MM)
    first = _start_layer(start, entry.get("layer"))
    given = _waypoints(entry.get("waypoints", [])) or None  # none given: a path is found
    if not end.copper_layers:
        raise DevelopmentError("invalid_geometry")
    free = given is None and entry.get("layer") is None
    layers = start.copper_layers if free else (first,)
    label = f"{start_label} to {end_label}"
    return _Route(index, start, end, label, width, layers, None if given is None else tuple(given))


def _lay(route: _Route, points: list[tuple[tuple[float, float], str]]) -> _Laid:
    """Tracks through `points`, each with the layer it is left on, and a via at each change."""
    pieces: list[Shape] = []
    for (a, layer), (b, following) in zip(points, points[1:], strict=False):
        pieces.append(track(route.net, layer, a, b, route.width))
        if following != layer:
            pieces.append(via(route.net, b))
    return _Laid(tuple(pieces))


def _given(route: _Route) -> _Laid:
    """The route through the caller's own waypoints, checked for angles and layers."""
    layer = route.layers[0]
    points = [((route.start.x_mm, route.start.y_mm), layer)]
    for waypoint in route.waypoints or ():
        layer = _other(layer) if waypoint.via else layer
        points.append(((waypoint.x_mm, waypoint.y_mm), layer))
    points.append(((route.end.x_mm, route.end.y_mm), layer))
    for (a, _), (b, _) in zip(points, points[1:], strict=False):
        _direction(a, b)
    if layer not in route.end.copper_layers:
        raise DevelopmentError("invalid_geometry")
    return _lay(route, points)


def _distance(route: _Route) -> float:
    return math.hypot(route.end.x_mm - route.start.x_mm, route.end.y_mm - route.start.y_mm)


def _all_laid(original: bytes, routes: list[_Route]) -> dict[int, _Laid]:
    """Every route's copper, or `route_blocked` naming the first that has none."""
    copper = board_copper(original)
    laid: dict[int, _Laid] = {}
    for route in routes:
        if route.waypoints is None:
            continue
        laid[route.index] = _given(route)
        pieces = laid[route.index].pieces
        if any(touches(piece, other) for piece in pieces for other in copper):
            raise DevelopmentError("route_blocked", route.label)
        copper += pieces
    order = sorted(
        (r for r in routes if r.waypoints is None), key=lambda r: (_distance(r), r.index)
    )
    return laid | _found(original, copper, order) if order else laid


def _found(original: bytes, copper: list[Shape], order: list[_Route]) -> dict[int, _Laid]:
    grid = board_grid(original, copper)
    grid.deadline = time.monotonic() + SEARCH_S
    for route in order:
        for pad, name in zip((route.start, route.end), route.label.split(" to "), strict=True):
            if not grid.holds((pad.x_mm, pad.y_mm)):
                raise DevelopmentError("route_blocked", f"{route.label}, {name} is off the board")
    for _ in range(_TRIES):
        laid: dict[int, _Laid] = {}
        shapes = list(copper)
        for route in order:
            path = find_path(grid, shapes, route.start, route.layers, route.end, route.width)
            if path is None:
                break
            laid[route.index] = _lay(route, list(path.points))
            shapes += laid[route.index].pieces
        else:
            return laid
        if route is order[0]:
            break  # blocked with nothing of this call in its way
        order = [route, *(other for other in order if other is not route)]
    raise DevelopmentError("route_blocked", route.label)


def minimum_width_mm(path: str) -> float:
    """The project's own `min_track_width`; KiCad's default when it sets none that can be read."""
    data = read_project(workspace(), path.removesuffix(".kicad_pcb") + ".kicad_pro")
    try:
        rules = json.loads(data or b"{}")["board"]["design_settings"]["rules"]
        minimum = rules["min_track_width"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return DEFAULT_MINIMUM_MM
    if type(minimum) not in (int, float) or not 0 <= minimum <= WIDTH_RANGE_MM[1]:
        return DEFAULT_MINIMUM_MM
    return float(minimum)


@lru_cache(maxsize=2)
def _planned(path: str, original: bytes, encoded: str, minimum: float) -> tuple[bytes, str, str]:
    """The new board, what was created and the preview rows (JSON, so a cached one is never
    shared). Cached: a preview, its repeat and the write itself ask for the same routes."""
    specs = json.loads(encoded)
    operation = {"operation": "add_tracks", "routes": specs}
    views = footprints(original)
    routes = [_asked(views, spec, index) for index, spec in enumerate(specs)]
    for route in routes:
        if route.width < minimum - _TOLERANCE:
            raise DevelopmentError(
                "track_too_thin", f"{route.label}, at least {format_number(minimum)} mm"
            )
    laid = _all_laid(original, routes)
    nodes: list[bytes] = []
    created: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    for route in routes:
        copper = laid[route.index]
        for step, piece in enumerate(copper.pieces):
            kind = "via" if piece.start == piece.end else "segment"
            uid = entity_uuid(path, original, operation, f"route{route.index}:{kind}{step}")
            nodes.append(
                via_node(piece.start, route.net, uid)
                if kind == "via"
                else segment_node(
                    piece.start, piece.end, route.width, piece.layers[0], route.net, uid
                )
            )
            created.append({"kind": kind, "uuid": uid})
        segments = len(copper.pieces) - copper.vias
        rows.append(
            {
                "label": f"Route {route.label}",
                "before": None,
                "after": f"net {route.net}, {format_number(route.width)} mm, {segments} segments, "
                f"{copper.vias} vias, {format_number(round(copper.length, 3))} mm",
            }
        )
    return insert_board_nodes(original, nodes), json.dumps(created), json.dumps(rows)


def add_tracks(
    board_path: str,
    expected_fingerprint: str,
    routes: list[dict[str, Any]],
    dry_run: bool = False,
) -> dict[str, Any]:
    path, original = original_board(board_path, expected_fingerprint)
    specs = batch(routes, MAX_BATCH)
    try:
        encoded = json.dumps(specs)
    except (TypeError, ValueError):  # not JSON, so not an argument a caller sent
        raise DevelopmentError("unsupported_value") from None
    proposed, created, rows = _planned(path, original, encoded, minimum_width_mm(path))
    plan = MutationPlan.build(
        path, original, proposed, {"operation": "add_tracks", "routes": specs}, json.loads(rows)
    )
    return finish(plan, dry_run, json.loads(created))
