# SOLUSDEV-200 (SOLX-01) — the Guide/Do action-mode layer.
#
# A request resolves each action to GUIDE (explain + point, never operate) or
# DO (operate the tool through the gated dispatcher). This is a different axis
# from SolMode (ADR-016), which sets the TONE of natural-language output; the
# action mode decides whether SOL is allowed to change anything at all.
#
# The enforcement is structural, mirroring build_dispatch (CTR-03): a runner in
# Guide mode holds a dispatch closure that refuses mutating tools before the
# dispatcher is reached, so "Guide never dispatches a mutation" is unwritable
# rather than merely forbidden. The wrapper composes OUTSIDE the confirmation
# gate — Do mode passes through to the gate untouched and cannot weaken it.
#
# Every action is logged with its mode (`agent.tool_invoked`, the emission the
# agent-tool contract §7 assigns to the SOL loop): identifiers, mode, and
# outcome only — never argument values (CLAUDE.md §7). When the data-collection
# event store lands, this log call is the one place to add the event write.

from __future__ import annotations

import enum
import logging
from collections.abc import Awaitable, Callable, Iterable
from typing import Final

from solus_api.agent.dynamic_gate import registry_needs_card
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import (
    ToolCall,
    ToolDescriptor,
    ToolError,
    ToolErrorCode,
    ToolResult,
)
from solus_api.agent.turn_context import bind_action_mode

logger = logging.getLogger("solus.agent.modes")

# Structurally identical to runtime.DispatchFn; declared here (not imported)
# so the dependency stays one-directional: runtime imports modes, never back.
DispatchFn = Callable[[ToolCall], Awaitable[ToolResult]]

#: Tools that change shared state WITHOUT the confirmation gate (they apply at
#: once and hand back inverse ops for Undo), so `requires_confirmation` does not
#: mark them. Solus-owned and named explicitly: Guide refuses them too
#: (docs/api/bench-view.md §6).
DIRECT_WRITE_TOOLS: Final = frozenset({"bench_view.update_display", "bench_view.upsert_derived"})


class ActionMode(enum.StrEnum):
    """How SOL is allowed to act on this request: explain, or operate."""

    GUIDE = "guide"
    DO = "do"


def mode_refusal(call: ToolCall) -> ToolResult:
    """The Guide-mode refusal for a mutating tool. Same envelope as the
    confirmation gate's refusal so runners and the UI branch on one shape.

    It names no switch: since SOLUSDEV-327 the person has none. A Guide turn comes from
    "Show me how instead" and other screens' explain turns, read-only by design; the bench's own
    explain turn is Do (SOLUSDEV-330)."""
    return ToolResult.failure(
        call.call_id,
        ToolError(
            code=ToolErrorCode.UNAUTHORIZED,
            message=(
                f"{call.tool} changes the connected tool. Guide mode can explain "
                "the change: this turn only explains, so describe the change and its "
                "steps instead of running it. Actions needing approval still ask."
            ),
            retryable=False,
        ),
    )


def build_mode_dispatch(
    mode: ActionMode,
    descriptors: Iterable[ToolDescriptor],
    dispatch: DispatchFn,
    *,
    registry: ToolRegistry | None = None,
) -> DispatchFn:
    """Wrap an already-gated dispatcher with the action-mode policy.

    GUIDE: calls to tools whose descriptor declares `requires_confirmation`
    (the CTR-03 mutation marker), and to `DIRECT_WRITE_TOOLS`, are refused
    here — the wrapped dispatcher is never invoked for them. With a `registry`,
    a tool's per-call `needs_confirmation` hook (SOLUSDEV-322 P2-T2) is
    consulted too, so an action that would card in Build is refused here
    instead. Everything else
    flows through unchanged, including unknown tool names (the registry
    answers NOT_FOUND; unknown is not treated as read-only, it is treated as
    the dispatcher's problem).

    DO: every call flows through to the gated dispatcher; destructive tools
    still park or refuse there. The mode layer never grants anything.

    Either way the action is logged with its mode — explicit, per action.
    """
    mutating = DIRECT_WRITE_TOOLS | {d.name for d in descriptors if d.requires_confirmation}

    async def guide_refuses(call: ToolCall) -> bool:
        if call.tool in mutating:
            return True
        return registry is not None and await registry_needs_card(registry, call)

    async def let_through(call: ToolCall) -> ToolResult:
        # SOLUSDEV-330 P1-13: the tool reads the turn's mode while it runs; a refused call
        # binds nothing, and the binding is gone when the call returns or raises.
        with bind_action_mode(mode.value):
            return await dispatch(call)

    async def mode_dispatch(call: ToolCall) -> ToolResult:
        refused = mode is ActionMode.GUIDE and await guide_refuses(call)
        result = mode_refusal(call) if refused else await let_through(call)
        # §7 logging: identifiers, mode, and outcome only — never args/values.
        logger.info(
            "agent.tool_invoked tool=%s call_id=%s mode=%s ok=%s mode_refused=%s",
            call.tool,
            call.call_id,
            mode.value,
            result.ok,
            refused,
        )
        return result

    return mode_dispatch
