"""The Onshape design tools (SOLUSDEV-331, ADR-047, docs/api/onshape-design.md section 2).

`onshape.inspect_part_studio` reads the workspace microversion (one call), then the Part Studio's
STEP export at that microversion through the connector's export cache (no call on a hit, one
bracketed translation on a miss), and describes every part with the local OpenCascade engine:
volume, bounding box, recognised holes and hex recesses, and the largest planar faces. That is
what SOL reads before it writes a DesignPlan.

`onshape.build_design` (a gated write) dry-runs a plan locally (one call: the microversion; the
exports and part ids come from the cache) and returns the FreeCAD dry-run shape plus the call
estimate; the approved real run re-renders the same card (it must match the approved one),
compiles the plan to native features and executes them with rollback (ADR-047.3-6, 9).

Part names come from the customer's CAD and are untrusted (CLAUDE.md section 7): single-line,
control and format characters dropped, bounded. Nothing here is logged but fixed codes.
"""

from __future__ import annotations

import json
import logging
import unicodedata
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

import httpx
from solus_contracts.design.capabilities import check_supported
from solus_contracts.design.fingerprint import plan_fingerprint
from solus_contracts.design.models import ASSEMBLY_OP_NAMES, Body, DesignPlan
from solus_contracts.design.rows import Row
from solus_contracts.design.validate import PlanValidationError, parse_plan

from solus_api.connectors.contracts import ConnectorError
from solus_api.connectors.onshape_confirmation import require_matching_preview
from solus_api.connectors.onshape_design_card import card_rows, preview_rows, row_dicts
from solus_api.connectors.onshape_design_compile import compile_plan
from solus_api.connectors.onshape_design_exec import (
    ConnectorCalls,
    OnshapeDesignError,
    execute_plan,
    microversion_fingerprint,
)
from solus_api.connectors.onshape_design_steps import CompiledPlan, DesignTarget
from solus_api.connectors.onshape_ops import OnshapeOperation, validated_id
from solus_api.design.fit_gate import refuse_misfit
from solus_api.design.types import DesignOpFailedError, LocalBuild

if TYPE_CHECKING:
    from solus_api.connectors.onshape import OnshapeConnector

logger = logging.getLogger(__name__)

PART_STUDIOS: Final = "partstudios"
ASSEMBLIES: Final = "assemblies"
MAX_INSPECT_CHARS: Final = 16_000
MAX_NAME_CHARS: Final = 64
_MAX_ISSUES: Final = 8
_ID_PROPERTY: Final = {"type": "string", "minLength": 1, "maxLength": 64}

TARGET_PARAMS: Final[dict[str, Any]] = {
    "document_id": {**_ID_PROPERTY, "description": "Onshape document id (24 hex)."},
    "workspace_id": {**_ID_PROPERTY, "description": "Workspace id (24 hex)."},
    "element_id": {**_ID_PROPERTY, "description": "Part Studio element id (24 hex)."},
}


def clean_name(value: object) -> str:
    """An ingested part name as inert text: one line, no control/format characters, bounded."""
    text = "" if value is None else str(value)
    kept = "".join(
        " " if ch in "\n\r\t" else ch for ch in text if unicodedata.category(ch)[0] != "C"
    )
    return " ".join(kept.split())[:MAX_NAME_CHARS]


async def current_microversion(
    connector: OnshapeConnector, client: httpx.AsyncClient, document_id: str, workspace_id: str
) -> str:
    return await connector._current_microversion(client, document_id, workspace_id)


async def element_step(
    connector: OnshapeConnector,
    client: httpx.AsyncClient,
    ids: tuple[str, str, str],
    *,
    collection: str,
    microversion: str,
) -> str:
    """The element's STEP text at `microversion` ("" for an empty element)."""
    document_id, workspace_id, element_id = ids
    text = await connector.design_export(
        client,
        document_id=document_id,
        workspace_id=workspace_id,
        element_id=element_id,
        collection=collection,
        microversion=microversion,
    )
    return text or ""


_PREVIEW_STOPPED: Final = (
    "The local preview did not finish ({code}); nothing was built. Try again, or narrow the "
    "plan to fewer parts."
)


async def _occ[T](work: Awaitable[T]) -> T:
    """Local OpenCascade work, in its worker process (design/occ_process.py), with the shared
    refusal mapping: unreadable export, a failed op, or a worker that stopped."""
    from solus_api.design.occ_process import OccWorkerError
    from solus_api.design.occ_step import StepError

    try:
        return await work
    except StepError as exc:
        logger.info("design export unreadable: %s", exc)
        raise ConnectorError(
            "export_unavailable", "The Part Studio export could not be read."
        ) from exc
    except DesignOpFailedError as error:
        raise _op_refusal(error) from None
    except OccWorkerError as error:
        raise ConnectorError("unavailable", _PREVIEW_STOPPED.format(code=error.code)) from None


