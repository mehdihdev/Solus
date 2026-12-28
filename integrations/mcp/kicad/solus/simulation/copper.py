"""Each routed net of a saved board as trace resistances between its pads (ADR-048 item 5).

A trace is 35 um copper: its resistance is its length over its width, times the sheet resistance.
A via joins its layers at a point. A filled zone joins what its copper touches,
ideally: KiCad's fill holds the thermal spokes, so a gap around a pad is a pad left out.
ponytail: an arc counts as its chord, and a zone's own spreading resistance is left out; a field
solver is the upgrade when a plane must be judged.
"""

import math
from collections import defaultdict
from dataclasses import dataclass, field

from solus.development.board_model import footprints, number_of, point_of
from solus.development.board_structural import require_current_format
from solus.development.models import DevelopmentError
from solus.development.structural import children, value
from solus.write.sexpr import Node

#: 1.724e-8 ohm m copper, 35 um thick, in ohms per square.
SHEET_OHM = 1.724e-8 / 35e-6
#: Two copper ends closer than this are the same point.
TOUCH_MM = 0.005
MAX_SEGMENTS = 2000
#: The most geometry tests one board may cost: a few seconds, so the run after an edit never holds
#: the edit's result. Vias, pads and fill outlines all count, not only traces.
MAX_TESTS = 6_000_000
#: The most trace pieces one board may be cut into, and the points its copper may have: they are
#: held in memory, so they are bounded before they are made.
MAX_PIECES = 20_000

type Spot = tuple[float, float]
#: A node, where it is, on which layer, and how far its copper reaches.
type _Point = tuple[int, Spot, str, float]


@dataclass(frozen=True)
class Copper:
    """One net's copper: a node for each pad, and the resistors between nodes."""

    pads: dict[tuple[str, str], int]
    resistors: tuple[tuple[int, int, float], ...]
    routed: bool


@dataclass
class _Trace:
    start: Spot
    end: Spot
    layer: str
    width: float


@dataclass
class _Net:
    pads: list[tuple[tuple[str, str], Spot, tuple[str, ...], float]] = field(default_factory=list)
    traces: list[_Trace] = field(default_factory=list)
    vias: list[tuple[Spot, float]] = field(default_factory=list)
    fills: list[tuple[str, list[Spot]]] = field(default_factory=list)


class _Work:
    """The geometry tests a board has cost so far; past `MAX_TESTS` it is refused."""

    def __init__(self) -> None:
        self.spent = 0
        self.held = 0

    def spend(self, tests: int) -> None:
        self.spent += tests
        if self.spent > MAX_TESTS:
            raise DevelopmentError("file_too_large")

    def hold(self, pieces: int) -> None:
        self.held += pieces
        if self.held > MAX_PIECES:
            raise DevelopmentError("file_too_large")


class _Union:
    def __init__(self) -> None:
        self.parent: list[int] = []

    def add(self) -> int:
        self.parent.append(len(self.parent))
        return len(self.parent) - 1

    def find(self, item: int) -> int:
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def join(self, a: int, b: int) -> None:
        self.parent[self.find(a)] = self.find(b)


def _net_name(node: Node) -> str | None:
    found = children(node, "net")
    return value(found[0]) if found and found[0].children[1:] else None


def _polygon(node: Node) -> list[Spot]:
    return [
        (float(value(xy, 1)), float(value(xy, 2)))
        for points in children(node, "pts")
        for xy in children(points, "xy")
    ]


def _collect(data: bytes) -> dict[str, _Net]:
    root = require_current_format(data)
    nets: dict[str, _Net] = defaultdict(_Net)
    _collect_pads(data, nets)
    _collect_copper(root, nets)
    return nets


def _collect_pads(data: bytes, nets: dict[str, _Net]) -> None:
    for view in footprints(data).values():
        for pad in view.pads:
            if pad.net:
                size = max(pad.size_mm) / 2
                spot = (pad.x_mm, pad.y_mm)
                nets[pad.net].pads.append(
                    ((view.reference, pad.number), spot, pad.copper_layers, size)
                )


def _collect_copper(root: Node, nets: dict[str, _Net]) -> None:
    traces = [*children(root, "segment"), *children(root, "arc")]
    if len(traces) > MAX_SEGMENTS:
        raise DevelopmentError("file_too_large")
    for node in traces:
        name = _net_name(node)
        if name:
            layer = value(children(node, "layer")[0])
            ends = point_of(node, "start"), point_of(node, "end")
            nets[name].traces.append(_Trace(*ends, layer, number_of(node, "width")))
    for node in children(root, "via"):
        name = _net_name(node)
        if name:
            nets[name].vias.append((point_of(node, "at"), number_of(node, "size") / 2))
    for node in children(root, "zone"):
        name = _net_name(node)
        for fill in children(node, "filled_polygon") if name else ():
            layers = children(fill, "layer")
            if layers and name:
                nets[name].fills.append((value(layers[0]), _polygon(fill)))


