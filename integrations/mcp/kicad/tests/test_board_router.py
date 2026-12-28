"""Paths found for tracks: clear of other nets, in reasonable time, or an honest refusal."""

import random
import time
from pathlib import Path
from typing import Any

import pytest

from board_support import board_with, footprint  # isort: skip
from test_board_tracks import BOARD, call, clear_of_other_nets, nodes, route  # isort: skip
from solus.development import board_tracks
from solus.development.board_model import footprints
from solus.development.board_router import Shape, board_copper, touches
from solus.development.models import DevelopmentError
from solus.development.structural import children, value
from solus.refusals import refusal_message


def outline(left: float, top: float, right: float, bottom: float) -> str:
    return (
        f"\t(gr_rect (start {left} {top}) (end {right} {bottom})"
        ' (stroke (width 0.1) (type solid)) (fill no) (layer "Edge.Cuts") (uuid "edge"))\n'
    )


def sensor(at: str = "20 20") -> str:
    """A BME280-like LGA-8: 0.65 mm pitch, 0.35 x 0.5 mm pads, two rows."""
    nets = ["GND", "VDD", "SDA", "SCL", "GND", "VDD", "GND", "VDD"]
    spots = [(-0.975 + 0.65 * n, 1.0) for n in range(4)]
    spots += [(0.975 - 0.65 * n, -1.0) for n in range(4)]
    pads = "".join(
        f'(pad "{n}" smd rect (at {x:.3f} {y}) (size 0.35 0.5) (layers "F.Cu" "F.Mask")'
        f' (net "{net}") (uuid "u-p{n}"))'
        for n, ((x, y), net) in enumerate(zip(spots, nets, strict=True), 1)
    )
    return (
        f'\t(footprint "S:LGA8" (layer "F.Cu") (uuid "u-u1") (at {at})'
        f' (property "Reference" "U1" (at 0 0 0) (layer "F.SilkS") (uuid "u-u1r")){pads})\n'
    )


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(tmp_path))
    board_tracks._planned.cache_clear()
    return tmp_path


def lay(workspace: Path, data: bytes, *routes: dict[str, Any]) -> bytes:
    (workspace / BOARD).write_bytes(data)
    call(*routes, data=data)
    return (workspace / BOARD).read_bytes()


SENSOR_BOARD = board_with(
    outline(10, 10, 32, 30),
    sensor(),
    footprint("R1", "u-r1", at="27 16", nets=("VDD", "SDA")),
    footprint("R2", "u-r2", at="27 24", nets=("VDD", "SCL")),
    footprint("C1", "u-c1", at="14 16 90", nets=("VDD", "GND")),
)
SENSOR_ROUTES = [
    route(("U1", "3"), ("R1", "2")),
    route(("U1", "4"), ("R2", "2")),
    route(("U1", "8"), ("C1", "1")),
    route(("U1", "7"), ("C1", "2")),
    route(("U1", "6"), ("U1", "8")),
    route(("U1", "2"), ("C1", "1")),
    route(("U1", "1"), ("C1", "2")),
    route(("U1", "5"), ("U1", "7")),
    route(("R1", "1"), ("U1", "8")),
    route(("R2", "1"), ("R1", "1")),
]


def test_a_fine_pitch_sensor_is_routed_whole_and_clear(workspace: Path) -> None:
    began = time.monotonic()
    routed = lay(workspace, SENSOR_BOARD, *SENSOR_ROUTES)
    assert time.monotonic() - began < 8  # a preview may take 10 s
    assert clear_of_other_nets(routed)


@pytest.mark.parametrize("seed", range(6))
def test_random_boards_are_clear_or_refused(workspace: Path, seed: int) -> None:
    pick = random.Random(seed)
    spots = [(15 + 6 * x, 15 + 5 * y) for x in range(4) for y in range(3)]
    parts = [
        footprint(
            f"R{n}", f"u-{n}", at=f"{x} {y} {pick.choice([0, 90, 180, 270])}",
            nets=(pick.choice("ABCD"), pick.choice("ABCD")),
        )
        for n, (x, y) in enumerate(spots, 1)
    ]  # fmt: skip
    data = board_with(outline(10, 10, 40, 32), *parts)
    pads: dict[str, list[tuple[str, str]]] = {}
    for view in footprints(data).values():
        for pad in view.pads:
            pads.setdefault(pad.net or "", []).append((view.reference, pad.number))
    routes = [route(a, b) for net in pads.values() for a, b in zip(net, net[1:], strict=False)]
    try:
        routed = lay(workspace, data, *routes[:20])
    except DevelopmentError as refused:
        assert refused.reason == "route_blocked" and " to " in refused.detail
        assert (workspace / BOARD).read_bytes() == data
        return
    assert clear_of_other_nets(routed)