async def _describe(step_text: str) -> list[dict[str, Any]]:
    from solus_api.design.occ_process import describe_in_process

    if not step_text:
        return []
    parts = await _occ(describe_in_process(step_text))
    return [{**part, "name": clean_name(part.get("name"))} for part in parts]


MAX_PART_FILTERS: Final = 8
_NEXT: Final = (
    "Call again with part_names (substrings of the omitted names) to describe those parts."
)


def _part_filters(args: dict[str, Any]) -> tuple[str, ...] | None:
    raw = args.get("part_names")
    if raw is None:
        return None
    if (
        not isinstance(raw, list)
        or not 0 < len(raw) <= MAX_PART_FILTERS
        or not all(isinstance(n, str) and 0 < len(n.strip()) <= MAX_NAME_CHARS for n in raw)
    ):
        raise ConnectorError(
            "config_invalid", f"part_names must be 1-{MAX_PART_FILTERS} names, each 1-64 chars."
        )
    return tuple(name.strip().casefold() for name in raw)


def _with_omitted(out: dict[str, Any], names: list[str]) -> dict[str, Any]:
    """Name the parts left out, as many as fit the cap, so SOL can ask for them by name."""
    if not names:
        return out
    listed = {**out, "omitted_count": len(names), "next": _NEXT, "omitted_parts": []}
    for name in names:
        candidate = {**listed, "omitted_parts": [*listed["omitted_parts"], name]}
        if len(json.dumps(candidate)) > MAX_INSPECT_CHARS:
            break
        listed = candidate
    return listed


def _bounded(
    microversion: str, parts: list[dict[str, Any]], filters: tuple[str, ...] | None = None
) -> dict[str, Any]:
    out: dict[str, Any] = {"microversion": microversion, "previewed_locally": True, "parts": []}
    chosen = [
        part
        for part in parts
        if filters is None or any(f in part["name"].casefold() for f in filters)
    ]
    if filters is not None:
        out["unmatched"] = len(parts) - len(chosen)
    for index, part in enumerate(chosen):
        candidate = {**out, "parts": [*out["parts"], part]}
        if len(json.dumps({**candidate, "truncated": True})) > MAX_INSPECT_CHARS * 3 // 4:
            rest = [p["name"] for p in chosen[index:]]
            return _with_omitted({**out, "truncated": True}, rest)
        out = candidate
    if not chosen:
        return _with_omitted(out, [p["name"] for p in parts])
    return out


async def _inspect(
    connector: OnshapeConnector, client: httpx.AsyncClient, args: dict[str, Any]
) -> dict[str, Any]:
    ids = (
        validated_id(args, "document_id"),
        validated_id(args, "workspace_id"),
        validated_id(args, "element_id"),
    )
    filters = _part_filters(args)
    microversion = await current_microversion(connector, client, ids[0], ids[1])
    step_text = await element_step(
        connector, client, ids, collection=PART_STUDIOS, microversion=microversion
    )
    parts = await _describe(step_text)
    return _bounded(microversion, parts, filters)


INSPECT_PART_STUDIO: Final = OnshapeOperation(
    name="onshape.inspect_part_studio",
    description=(
        "Describe every part of one Part Studio from its STEP export, measured locally (no "
        "Onshape geometry calls): volume, bounding box, holes and hex recesses (diameter, axis, "
        "centre), and the largest planar faces (normal, a point on the face, area). Use it "
        "before writing a DesignPlan for onshape.build_design: face selectors take a normal and "
        "a point from here. Returns the current microversion. A large Part Studio is truncated "
        "and lists the omitted part names: pass part_names (case-insensitive substrings) to "
        "describe only the parts you need."
    ),
    params={
        "type": "object",
        "properties": {
            **TARGET_PARAMS,
            "part_names": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": MAX_NAME_CHARS},
                "minItems": 1,
                "maxItems": MAX_PART_FILTERS,
                "description": "Only describe parts whose name contains one of these.",
            },
        },
        "required": ["document_id", "workspace_id", "element_id"],
        "additionalProperties": False,
    },
    returns={"type": "object"},
    run=_inspect,
    tags=("read",),
)

# ----------------------------------------------------------------- onshape.build_design


