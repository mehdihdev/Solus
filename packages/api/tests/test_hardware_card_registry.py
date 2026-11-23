"""SOLUSDEV-326 P7-T5 — hardware card/read registration lives in `hardware_card_registry`; the old
modules re-export it and the registered tool set is unchanged."""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock

from solus_api.agent.runtime import build_sol_registry
from solus_api.agent.tools import (
    ask_user,
    hardware_card_registry,
    hardware_cards,
    hardware_onboarding,
)
from solus_api.agent.tools.hardware_bus_names import (
    BUS_WRITE,
    CALIBRATION_FILE,
    GUIDED_STEP,
    ROUTINE_RUNNING,
    RUN_GUIDED,
    RUN_ROUTINE,
    SAVE_CALIBRATION,
    STOP_LABEL,
)
from solus_api.graph.live import LiveHub

#: Pinned before the split: a local runner plus a live hub.
REGISTERED = [
    "add_solus_entry",
    "apply_sim_change",
    "ask_user",
    "code.resolve_environment",
    "get_entity",
    "get_envelope",
    "get_environment_divergences",
    "get_finding",
    "get_history",
    "get_machine",
    "get_run",
    "get_sim_result",
    "hardware.add_board",
    "hardware.add_connection",
    "hardware.add_parts",
    "hardware.apply_evidence",
    "hardware.approve_host_folder",
    "hardware.board_pin_map",
    "hardware.check_firmware_against_board",
    "hardware.connect_host",
    "hardware.expected_parts",
    "hardware.find_host_code",
    "hardware.find_hosts",
    "hardware.import_definition",
    "hardware.inspect_device",
    "hardware.install_agent",
    "hardware.link_part",
    "hardware.list_devices",
    "hardware.list_parts",
    "hardware.port_busy",
    "hardware.read_evidence",
    "hardware.read_host_file",
    "hardware.restart_host_service",
    "hardware.search_library",
    "hardware.set_in_graph",
    "hardware.survey_host",
    "hardware.write_host_file",
    "search_corpus",
    "search_solus",
    "search_workspace",
    "sim.available",
    "sim.generate_model",
    "sim.map_to_parts",
    "simulate",
    "sourcing.derive_torque",
]


def test_moved_names_are_the_same_objects_through_both_paths() -> None:
    reg = hardware_card_registry
    assert hardware_cards.HARDWARE_CARDS is reg.HARDWARE_CARDS
    assert hardware_cards.register_hardware_cards is reg.register_hardware_cards
    assert hardware_onboarding.register_hardware_tools is reg.register_hardware_tools


def test_card_names_match_their_constants() -> None:
    c = hardware_cards
    head = (
        c.ADD_PARTS,
        c.ADD_CONNECTION,
        c.APPLY_EVIDENCE,
        c.LINK_PART,
        c.IMPORT_DEFINITION,
        c.SET_IN_GRAPH,
    )
    assert hardware_card_registry.HARDWARE_CARDS[:6] == head


def test_registered_tool_names_are_unchanged() -> None:
    registry = build_sol_registry(
        MagicMock(),
        uuid.uuid4(),
        user_id=uuid.uuid4(),
        hardware_local=object(),
        graph_hub=LiveHub(),
    )
    assert sorted(d.name for d in registry.list()) == REGISTERED


def test_bus_names() -> None:
    assert (BUS_WRITE, RUN_GUIDED, GUIDED_STEP, SAVE_CALIBRATION, CALIBRATION_FILE) == (
        "hardware.bus_write",
        "hardware.run_guided",
        "hardware.guided_step",
        "hardware.save_calibration",
        "hardware.calibration_file",
    )
    assert (RUN_ROUTINE, ROUTINE_RUNNING) == ("hardware.run_routine", "hardware.routine_running")
    assert STOP_LABEL == "Stop"


def test_ask_user_guard_is_public() -> None:
    assert ask_user.imitates_solus({"title": "Approve: x", "body": "b"}) is True
    assert ask_user.imitates_solus({"title": "Which port?", "primary": "Use it"}) is False
    assert not hasattr(ask_user, "_imitates_solus")
