"""Showing a committed build in the FreeCAD window (cosmetic, GUI only).

Pure over the `FreeCADGui` object it is handed, so it is unit-tested with a fake. A design built
into a NEW document opens isometric and fitted (FreeCAD's default top view showed the part
flat-on); an edit to an existing document keeps the person's camera and is only fitted. A GUI
failure never fails the build: the transaction is already committed.
"""

from __future__ import annotations

from typing import Any


def show_result(gui: Any | None, document: str, *, created: bool) -> None:
    if gui is None:
        return
    try:
        if created:
            gui.getDocument(document).activeView().viewIsometric()
        gui.SendMsgToActiveView("ViewFit")
    except Exception:  # noqa: BLE001 - cosmetic only; the build is already committed
        return
