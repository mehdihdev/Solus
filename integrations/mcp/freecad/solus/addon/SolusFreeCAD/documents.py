"""Open-document reads and the two file writes: list, fingerprint, save and export (API doc 2).

Nothing here overwrites a file unless `overwrite` was asked for, and every path is confined to the
workspace (`paths`). Saves and exports are the only functions that write."""

from __future__ import annotations

import hashlib
import importlib
import uuid
from pathlib import Path
from typing import Any

from . import args, fc, paths, protocol, state
from ._ops import fingerprint, rows

SCRATCH_PREFIX = "SolusScratch"
MAX_DOCUMENTS = 32
MAX_LABEL = 120
MAX_EXPORT_BYTES = 64 * 1024 * 1024
_EXPORT_SUFFIXES = {"fcstd": (".fcstd",), "step": (".step", ".stp"), "stl": (".stl",)}
_EXPORT_DEFAULT = {"fcstd": ".FCStd", "step": ".step", "stl": ".stl"}


def open_document(name: str) -> Any:
    doc = fc.App.listDocuments().get(name)
    if doc is None or name.startswith(SCRATCH_PREFIX):
        raise protocol.AddonError(protocol.CODE_DOCUMENT_NOT_FOUND)
    return doc


def _modified(name: str) -> bool:
    gui = fc.gui()
    if gui is None:
        return False
    try:
        return bool(gui.getDocument(name).Modified)
    except Exception:  # noqa: BLE001 - a document without a GUI twin is simply not modified
        return False


def _active_name() -> str | None:
    active = fc.App.ActiveDocument
    return None if active is None else str(active.Name)


def list_documents(params: dict[str, Any], deadline: protocol.Deadline) -> dict[str, Any]:
    args.check_keys(params, ("workspace",))
    workspace = args.string(params, "workspace")
    paths.workspace_root(workspace)
    active = _active_name()
    listed = []
    visible = [n for n in sorted(fc.App.listDocuments()) if not n.startswith(SCRATCH_PREFIX)]
    for name in visible[:MAX_DOCUMENTS]:
        doc = fc.App.listDocuments()[name]
        relative = paths.relative_to_workspace(workspace, doc.FileName)
        listed.append(
            {
                "name": name,
                "label": str(doc.Label)[:MAX_LABEL],
                "file_path": relative,
                "outside_workspace": bool(doc.FileName) and relative is None,
                "is_active": name == active,
                "object_count": len(doc.Objects),
                "modified": _modified(name),
                "fingerprint": state.document_fingerprint(doc),
            }
        )
    return {"documents": listed[:MAX_DOCUMENTS]}


def document_fingerprint(params: dict[str, Any], deadline: protocol.Deadline) -> dict[str, Any]:
    args.check_keys(params, ("document",))
    name = args.doc_name(params)
    return {"document": name, "fingerprint": state.document_fingerprint(open_document(name))}


# --- file digests --------------------------------------------------------------------------


