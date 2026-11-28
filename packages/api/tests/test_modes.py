# SOLUSDEV-200 (SOLX-01) — the Guide/Do action-mode layer. Guide explains and
# points; Do operates the tool. The property under test is structural: in Guide
# mode the dispatch closure a runner holds refuses mutating tools BEFORE the
# (already gated) dispatcher is even reached, so "Guide never dispatches a
# mutation" is unwritable rather than merely forbidden. Do mode passes through
# to the CTR-03 gate untouched — the mode layer composes OUTSIDE the gate and
# cannot weaken it.
from __future__ import annotations

import dataclasses
import logging
from typing import Any

import pytest
from solus_api.agent.modes import ActionMode, build_mode_dispatch
from solus_api.agent.runtime import AgentRunContext, build_dispatch
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import (
    ToolCall,
    ToolDescriptor,
    ToolErrorCode,
    ToolResult,
)
from solus_api.agent.tools.tool import InProcessTool
from solus_api.agent.turn_context import bind_action_mode, current_action_mode

MUTATING = ToolDescriptor(
    name="onshape.set_variable",
    description="Change a Variable Studio value.",
    params={"type": "object", "properties": {"name": {"type": "string"}}},
    returns={"type": "object"},
    requires_confirmation=True,
)
READ_ONLY = ToolDescriptor(
    name="onshape.get_variables",
    description="Read variables.",
    params={"type": "object", "properties": {}},
    returns={"type": "object"},
)


def _registry(executed: list[str]) -> ToolRegistry:
    async def mutate(args: dict[str, Any]) -> dict[str, Any]:
        executed.append("mutate")
        return {"changed": True}

    async def read(args: dict[str, Any]) -> dict[str, Any]:
        executed.append("read")
        return {"variables": []}

    registry = ToolRegistry()
    registry.register(InProcessTool(MUTATING, mutate))
    registry.register(InProcessTool(READ_ONLY, read))
    return registry


def _mode_dispatch(mode: ActionMode, executed: list[str]):  # type: ignore[no-untyped-def]
    registry = _registry(executed)
    return build_mode_dispatch(mode, (MUTATING, READ_ONLY), build_dispatch(registry, None))


async def test_guide_never_dispatches_a_mutation() -> None:
    executed: list[str] = []
    dispatch = _mode_dispatch(ActionMode.GUIDE, executed)
    result = await dispatch(ToolCall(tool="onshape.set_variable", args={"name": "width"}))
    assert executed == []  # the acceptance line, verbatim
    assert result.ok is False
    assert result.error is not None
    assert result.error.code is ToolErrorCode.UNAUTHORIZED
    assert "guide" in result.error.message.lower()
    # SOLUSDEV-327 removed the Guide|Build switch: the refusal names no mode to switch to.
    assert "Build mode" not in result.error.message
    assert "switch" not in result.error.message.lower()
    assert "instead of running it" in result.error.message
    assert "Do mode" not in result.error.message
    assert result.error.retryable is False


async def test_guide_dispatches_read_only_tools() -> None:
    executed: list[str] = []
    dispatch = _mode_dispatch(ActionMode.GUIDE, executed)
    result = await dispatch(ToolCall(tool="onshape.get_variables", args={}))
    assert executed == ["read"]
    assert result.ok is True


async def test_do_mode_still_hits_the_confirmation_gate() -> None:
    # Do mode is not a bypass: the mode layer wraps the ALREADY-gated dispatch,
    # so a mutating call in Do mode reaches the CTR-03 gate (flat refusal here,
    # park when a ParkFn is wired) and the tool still never runs unconfirmed.
    executed: list[str] = []
    dispatch = _mode_dispatch(ActionMode.DO, executed)
    result = await dispatch(ToolCall(tool="onshape.set_variable", args={"name": "width"}))
    assert executed == []
    assert result.ok is False
    assert result.error is not None
    assert result.error.code is ToolErrorCode.UNAUTHORIZED
    assert "confirmation" in result.error.message


