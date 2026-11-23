"""SOLUSDEV-326 P9-T8: the board tools register on a local API only; add_board is a card (it
writes the graph, not a bus, so it is not behind SOLUS_HARDWARE_BUS_WRITES), refused in Guide."""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import MagicMock

from solus_api.agent.modes import ActionMode, build_mode_dispatch
from solus_api.agent.runtime import build_sol_registry
from solus_api.agent.tools.hardware_board import CHECK_FIRMWARE, PIN_MAP
from solus_api.agent.tools.hardware_board_card import ADD_BOARD
from solus_api.agent.tools.hardware_card_registry import HARDWARE_CARDS
from solus_api.agent.tools.hardware_host_cards import HOST_CARDS
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolResult
from solus_api.graph.live import LiveHub

READS = (PIN_MAP, CHECK_FIRMWARE)


def _built(**kw: Any) -> ToolRegistry:
    return build_sol_registry(
        MagicMock(), uuid.uuid4(), user_id=uuid.uuid4(), graph_hub=LiveHub(), **kw
    )


def _registered(registry: ToolRegistry) -> set[str]:
    return {d.name for d in registry.list()}


def test_a_cloud_api_has_none_of_the_three() -> None:
    assert not {*READS, ADD_BOARD} & _registered(_built())


def test_a_local_api_has_all_three_without_the_bus_opt_in() -> None:
    assert {*READS, ADD_BOARD} <= _registered(_built(hardware_local=object()))


def test_the_reads_are_ungated_and_the_card_is_gated() -> None:
    by_name = {d.name: d for d in _built(hardware_local=object()).list()}
    assert not any(by_name[n].requires_confirmation for n in READS)
    assert by_name[ADD_BOARD].requires_confirmation is True
    assert by_name[ADD_BOARD].consent_summary


def test_the_card_name_sits_before_the_host_cards() -> None:
    assert ADD_BOARD in HARDWARE_CARDS[:-5]
    assert tuple(HOST_CARDS) == HARDWARE_CARDS[-5:]
    assert not set(READS) & set(HARDWARE_CARDS)


async def test_add_board_is_refused_in_guide_and_never_auto_run() -> None:
    from solus_api.agent.command_auto import AUTO_TOOLS

    assert ADD_BOARD not in AUTO_TOOLS
    registry = _built(hardware_local=object())
    ran: list[str] = []

    async def inner(call: ToolCall) -> ToolResult:
        ran.append(call.tool)
        return ToolResult.success(call.call_id, {})

    guide = build_mode_dispatch(ActionMode.GUIDE, registry.list(), inner, registry=registry)
    refused = await guide(ToolCall(tool=ADD_BOARD, args={}, call_id="g"))
    assert not refused.ok and ran == []


def test_the_descriptions_are_terse() -> None:
    by_name = {d.name: d for d in _built(hardware_local=object()).list()}
    for name in (*READS, ADD_BOARD):
        assert len(by_name[name].description) <= 200, name


def test_the_board_reads_are_in_the_shared_hardware_reads() -> None:
    """Local-only like every hardware read (test_hardware_onboarding checks local vs hosted)."""
    from solus_api.agent.tools.hardware_board import CHECK_FIRMWARE, PIN_MAP
    from solus_api.agent.tools.hardware_onboarding import HARDWARE_READS

    assert {PIN_MAP, CHECK_FIRMWARE} <= set(HARDWARE_READS)
