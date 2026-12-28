"""add_tracks: same-net routes through explicit 0/45/90 degree waypoints, with layer-change vias."""

import re
from pathlib import Path
from typing import Any

import pytest

from board_support import board_with, footprint  # isort: skip
from solus.development.board_router import board_copper
from solus.development.board_structural import board_document
from solus.development.board_tracks import add_tracks
from solus.development.models import DevelopmentError, fingerprint
from solus.development.structural import children, value

BOARD = "adapter.kicad_pcb"
DATA = board_with(
    footprint("R1", "u-r1", at="10 10", nets=("A", "B")),
    footprint("R2", "u-r2", at="20 14", nets=("B", "C")),
    footprint("R3", "u-r3", at="30 10", nets=("A", None)),
    footprint("C1", "u-c1", at="20 10", layer="B.Cu", nets=("B", "A")),
)


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(tmp_path))
    (tmp_path / BOARD).write_bytes(DATA)
    return tmp_path


def route(
    start: tuple[str, str], end: tuple[str, str], *waypoints: dict[str, Any], **extra: Any
) -> dict[str, Any]:
    return {
        "start": {"reference": start[0], "pad": start[1]},
        "end": {"reference": end[0], "pad": end[1]},
        "waypoints": list(waypoints),
        **extra,
    }


def call(*routes: dict[str, Any], data: bytes = DATA, dry_run: bool = False) -> dict[str, Any]:
    return add_tracks(
        board_path=BOARD,
        expected_fingerprint=fingerprint(data),
        routes=list(routes),
        dry_run=dry_run,
    )


def clear_of_other_nets(data: bytes, least: float = 0.2) -> bool:
    """Every track and via keeps `least` from other nets' copper, sampled along its length."""
    copper = board_copper(data)
    laid = [shape for shape in copper if shape.half is None]
    return all(
        other.distance(
            (
                shape.start[0] + (shape.end[0] - shape.start[0]) * part / 200,
                shape.start[1] + (shape.end[1] - shape.start[1]) * part / 200,
            )
        )
        >= shape.reach + least - 1e-3
        for shape in laid
        for other in copper
        if other.net != shape.net and set(other.layers) & set(shape.layers)
        for part in range(201)
    )


def nodes(workspace: Path, name: str) -> list[Any]:
    return children(board_document((workspace / BOARD).read_bytes()), name)


def point(node: Any, name: str) -> tuple[float, float]:
    inner = children(node, name)[0]
    return float(value(inner, 1)), float(value(inner, 2))


# R1.2 sits at (10.825, 10); R2.1 at (19.175, 14): net B, both on F.Cu.
R1_2, R2_1 = (10.825, 10.0), (19.175, 14.0)


def test_a_45_degree_route_becomes_connected_segments_with_the_net(workspace: Path) -> None:
    result = call(route(("R1", "2"), ("R2", "1"), {"x_mm": 14.825, "y_mm": 14}))
    segments = nodes(workspace, "segment")
    assert [(point(s, "start"), point(s, "end")) for s in segments] == [
        (R1_2, (14.825, 14.0)),
        ((14.825, 14.0), R2_1),
    ]
    for segment in segments:
        assert value(children(segment, "net")[0]) == "B"
        assert value(children(segment, "layer")[0]) == "F.Cu"
        assert value(children(segment, "width")[0]) == "0.2"
    assert not nodes(workspace, "via")
    assert [c["kind"] for c in result["created"]] == ["segment", "segment"]


def test_with_no_waypoints_the_track_goes_around_another_net(workspace: Path) -> None:
    # R1.1 and R3.1 are net A at y = 10; R1.2, straight between them, is net B.
    call(route(("R1", "1"), ("R3", "1")))
    segments = nodes(workspace, "segment")
    assert point(segments[0], "start") == (9.175, 10.0)
    assert point(segments[-1], "end") == (29.175, 10.0)
    assert len(segments) > 1 and clear_of_other_nets((workspace / BOARD).read_bytes())


def test_a_given_track_through_another_net_is_refused_and_named(workspace: Path) -> None:
    good = route(("R1", "2"), ("R2", "1"), {"x_mm": 14.825, "y_mm": 14})
    short = route(("R1", "1"), ("R3", "1"), {"x_mm": 12, "y_mm": 10})
    with pytest.raises(DevelopmentError) as raised:
        call(good, short)
    assert (raised.value.reason, raised.value.detail) == ("route_blocked", "R1.1 to R3.1")
    assert (workspace / BOARD).read_bytes() == DATA


