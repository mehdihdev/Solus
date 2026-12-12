"""`design.dry_run`: SOL checks a design plan itself before any card (ADR-046 item 6).

A Solus-authored read tool wrapping the live CAD build tools (`freecad.build_design`,
`onshape.build_design`; `cad` picks one, docs/api/onshape-design.md section 2). Solus
code forces `dry_run: true` on every call, and the advertised schema has no `dry_run` at all, so a
model can never turn it off. A dry run builds only in a hidden scratch document and writes
nothing (ADR-046.2). Only the checks come back: rows, metrics, warnings, the document state and
the plan fingerprint. The real build stays a gated write that parks the one card.

Live finding (SOLUSDEV-331): a parked card showed 1,154 mm^3 of interference that SOL never saw.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterable
from typing import Any, Final, Protocol

from solus_contracts.design.models import DesignPlan, PlanValidationError
from solus_contracts.design.validate import parse_plan

from solus_api.agent.tools.shapes import ToolDescriptor, ToolErrorCode
from solus_api.agent.tools.tool import InProcessTool, Tool, ToolException
from solus_api.design.fit_gate import misfit_message

#: The design build tools this wraps, by the `cad` value that picks each (in advertised order).
DESIGN_BUILD_TOOLS: Final = {"freecad": "freecad.build_design", "onshape": "onshape.build_design"}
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


def _cad_of(build: BuildTool) -> str:
    return next(cad for cad, name in DESIGN_BUILD_TOOLS.items() if name == build.descriptor.name)


def _own_fields(build: BuildTool) -> set[str]:
    return set(build.descriptor.params.get("properties", {})) - {"dry_run"}


def _params(builds: dict[str, BuildTool]) -> dict[str, Any]:
    """The union of the live tools' fields (never `dry_run`) plus `cad`; only the fields every
    live tool requires are required, since `cad` decides which tool's fields apply."""
    properties: dict[str, Any] = {}
    required: list[str] | None = None
    for build in builds.values():
        params = copy.deepcopy(build.descriptor.params)
        own = [name for name in params.get("required", []) if name != "dry_run"]
        required = own if required is None else [name for name in required if name in own]
        properties.update(
            (key, value) for key, value in params.get("properties", {}).items() if key != "dry_run"
        )
    properties["cad"] = {
        "type": "string",
        "enum": list(builds),
        "description": "The live CAD tool to trial-build with; needed when more than one is live.",
    }
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": False,
    }


def _invalid(issue: str) -> ToolException:
    return ToolException(
        f"The plan failed validation. Fix: $.cad: {issue}", code=ToolErrorCode.INVALID_ARGS
    )


def _pick(builds: dict[str, BuildTool], cad: object) -> BuildTool:
    if cad is None:
        if len(builds) != 1:
            raise _invalid("cad_required")
        return next(iter(builds.values()))
    if not isinstance(cad, str) or cad not in builds:
        raise _invalid("bad_value")
    return builds[cad]


#: Told of each plan a dry run checked, with its warnings (ADR-041 amendment 2026-12-06: SOL
#: drives Onshape's UI only for a checked plan).
OnChecked = Callable[[DesignPlan, list[str]], None]


def _report(on_checked: OnChecked | None, plan: object, warnings: object) -> None:
    if on_checked is None:
        return
    try:
        parsed = parse_plan(plan)
    except PlanValidationError:
        return  # the build accepted it, so this only guards a tool that answered loosely
    found = [w for w in warnings if isinstance(w, str)] if isinstance(warnings, list) else []
    on_checked(parsed, found)


def build_design_dry_run_tool(*live: BuildTool, on_checked: OnChecked | None = None) -> Tool:
    """The read tool over the live build tools, bound by Solus code. `cad` picks one; the call
    carries only that tool's own fields, with `dry_run` forced true."""
    builds = {_cad_of(build): build for build in live}
    descriptor = ToolDescriptor(
        name=NAME,
        description=DESCRIPTION,
        description_trusted=True,
        params=_params(builds),
        returns={"type": "object"},
        requires_confirmation=False,
        result_cap=RESULT_CAP,
    )

    async def handler(args: dict[str, Any]) -> dict[str, Any]:
        build = _pick(builds, args.get("cad"))
        own = _own_fields(build)
        forwarded = {key: value for key, value in args.items() if key in own}
        reply = await build.invoke({**forwarded, "dry_run": True})
        if not isinstance(reply, dict) or reply.get("dry_run") is not True:
            raise ToolException(
                "The design tool did not answer with a dry run. Nothing is shown.",
                code=ToolErrorCode.TOOL_ERROR,
            )
        warnings = reply.get("warnings")
        _report(on_checked, args.get("plan"), warnings)
        metrics = reply.get("metrics")
        metrics = dict(metrics) if isinstance(metrics, dict) else metrics
        fit = metrics.pop("fit", None) if isinstance(metrics, dict) else None
        found = [w for w in warnings if isinstance(w, str)] if isinstance(warnings, list) else []
        misfit = misfit_message(found)
        return {
            # SOLUSDEV-332: warnings, what to do next, then the fit, before the rest (results
            # are read through a size cap; Phase 4 M3: `next` is never cut off by a long fit).
            "warnings": warnings,
            "next": (
                f"{misfit} Do not call {build.descriptor.name} until a dry run passes."
                if misfit
                else f"If the checks pass, call {build.descriptor.name} once with the same "
                "arguments (without `cad`) to show the person the card."
            ),
            "plan_fingerprint": reply.get("plan_fingerprint"),
            "fit": fit,
            **{key: reply.get(key) for key in _KEPT if key not in ("warnings", "plan_fingerprint")},
            "metrics": metrics,
        }

    return InProcessTool(descriptor, handler)


def design_dry_run_for(
    tools: Iterable[BuildTool], on_checked: OnChecked | None = None
) -> Tool | None:
    """The dry-run tool over every live design build tool, or None when none is live."""
    by_name = {tool.descriptor.name: tool for tool in tools}
    live = [by_name[name] for name in DESIGN_BUILD_TOOLS.values() if name in by_name]
    return build_design_dry_run_tool(*live, on_checked=on_checked) if live else None
