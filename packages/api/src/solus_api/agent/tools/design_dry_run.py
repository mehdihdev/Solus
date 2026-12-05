"""`design.dry_run`: SOL checks a design plan itself before any card (ADR-046 item 6).

A Solus-authored read tool wrapping the live CAD build tool (first `freecad.build_design`). Solus
code forces `dry_run: true` on every call, and the advertised schema has no `dry_run` at all, so a
model can never turn it off. A dry run builds only in a hidden scratch document and writes
nothing (ADR-046.2). Only the checks come back: rows, metrics, warnings, the document state and
the plan fingerprint. The real build stays a gated write that parks the one card.

Live finding (SOLUSDEV-331): a parked card showed 1,154 mm^3 of interference that SOL never saw.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable
from typing import Any, Final, Protocol

from solus_api.agent.tools.shapes import ToolDescriptor, ToolErrorCode
from solus_api.agent.tools.tool import InProcessTool, Tool, ToolException

#: The design build tools this wraps; the first live one wins.
DESIGN_BUILD_TOOLS: Final = ("freecad.build_design",)
NAME: Final = "design.dry_run"
RESULT_CAP: Final = 12_000
_KEPT: Final = ("plan_fingerprint", "document", "rows", "metrics", "warnings")

DESCRIPTION: Final = (
    "Trial-build a complete DesignPlan with no card and nothing written: the CAD tool builds it in "
    "a hidden scratch document and returns the checks (bounding box, volume, interference with "
    "existing bodies, sketch constraint state, warnings). Call this BEFORE the build tool, fix "
    "any interference with the part it mounts to or any loose sketch, and only then call the "
    "build tool once with the same arguments: that call shows the person the one card."
)


class BuildTool(Protocol):
    @property
    def descriptor(self) -> ToolDescriptor: ...

    async def invoke(self, args: dict[str, Any]) -> Any: ...


def _params(build: BuildTool) -> dict[str, Any]:
    params = copy.deepcopy(build.descriptor.params)
    properties = params.get("properties", {})
    properties.pop("dry_run", None)
    params["required"] = [name for name in params.get("required", []) if name != "dry_run"]
    params["additionalProperties"] = False
    return params


def build_design_dry_run_tool(build: BuildTool) -> Tool:
    """The read tool over ONE live build tool, bound by Solus code."""
    descriptor = ToolDescriptor(
        name=NAME,
        description=DESCRIPTION,
        description_trusted=True,
        params=_params(build),
        returns={"type": "object"},
        requires_confirmation=False,
        result_cap=RESULT_CAP,
    )

    async def handler(args: dict[str, Any]) -> dict[str, Any]:
        forwarded = {key: value for key, value in args.items() if key != "dry_run"}
        reply = await build.invoke({**forwarded, "dry_run": True})
        if not isinstance(reply, dict) or reply.get("dry_run") is not True:
            raise ToolException(
                "The design tool did not answer with a dry run. Nothing is shown.",
                code=ToolErrorCode.TOOL_ERROR,
            )
        return {
            **{key: reply.get(key) for key in _KEPT},
            "next": f"If the checks pass, call {build.descriptor.name} once with the same "
            "arguments to show the person the card.",
        }

    return InProcessTool(descriptor, handler)


def design_dry_run_for(tools: Iterable[BuildTool]) -> Tool | None:
    """The dry-run tool over the first live design build tool, or None when none is live."""
    by_name = {tool.descriptor.name: tool for tool in tools}
    build = next((by_name[name] for name in DESIGN_BUILD_TOOLS if name in by_name), None)
    return build_design_dry_run_tool(build) if build is not None else None