def test_a_wall_on_one_side_is_crossed_with_two_vias(workspace: Path) -> None:
    wall = (
        '\t(segment (start 20 10.2) (end 20 29.8) (width 0.3) (layer "F.Cu") (net "W")'
        ' (uuid "w"))\n'
    )
    data = board_with(
        outline(10, 10, 30, 30),
        footprint("R1", "u-r1", at="14 20", nets=("X", "A")),
        footprint("R2", "u-r2", at="26 20", nets=("A", "Y")),
        wall,
    )
    routed = lay(workspace, data, route(("R1", "2"), ("R2", "1")))
    assert len(nodes(workspace, "via")) == 2 and clear_of_other_nets(routed)

    both = data.replace(
        wall.encode(), (wall + wall.replace("F.Cu", "B.Cu").replace('"w"', '"w2"')).encode()
    )
    with pytest.raises(DevelopmentError) as refused:
        lay(workspace, both, route(("R1", "2"), ("R2", "1")))
    assert (refused.value.reason, refused.value.detail) == ("route_blocked", "R1.2 to R2.1")
    message = refusal_message(refused.value.reason, refused.value.detail)
    assert message.startswith("route_blocked: R1.2 to R2.1: this route")


def test_tracks_and_vias_keep_off_the_board_edge(workspace: Path) -> None:
    routed = lay(workspace, SENSOR_BOARD, *SENSOR_ROUTES)
    for shape in board_copper(routed):
        if shape.half is None:
            for x, y in (shape.start, shape.end):
                assert 10.5 <= x - shape.reach and x + shape.reach <= 31.5
                assert 10.5 <= y - shape.reach and y + shape.reach <= 29.5


def test_touching_agrees_with_measuring_along_the_track() -> None:
    pick = random.Random(7)

    def spot() -> tuple[float, float]:
        return pick.uniform(0, 6), pick.uniform(0, 6)

    met = 0
    for _ in range(400):
        line = Shape("A", ("F.Cu",), spot(), spot(), 0.1)
        at = spot()
        other = pick.choice(
            [
                Shape("B", ("F.Cu",), spot(), spot(), 0.15),
                Shape("B", ("F.Cu",), at, at, 0.0, (0.9, 0.3), pick.uniform(0, 360)),
            ]
        )
        along = [
            tuple(a + (b - a) * n / 2000 for a, b in zip(line.start, line.end, strict=True))
            for n in range(2001)
        ]
        gap = min(other.distance((x, y)) for x, y in along) - line.reach
        if abs(gap) > 0.01:
            assert touches(line, other) is (gap < 0)
            met += gap < 0
    assert 40 < met < 360


def test_a_turned_pad_is_measured_as_kicad_draws_it() -> None:
    long_pad = Shape("N", ("F.Cu",), (0, 0), (0, 0), 0.0, (2.0, 0.5), 90.0)
    assert long_pad.distance((0, 3)) == pytest.approx(1.0)
    assert long_pad.distance((3, 0)) == pytest.approx(2.5)
    slanted = Shape("N", ("F.Cu",), (0, 0), (0, 0), 0.0, (2.0, 0.1), 45.0)
    assert slanted.distance((1, -1)) < 0 < slanted.distance((1, 1))  # KiCad turns y up


def test_a_custom_pad_counts_everything_it_draws() -> None:
    # Live 2026-12-23: a solder jumper's pads are custom shapes around a 1 x 0.5 mm anchor.
    drawn = (
        '(pad "1" smd custom (at -0.825 0) (size 1 0.5) (layers "F.Cu") (primitives'
        " (gr_circle (center 0 0.25) (end 0.5 0.25) (width 0) (fill yes))"
        " (gr_poly (pts (xy 0.6 -0.75) (xy 0 -0.75) (xy 0 0.75)) (width 0.1) (fill yes)))"
    )
    plain = (
        '(pad "1" smd roundrect (at -0.825 0) (size 0.8 0.95) (layers "F.Cu" "F.Mask" "F.Paste")'
    )
    part = footprint("R1", "u-r1")
    assert plain in part
    pad = next(s for s in board_copper(board_with(part.replace(plain, drawn))) if s.net == "N1")
    assert pad.half == pytest.approx((0.65, 0.8))


