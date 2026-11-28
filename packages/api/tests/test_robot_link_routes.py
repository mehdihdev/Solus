"""SOLUSDEV-330 P10-15 and P10-20 (P10 spec 1.13 R1 to R5): the robot-link router mounts the
downstream stream socket (R5) and the four recording routes (R1 to R4), each once, at its path."""

from __future__ import annotations

from fastapi.routing import APIRoute, APIWebSocketRoute
from solus_api.livebench.robot_link import pull_routes, robot_link_routes
from solus_api.livebench.robot_link.link_media_socket import robot_stream_socket

_TRLR_R5 = "/ws/v1/bench/sessions/{session_id}/streams/{stream_id}"
_TRLR_BENCH = "/api/v1/projects/{project_id}/bench"
_TRLR_HTTP = {
    ("GET", f"{_TRLR_BENCH}/sessions/{{session_id}}/robot-recordings"): "list_robot_recordings",
    ("POST", f"{_TRLR_BENCH}/runs/{{run_id}}/robot-recording/pull"): "pull_robot_recording",
    ("POST", f"{_TRLR_BENCH}/runs/{{run_id}}/robot-recording/cancel"): "cancel_robot_pull",
    ("DELETE", f"{_TRLR_BENCH}/runs/{{run_id}}/robot-recording"): "delete_robot_recording",
}


def test_the_router_mounts_the_stream_socket_once_at_r5s_path() -> None:
    routes = [
        route
        for route in robot_link_routes.robot_link_router.routes
        if getattr(route, "path", None) == _TRLR_R5
    ]

    assert robot_link_routes.ROBOT_STREAM_PATH == _TRLR_R5
    assert len(routes) == 1
    (route,) = routes
    assert isinstance(route, APIWebSocketRoute)
    assert route.endpoint is robot_stream_socket


def test_the_router_mounts_r1_to_r4_once_each_with_their_handlers() -> None:
    http = [r for r in robot_link_routes.robot_link_router.routes if isinstance(r, APIRoute)]
    mounted = [(method, route.path) for route in http for method in route.methods]

    assert sorted(mounted) == sorted(_TRLR_HTTP)  # once each, and nothing else
    for route in http:
        (method,) = route.methods
        assert route.endpoint is getattr(pull_routes, _TRLR_HTTP[(method, route.path)])


def test_the_router_holds_r1_to_r5_and_nothing_else() -> None:
    paths = [
        str(getattr(route, "path", "")) for route in robot_link_routes.robot_link_router.routes
    ]

    assert sorted(p for p in paths if p != _TRLR_R5) == sorted(p for _m, p in _TRLR_HTTP)
    assert paths.count(_TRLR_R5) == 1 and len(paths) == 5
