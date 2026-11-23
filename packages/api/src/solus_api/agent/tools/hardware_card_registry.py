"""SOLUSDEV-326 P7-T5 — where SOL's hardware reads and cards are registered.

Moved out of `hardware_onboarding` (the reads) and `hardware_cards` (the cards), which re-export
every name here. This module imports the tool classes lazily, so neither import order can cycle;
the card names are spelled here for the same reason (`test_hardware_card_registry` holds them
equal to the constants in `hardware_cards`).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.tools.registry import ToolRegistry

if TYPE_CHECKING:
    from solus_api.graph.live import LiveHub
    from solus_api.hardware.sketch_sources import SketchSources

#: Every card tool. New cards go BEFORE the five SSH host cards, which `test_hardware_cards` pins
#: last (`hardware_host_cards.HOST_CARDS` imports `hardware_cards`, so the names are spelled).
HARDWARE_CARDS: Final = (
    "hardware.add_parts",
    "hardware.add_connection",
    "hardware.apply_evidence",
    "hardware.link_part",
    "hardware.import_definition",
    "hardware.set_in_graph",
    "hardware.bus_write",
    "hardware.run_guided",
    "hardware.guided_step",
    "hardware.save_calibration",
    "hardware.run_routine",
    "hardware.add_board",
    "hardware.port_busy",
    "hardware.connect_host",
    "hardware.install_agent",
    "hardware.approve_host_folder",
    "hardware.write_host_file",
    "hardware.restart_host_service",
)


@dataclass(frozen=True, slots=True)
class RoutineHost:
    """The app state `hardware.run_routine` needs (the registry builder has no request to read it
    from): the live sessions, the runs capture manager, the artifact store and its TTL."""

    bench_sessions: Any
    captures: Any
    artifacts: Any
    ttl_seconds: int


def register_hardware_cards(
    registry: ToolRegistry,
    sessions: async_sessionmaker[AsyncSession],
    project_id: uuid.UUID,
    *,
    user_id: uuid.UUID,
    local: Any,
    hub: LiveHub,
    bus_writes: bool = False,
    routine_host: RoutineHost | None = None,
) -> None:
    """The six card tools and the nine host tools (the connect card is what makes the reads
    useful), as `user_id` in `project_id`, publishing through the app's `hub`; with `bus_writes`
    (Q6, `SOLUS_HARDWARE_BUS_WRITES`) the servo-bus tools too, and with a `routine_host` (the app's
    own state, set only where a watcher runs) the motion-routine tools."""
    from solus_api.agent.tools.hardware_board_card import AddBoard
    from solus_api.agent.tools.hardware_busy_card import PortBusy
    from solus_api.agent.tools.hardware_cards import AddConnection, AddParts
    from solus_api.agent.tools.hardware_graph_cards import GRAPH_CARDS
    from solus_api.agent.tools.hardware_host_cards import register_host_cards
    from solus_api.agent.tools.hardware_hosts import register_host_reads

    for card in (AddParts, AddConnection, *GRAPH_CARDS, AddBoard, PortBusy):
        registry.register(card(sessions, project_id, user_id, local, hub))
    register_host_reads(registry, sessions, project_id, user_id=user_id, local=local)
    register_host_cards(registry, sessions, project_id, user_id=user_id, local=local, hub=hub)
    if bus_writes:
        _register_bus_tools(
            registry, sessions, project_id, user_id=user_id, local=local, hub=hub, host=routine_host
        )


def _register_bus_tools(
    registry: ToolRegistry,
    sessions: async_sessionmaker[AsyncSession],
    project_id: uuid.UUID,
    *,
    user_id: uuid.UUID,
    local: Any,
    hub: LiveHub,
    host: RoutineHost | None,
) -> None:
    """The write cards, the routine card, the two server-driven rows (step, routine) and the
    calibration-file read (P7, P8)."""
    from solus_api.agent.tools.hardware_bus_write import BusWrite
    from solus_api.agent.tools.hardware_calibration import SaveCalibration
    from solus_api.agent.tools.hardware_calibration_file import build_calibration_file_tool
    from solus_api.agent.tools.hardware_guided import RunGuided
    from solus_api.agent.tools.hardware_guided_step import GuidedStepTool
    from solus_api.agent.tools.hardware_routine import RunHardwareRoutine
    from solus_api.agent.tools.hardware_routine_running import RoutineRunningTool

    for card in (BusWrite, RunGuided, SaveCalibration):
        registry.register(card(sessions, project_id, user_id, local, hub))
    registry.register(GuidedStepTool(sessions, project_id, user_id))
    if host is not None:  # the same condition that ends routines at shutdown: a watcher runs
        registry.register(
            RunHardwareRoutine(
                sessions,
                project_id,
                user_id,
                local,
                hub,
                bench_sessions=host.bench_sessions,
                captures=host.captures,
                artifacts=host.artifacts,
                ttl_seconds=host.ttl_seconds,
            )
        )
        registry.register(RoutineRunningTool(sessions, project_id, user_id))
    registry.register(
        build_calibration_file_tool(
            sessions=sessions, project_id=project_id, user_id=user_id, local=local
        )
    )


def register_hardware_tools(
    registry: ToolRegistry,
    sessions: async_sessionmaker[AsyncSession],
    project_id: uuid.UUID,
    *,
    user_id: uuid.UUID,
    local: Any,
    hub: LiveHub | None = None,
    sketches: SketchSources | None = None,
    bus_writes: bool = False,
    routine_host: RoutineHost | None = None,
) -> None:
    """The hardware reads, as `user_id` in `project_id`, over this API's local runner; with the
    app's `hub` to publish through, the card tools too (P2-T5, `hardware_cards`). `sketches`
    reads the member's workspace sketches for `inspect_device` (P5-T11); `bus_writes` adds the
    servo-bus tools (P7-T13)."""
    from solus_api.agent.tools.hardware_board import BoardPinMap, CheckFirmwareAgainstBoard
    from solus_api.agent.tools.hardware_onboarding import (
        ExpectedParts,
        InspectDevice,
        ListDevices,
        ListParts,
        ReadEvidence,
        SearchLibrary,
    )

    reads = (
        ListDevices,
        InspectDevice,
        ExpectedParts,
        ListParts,
        ReadEvidence,
        SearchLibrary,
        BoardPinMap,
        CheckFirmwareAgainstBoard,
    )
    for read in reads:
        tool = read(sessions, project_id, user_id, local)
        if isinstance(tool, InspectDevice):
            tool.sketches = sketches
        registry.register(tool)
    if hub is not None:
        register_hardware_cards(
            registry,
            sessions,
            project_id,
            user_id=user_id,
            local=local,
            hub=hub,
            bus_writes=bus_writes,
            routine_host=routine_host,
        )


__all__ = [
    "HARDWARE_CARDS",
    "RoutineHost",
    "register_hardware_cards",
    "register_hardware_tools",
]