def _plan_refusal(error: PlanValidationError) -> ConnectorError:
    listed = "; ".join(f"{issue.path}: {issue.code}" for issue in error.issues[:_MAX_ISSUES])
    return ConnectorError(
        "config_invalid", f"The plan failed validation and nothing ran. Fix: {listed}"
    )


def _op_refusal(error: DesignOpFailedError) -> ConnectorError:
    where = f" at {error.path}" if error.path else ""
    return ConnectorError(
        "config_invalid",
        f"Operation {error.op} '{error.op_id}' failed ({error.reason}{where}) and nothing was "
        "built. Change the plan and retry.",
    )


def _parse(args: dict[str, Any]) -> tuple[DesignTarget, DesignPlan]:
    target = DesignTarget(
        document_id=validated_id(args, "document_id"),
        workspace_id=validated_id(args, "workspace_id"),
        element_id=validated_id(args, "element_id"),
        assembly_id=validated_id(args, "assembly_id", required=False) or None,
    )
    try:
        plan = parse_plan(args.get("plan"))
        check_supported(plan, "onshape")
    except PlanValidationError as error:
        raise _plan_refusal(error) from None
    has_assembly_ops = any(op.OP in ASSEMBLY_OP_NAMES for op in plan.ops)
    if has_assembly_ops != (target.assembly_id is not None):
        missing = PlanValidationError(
            "$.assembly_id", "missing_field" if has_assembly_ops else "unknown_field"
        )
        raise _plan_refusal(missing)
    return target, plan


@dataclass(frozen=True)
class _Prepared:
    microversion: str
    local: LocalBuild
    compiled: CompiledPlan
    rows: tuple[Row, ...]


async def _prepare(
    connector: OnshapeConnector, client: httpx.AsyncClient, target: DesignTarget, plan: DesignPlan
) -> _Prepared:
    """The microversion (1 call), the stored exports and part ids (cached), the local preview and
    the compiled steps: everything a dry run shows and a real run re-checks."""
    microversion = await current_microversion(
        connector, client, target.document_id, target.workspace_id
    )
    ids = (target.document_id, target.workspace_id, target.element_id)
    studio = await element_step(
        connector, client, ids, collection=PART_STUDIOS, microversion=microversion
    )
    assembly = None
    if target.assembly_id is not None:
        asm_ids = (target.document_id, target.workspace_id, target.assembly_id)
        assembly = await element_step(
            connector, client, asm_ids, collection=ASSEMBLIES, microversion=microversion
        )
    parts: dict[str, str] = {}
    if any(isinstance(op, Body) and op.existing for op in plan.ops):
        parts = await connector.design_part_ids(
            client,
            document_id=target.document_id,
            element_id=target.element_id,
            microversion=microversion,
        )
    from solus_api.design.occ_process import build_local_in_process

    local = await _occ(build_local_in_process(plan, studio, assembly))
    try:
        compiled = compile_plan(plan, local, target, parts)
    except PlanValidationError as error:
        raise _plan_refusal(error) from None
    warnings = _warnings(local)
    rows = card_rows(plan, local.metrics, warnings, compiled.call_estimate)
    return _Prepared(microversion, local, compiled, rows)


def _warnings(local: LocalBuild) -> list[str]:
    truncated = local.metrics.get("interference", {}).get("truncated") is True
    return [*local.warnings, *(["interference_truncated"] if truncated else [])]


def _fingerprint(target: DesignTarget, microversion: str) -> str:
    return microversion_fingerprint(
        document_id=target.document_id,
        workspace_id=target.workspace_id,
        element_id=target.element_id,
        assembly_id=target.assembly_id,
        microversion=microversion,
    )


def _dry_run_output(target: DesignTarget, plan: DesignPlan, prepared: _Prepared) -> dict[str, Any]:
    return {
        "dry_run": True,
        "plan_fingerprint": plan_fingerprint(plan),
        "document": {
            "name": clean_name(plan.document),
            "exists": True,
            "fingerprint": _fingerprint(target, prepared.microversion),
            "microversion": prepared.microversion,
        },
        "rows": row_dicts(prepared.rows),
        "preview": preview_rows(prepared.rows),
        "metrics": dict(prepared.local.metrics),
        "warnings": _warnings(prepared.local),
        "call_estimate": prepared.compiled.call_estimate,
    }


