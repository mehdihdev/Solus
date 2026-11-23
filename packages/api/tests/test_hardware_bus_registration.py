"""SOLUSDEV-326 P7-T13: the servo-bus tools register only on a local API with a watcher AND the
opt-in `SOLUS_HARDWARE_BUS_WRITES` (Q6, default off); `hardware.guided_step` is server-driven."""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import MagicMock

from solus_api.agent.research import SERVER_DRIVEN_TOOLS, model_visible, withhold_server_driven
from solus_api.agent.runtime import build_sol_registry
from solus_api.agent.tools.hardware_bus_names import (
    BUS_WRITE,
    CALIBRATION_FILE,
    GUIDED_STEP,
    RUN_GUIDED,
    SAVE_CALIBRATION,
)
from solus_api.agent.tools.hardware_card_registry import HARDWARE_CARDS
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolErrorCode, ToolResult
from solus_api.core.config import Settings
from solus_api.graph.live import LiveHub

P7 = (BUS_WRITE, RUN_GUIDED, GUIDED_STEP, SAVE_CALIBRATION, CALIBRATION_FILE)
DESCRIPTION_CAP, RUN_GUIDED_CAP = 300, 400


def _built(hub: bool = True, **kw: Any) -> ToolRegistry:
    return build_sol_registry(
        MagicMock(), uuid.uuid4(), user_id=uuid.uuid4(), graph_hub=LiveHub() if hub else None, **kw
    )


def _tool_names(tools: ToolRegistry) -> set[str]:
    return {d.name for d in tools.list()}


def test_the_setting_is_off_by_default() -> None:
    assert Settings.model_fields["hardware_bus_writes"].default is False


def test_the_bus_tools_need_the_setting_and_a_local_runner() -> None:
    assert not set(P7) & _tool_names(_built(hardware_local=object()))
    off = _built(hardware_local=object(), hardware_bus_writes=False)
    assert not set(P7) & _tool_names(off)
    assert not set(P7) & _tool_names(_built(hardware_bus_writes=True))  # hosted: no watcher
    assert set(P7) <= _tool_names(_built(hardware_local=object(), hardware_bus_writes=True))


def test_no_hub_means_no_bus_tools() -> None:
    tools = _built(hub=False, hardware_local=object(), hardware_bus_writes=True)
    assert not set(P7) & _tool_names(tools)


def test_card_names_sit_before_the_host_cards() -> None:
    assert HARDWARE_CARDS[6:10] == (BUS_WRITE, RUN_GUIDED, GUIDED_STEP, SAVE_CALIBRATION)
    assert CALIBRATION_FILE not in HARDWARE_CARDS  # a read-shaped tool, not a card


async def test_the_step_tool_is_server_driven() -> None:
    assert GUIDED_STEP in SERVER_DRIVEN_TOOLS
    tools = _built(hardware_local=object(), hardware_bus_writes=True)
    assert GUIDED_STEP in _tool_names(tools)  # dispatch needs it
    assert GUIDED_STEP not in {d.name for d in model_visible(tools.list())}

    async def inner(call: ToolCall) -> ToolResult:
        raise AssertionError("a model call must never reach the step tool")

    refused = await withhold_server_driven(inner)(ToolCall(tool=GUIDED_STEP, args={}, call_id="c"))
    assert not refused.ok and refused.error is not None
    assert refused.error.code is ToolErrorCode.NOT_FOUND
    assert "No tool named" in refused.error.message


def test_descriptions_stay_within_the_prompt_budget() -> None:
    tools = _built(hardware_local=object(), hardware_bus_writes=True)
    for d in tools.list():
        if d.name in P7 and d.name != GUIDED_STEP:
            cap = RUN_GUIDED_CAP if d.name == RUN_GUIDED else DESCRIPTION_CAP
            assert len(d.description) <= cap, (d.name, len(d.description))
