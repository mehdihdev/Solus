"""`solus.get_view`: render the 3D view of a document to a bounded PNG with a named camera.

Needs a FreeCAD GUI (`addon_unavailable`/`gui_required` otherwise). The user's camera and selection
are restored afterwards; the PNG is written to a private temporary directory that is always
removed, and is capped at `MAX_PNG_BYTES` (one retry at half size)."""

from __future__ import annotations

import base64
import tempfile
from pathlib import Path
from typing import Any

from . import args, documents, fc, protocol

MAX_PNG_BYTES = 2 * 1024 * 1024
MIN_PX, MAX_PX = 256, 1600
DEFAULT_WIDTH, DEFAULT_HEIGHT = 1024, 768
MAX_HIGHLIGHT = 16
_VIEWS = {
    "isometric": "viewIsometric",
    "front": "viewFront",
    "back": "viewRear",
    "left": "viewLeft",
    "right": "viewRight",
    "top": "viewTop",
    "bottom": "viewBottom",
}


def _gui_required() -> protocol.AddonError:
    return protocol.AddonError(protocol.CODE_ADDON_UNAVAILABLE, {"reason": "gui_required"})


def _active_view(gui: Any, name: str) -> Any:
    try:
        gui.setActiveDocument(name)
        view = gui.ActiveDocument.ActiveView
    except Exception:  # noqa: BLE001 - a hidden document has no GUI twin
        raise _gui_required() from None
    if view is None:
        raise _gui_required()
    return view


def _select(gui: Any, doc_name: str, names: list[str]) -> list[tuple[str, str]]:
    """Select `names`; returns the previous selection so it can be restored."""
    previous = [(o.Document.Name, o.Name) for o in gui.Selection.getSelection()]
    gui.Selection.clearSelection()
    for name in names:
        gui.Selection.addSelection(doc_name, name)
    return previous


def _restore_selection(gui: Any, previous: list[tuple[str, str]]) -> None:
    gui.Selection.clearSelection()
    for doc_name, name in previous:
        gui.Selection.addSelection(doc_name, name)


def _capture(view: Any, directory: Path, width: int, height: int) -> bytes:
    target = directory / "view.png"
    view.saveImage(str(target), width, height, "Current")
    return target.read_bytes() if target.is_file() else b""


def _bounded_png(view: Any, directory: Path, width: int, height: int) -> tuple[bytes, int, int]:
    data = _capture(view, directory, width, height)
    if len(data) > MAX_PNG_BYTES:
        width, height = max(width // 2, MIN_PX), max(height // 2, MIN_PX)
        data = _capture(view, directory, width, height)
    if not data or len(data) > MAX_PNG_BYTES:
        raise protocol.op_failed("invalid_shape", op="get_view")
    return data, width, height


def get_view(params: dict[str, Any], deadline: protocol.Deadline) -> dict[str, Any]:
    args.check_keys(params, ("document",), ("view", "width_px", "height_px", "highlight"))
    name = args.doc_name(params)
    which = args.choice(params, "view", tuple(_VIEWS), "isometric")
    width = args.integer(params, "width_px", MIN_PX, MAX_PX, DEFAULT_WIDTH)
    height = args.integer(params, "height_px", MIN_PX, MAX_PX, DEFAULT_HEIGHT)
    highlight = (
        args.string_list(params, "highlight", 0, MAX_HIGHLIGHT) if "highlight" in params else []
    )
    gui = fc.gui()
    if gui is None:
        raise _gui_required()
    doc = documents.open_document(name)
    for item in highlight:
        if doc.getObject(item) is None:
            raise protocol.AddonError(protocol.CODE_OBJECT_NOT_FOUND)
    view = _active_view(gui, name)
    camera = view.getCamera()
    previous = _select(gui, name, highlight)
    try:
        getattr(view, _VIEWS[which])()
        view.fitAll()
        with tempfile.TemporaryDirectory(prefix="solus-view-") as scratch:
            data, width, height = _bounded_png(view, Path(scratch), width, height)
    finally:
        _restore_selection(gui, previous)
        view.setCamera(camera)
    return {
        "width_px": width,
        "height_px": height,
        "png_base64": base64.b64encode(data).decode("ascii"),
    }
