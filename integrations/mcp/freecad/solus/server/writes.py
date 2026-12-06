"""The two confirmed write tools. Both are dry-run capable; the real run carries the document
fingerprint the preview was computed against and the add-on refuses `stale_plan`."""

from __future__ import annotations

from typing import Any, Final

from solus_contracts.design.capabilities import check_supported
from solus_contracts.design.fingerprint import plan_fingerprint
from solus_contracts.design.models import DesignPlan, PlanValidationError
from solus_contracts.design.rows import Row, render_plan_rows
from solus_contracts.design.validate import check_workspace_path, parse_plan

from .arguments import Args, reject_non_finite
from .errors import FreeCADToolError, invalid
from .plan_input import inline_plan_schema
from .preview import card_rows, preview_rows, row_dicts
from .toolkit import (
    DOC_SCHEMA,
    FINGERPRINT_SCHEMA,
    PATH_SCHEMA,
    Parsed,
    ToolContext,
    ToolOutput,
    ToolSpec,
)

_REAL_RUN_KEYS: Final = ("document", "built_ops", "metrics", "saved")


def _bad_reply() -> FreeCADToolError:
    return FreeCADToolError("op_failed", {"reason": "bad_reply"})


def _plan_error(error: PlanValidationError) -> FreeCADToolError:
    return FreeCADToolError("invalid_plan", error.to_details())


# --- build_design --------------------------------------------------------------------------
def _parse_build(args: Args) -> Parsed:
    raw_plan = args.raw_object("plan")
    fingerprint = args.fingerprint("expected_fingerprint", required=False)
    absent = args.boolean("expected_absent", False)
    dry_run = args.boolean("dry_run", False)
    if fingerprint is None and not absent:
        raise invalid("$.expected_fingerprint", "missing_field")
    if fingerprint is not None and absent:
        raise invalid("$.expected_absent", "conflicting_fields")
    try:
        reject_non_finite(raw_plan, "$.plan")
        plan = parse_plan(raw_plan)
        check_supported(plan, "freecad")  # ADR-047.8: no assembly ops here
        render_plan_rows(plan)  # a plan that cannot be reviewed in full never runs
    except PlanValidationError as error:
        raise _plan_error(error) from None
    return {"plan": plan, "fingerprint": fingerprint, "absent": absent, "dry_run": dry_run}


def _run_build(ctx: ToolContext, parsed: Parsed) -> ToolOutput:
    plan: DesignPlan = parsed["plan"]
    payload: dict[str, Any] = {
        "workspace": str(ctx.workspace.root),
        "plan": plan.to_dict(),
        "dry_run": parsed["dry_run"],
    }
    if parsed["absent"]:
        payload["expected_absent"] = True
    else:
        payload["expected_fingerprint"] = parsed["fingerprint"]
    result = ctx.client.call("solus.build", payload)
    fingerprint = plan_fingerprint(plan)
    if parsed["dry_run"]:
        return ToolOutput(_dry_run_output(plan, fingerprint, result))
    return ToolOutput(
        {
            "dry_run": False,
            "plan_fingerprint": fingerprint,
            **{key: result.get(key) for key in _REAL_RUN_KEYS},
        }
    )


def _dry_run_output(plan: DesignPlan, fingerprint: str, result: dict[str, Any]) -> dict[str, Any]:
    document = result.get("document")
    if not isinstance(document, dict) or not isinstance(document.get("exists"), bool):
        raise _bad_reply()
    try:
        plan_rows = render_plan_rows(plan, document_exists=document["exists"])
        rows = card_rows(plan_rows, result.get("metrics"), result.get("warnings"))
    except PlanValidationError as error:
        raise _plan_error(error) from None
    return {
        "dry_run": True,
        "plan_fingerprint": fingerprint,
        "document": document,
        "rows": row_dicts(rows),
        "preview": preview_rows(rows),
        "metrics": result["metrics"],
        "warnings": result.get("warnings") or [],
    }


# --- save_document -------------------------------------------------------------------------
def _parse_save(args: Args) -> Parsed:
    return {
        "document": args.doc_name(),
        "expected_fingerprint": args.fingerprint("expected_fingerprint", required=True),
        "path": args.path("path", (".fcstd",)),
        "overwrite": args.boolean("overwrite", False),
        "dry_run": args.boolean("dry_run", False),
    }


def _run_save(ctx: ToolContext, parsed: Parsed) -> ToolOutput:
    path = parsed["path"]
    if path is not None:
        ctx.workspace.confine(path, must_exist=False)
    payload: dict[str, Any] = {
        "workspace": str(ctx.workspace.root),
        "document": parsed["document"],
        "expected_fingerprint": parsed["expected_fingerprint"],
        "overwrite": parsed["overwrite"],
        "dry_run": parsed["dry_run"],
    }
    if path is not None:
        payload["path"] = path
    result = ctx.client.call("solus.save_document", payload)
    if parsed["dry_run"]:
        return ToolOutput(_save_preview(parsed["document"], result))
    return ToolOutput({"dry_run": False, **result})


def _save_preview(document: str, result: dict[str, Any]) -> dict[str, Any]:
    path = result.get("path")
    exists, would_overwrite = result.get("exists"), result.get("would_overwrite")
    if not isinstance(exists, bool) or not isinstance(would_overwrite, bool):
        raise _bad_reply()
    if path is not None:
        try:
            check_workspace_path(path, "$.path")
        except PlanValidationError:
            raise _bad_reply() from None
    if would_overwrite:
        how = "(overwrites an existing file)"
    elif exists or path is None:
        how = "(in place)"
    else:
        how = "(new file)"
    target = "" if path is None else f" to {path}"
    row = Row(n=1, kind="save", text=f"Save document {document}{target} {how}")
    return {
        "dry_run": True,
        "document": document,
        "path": path,
        "exists": exists,
        "would_overwrite": would_overwrite,
        "rows": row_dicts((row,)),
    }


def write_tools() -> tuple[ToolSpec, ...]:
    return (
        ToolSpec(
            "build_design",
            "Build a complete DesignPlan as ONE FreeCAD transaction. Set dry_run to preview rows, "
            "metrics and the plan fingerprint without touching the document. Give exactly one of "
            "expected_fingerprint (document exists) or expected_absent true. Needs user "
            "confirmation.",
            {
                "plan": inline_plan_schema(),
                "expected_fingerprint": FINGERPRINT_SCHEMA,
                "expected_absent": {"type": "boolean", "default": False},
                "dry_run": {"type": "boolean", "default": False},
            },
            ("plan",),
            _parse_build,
            _run_build,
        ),
        ToolSpec(
            "save_document",
            "Save an open document in place or to a workspace .FCStd path; overwrites only with "
            "overwrite true. Set dry_run to preview. Needs user confirmation.",
            {
                "document": DOC_SCHEMA,
                "expected_fingerprint": FINGERPRINT_SCHEMA,
                "path": PATH_SCHEMA,
                "overwrite": {"type": "boolean", "default": False},
                "dry_run": {"type": "boolean", "default": False},
            },
            ("document", "expected_fingerprint"),
            _parse_save,
            _run_save,
        ),
    )