def file_digest(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            sha.update(block)
    return str(fingerprint.format_digest(sha.hexdigest()))


def save_in_place_or_as(doc: Any, target: Path, *, in_place: bool) -> None:
    """Write the document. Any failure is `op_failed`/`save_failed`."""
    try:
        if in_place:
            doc.save()
        else:
            doc.saveAs(str(target))
    except Exception:  # noqa: BLE001 - FreeCAD raises its own exception types
        raise protocol.op_failed("save_failed", op="save") from None
    if not target.is_file():
        raise protocol.op_failed("save_failed", op="save")


# --- save_document -------------------------------------------------------------------------


def _save_target(
    workspace: str, doc: Any, params: dict[str, Any], *, dry_run: bool
) -> tuple[Path, bool, str, bool]:
    """`(target, in_place, relative, exists)` after every precondition has been checked."""
    overwrite = args.boolean(params, "overwrite", False)
    if "path" not in params:
        relative = paths.relative_to_workspace(workspace, doc.FileName)
        if relative is None:
            raise args.invalid("$.path", "save_needs_path")
        target = paths.new_file(workspace, relative, (".fcstd",), overwrite=True)
        return target, True, relative, target.exists()
    relative = args.string(params, "path")
    own = Path(fc.App.listDocuments()[doc.Name].FileName or "/")
    target = paths.new_file(
        workspace,
        relative,
        (".fcstd",),
        create_parents=None if dry_run else True,
        overwrite=overwrite or own.resolve() == (Path(workspace).resolve() / relative),
    )
    return target, False, relative, target.exists()


def _save_row(relative: str, *, in_place: bool, exists: bool) -> list[dict[str, Any]]:
    how = "in place" if in_place else ("overwrites an existing file" if exists else "new file")
    text = f"Save document {{doc}} to {relative} ({how})"
    return [{"kind": "save", "text": text}]


def save_document(params: dict[str, Any], deadline: protocol.Deadline) -> dict[str, Any]:
    args.check_keys(
        params,
        ("workspace", "document", "expected_fingerprint"),
        ("path", "overwrite", "dry_run"),
    )
    workspace = args.string(params, "workspace")
    name = args.doc_name(params)
    expected = args.fingerprint_value(params, "expected_fingerprint")
    dry_run = args.boolean(params, "dry_run", False)
    doc = open_document(name)
    if state.document_fingerprint(doc) != expected:
        raise protocol.AddonError(protocol.CODE_STALE_PLAN)
    target, in_place, relative, exists = _save_target(workspace, doc, params, dry_run=dry_run)
    if dry_run:
        text = _save_row(relative, in_place=in_place, exists=exists)[0]["text"].format(doc=name)
        preview = rows.append_rows((), [("save", text)])
        return {
            "dry_run": True,
            "document": name,
            "path": relative,
            "exists": exists,
            "would_overwrite": exists,
            "rows": [{"n": r.n, "kind": r.kind, "text": r.text} for r in preview],
        }
    deadline.check(op="save")
    save_in_place_or_as(doc, target, in_place=in_place)
    return {
        "dry_run": False,
        "document": name,
        "path": relative,
        "size_bytes": target.stat().st_size,
        "sha256": file_digest(target),
        "fingerprint": state.document_fingerprint(doc),
    }


# --- export_document -----------------------------------------------------------------------


def _export_objects(doc: Any) -> list[Any]:
    found = [obj for obj, _shape in state.solid_objects(doc)]
    if not found:
        raise protocol.AddonError(protocol.CODE_NOT_A_SOLID)
    return found


def _write_export(doc: Any, kind: str, target: Path) -> None:
    try:
        if kind == "fcstd":
            doc.saveCopy(str(target))
        elif kind == "step":
            importlib.import_module("Import").export(_export_objects(doc), str(target))
        else:
            importlib.import_module("Mesh").export(_export_objects(doc), str(target))
    except protocol.AddonError:
        raise
    except Exception:  # noqa: BLE001 - exporters raise their own exception types
        raise protocol.op_failed("save_failed", op="export") from None
    if not target.is_file():
        raise protocol.op_failed("save_failed", op="export")


def _export_target(params: dict[str, Any], workspace: str, kind: str) -> tuple[Path, str | None]:
    if "path" in params:
        relative = args.string(params, "path")
        target = paths.new_file(workspace, relative, _EXPORT_SUFFIXES[kind], create_parents=True)
        return target, relative
    directory = paths.artifact_directory(args.string(params, "artifact_dir"), workspace)
    return directory / f"{uuid.uuid4().hex}{_EXPORT_DEFAULT[kind]}", None


def export_document(params: dict[str, Any], deadline: protocol.Deadline) -> dict[str, Any]:
    args.check_keys(params, ("workspace", "document", "format"), ("path", "artifact_dir"))
    workspace = args.string(params, "workspace")
    name = args.doc_name(params)
    kind = args.choice(params, "format", tuple(_EXPORT_SUFFIXES))
    if "path" not in params and "artifact_dir" not in params:
        raise args.invalid("$.artifact_dir", "missing_field")
    doc = open_document(name)
    target, relative = _export_target(params, workspace, kind)
    _write_export(doc, kind, target)
    size = target.stat().st_size
    if size > MAX_EXPORT_BYTES:
        target.unlink(missing_ok=True)
        raise protocol.op_failed("save_failed", op="export")
    artifact = None if relative is not None else {"filename": target.name, "size_bytes": size}
    return {
        "document": name,
        "format": kind,
        "path": relative,
        "artifact": artifact,
        "size_bytes": size,
        "sha256": file_digest(target),
    }
