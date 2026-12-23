"""Read-only views of a board's footprints, pads and outline (no tool-specific raw data)."""

import math
from dataclasses import dataclass

from solus.development.board_structural import board_document, direct_uuid, footprint_reference
from solus.development.models import DevelopmentError
from solus.development.structural import children, head, value
from solus.write.sexpr import Node

COPPER = ("F.Cu", "B.Cu")
_EDGE_HEADS = frozenset({"gr_line", "gr_rect", "gr_arc", "gr_circle", "gr_poly"})


@dataclass(frozen=True)
class PadView:
    number: str
    x_mm: float
    y_mm: float
    layers: tuple[str, ...]
    net: str | None
    identity: str | None
    size_mm: tuple[float, float] = (0.0, 0.0)
    #: As the file has it: the pad's own turn with its footprint's already in it.
    angle_deg: float = 0.0
    #: Half the width and height that hold all its copper, drawn shapes and offset included.
    half_mm: tuple[float, float] = (0.0, 0.0)

    @property
    def copper_layers(self) -> tuple[str, ...]:
        return tuple(layer for layer in COPPER if layer in self.layers)


@dataclass(frozen=True)
class FootprintView:
    reference: str
    identity: str
    library_id: str
    x_mm: float
    y_mm: float
    rotation_deg: float
    side: str
    pads: tuple[PadView, ...]
    value: str | None
    start: int
    end: int


def _numbers(node: Node, count: int) -> list[float]:
    try:
        numbers = [float(value(node, index)) for index in range(1, count + 1)]
    except ValueError as exc:
        raise DevelopmentError("guard_failed") from exc
    if not all(math.isfinite(number) for number in numbers):
        raise DevelopmentError("guard_failed")
    return numbers


def required_child(node: Node, name: str) -> Node:
    """The one child named `name`, or a fixed `guard_failed` (never an IndexError)."""
    found = children(node, name)
    if len(found) != 1:
        raise DevelopmentError("guard_failed")
    return found[0]


def number_of(node: Node, name: str) -> float:
    """The finite number held by the child `name`; non-numeric, nan or inf is `guard_failed`."""
    return _numbers(required_child(node, name), 1)[0]


def point_of(node: Node, name: str) -> tuple[float, float]:
    x, y = _numbers(required_child(node, name), 2)
    return x, y


def _at(node: Node) -> tuple[float, float, float]:
    found = children(node, "at")
    if len(found) != 1 or len(found[0].children) not in (3, 4):
        raise DevelopmentError("guard_failed")
    at = found[0]
    x, y = _numbers(at, 2)
    angle = _numbers(at, 3)[2] if len(at.children) == 4 else 0.0
    return x, y, angle


def _copper(layers: Node) -> tuple[str, ...]:
    names = [str(item.value) for item in layers.children[1:] if item.value is not None]
    expanded: list[str] = []
    for name in names:
        expanded += list(COPPER) if name in ("*.Cu", "F&B.Cu") else [name]
    return tuple(dict.fromkeys(expanded))


def _pad_half(pad: Node, size: tuple[float, float]) -> tuple[float, float]:
    """A custom pad's `size` is only its anchor, and a drill offset moves the copper off centre:
    the half extents, about the pad's own position, that hold everything it draws."""
    x, y = size[0] / 2, size[1] / 2
    for drill in children(pad, "drill"):
        for offset in children(drill, "offset"):
            dx, dy = _numbers(offset, 2)
            x, y = x + abs(dx), y + abs(dy)
    for shapes in children(pad, "primitives"):
        for shape in shapes.children[1:]:
            points = [
                _numbers(xy, 2) for pts in children(shape, "pts") for xy in children(pts, "xy")
            ]
            for name in ("start", "mid", "end", "center"):
                points += [_numbers(point, 2) for point in children(shape, name)]
            line = sum(_numbers(width, 1)[0] for width in children(shape, "width")) / 2
            if head(shape) == "gr_circle" and len(points) == 2:
                end, center = points  # in the order the names are read above
                line, points = line + math.dist(end, center), [center]
            x = max([x, *(abs(point[0]) + line for point in points)])
            y = max([y, *(abs(point[1]) + line for point in points)])
    return x, y


def _pad(pad: Node, x: float, y: float, rotation: float) -> PadView:
    px, py, angle = _at(pad)
    turn = math.radians(rotation)
    sin, cos = math.sin(turn), math.cos(turn)
    layers = children(pad, "layers")
    nets = children(pad, "net")
    if nets and len(nets[0].children) > 2:  # legacy `(net 1 "GND")`: a code, not a name
        raise DevelopmentError("unsupported_board_version")
    sizes = children(pad, "size")
    size = (_numbers(sizes[0], 2)[0], _numbers(sizes[0], 2)[1]) if sizes else (0.0, 0.0)
    return PadView(
        value(pad),
        round(x + px * cos + py * sin, 6),
        round(y - px * sin + py * cos, 6),
        _copper(layers[0]) if layers else (),
        value(nets[0]) if nets and nets[0].children[1:] else None,
        direct_uuid(pad),
        size,
        angle,
        _pad_half(pad, size),
    )


def _footprint(node: Node) -> FootprintView:
    x, y, rotation = _at(node)
    layer = children(node, "layer")
    identity = direct_uuid(node)
    reference = footprint_reference(node)
    if len(layer) != 1 or identity is None or reference is None:
        raise DevelopmentError("guard_failed")
    values = [value(p, 2) for p in children(node, "property") if value(p) == "Value"]
    return FootprintView(
        reference,
        identity,
        value(node),
        x,
        y,
        rotation % 360,
        "back" if value(layer[0]) == "B.Cu" else "front",
        tuple(_pad(pad, x, y, rotation) for pad in children(node, "pad")),
        values[0] if values else None,
        node.start,
        node.end,
    )


def all_footprints(data: bytes) -> list[FootprintView]:
    """Every footprint, placeholders and shared references included."""
    return [_footprint(node) for node in children(board_document(data), "footprint")]


def footprints(data: bytes) -> dict[str, FootprintView]:
    """Footprints by reference (placeholder REF** footprints are not addressable)."""
    result: dict[str, FootprintView] = {}
    for view in all_footprints(data):
        if view.reference != "REF**":
            result[view.reference] = view
    return result


def edge_cut_nodes(root: Node) -> list[Node]:
    return [
        node
        for node in root.children
        if head(node) in _EDGE_HEADS
        and any(value(layer) == "Edge.Cuts" for layer in children(node, "layer"))
    ]


def outline_bounds(data: bytes) -> tuple[float, float, float, float] | None:
    """(min_x, min_y, max_x, max_y) of the top-level Edge.Cuts rectangle/lines, if any."""
    xs: list[float] = []
    ys: list[float] = []
    for node in edge_cut_nodes(board_document(data)):
        for name in ("start", "end", "center"):
            for point in children(node, name):
                x, y = _numbers(point, 2)
                xs.append(x)
                ys.append(y)
        for pts in children(node, "pts"):
            for xy in children(pts, "xy"):
                x, y = _numbers(xy, 2)
                xs.append(x)
                ys.append(y)
    return (min(xs), min(ys), max(xs), max(ys)) if xs else None
