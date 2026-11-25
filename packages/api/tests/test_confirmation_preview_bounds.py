"""SOLUSDEV-330: a card's park-time preview may outlast the locked decide bound.

Live run: `create_circle_sketch` on a real imported-STEP Part Studio needs its
9.57 MB feature-spec table, and the cold park-time preview took ~10 s, so the
10 s bound refused a valid card. That bound exists (SEC-M3) because the
DECIDE-time preview runs under a FOR UPDATE row lock; park time holds no lock.
"""

import asyncio
from typing import Any

import pytest
from solus_api.agent import confirmations
from solus_api.agent.confirmations import _build_preview, _card_preview
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolDescriptor
from solus_api.agent.tools.tool import InProcessTool

MUTATING = ToolDescriptor(
    name="onshape.slow_preview",
    description="A write whose preview is slow but valid.",
    params={"type": "object", "properties": {}, "additionalProperties": True},
    returns={"type": "object"},
    requires_confirmation=True,
)
ROWS = [{"label": "Sketch", "before": None, "after": "FSR pad profile"}]


def _slow_tool(seconds: float) -> InProcessTool:
    async def slow(args: dict[str, Any]) -> list[dict[str, Any]]:
        await asyncio.sleep(seconds)
        return ROWS

    async def noop(args: dict[str, Any]) -> dict[str, Any]:
        return {}

    return InProcessTool(MUTATING, noop, preview=slow)


async def test_a_slow_valid_preview_still_parks_its_card(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(confirmations, "_PREVIEW_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(confirmations, "_PARK_PREVIEW_TIMEOUT_SECONDS", 2.0)
    registry = ToolRegistry()
    registry.register(_slow_tool(0.2))
    rows, refusal = await _card_preview(registry, ToolCall(tool=MUTATING.name, args={}))
    assert refusal is None
    assert rows == ROWS


async def test_the_locked_decide_bound_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default bound (what decide uses, under the row lock) still cuts a slow
    preview off: SEC-M3 is not relaxed."""
    monkeypatch.setattr(confirmations, "_PREVIEW_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(confirmations, "_PARK_PREVIEW_TIMEOUT_SECONDS", 2.0)
    rows = await _build_preview(_slow_tool(0.2), {})
    assert rows != ROWS


def test_the_bounds() -> None:
    assert confirmations._PREVIEW_TIMEOUT_SECONDS == 10.0
    assert confirmations._PARK_PREVIEW_TIMEOUT_SECONDS == 30.0
