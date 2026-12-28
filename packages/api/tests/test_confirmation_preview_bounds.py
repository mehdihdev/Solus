"""SOLUSDEV-330: every card preview keeps the 10 s bound (SEC-M3).

A 30 s park-time bound was tried for a real model's slow sketch preview and
reverted: the park-time preview also runs after `_pending_duplicate` takes the
conversation's FOR UPDATE row lock, so a longer bound holds that lock across
network I/O. Slow previews of large models are addressed by reusing immutable
spec downloads instead, never by widening the bound.
"""

from solus_api.agent import confirmations


def test_every_preview_keeps_the_locked_bound() -> None:
    assert confirmations._PREVIEW_TIMEOUT_SECONDS == 10.0
    assert not hasattr(confirmations, "_PARK_PREVIEW_TIMEOUT_SECONDS")


async def test_a_deterministic_preview_refusal_reaches_sol_with_its_reason() -> None:
    """SOLUSDEV-330 live run: a fastened-mate preview refused because the connectors
    were not coincident, but SOL only ever saw 'The complete routine preview is
    unavailable', so it guessed 'regenerate the assembly' every time. A tool's own
    invalid_args/not_found refusal (Solus-authored text) is passed on as the reason."""
    from typing import Any

    from solus_api.agent.confirmations import _build_preview
    from solus_api.agent.tools.shapes import ToolDescriptor, ToolErrorCode
    from solus_api.agent.tools.tool import InProcessTool, ToolException

    descriptor = ToolDescriptor(
        name="onshape.create_fastened_mate",
        description="x",
        params={"type": "object", "properties": {}, "additionalProperties": True},
        returns={"type": "object"},
        requires_confirmation=True,
    )

    async def refuse(args: dict[str, Any]) -> list[dict[str, Any]]:
        raise ToolException("Connectors are not coincident.", code=ToolErrorCode.INVALID_ARGS)

    async def noop(args: dict[str, Any]) -> dict[str, Any]:
        return {}

    tool = InProcessTool(descriptor, noop, preview=refuse)
    reasons: list[str] = []
    assert await _build_preview(tool, {}, force_complete=True, quota_failures=reasons) == []
    assert reasons == ["Connectors are not coincident."]


async def test_a_transient_preview_failure_keeps_the_generic_message() -> None:
    from typing import Any

    from solus_api.agent.confirmations import _build_preview
    from solus_api.agent.tools.shapes import ToolDescriptor, ToolErrorCode
    from solus_api.agent.tools.tool import InProcessTool, ToolException

    descriptor = ToolDescriptor(
        name="onshape.create_fastened_mate",
        description="x",
        params={"type": "object", "properties": {}, "additionalProperties": True},
        returns={"type": "object"},
        requires_confirmation=True,
    )

    async def flaky(args: dict[str, Any]) -> list[dict[str, Any]]:
        raise ToolException("upstream hiccup", code=ToolErrorCode.TOOL_ERROR, retryable=True)

    async def noop(args: dict[str, Any]) -> dict[str, Any]:
        return {}

    reasons: list[str] = []
    await _build_preview(
        InProcessTool(descriptor, noop, preview=flaky),
        {},
        force_complete=True,
        quota_failures=reasons,
    )
    assert reasons == []


async def test_a_kicad_design_refusal_reaches_sol_with_its_reason() -> None:
    """SOLUSDEV-341 live run: a new sheet was refused, SOL saw only 'preview is unavailable',
    and it gave up on the reviewed tools and wrote old-format files by hand."""
    from typing import Any

    from solus_api.agent.confirmations import _build_preview
    from solus_api.agent.tools.shapes import ToolDescriptor, ToolErrorCode
    from solus_api.agent.tools.tool import InProcessTool, ToolException

    async def refuse(args: dict[str, Any]) -> list[dict[str, Any]]:
        raise ToolException("already_exists:\nthe target exists", code=ToolErrorCode.TOOL_ERROR)

    async def noop(args: dict[str, Any]) -> dict[str, Any]:
        return {}

    descriptor = ToolDescriptor(
        name="kicad.create_schematic",
        description="x",
        params={"type": "object", "properties": {}, "additionalProperties": True},
        returns={"type": "object"},
        requires_confirmation=True,
    )
    reasons: list[str] = []
    tool = InProcessTool(descriptor, noop, preview=refuse)
    assert await _build_preview(tool, {}, force_complete=True, quota_failures=reasons) == []
    assert reasons == ["already_exists: the target exists"]