async def test_do_mode_dispatches_read_only_tools() -> None:
    executed: list[str] = []
    dispatch = _mode_dispatch(ActionMode.DO, executed)
    result = await dispatch(ToolCall(tool="onshape.get_variables", args={}))
    assert executed == ["read"]
    assert result.ok is True


async def test_unknown_tool_falls_through_to_the_dispatcher() -> None:
    # A tool the mode layer has no descriptor for is not silently trusted as
    # read-only forever — it falls through to the gated dispatcher, whose
    # registry answers NOT_FOUND. Nothing runs.
    executed: list[str] = []
    dispatch = _mode_dispatch(ActionMode.GUIDE, executed)
    result = await dispatch(ToolCall(tool="no.such_tool", args={}))
    assert executed == []
    assert result.ok is False


async def test_every_action_is_logged_with_its_mode(caplog: pytest.LogCaptureFixture) -> None:
    # Acceptance: "the chosen mode is explicit and logged per action" — and the
    # agent-tool contract assigns `agent.tool_invoked` emission to the SOL loop.
    # §7: identifiers and outcomes only, never argument values.
    executed: list[str] = []
    dispatch = _mode_dispatch(ActionMode.GUIDE, executed)
    with caplog.at_level(logging.INFO, logger="solus.agent.modes"):
        await dispatch(ToolCall(tool="onshape.set_variable", args={"name": "SECRET-ARG"}))
        await dispatch(ToolCall(tool="onshape.get_variables", args={}))
    events = [r for r in caplog.records if r.message.startswith("agent.tool_invoked")]
    assert len(events) == 2
    refused, dispatched = events[0].message, events[1].message
    assert "mode=guide" in refused
    assert "tool=onshape.set_variable" in refused
    assert "mode_refused=True" in refused
    assert "mode_refused=False" in dispatched
    assert "SECRET-ARG" not in refused and "SECRET-ARG" not in dispatched


def test_run_context_carries_an_explicit_action_mode_defaulting_to_guide() -> None:
    fields = {f.name: f for f in dataclasses.fields(AgentRunContext)}
    assert "action_mode" in fields
    assert fields["action_mode"].default is ActionMode.GUIDE
    # The structural-gate invariants hold unchanged.
    assert "registry" not in fields
    assert {"tools", "dispatch"} <= set(fields)


# SOLUSDEV-319 G1: Live Bench's direct writes are not `requires_confirmation`
# (they apply at once and return inverse_ops for Undo), yet they still change
# the team's view — so Guide refuses them by a Solus-owned name set.
def _direct_write(name: str) -> ToolDescriptor:
    return ToolDescriptor(
        name=name,
        description="Direct bench view write.",
        params={"type": "object", "properties": {}},
        returns={"type": "object"},
    )


@pytest.mark.parametrize("name", ["bench_view.update_display", "bench_view.upsert_derived"])
async def test_guide_refuses_direct_write_tools(name: str) -> None:
    from solus_api.agent.modes import DIRECT_WRITE_TOOLS

    assert name in DIRECT_WRITE_TOOLS
    executed: list[str] = []

    async def write(args: dict[str, Any]) -> dict[str, Any]:
        executed.append(name)
        return {"version": 2}

    registry = ToolRegistry()
    descriptor = _direct_write(name)
    registry.register(InProcessTool(descriptor, write))
    guide = build_mode_dispatch(ActionMode.GUIDE, (descriptor,), build_dispatch(registry, None))
    do = build_mode_dispatch(ActionMode.DO, (descriptor,), build_dispatch(registry, None))

    refused = await guide(ToolCall(tool=name, args={}))
    assert executed == []
    assert refused.error is not None
    assert refused.error.code is ToolErrorCode.UNAUTHORIZED
    assert (await do(ToolCall(tool=name, args={}))).ok is True
    assert executed == [name]


def test_direct_write_tools_is_exactly_the_bench_view_direct_writes() -> None:
    from solus_api.agent.modes import DIRECT_WRITE_TOOLS

    assert frozenset({"bench_view.update_display", "bench_view.upsert_derived"}) == (
        DIRECT_WRITE_TOOLS
    )


