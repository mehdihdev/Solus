"""Which placed parts would sit inside each other's courtyard (SOLUSDEV-341).

Only a rectangular courtyard on a part turned by quarters is judged here; any other shape is left
to the design rules check, so a part that fits a notch is never refused.
"""

from collections.abc import Collection
from dataclasses import dataclass

from solus.development.board_model import point_of, required_child
from solus.development.board_structural import board_document, direct_uuid, footprint_reference
from solus.development.structural import children, value
from solus.write.sexpr import Node

_TOLERANCE_MM = 1e-3
_SIDES = 4  # drawn as four level or upright lines
_OTHER_SHAPES = ("fp_arc", "fp_circle", "fp_poly", "fp_curve")


@dataclass(frozen=True)
class Courtyard:
    reference: str
    identity: str
    layer: str
    box: tuple[float, float, float, float]


@dataclass(frozen=True)
class Overlap:
    first: str
    second: str
    #: The shortest move that parts them.
    by_mm: float


def _on(node: Node, name: str, layer: str) -> list[Node]:
    return [
        shape
        for shape in children(node, name)
        if any(value(found) == layer for found in children(shape, "layer"))
    ]


def _corners(node: Node, layer: str) -> list[tuple[float, float]] | None:
    if any(_on(node, name, layer) for name in _OTHER_SHAPES):
        return None
    rects, lines = _on(node, "fp_rect", layer), _on(node, "fp_line", layer)
    if (len(rects), len(lines)) not in ((1, 0), (0, _SIDES)):
        return None
    ends = [(point_of(shape, "start"), point_of(shape, "end")) for shape in rects + lines]
    if lines and any(abs(a[0] - b[0]) > 1e-6 and abs(a[1] - b[1]) > 1e-6 for a, b in ends):
        return None
    return [point for pair in ends for point in pair]


def _turned(point: tuple[float, float], quarters: int) -> tuple[float, float]:
    x, y = point
    return ((x, y), (y, -x), (-x, -y), (-y, x))[quarters % 4]


def courtyards(data: bytes) -> list[Courtyard]:
    found = []
    for node in children(board_document(data), "footprint"):
        reference, identity = footprint_reference(node), direct_uuid(node)
        at = required_child(node, "at")
        angle = float(value(at, 3)) if len(at.children) == 4 else 0.0
        x, y = point_of(node, "at")
        for layer in ("F.CrtYd", "B.CrtYd"):
            corners = _corners(node, layer)
            if not corners or reference is None or identity is None or angle % 90:
                continue
            turned = [_turned(corner, int(angle // 90)) for corner in corners]
            xs, ys = [x + p[0] for p in turned], [y + p[1] for p in turned]
            found.append(
                Courtyard(reference, identity, layer, (min(xs), min(ys), max(xs), max(ys)))
            )
    return found


def first_overlap(data: bytes, moved: Collection[str]) -> Overlap | None:
    """The first pair that overlaps, among the parts whose identity is in `moved` and the rest."""
    yards = courtyards(data)
    for one in (yard for yard in yards if yard.identity in moved):
        for other in yards:
            if other.identity == one.identity or other.layer != one.layer:
                continue
            a, b = one.box, other.box
            into = min(a[2] - b[0], b[2] - a[0], a[3] - b[1], b[3] - a[1])
            if into > _TOLERANCE_MM:
                return Overlap(one.reference, other.reference, into)
    return None
