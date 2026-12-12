"""`solus.build`: validate a DesignPlan, trial-build it in a hidden scratch document (dry run) or
build it for real in ONE transaction (ADR-045.4, ADR-046).

Guarantees:
- the plan is re-validated here with the same `ops.validate` the fork used;
- every op recomputes and checks validity (`features.settle`);
- a failure, or a deadline that passes between ops or before the commit, aborts the whole
  transaction: the document is exactly as before (a new document is closed, never created);
- a dry run never touches the target document or its fingerprint, and always closes its scratch.
"""

from __future__ import annotations

import shutil
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import (
    args,
    documents,
    fc,
    features,
    fitting,
    paths,
    place,
    present,
    preview,
    protocol,
    sketch,
    state,
)
from ._ops import capabilities, fingerprint, models, rows, validate
from .context import BuildContext
from .selectors import SelectorError

Builder = Callable[[BuildContext, Any], None]


def _build_sketch(ctx: BuildContext, op: models.Sketch) -> None:
    sketch.build_sketch(ctx, op)


_BUILDERS: dict[type, Builder] = {
    models.Body: features.build_body,
    models.ImportStep: features.build_import_step,
    models.Sketch: _build_sketch,
    models.Pad: features.build_pad,
    models.Pocket: features.build_pocket,
    models.Hole: features.build_hole,
    models.Fillet: features.build_fillet,
    models.Chamfer: features.build_chamfer,
    models.Place: place.build_place,
}
_TRANSACTION_TITLE_MAX = 60


def _run_op(ctx: BuildContext, op: models.Op, builder: Builder) -> None:
    ctx.deadline.check(op_id=op.id, op=op.OP)
    try:
        builder(ctx, op)
    except protocol.AddonError as error:
        if error.code == protocol.CODE_OP_FAILED:
            error.details.setdefault("op_id", op.id)
            error.details.setdefault("op", op.OP)
        raise
    except SelectorError as error:
        raise protocol.op_failed(error.reason, op_id=op.id, op=op.OP) from None
    except Exception as error:  # noqa: BLE001 - FreeCAD raises its own exception types
        # Logged in FreeCAD's own console only: the client gets the stable reason, never the text.
        fc.App.Console.PrintWarning(
            f"[Solus] op {op.id} ({op.OP}) failed: {type(error).__name__}: {error}\n"
        )
        raise protocol.op_failed("recompute_failed", op_id=op.id, op=op.OP) from None


def run_ops(ctx: BuildContext) -> list[dict[str, Any]]:
    """Build every op except `save`, in order. Returns the `built_ops` list."""
    built: list[dict[str, Any]] = []
    for op in ctx.plan.ops:
        if isinstance(op, models.Save):
            continue
        _run_op(ctx, op, _BUILDERS[type(op)])
        built.append({"id": op.id, "op": op.OP, "status": "ok"})
    return built


# --- target document -----------------------------------------------------------------------


def _parse_plan(raw: Any) -> models.DesignPlan:
    try:
        plan = validate.parse_plan(raw)
        capabilities.check_supported(plan, "freecad")  # ADR-047.8: the fork checks first too
        return plan
    except models.PlanValidationError as error:
        raise protocol.AddonError(protocol.CODE_INVALID_PLAN, error.to_details()) from None


def _existing(name: str) -> Any | None:
    return fc.App.listDocuments().get(name)


def _check_guard(doc: Any | None, params: dict[str, Any]) -> str | None:
    """Exactly one of `expected_fingerprint` / `expected_absent`; `stale_plan` on a mismatch.
    Returns the target's current fingerprint (None when absent)."""
    has_fp = "expected_fingerprint" in params
    absent = args.boolean(params, "expected_absent", False)
    if has_fp == absent:
        raise args.invalid("$.expected_fingerprint", "conflicting_fields")
    if absent:
        if doc is not None:
            raise protocol.AddonError(protocol.CODE_STALE_PLAN)
        return None
    expected = args.fingerprint_value(params, "expected_fingerprint")
    current = state.document_fingerprint(doc) if doc is not None else None
    if current != expected:
        raise protocol.AddonError(protocol.CODE_STALE_PLAN)
    return current