# SOLUSDEV-330 P1-13: the mode layer binds the turn's action mode around the call it lets
# through, so a tool that changes something without a card (the bench's listen, stop and record)
# can refuse a Guide turn itself. Nothing is bound for a call the layer refuses, or after one.
class _ModeReadingTool(InProcessTool):
    """A fake that records the action mode its handler and its per-call hook each read."""

    def __init__(self, descriptor: ToolDescriptor, *, cards: bool) -> None:
        self.ran: list[str | None] = []
        self.asked: list[str | None] = []

        async def handler(args: dict[str, Any]) -> dict[str, Any]:
            self.ran.append(current_action_mode())
            return {"mode": current_action_mode()}

        async def hook(args: dict[str, Any]) -> bool:
            self.asked.append(current_action_mode())
            return cards

        super().__init__(descriptor, handler)
        self.needs_confirmation = hook


def _mode_reading_dispatch(mode: ActionMode, tool: _ModeReadingTool):  # type: ignore[no-untyped-def]
    registry = ToolRegistry()
    registry.register(tool)
    return build_mode_dispatch(
        mode, (tool.descriptor,), build_dispatch(registry, None), registry=registry
    )


@pytest.mark.parametrize(("mode", "read"), [(ActionMode.GUIDE, "guide"), (ActionMode.DO, "do")])
async def test_a_dispatched_tool_reads_the_turns_action_mode(mode: ActionMode, read: str) -> None:
    tool = _ModeReadingTool(READ_ONLY, cards=False)
    dispatch = _mode_reading_dispatch(mode, tool)

    result = await dispatch(ToolCall(tool=READ_ONLY.name, args={}))

    assert result.ok is True and result.value == {"mode": read}
    assert tool.ran == [read]
    assert current_action_mode() is None


async def test_a_refused_call_binds_no_action_mode() -> None:
    # Guide asks the per-call hook before anything is dispatched; the hook is not the call, so
    # it reads no mode, and the refusal that follows leaves none behind.
    tool = _ModeReadingTool(READ_ONLY, cards=True)
    dispatch = _mode_reading_dispatch(ActionMode.GUIDE, tool)

    result = await dispatch(ToolCall(tool=READ_ONLY.name, args={}))

    assert result.error is not None and result.error.code is ToolErrorCode.UNAUTHORIZED
    assert "guide" in result.error.message.lower()
    assert tool.asked == [None] and tool.ran == []
    assert current_action_mode() is None


async def test_a_statically_refused_call_never_reaches_the_dispatcher() -> None:
    reached: list[str | None] = []

    async def inner(call: ToolCall) -> ToolResult:
        reached.append(current_action_mode())
        return ToolResult.success(call.call_id, {})

    dispatch = build_mode_dispatch(ActionMode.GUIDE, (MUTATING, READ_ONLY), inner)

    refused = await dispatch(ToolCall(tool=MUTATING.name, args={"name": "width"}))
    passed = await dispatch(ToolCall(tool=READ_ONLY.name, args={}))

    assert refused.ok is False and passed.ok is True
    assert reached == ["guide"]  # only the call that was let through
    assert current_action_mode() is None


async def test_a_dispatch_that_raises_leaves_no_action_mode_bound() -> None:
    async def inner(call: ToolCall) -> ToolResult:
        raise RuntimeError(f"the dispatcher failed in {current_action_mode()}")

    dispatch = build_mode_dispatch(ActionMode.DO, (READ_ONLY,), inner)

    with pytest.raises(RuntimeError, match="failed in do"):
        await dispatch(ToolCall(tool=READ_ONLY.name, args={}))
    assert current_action_mode() is None


async def test_the_mode_layer_restores_the_binding_it_found() -> None:
    # A caller that bound a mode itself (a tool test, a nested dispatch) gets it back.
    tool = _ModeReadingTool(READ_ONLY, cards=False)
    dispatch = _mode_reading_dispatch(ActionMode.DO, tool)

    with bind_action_mode("guide"):
        await dispatch(ToolCall(tool=READ_ONLY.name, args={}))
        assert current_action_mode() == "guide"
    assert tool.ran == ["do"]
