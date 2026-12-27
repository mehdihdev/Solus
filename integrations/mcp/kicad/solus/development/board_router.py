"""Find a clear path for a track (SOLUSDEV-341): a two-layer grid search around the other copper.

Pads count as their bounding rectangle, tracks and vias as what they are; everything of another net
keeps `CLEARANCE_MM`, KiCad's default. Zones are not obstacles: they are refilled around tracks.
ponytail: one net at a time, with the blocked one moved to the front and tried again; a
push-and-shove router is the upgrade when boards get dense.
"""

import heapq
import math
import time
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from itertools import pairwise

from solus.development.board_model import (
    COPPER,
    PadView,
    all_footprints,
    number_of,
    outline_bounds,
    point_of,
)
from solus.development.board_structural import board_document
from solus.development.models import DevelopmentError
from solus.development.structural import children, value

CLEARANCE_MM = 0.2
#: Track copper to the board edge, and a drill to any other hole or copper: KiCad's defaults.
EDGE_MM = 0.5
HOLE_MM = 0.25
VIA_RADIUS_MM = 0.3
#: A via costs as much as this much track, so a path changes side only when it must.
VIA_COST_MM = 6.0
#: How far from a pad `via_beside` looks.
VIA_REACH_MM = 3.0
#: Search steps one call may cost, all routes and tries together: about two seconds.
MAX_STEPS = 500_000
MAX_CELLS = 400_000
#: Cells that may be measured against copper in one call, and the copper pieces it may hold.
MAX_MEASURED = 3_000_000
MAX_SHAPES = 5_000
#: Joining a measured cell to a set costs this much less than measuring it.
_SET_SPEED = 20
_STEPS_MM = (0.1, 0.2, 0.25, 0.5, 1.0)
_MOVES = tuple((dx, dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1) if dx or dy)

type Spot = tuple[float, float]


@dataclass(frozen=True)
class Shape:
    """Copper of one net: a segment with a half-width, or a turned rectangle (`half`)."""

    net: str | None
    layers: tuple[str, ...]
    start: Spot
    end: Spot
    reach: float
    half: Spot | None = None
    angle_deg: float = 0.0

    def distance(self, spot: Spot) -> float:
        """From `spot` to this copper's edge; zero or less inside it."""
        if self.half is None:
            return segment_distance(spot, self.start, self.end) - self.reach
        across, down = self.framed(spot)
        x, y = abs(across) - self.half[0], abs(down) - self.half[1]
        return math.hypot(max(x, 0.0), max(y, 0.0)) if x > 0 or y > 0 else max(x, y)

    def framed(self, spot: Spot) -> Spot:
        """`spot` from this shape's centre, turned so its sides are level."""
        turn = math.radians(self.angle_deg)
        dx, dy = spot[0] - self.start[0], spot[1] - self.start[1]
        return (
            dx * math.cos(turn) - dy * math.sin(turn),
            dx * math.sin(turn) + dy * math.cos(turn),
        )

    def box(self, grow: float) -> tuple[float, float, float, float]:
        reach = grow + (self.reach if self.half is None else math.hypot(*self.half))
        xs, ys = (self.start[0], self.end[0]), (self.start[1], self.end[1])
        return min(xs) - reach, min(ys) - reach, max(xs) + reach, max(ys) + reach


def segment_distance(spot: Spot, start: Spot, end: Spot) -> float:
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = dx * dx + dy * dy
    along = ((spot[0] - start[0]) * dx + (spot[1] - start[1]) * dy) / length if length else 0.0
    along = min(1.0, max(0.0, along))
    return math.dist(spot, (start[0] + along * dx, start[1] + along * dy))


def track(net: str, layer: str, start: Spot, end: Spot, width: float) -> Shape:
    return Shape(net, (layer,), start, end, width / 2)


def via(net: str | None, at: Spot, radius: float = VIA_RADIUS_MM) -> Shape:
    return Shape(net, COPPER, at, at, radius)