def _has_workspace_file(doc: Any | None, workspace: str) -> bool:
    return doc is not None and paths.relative_to_workspace(workspace, doc.FileName) is not None


# --- save op -------------------------------------------------------------------------------


def _save_op(plan: models.DesignPlan) -> models.Save | None:
    return next((op for op in plan.ops if isinstance(op, models.Save)), None)


def _resolve_save(
    ctx: BuildContext, op: models.Save, *, dry_run: bool
) -> tuple[Path, bool, str, bool]:
    """`(target, in_place, relative, overwrites_own_file)`; a plan never overwrites another file."""
    own = paths.relative_to_workspace(ctx.workspace, ctx.doc.FileName)
    relative = op.path if op.path is not None else own
    if relative is None:
        raise protocol.op_failed("save_failed", op_id=op.id, op=op.OP)
    same_file = relative == own
    try:
        target = paths.new_file(
            ctx.workspace,
            relative,
            (".fcstd",),
            create_parents=None if dry_run else True,
            overwrite=same_file,
        )
    except protocol.AddonError as error:
        if error.code == protocol.CODE_FILE_EXISTS:
            raise protocol.op_failed("file_exists", op_id=op.id, op=op.OP) from None
        raise
    return target, same_file, relative, same_file and target.exists()


# --- dry run -------------------------------------------------------------------------------


def _scratch_document(source: Any | None, work_dir: Path) -> Any:
    """A hidden copy of `source` (saved state equivalent), or an empty hidden document."""
    if source is None:
        name = f"{documents.SCRATCH_PREFIX}{uuid.uuid4().hex[:8]}"
        return fc.App.newDocument(name, hidden=True)
    copy_path = work_dir / f"{documents.SCRATCH_PREFIX}{uuid.uuid4().hex[:8]}.FCStd"
    source.saveCopy(str(copy_path))
    return fc.App.openDocument(str(copy_path), True)


def _dry_run(
    plan: models.DesignPlan, doc: Any | None, workspace: str, deadline: protocol.Deadline
) -> dict[str, Any]:
    target_fp = state.document_fingerprint(doc) if doc is not None else None
    work_dir = Path(tempfile.mkdtemp(prefix="solus-dry-"))
    scratch = None
    try:
        scratch = _scratch_document(doc, work_dir)
        ctx = BuildContext(doc=scratch, workspace=workspace, plan=plan, deadline=deadline)
        run_ops(ctx)
        overwrites = _dry_run_save(ctx, plan)
        result = preview.metrics(ctx)
        card = rows.render_plan_rows(plan, document_exists=doc is not None)
        card = rows.append_rows(
            card, preview.result_rows(result, overwrites_existing_file=overwrites)
        )
        return {
            "dry_run": True,
            "plan_fingerprint": _plan_fp(plan),
            "document": {
                "name": plan.document,
                "exists": doc is not None,
                "fingerprint": target_fp,
            },
            "rows": [{"n": r.n, "kind": r.kind, "text": r.text} for r in card],
            "metrics": result,
            "warnings": preview.warnings(result, overwrites_existing_file=overwrites),
        }
    finally:
        if scratch is not None:
            fc.App.closeDocument(scratch.Name)
        shutil.rmtree(work_dir, ignore_errors=True)


def _dry_run_save(ctx: BuildContext, plan: models.DesignPlan) -> bool:
    op = _save_op(plan)
    if op is None:
        return False
    # The scratch document has no file of its own: judge the save against the real target.
    real = _existing(plan.document)
    holder = BuildContext(
        doc=real if real is not None else ctx.doc,
        workspace=ctx.workspace,
        plan=plan,
        deadline=ctx.deadline,
    )
    return _resolve_save(holder, op, dry_run=True)[3]