def _design_failure(error: OnshapeDesignError) -> ConnectorError:
    details = error.details
    if error.code == "stale_plan":
        return ConnectorError(
            "stale_state",
            "The Part Studio changed since the dry run; nothing was written. Dry-run the plan "
            "again and use its microversion.",
        )
    if error.code == "quota_insufficient":
        return ConnectorError(
            "quota_insufficient",
            f"This build needs about {details.get('needed')} Onshape API calls and "
            f"{details.get('remaining')} remain this year; nothing was written.",
        )
    if error.code == "rollback_incomplete":
        remaining = [f for f in details.get("remaining", []) if isinstance(f, str)]
        return ConnectorError(
            "rollback_incomplete",
            "The build failed and these Onshape features could not be removed; delete them in "
            f"the Part Studio: {', '.join(remaining[:_MAX_ISSUES]) or 'unknown'}.",
        )
    return ConnectorError(
        "op_failed",
        f"Operation {details.get('op', '?')} '{details.get('op_id', '?')}' failed in Onshape "
        f"({details.get('reason', 'feature_rejected')}); every feature it posted was removed "
        "and nothing was built.",
    )


async def _real_run(
    connector: OnshapeConnector,
    client: httpx.AsyncClient,
    args: dict[str, Any],
    target: DesignTarget,
    plan: DesignPlan,
) -> dict[str, Any]:
    expected = args.get("expected_microversion")
    if not isinstance(expected, str) or not expected:
        raise _plan_refusal(PlanValidationError("$.expected_microversion", "missing_field"))
    prepared = await _prepare(connector, client, target, plan)
    refuse_misfit(_warnings(prepared.local))
    require_matching_preview(preview_rows(prepared.rows))
    calls = ConnectorCalls(connector, client, rollback_connector=connector.for_rollback())
    try:
        result = await execute_plan(
            prepared.compiled,
            calls=calls,
            meter=getattr(connector, "_meter", None),
            expected_microversion=expected,
        )
    except OnshapeDesignError as error:
        logger.info("onshape design build refused: %s", error.code)
        raise _design_failure(error) from None
    microversions = result.get("microversions", {})
    return {
        "dry_run": False,
        "plan_fingerprint": plan_fingerprint(plan),
        "document": {
            "name": clean_name(plan.document),
            "microversion_before": microversions.get("before"),
            "microversion_after": microversions.get("after"),
        },
        **{key: result.get(key) for key in ("built_ops", "parts", "feature_states", "calls_used")},
    }


async def _build(
    connector: OnshapeConnector, client: httpx.AsyncClient, args: dict[str, Any]
) -> dict[str, Any]:
    target, plan = _parse(args)
    if args.get("dry_run") is True:
        return _dry_run_output(target, plan, await _prepare(connector, client, target, plan))
    return await _real_run(connector, client, args, target, plan)


async def _build_preview(
    connector: OnshapeConnector, client: httpx.AsyncClient, args: dict[str, Any]
) -> list[dict[str, Any]]:
    target, plan = _parse(args)
    prepared = await _prepare(connector, client, target, plan)
    refuse_misfit(_warnings(prepared.local))  # SOLUSDEV-332: no card for a plate that cannot fit
    return preview_rows(prepared.rows)


BUILD_DESIGN: Final = OnshapeOperation(
    name="onshape.build_design",
    description=(
        "Build a complete DesignPlan in one Onshape Part Studio (and, for insert/mate ops, one "
        "Assembly) as native features, as ONE approval card. First check it with design.dry_run "
        'and cad "onshape" (local preview, no card, one call), fix interference and failing '
        "ops, then call this once with the same plan and expected_microversion set to the dry "
        "run's document.microversion. Supported ops: body, sketch, pad, pocket, hole, fillet, "
        "chamfer, insert, mate. On any Onshape failure every posted feature is removed."
    ),
    params={
        "type": "object",
        "properties": {
            **TARGET_PARAMS,
            "assembly_id": {**_ID_PROPERTY, "description": "Assembly id, only with insert/mate."},
            "plan": {"type": "object", "description": "The DesignPlan (schema_version 1)."},
            "expected_microversion": {
                "type": "string",
                "maxLength": 64,
                "description": "document.microversion from the dry run; required to build.",
            },
            "dry_run": {"type": "boolean", "default": False},
        },
        "required": ["document_id", "workspace_id", "element_id", "plan"],
        "additionalProperties": False,
    },
    returns={"type": "object"},
    run=_build,
    requires_confirmation=True,
    preview=_build_preview,
    tags=("write", "local_dry_run"),
)

DESIGN_OPERATIONS: Final = (INSPECT_PART_STUDIO, BUILD_DESIGN)

__all__ = [
    "BUILD_DESIGN",
    "DESIGN_OPERATIONS",
    "INSPECT_PART_STUDIO",
    "MAX_INSPECT_CHARS",
    "clean_name",
    "current_microversion",
    "element_step",
]