def pad_shape(pad: PadView) -> Shape:
    at = (pad.x_mm, pad.y_mm)
    return Shape(pad.net, pad.copper_layers, at, at, 0.0, pad.half_mm, pad.angle_deg)


def board_copper(data: bytes) -> list[Shape]:
    """Every pad, track and via on the board; an arc counts as its chord."""
    root = board_document(data)
    shapes = [
        pad_shape(pad)
        for view in all_footprints(data)
        for pad in view.pads
        if pad.copper_layers and max(pad.size_mm) > 0
    ]
    for node in [*children(root, "segment"), *children(root, "arc")]:
        layer, nets = value(children(node, "layer")[0]), children(node, "net")
        ends = point_of(node, "start"), point_of(node, "end")
        width = number_of(node, "width") / 2
        shapes.append(Shape(value(nets[0]) if nets else None, (layer,), *ends, width))
    for node in children(root, "via"):
        nets = children(node, "net")
        radius = number_of(node, "size") / 2
        shapes.append(via(value(nets[0]) if nets else None, point_of(node, "at"), radius))
    if len(shapes) > MAX_SHAPES:
        raise DevelopmentError("file_too_large")
    return shapes


def touches(line: Shape, other: Shape) -> bool:
    """Whether a track or via meets another net's copper: a short, whatever the clearance."""
    if line.net == other.net or not set(line.layers) & set(other.layers):
        return False
    if other.half is None:
        a, b, c, d = line.start, line.end, other.start, other.end
        near = min(
            segment_distance(a, c, d), segment_distance(b, c, d),
            segment_distance(c, a, b), segment_distance(d, a, b),
        )  # fmt: skip
        return _cross(a, b, c, d) or near < line.reach + other.reach
    a, b = other.framed(line.start), other.framed(line.end)
    x, y = other.half
    corners = [(-x, -y), (x, -y), (x, y), (-x, y)]
    sides = list(zip(corners, [*corners[1:], corners[0]], strict=True))
    near = min(
        *(math.hypot(max(abs(p[0]) - x, 0.0), max(abs(p[1]) - y, 0.0)) for p in (a, b)),
        *(segment_distance(corner, a, b) for corner in corners),
    )
    return any(_cross(a, b, *side) for side in sides) or near < line.reach


def _cross(a: Spot, b: Spot, c: Spot, d: Spot) -> bool:
    """Whether the segments a-b and c-d cross; ends that only touch are caught by distance."""

    def turn(p: Spot, q: Spot, r: Spot) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    return turn(a, b, c) * turn(a, b, d) < 0 and turn(c, d, a) * turn(c, d, b) < 0


@dataclass(frozen=True)
class Path:
    """Corner points, each with the layer the track leaves it on."""

    points: tuple[tuple[Spot, str], ...]