def test_a_via_waypoint_changes_layer_and_ends_on_the_pad_layer(workspace: Path) -> None:
    # R1.2 (net B, F.Cu) to C1.1 (net B, back footprint at 20,10: B.Cu pad at 19.175,10)
    call(route(("R1", "2"), ("C1", "1"), {"x_mm": 14, "y_mm": 10, "via": True}))
    segments = nodes(workspace, "segment")
    assert [value(children(s, "layer")[0]) for s in segments] == ["F.Cu", "B.Cu"]
    (via,) = nodes(workspace, "via")
    assert point(via, "at") == (14.0, 10.0)
    assert value(children(via, "size")[0]) == "0.6" and value(children(via, "drill")[0]) == "0.3"
    assert [c.value for c in children(via, "layers")[0].children[1:]] == ["F.Cu", "B.Cu"]
    assert value(children(via, "net")[0]) == "B"


def test_back_pad_start_layer_is_b_cu(workspace: Path) -> None:
    call(
        route(
            ("C1", "1"),
            ("R2", "1"),
            {"x_mm": 19.175, "y_mm": 11},
            {"x_mm": 19.175, "y_mm": 12, "via": True},
        )
    )
    layers = [value(children(s, "layer")[0]) for s in nodes(workspace, "segment")]
    assert layers == ["B.Cu", "B.Cu", "F.Cu"]


def test_width_is_honoured(workspace: Path) -> None:
    call(route(("R1", "1"), ("R3", "1"), width_mm=0.5))
    assert value(children(nodes(workspace, "segment")[0], "width")[0]) == "0.5"


def test_dry_run_previews_every_route_and_writes_nothing(workspace: Path) -> None:
    result = call(
        route(("R1", "2"), ("R2", "1"), {"x_mm": 14.825, "y_mm": 14}),
        route(("R1", "1"), ("R3", "1")),
        dry_run=True,
    )
    assert (workspace / BOARD).read_bytes() == DATA
    labels = [row["label"] for row in result["preview"]]
    assert labels[:2] == ["Route R1.2 to R2.1", "Route R1.1 to R3.1"]
    assert (
        "net B" in result["preview"][0]["after"] and "2 segments" in result["preview"][0]["after"]
    )


def test_the_plan_is_deterministic(workspace: Path) -> None:
    one = route(("R1", "1"), ("R3", "1"))
    assert call(one, dry_run=True) == call(one, dry_run=True)


def test_only_insertions_change_the_board(workspace: Path) -> None:
    call(route(("R1", "1"), ("R3", "1")))
    result = (workspace / BOARD).read_bytes()
    assert re.sub(rb"\t\(segment.*?\n", b"", result, flags=re.S) == DATA


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        (route(("R1", "1"), ("R2", "1")), "invalid_geometry"),  # nets A and B
        (route(("R1", "1"), ("R2", "1"), {"x_mm": 10, "y_mm": 10}), "invalid_geometry"),
        (route(("R2", "2"), ("R1", "1")), "invalid_geometry"),
        (route(("R3", "2"), ("R3", "1")), "invalid_geometry"),  # unconnected pad
        (route(("R1", "1"), ("R1", "1")), "invalid_geometry"),
        (route(("Q9", "1"), ("R3", "1")), "reference_not_found"),
        (route(("R1", "9"), ("R3", "1")), "not_found"),
        (route(("R1", "1"), ("R3", "1"), {"x_mm": 12, "y_mm": 11}), "invalid_geometry"),
        (route(("R1", "1"), ("R3", "1"), {"x_mm": 9.175, "y_mm": 10}), "invalid_geometry"),
        # F.Cu cannot end on a B.Cu pad
        (route(("R1", "2"), ("C1", "1"), {"x_mm": 14, "y_mm": 10}), "invalid_geometry"),
        (route(("R1", "1"), ("R3", "1"), layer="B.Cu"), "invalid_geometry"),
        (route(("R1", "1"), ("R3", "1"), width_mm=0.01), "invalid_geometry"),
        (route(("R1", "1"), ("R3", "1"), width_mm=5), "invalid_geometry"),
        (route(("R1", "1"), ("R3", "1"), width_mm=float("nan")), "invalid_geometry"),
        (
            route(("R1", "1"), ("R3", "1"), {"x_mm": 12, "y_mm": 10, "via": "yes"}),
            "unsupported_value",
        ),
        (route(("R1", "1"), ("R3", "1"), {"x_mm": 12, "y_mm": 10, "z": 1}), "unsupported_value"),
        (route(("R1", "1"), ("R3", "1"), {"x_mm": 12}), "unsupported_value"),
        (route(("R1", "1"), ("R3", "1"), {"x_mm": -1, "y_mm": 10}), "invalid_geometry"),
        (route(("bad ref", "1"), ("R3", "1")), "unsupported_value"),
        (route(("R1", "p/1"), ("R3", "1")), "unsupported_value"),
        (route(("R1", "1"), ("R3", "1"), **{"layer": "In1.Cu"}), "invalid_geometry"),
        ({"start": {"reference": "R1", "pad": "1"}}, "unsupported_value"),
        ({**route(("R1", "1"), ("R3", "1")), "extra": 1}, "unsupported_value"),
    ],
)
def test_bad_routes_are_refused_and_write_nothing(
    workspace: Path, bad: dict[str, Any], reason: str
) -> None:
    with pytest.raises(DevelopmentError) as raised:
        call(bad)
    assert raised.value.reason == reason
    assert (workspace / BOARD).read_bytes() == DATA