def _distance(spot: Spot, start: Spot, end: Spot) -> float:
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = dx * dx + dy * dy
    along = 0.0
    if length:
        along = ((spot[0] - start[0]) * dx + (spot[1] - start[1]) * dy) / length
        along = min(1.0, max(0.0, along))
    return math.dist(spot, (start[0] + along * dx, start[1] + along * dy))


def _touches(spot: Spot, polygon: list[Spot], reach: float) -> bool:
    inside = False
    for index, end in enumerate(polygon):
        start = polygon[index - 1]
        if _distance(spot, start, end) <= reach:
            return True
        crosses = (start[1] > spot[1]) != (end[1] > spot[1])
        if crosses:
            at = (end[0] - start[0]) * (spot[1] - start[1]) / (end[1] - start[1]) + start[0]
            inside ^= spot[0] < at
    return inside


def _split(traces: list[_Trace], taps: list[tuple[Spot, str | None]], work: _Work) -> list[_Trace]:
    """Every trace cut where another end or a via lands along it."""
    work.spend(len(traces) * len(taps))
    pieces: list[_Trace] = []
    for trace in traces:
        cuts = [
            spot
            for spot, layer in taps
            if layer in (None, trace.layer)
            and min(math.dist(spot, trace.start), math.dist(spot, trace.end)) > TOUCH_MM
            and _distance(spot, trace.start, trace.end) <= trace.width / 2
        ]
        work.hold(len(cuts) + 1)
        ordered = sorted(cuts, key=lambda spot: math.dist(spot, trace.start))
        stops = [trace.start, *ordered, trace.end]
        pieces += [
            _Trace(a, b, trace.layer, trace.width) for a, b in zip(stops, stops[1:], strict=False)
        ]
    return pieces


def _join_touching(
    union: _Union, points: list[_Point], fills: list[tuple[str, list[Spot]]], work: _Work
) -> None:
    corners = sum(len(polygon) for _, polygon in fills)
    work.spend(len(points) * (len(points) // 2 + corners))
    for index, (node, spot, layer, reach) in enumerate(points):
        for other, where, on, far in points[index + 1 :]:
            if layer == on and math.dist(spot, where) <= max(reach, far):
                union.join(node, other)
    for layer, polygon in fills:
        touching = [
            node
            for node, spot, on, reach in points
            if on == layer and _touches(spot, polygon, reach)
        ]
        for node in touching[1:]:
            union.join(touching[0], node)


def _network(net: _Net, work: _Work) -> Copper:
    union = _Union()
    points: list[_Point] = []

    def add(spot: Spot, layers: tuple[str, ...], reach: float) -> int:
        node = union.add()
        points.extend((node, spot, layer, reach) for layer in layers)
        return node

    taps = [(end, trace.layer) for trace in net.traces for end in (trace.start, trace.end)]
    traces = _split(net.traces, [*taps, *((spot, None) for spot, _ in net.vias)], work)
    every_layer = tuple({*(t.layer for t in traces), *(layer for layer, _ in net.fills)})
    work.hold(len(net.vias) * len(every_layer))
    pads: dict[tuple[str, str], int] = {}
    for key, spot, layers, reach in net.pads:
        node = add(spot, layers, reach)
        # Pads of one number are one pin, joined inside the part.
        union.join(node, pads.setdefault(key, node))
    for spot, reach in net.vias:
        add(spot, every_layer, reach)
    ends = [
        (add(t.start, (t.layer,), TOUCH_MM), add(t.end, (t.layer,), TOUCH_MM), t) for t in traces
    ]
    _join_touching(union, points, net.fills, work)
    resistors = [
        (union.find(a), union.find(b), SHEET_OHM * math.dist(t.start, t.end) / max(t.width, 0.01))
        for a, b, t in ends
        if union.find(a) != union.find(b)
    ]
    reached = _Union()
    for _ in union.parent:
        reached.add()
    for a, b, _ in resistors:
        reached.join(a, b)
    roots = {key: union.find(node) for key, node in pads.items()}
    routed = len({reached.find(node) for node in roots.values()}) <= 1
    return Copper(roots, tuple(resistors), routed)


def copper_networks(data: bytes) -> dict[str, Copper]:
    """Every net of the board that has a pad, by name."""
    work = _Work()
    return {name: _network(net, work) for name, net in _collect(data).items() if net.pads}


def has_copper(data: bytes) -> bool:
    """Whether the board has any trace yet: before that there is nothing to add."""
    return any(net.traces for net in _collect(data).values())