@dataclass
class Grid:
    """The board as cells; a cell is where a track or via centre may be."""

    left: float
    top: float
    step: float
    columns: int
    rows: int
    steps_left: int = MAX_STEPS
    measured_left: int = MAX_MEASURED
    #: When a search gives up, on `time.monotonic`'s clock.
    deadline: float = math.inf
    _covered: dict[tuple[Shape, float], frozenset[int]] = field(default_factory=dict)

    def at(self, cell: int) -> Spot:
        row, column = divmod(cell, self.columns)
        return round(self.left + column * self.step, 4), round(self.top + row * self.step, 4)

    def nearest(self, spot: Spot) -> int:
        column = min(self.columns - 1, max(0, round((spot[0] - self.left) / self.step)))
        row = min(self.rows - 1, max(0, round((spot[1] - self.top) / self.step)))
        return row * self.columns + column

    def holds(self, spot: Spot) -> bool:
        """Whether `spot` is on the board: the grid stops `EDGE_MM` inside its outline."""
        room = EDGE_MM + self.step
        right = self.left + (self.columns - 1) * self.step
        bottom = self.top + (self.rows - 1) * self.step
        return (
            self.left - room <= spot[0] <= right + room
            and self.top - room <= spot[1] <= bottom + room
        )

    def on_time(self) -> None:
        if time.monotonic() > self.deadline:
            raise DevelopmentError("search_too_long")

    def covered(self, shape: Shape, reach: float) -> frozenset[int]:
        """The cells nearer than `reach` to `shape`."""
        key = (shape, reach)
        if key not in self._covered:
            self._covered[key] = frozenset(self._near(shape, reach))
        self._spend(len(self._covered[key]) // _SET_SPEED)
        return self._covered[key]

    def _spend(self, cells: int) -> None:
        self.on_time()
        self.measured_left -= cells
        if self.measured_left < 0:
            raise DevelopmentError("file_too_large")

    def _near(self, shape: Shape, reach: float) -> Iterator[int]:
        left, top, right, bottom = shape.box(reach)
        columns = range(*self._span(left - self.left, right - self.left, self.columns))
        rows = range(*self._span(top - self.top, bottom - self.top, self.rows))
        self._spend(len(columns) * len(rows))
        for row in rows:
            for column in columns:
                cell = row * self.columns + column
                if shape.distance(self.at(cell)) < reach - 1e-6:
                    yield cell

    def _span(self, low: float, high: float, count: int) -> tuple[int, int]:
        """The indexes from `low` to `high`, kept on the grid."""
        first = min(count, max(0, math.floor(low / self.step)))
        return first, max(first, min(count - 1, math.ceil(high / self.step)) + 1)


def board_grid(data: bytes, shapes: Iterable[Shape]) -> Grid:
    bounds = outline_bounds(data)
    inset = EDGE_MM
    if bounds is None:  # no outline yet: the pads' own area, with room to go around them
        boxes = [shape.box(0.0) for shape in shapes]
        bounds = (
            max(0.0, min(box[0] for box in boxes)),
            max(0.0, min(box[1] for box in boxes)),
            max(box[2] for box in boxes),
            max(box[3] for box in boxes),
        )
        inset = -3.0
    left, top = max(0.0, bounds[0] + inset), max(0.0, bounds[1] + inset)
    width, height = max(0.0, bounds[2] - inset - left), max(0.0, bounds[3] - inset - top)
    sizes = [(step, int(width / step) + 1, int(height / step) + 1) for step in _STEPS_MM]
    fitting = next((size for size in sizes if size[1] * size[2] <= MAX_CELLS), None)
    if fitting is None:
        raise DevelopmentError("file_too_large")
    step, columns, rows = fitting
    return Grid(round(left, 4), round(top, 4), step, columns, rows)


@dataclass(frozen=True)
class _Blocked:
    track: dict[str, set[int]]
    via: set[int]
    edge: int
    via_edge: int

    def cell(self, grid: Grid, cell: int, layer: str) -> bool:
        return cell in self.track[layer] or self.beyond(grid, cell, self.edge)

    def hole(self, grid: Grid, cell: int) -> bool:
        """Whether a via may not go here."""
        return (
            cell in self.via
            or any(cell in covered for covered in self.track.values())
            or self.beyond(grid, cell, self.via_edge)
        )

    def beyond(self, grid: Grid, cell: int, edge: int) -> bool:
        """Nearer the board's edge than half the copper's width, `edge` cells, allows."""
        row, column = divmod(cell, grid.columns)
        return not (edge <= column < grid.columns - edge and edge <= row < grid.rows - edge)


def _blocked(grid: Grid, shapes: Iterable[Shape], net: str, width: float) -> _Blocked:
    tracks: dict[str, set[int]] = {layer: set() for layer in COPPER}
    vias: set[int] = set()
    for shape in dict.fromkeys(shapes):
        if shape.net == net:
            vias |= grid.covered(shape, VIA_RADIUS_MM)  # no via in a pad, nor over another via
            continue
        for layer in shape.layers:
            tracks[layer] |= grid.covered(shape, width / 2 + max(CLEARANCE_MM, HOLE_MM
                                          if shape.net is None else 0.0))  # fmt: skip
        vias |= grid.covered(shape, VIA_RADIUS_MM + HOLE_MM)
    edges = (math.ceil(half / grid.step - 1e-9) for half in (width / 2, VIA_RADIUS_MM))
    return _Blocked(tracks, vias, *edges)


def via_beside(
    grid: Grid, shapes: Sequence[Shape], pad: PadView, width: float
) -> tuple[Spot, ...] | None:
    """The shortest straight track from a one-sided pad to a clear via: its points, or None."""
    if not grid.holds((pad.x_mm, pad.y_mm)):
        return None
    others = [shape for shape in shapes if shape.net != pad.net]
    blocked = _blocked(grid, shapes, pad.net or "", width)
    (layer,) = pad.copper_layers
    row, column = divmod(grid.nearest((pad.x_mm, pad.y_mm)), grid.columns)
    open_ways = list(_MOVES)
    for count in range(1, int(VIA_REACH_MM / grid.step) + 1):
        for dx, dy in tuple(open_ways):
            x, y = column + dx * count, row + dy * count
            cell = y * grid.columns + x
            inside = 0 <= x < grid.columns and 0 <= y < grid.rows
            if not inside or blocked.cell(grid, cell, layer):
                open_ways.remove((dx, dy))
            elif not blocked.hole(grid, cell):
                centre, start = (pad.x_mm, pad.y_mm), grid.at(row * grid.columns + column)
                points = (*dict.fromkeys((centre, start)), grid.at(cell))
                if not _shorts(pad.net or "", [(at, layer) for at in points], width, others):
                    return points
                open_ways.remove((dx, dy))
    return None


def _shorts(net: str, points: list[tuple[Spot, str]], width: float, others: list[Shape]) -> bool:
    """Whether a track through `points` meets other copper. The cells it crosses are clear, but the
    stub from a pad to its nearest cell was never measured."""
    lines = [track(net, layer, a, b, width) for (a, layer), (b, _) in pairwise(points)]
    return any(touches(line, other) for line in lines for other in others)


def find_path(
    grid: Grid, shapes: Sequence[Shape], start: PadView, layers: tuple[str, ...], end: PadView,
    width: float,
) -> Path | None:  # fmt: skip
    """The cheapest clear path from one pad to the other, or None."""
    blocked = _blocked(grid, shapes, start.net or "", width)
    source = grid.nearest((start.x_mm, start.y_mm))
    target = grid.nearest((end.x_mm, end.y_mm))
    cells = _search(grid, blocked, source, layers, target, end.copper_layers)
    if cells is None:
        return None
    corners = _straighten(grid, blocked, _corners(grid, cells))
    points = [(grid.at(cell), layer) for cell, layer in corners]
    first, last = (start.x_mm, start.y_mm), (end.x_mm, end.y_mm)
    if math.dist(first, points[0][0]) > 1e-6:
        points.insert(0, (first, points[0][1]))
    if math.dist(last, points[-1][0]) > 1e-6:
        points.append((last, points[-1][1]))
    others = [shape for shape in shapes if shape.net != start.net]
    return None if _shorts(start.net or "", points, width, others) else Path(tuple(points))


type _Cell = tuple[int, str]


def _search(
    grid: Grid, blocked: _Blocked, source: int, layers: tuple[str, ...], target: int,
    ends: tuple[str, ...],
) -> list[_Cell] | None:  # fmt: skip
    target_row, target_column = divmod(target, grid.columns)

    def left_to_go(cell: int) -> float:
        row, column = divmod(cell, grid.columns)
        a, b = sorted((abs(row - target_row), abs(column - target_column)))
        return b + (math.sqrt(2) - 1) * a

    best: dict[_Cell, float] = {}
    came: dict[_Cell, _Cell] = {}
    queue: list[tuple[float, float, int, str]] = []
    for layer in layers:
        best[(source, layer)] = 0.0
        heapq.heappush(queue, (left_to_go(source), 0.0, source, layer))
    while queue and grid.steps_left > 0:
        _, spent, cell, layer = heapq.heappop(queue)
        if spent > best[(cell, layer)]:
            continue
        if cell == target and layer in ends:
            path = [(cell, layer)]
            while path[-1] in came:
                path.append(came[path[-1]])
            return path[::-1]
        grid.steps_left -= 1
        grid.on_time()
        for following, cost in _next(grid, blocked, cell, layer, target):
            total = spent + cost
            if total < best.get(following, math.inf):
                best[following] = total
                came[following] = (cell, layer)
                heapq.heappush(queue, (total + left_to_go(following[0]), total, *following))
    return None


def _next(
    grid: Grid, blocked: _Blocked, cell: int, layer: str, target: int
) -> Iterator[tuple[_Cell, float]]:
    row, column = divmod(cell, grid.columns)
    for dx, dy in _MOVES:
        if not (0 <= column + dx < grid.columns and 0 <= row + dy < grid.rows):
            continue
        following = cell + dy * grid.columns + dx
        if following == target or not blocked.cell(grid, following, layer):
            yield (following, layer), math.sqrt(2) if dx and dy else 1.0
    if not blocked.hole(grid, cell):
        other = COPPER[1] if layer == COPPER[0] else COPPER[0]
        yield (cell, other), VIA_COST_MM / grid.step


def _corners(grid: Grid, cells: list[_Cell]) -> list[_Cell]:
    """The path's ends, turns and layer changes. Each carries the layer it is LEFT on."""
    kept = [cells[0]]
    for before, here, after in zip(cells, cells[1:], cells[2:], strict=False):
        if before[1] == here[1] == after[1] and here[0] - before[0] == after[0] - here[0]:
            continue
        kept.append(here)
    if len(cells) > 1:
        kept.append(cells[-1])
    # A layer change is the same cell twice; the second one names the layer it goes on with.
    return [
        spot for spot, after in zip(kept, [*kept[1:], (-1, "")], strict=True) if spot[0] != after[0]
    ]


def _line(grid: Grid, a: int, b: int) -> list[int]:
    (ar, ac), (br, bc) = divmod(a, grid.columns), divmod(b, grid.columns)
    count = max(abs(br - ar), abs(bc - ac))
    dy, dx = (br > ar) - (br < ar), (bc > ac) - (bc < ac)
    return [(ar + dy * n) * grid.columns + ac + dx * n for n in range(count + 1)]


def _shortcut(grid: Grid, blocked: _Blocked, a: int, b: int, layer: str) -> int | None:
    """The one corner of a clear two-piece line from `a` to `b` (itself `b` when it is straight)."""
    (ar, ac), (br, bc) = divmod(a, grid.columns), divmod(b, grid.columns)
    dy, dx = br - ar, bc - ac
    slant = min(abs(dx), abs(dy))
    sy, sx = (dy > 0) - (dy < 0), (dx > 0) - (dx < 0)
    turned = (ar + sy * slant) * grid.columns + ac + sx * slant
    straight = (br - sy * slant) * grid.columns + bc - sx * slant
    for corner in (turned, straight):
        line = [*_line(grid, a, corner), *_line(grid, corner, b)]
        if not any(blocked.cell(grid, cell, layer) for cell in line[1:-1]):
            return corner
    return None


def _straighten(grid: Grid, blocked: _Blocked, corners: list[_Cell]) -> list[_Cell]:
    """The same path with the search's staircases drawn as one slant and one straight."""
    result, index = [corners[0]], 0
    while index < len(corners) - 1:
        here, layer = corners[index]
        reach = index + 1
        while reach < len(corners) - 1 and corners[reach][1] == layer:
            reach += 1  # as far as the track stays on this layer
        for later in range(reach, index, -1):
            corner = _shortcut(grid, blocked, here, corners[later][0], layer)
            if corner is not None or later == index + 1:
                break
        if corner is not None and corner not in (here, corners[later][0]):
            result.append((corner, layer))
        result.append(corners[later])
        index = later
    return result
