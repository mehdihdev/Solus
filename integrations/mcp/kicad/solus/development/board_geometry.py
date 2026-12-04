"""`get_board_geometry`: a bounded read-only view of a saved board for planning edits.

Pad centres are absolute board coordinates (the same frame `add_tracks` waypoints use). The
fingerprint is the `expected_fingerprint` the next board write needs.
"""

from typing import Any

from solus.development.board_inputs import board_reference
from solus.development.board_model import (
    FootprintView,
    footprints,
    number_of,
    outline_bounds,
    point_of,
    required_child,
)
from solus.development.board_structural import require_current_format
from solus.development.commit import read_board
from solus.development.common import workspace
from solus.development.models import DevelopmentError, fingerprint
from solus.development.models import board_path as valid_board_path
from solus.development.structural import children, value
from solus.write.sexpr import Node

MAX_PADS = 300
MAX_TRACKS = 300
MAX_VIAS = 100
MAX_ZONES = 50
MAX_STRING = 256


class _Strings:
    """Caps every design string and remembers whether any was cut."""

    def __init__(self) -> None:
        self.cut = False

    def __call__(self, text: str | None) -> str | None:
        if text is not None and len(text) > MAX_STRING:
            self.cut = True
            return text[:MAX_STRING]
        return text

    def required(self, text: str) -> str:
        return str(self(text))


def _point(node: Node, name: str) -> dict[str, float]:
    x, y = point_of(node, name)
    return {"x_mm": x, "y_mm": y}


def _net(node: Node, cap: _Strings) -> str | None:
    found = children(node, "net")
    if len(found) > 1:
        raise DevelopmentError("guard_failed")
    if found and len(found[0].children) > 2:
        raise DevelopmentError("unsupported_board_version")
    return cap(value(found[0])) if found and found[0].children[1:] else None


def _layer(node: Node, cap: _Strings) -> str:
    return cap.required(value(required_child(node, "layer")))


def _footprint(view: FootprintView, cap: _Strings) -> dict[str, Any]:
    return {
        "reference": cap.required(view.reference),
        "library_id": cap.required(view.library_id),
        "side": view.side,
        "at": {"x_mm": view.x_mm, "y_mm": view.y_mm, "rotation_deg": view.rotation_deg},
        "pads": [
            {
                "number": cap.required(p.number),
                "net": cap(p.net),
                "layers": list(p.copper_layers),
                "x_mm": p.x_mm,
                "y_mm": p.y_mm,
                "size_mm": {"width": p.size_mm[0], "height": p.size_mm[1]},
            }
            for p in view.pads
        ],
    }


def _selected(views: dict[str, FootprintView]) -> tuple[list[FootprintView], bool]:
    chosen: list[FootprintView] = []
    pads = 0
    for view in views.values():
        if pads + len(view.pads) > MAX_PADS:
            return chosen, True
        chosen.append(view)
        pads += len(view.pads)
    return chosen, False


def _capped(items: list[Any], limit: int) -> tuple[list[Any], bool]:
    return items[:limit], len(items) > limit


def _outline(data: bytes) -> dict[str, Any] | None:
    bounds = outline_bounds(data)
    if bounds is None:
        return None
    return {
        "origin": {"x_mm": bounds[0], "y_mm": bounds[1]},
        "width_mm": round(bounds[2] - bounds[0], 6),
        "height_mm": round(bounds[3] - bounds[1], 6),
    }


def _track(node: Node, cap: _Strings) -> dict[str, Any]:
    return {
        "start": _point(node, "start"),
        "end": _point(node, "end"),
        "layer": _layer(node, cap),
        "width_mm": number_of(node, "width"),
        "net": _net(node, cap),
    }


def _via(node: Node, cap: _Strings) -> dict[str, Any]:
    layers = required_child(node, "layers")
    return {
        "at": _point(node, "at"),
        "size_mm": number_of(node, "size"),
        "drill_mm": number_of(node, "drill"),
        "layers": [cap.required(str(i.value)) for i in layers.children[1:] if i.value is not None],
        "net": _net(node, cap),
    }


def _zone(node: Node, cap: _Strings) -> dict[str, Any]:
    layers = children(node, "layer")
    return {
        "net": _net(node, cap),
        "layer": cap.required(value(layers[0])) if layers else None,
        "filled": bool(children(node, "filled_polygon")),
    }


def get_board_geometry(board_path: str, reference: str | None = None) -> dict[str, Any]:
    relative = valid_board_path(board_path)
    wanted = None if reference is None else board_reference(reference)
    data = read_board(workspace().resolve(), relative)
    root = require_current_format(data)
    views = footprints(data)
    if wanted is not None:
        if wanted not in views:
            raise DevelopmentError("reference_not_found")
        views = {wanted: views[wanted]}
    cap = _Strings()
    chosen, cut_footprints = _selected(views)
    footprint_rows = [_footprint(v, cap) for v in chosen]
    tracks, cut_tracks = _capped(children(root, "segment"), MAX_TRACKS)
    vias, cut_vias = _capped(children(root, "via"), MAX_VIAS)
    zones, cut_zones = _capped(children(root, "zone"), MAX_ZONES)
    result = {
        "board_path": relative,
        "fingerprint": fingerprint(data),
        "outline": _outline(data),
        "footprints": footprint_rows,
        "tracks": [_track(n, cap) for n in tracks],
        "vias": [_via(n, cap) for n in vias],
        "zones": [_zone(n, cap) for n in zones],
    }
    cut = {
        "footprints": cut_footprints,
        "tracks": cut_tracks,
        "vias": cut_vias,
        "zones": cut_zones,
        "strings": cap.cut,
    }
    return {
        **result,
        "truncated": any(cut.values()),
        "truncated_lists": sorted(name for name, flag in cut.items() if flag),
    }