@pytest.mark.parametrize(
    "case", ["huge outline", "huge copper", "far pad", "many pieces", "same piece"]
)
def test_a_hostile_board_is_refused_quickly(workspace: Path, case: str) -> None:
    parts = [
        footprint("R1", "u-r1", at="14 20", nets=("X", "A")),
        footprint("R2", "u-r2", at="26 20", nets=("A", "Y")),
    ]

    def segment(n: int, end: str = "900 900", width: int = 900) -> str:
        return (
            f'\t(segment (start 0 0) (end {end}) (width {width}) (layer "F.Cu") (net "W")'
            f' (uuid "s{n}"))\n'
        )

    data = {
        "huge outline": board_with(outline(0, 0, 1e7, 1e7), *parts),
        "huge copper": board_with(outline(0, 0, 600, 600), *parts, *map(segment, range(60))),
        "far pad": board_with(
            outline(0, 0, 100, 100), parts[0], parts[1].replace("26 20", "1e8 20")
        ),
        "many pieces": board_with(
            outline(0, 0, 100, 100), *parts, *(segment(n, "1 1", 1) for n in range(5001))
        ),
        "same piece": board_with(
            outline(0, 0, 60, 60), *parts, *(segment(n, "0 0", 200 + n % 90) for n in range(4900))
        ),
    }[case]
    began = time.process_time()  # the work itself, however busy the machine is
    for extra in ([], [{"x_mm": 20, "y_mm": 20}]):
        if case == "huge outline" and extra:
            continue  # given waypoints need no search
        with pytest.raises(DevelopmentError):
            lay(workspace, data, route(("R1", "2"), ("R2", "1"), *extra))
    assert time.process_time() - began < 8


def test_a_repeated_plan_is_not_searched_again(workspace: Path) -> None:
    (workspace / BOARD).write_bytes(SENSOR_BOARD)
    first = call(*SENSOR_ROUTES, data=SENSOR_BOARD, dry_run=True)
    began = time.monotonic()
    assert call(*SENSOR_ROUTES, data=SENSOR_BOARD, dry_run=True) == first
    assert time.monotonic() - began < 0.3


def test_a_via_keeps_its_own_copper_from_the_edge(workspace: Path) -> None:
    """It used to keep only the track's half-width, short of KiCad's 0.5 mm edge clearance."""
    data = board_with(
        outline(10, 10, 30, 30),
        footprint("R1", "u-r1", at="14 10.7", nets=("X", "A")),
        footprint("R2", "u-r2", at="26 10.7", nets=("A", "Y")),
        '\t(segment (start 20 10.2) (end 20 29.8) (width 0.3) (layer "F.Cu") (net "W")'
        ' (uuid "w"))\n',
    )
    lay(workspace, data, route(("R1", "2"), ("R2", "1")))
    vias = nodes(workspace, "via")
    assert len(vias) == 2
    for node in vias:
        assert float(value(children(node, "at")[0], 2)) - 0.3 >= 10.5 - 1e-6


def staged(*extra: str) -> bytes:
    """J1 on the board, J2 still parked below its outline."""
    return board_with(
        outline(0, 0, 30, 30),
        footprint("J1", "u1", at="10 10", nets=("SIG", None)),
        footprint("J2", "u2", at="20 40", nets=("SIG", None)),
        *extra,
    )


def test_a_pad_off_the_board_is_refused_by_name(workspace: Path) -> None:
    """The path was drawn straight from the board's edge to it, through whatever lay between."""
    wall = '\t(segment (start 5 35) (end 35 35) (width 0.2) (layer "F.Cu") (net "G") (uuid "s"))\n'
    data = staged(wall)
    (workspace / BOARD).write_bytes(data)
    with pytest.raises(DevelopmentError) as refused:
        call(route(("J1", "1"), ("J2", "1")), data=data)
    assert refused.value.reason == "route_blocked"
    assert "J2.1 is off the board" in str(refused.value.detail)


@pytest.mark.parametrize("at", ["20.4 20.3", "20.65 20.5", "20.2 20.45"])
def test_the_stub_from_a_pad_to_a_coarse_grid_never_shorts(workspace: Path, at: str) -> None:
    """On a big board the cells are 1 mm apart, wider than the pads of a sensor."""
    data = board_with(
        outline(0, 0, 600, 600),
        sensor(at),
        footprint("R1", "u-r1", at="40 16", nets=("VDD", "SDA")),
        footprint("R2", "u-r2", at="40 24", nets=("VDD", "SCL")),
    )
    for ends in (
        (("U1", "3"), ("R1", "2")),
        (("U1", "4"), ("R2", "2")),
        (("U1", "2"), ("R1", "1")),
    ):
        try:
            copper = board_copper(lay(workspace, data, route(*ends)))
        except DevelopmentError as refused:
            assert refused.reason == "route_blocked"
            continue
        laid = [shape for shape in copper if shape.half is None]
        assert not any(touches(line, other) for line in laid for other in copper)


def test_a_search_that_takes_too_long_stops(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A preview that overruns the cloud's 10 seconds is lost, whatever the step count."""
    monkeypatch.setattr(board_tracks, "SEARCH_S", 0.0)
    (workspace / BOARD).write_bytes(SENSOR_BOARD)
    with pytest.raises(DevelopmentError, match="search_too_long"):
        call(*SENSOR_ROUTES, data=SENSOR_BOARD)
