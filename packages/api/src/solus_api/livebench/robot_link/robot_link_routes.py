"""SOLUSDEV-330 P10: the robot link's one router (P10 spec 1.13), mounted by
`bench_app_wiring.mount_bench_routers` right after the scene's. P10-15 mounts R5, the downstream
stream socket; P10-20 mounts R1 to R4 (`pull_routes`), the leftovers read and a run's robot copy."""

from __future__ import annotations

from typing import Final

from fastapi import APIRouter

from solus_api.livebench.robot_link.link_media_socket import robot_stream_socket
from solus_api.livebench.robot_link.pull_routes import pull_router

ROBOT_STREAM_PATH: Final = "/ws/v1/bench/sessions/{session_id}/streams/{stream_id}"

robot_link_router = APIRouter()
robot_link_router.add_api_websocket_route(ROBOT_STREAM_PATH, robot_stream_socket)
robot_link_router.include_router(pull_router)