def test_a_via_that_never_reaches_the_end_layer_is_refused(workspace: Path) -> None:
    with pytest.raises(DevelopmentError):
        call(route(("R1", "2"), ("R2", "1"), {"x_mm": 14.825, "y_mm": 14, "via": True}))


def test_duplicate_pad_numbers_are_ambiguous(workspace: Path) -> None:
    twin = footprint("R5", "u-r5", at="40 10").replace('(pad "2"', '(pad "1"').replace("-p2", "-p3")
    data = board_with(twin, footprint("R6", "u-r6", at="50 10", nets=("N1", "N2")))
    (workspace / BOARD).write_bytes(data)
    with pytest.raises(DevelopmentError) as raised:
        call(route(("R5", "1"), ("R6", "1")), data=data)
    assert raised.value.reason == "ambiguous_target"


def test_batch_limits(workspace: Path) -> None:
    with pytest.raises(DevelopmentError):
        call()
    with pytest.raises(DevelopmentError):
        call(*[route(("R1", "1"), ("R3", "1"))] * 21)
    with pytest.raises(DevelopmentError):
        call(route(("R1", "1"), ("R3", "1"), *[{"x_mm": 12, "y_mm": 10}] * 17))


def test_stale_fingerprint_is_refused(workspace: Path) -> None:
    with pytest.raises(DevelopmentError) as raised:
        add_tracks(BOARD, "0" * 16 + (":" + "0" * 16) * 3, [route(("R1", "1"), ("R3", "1"))])
    assert raised.value.reason == "stale_plan"


@pytest.mark.parametrize(
    ("project", "width", "least"),
    [
        (None, 0.15, "0.2"),  # KiCad's own default, live 2026-12-23: 108 rule errors
        ('{"board": {"design_settings": {"rules": {"min_track_width": 0.3}}}}', 0.25, "0.3"),
        ('{"board": {"design_settings": {"rules": {"min_track_width": "x"}}}}', 0.15, "0.2"),
        ("not json", 0.15, "0.2"),
        ('{"board": {"design_settings": {"rules": {"min_track_width": 0.1}}}}', 0.15, None),
        (None, 0.2, None),
    ],
)
def test_a_track_under_the_boards_minimum_is_refused(
    workspace: Path, project: str | None, width: float, least: str | None
) -> None:
    if project is not None:
        (workspace / BOARD.replace(".kicad_pcb", ".kicad_pro")).write_text(project)
    asked = route(("R1", "1"), ("R3", "1"), width_mm=width)
    if least is None:
        assert call(asked)["changed"]
        return
    with pytest.raises(DevelopmentError) as refused:
        call(asked)
    assert (refused.value.reason, refused.value.detail) == (
        "track_too_thin",
        f"R1.1 to R3.1, at least {least} mm",
    )
    assert (workspace / BOARD).read_bytes() == DATA