def _plan_fp(plan: models.DesignPlan) -> str:
    return str(fingerprint.plan_fingerprint(plan))


# --- real run ------------------------------------------------------------------------------


def _title(plan: models.DesignPlan) -> str:
    return f"Solus: {plan.title[:_TRANSACTION_TITLE_MAX]}"


def _build_in_transaction(
    ctx: BuildContext, plan: models.DesignPlan, *, created: bool
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    doc = ctx.doc
    if getattr(doc, "UndoMode", 1) == 0:
        doc.UndoMode = 1
    doc.openTransaction(_title(plan))
    try:
        built = run_ops(ctx)
        # SOLUSDEV-332: a part that cannot be screwed on as designed is never committed.
        fit = fitting.refuse_misfit(ctx)
        _hide_consumed_sketches(doc)
        ctx.deadline.check(op="commit")  # a late build rolls back instead of committing
        doc.commitTransaction()
    except BaseException:
        doc.abortTransaction()
        if created:
            fc.App.closeDocument(doc.Name)
        raise
    return built, fit


def _hide_consumed_sketches(doc: Any) -> None:
    """Hide every sketch a feature consumes, as FreeCAD's own Pad/Pocket commands do. Visibility
    is outside the document state (API doc section 9), so fingerprints are unchanged."""
    for obj in doc.Objects:
        if obj.TypeId != "Sketcher::SketchObject":
            continue
        if any(user.TypeId != "PartDesign::Body" for user in obj.InList):
            obj.Visibility = False


def _perform_save(ctx: BuildContext, op: models.Save) -> dict[str, Any]:
    target, in_place, relative, _own = _resolve_save(ctx, op, dry_run=False)
    try:
        documents.save_in_place_or_as(ctx.doc, target, in_place=in_place)
    except protocol.AddonError as error:
        error.details.update({"committed": True, "op_id": op.id, "op": op.OP})
        raise
    return {"path": relative, "size_bytes": target.stat().st_size}


def _real_run(
    plan: models.DesignPlan,
    doc: Any | None,
    workspace: str,
    deadline: protocol.Deadline,
    before: str | None,
) -> dict[str, Any]:
    created = doc is None
    target = fc.App.newDocument(plan.document) if doc is None else doc
    ctx = BuildContext(doc=target, workspace=workspace, plan=plan, deadline=deadline)
    built, fit = _build_in_transaction(ctx, plan, created=created)
    present.show_result(fc.gui(), target.Name, created=created)
    save_op = _save_op(plan)
    saved = _perform_save(ctx, save_op) if save_op is not None else None
    return {
        "dry_run": False,
        "plan_fingerprint": _plan_fp(plan),
        "document": {
            "name": plan.document,
            "fingerprint_before": before,
            "fingerprint_after": state.document_fingerprint(target),
        },
        "built_ops": built,
        "metrics": preview.metrics(ctx, fit=fit),
        "saved": saved,
    }


def build(params: dict[str, Any], deadline: protocol.Deadline) -> dict[str, Any]:
    """The `solus.build` handler."""
    args.check_keys(
        params,
        ("workspace", "plan"),
        ("expected_fingerprint", "expected_absent", "dry_run"),
    )
    workspace = args.string(params, "workspace")
    paths.workspace_root(workspace)
    plan = _parse_plan(params["plan"])
    doc = _existing(plan.document)
    before = _check_guard(doc, params)
    try:
        validate.check_document_target(plan, document_exists=_has_workspace_file(doc, workspace))
    except models.PlanValidationError as error:
        raise protocol.AddonError(protocol.CODE_INVALID_PLAN, error.to_details()) from None
    if args.boolean(params, "dry_run", False):
        return _dry_run(plan, doc, workspace, deadline)
    return _real_run(plan, doc, workspace, deadline, before)
