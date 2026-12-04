"""The one place the add-on imports FreeCAD's modules.

They are loaded by name (`importlib`) and typed `Any`: FreeCAD ships no stubs, and the tests install
a fake shim in `sys.modules` before importing the add-on. Importing this module outside FreeCAD (and
without a shim) raises ImportError, which is the intended failure.
"""

from __future__ import annotations

import importlib
from typing import Any

App: Any = importlib.import_module("FreeCAD")
Part: Any = importlib.import_module("Part")
PartDesign: Any = importlib.import_module("PartDesign")
Sketcher: Any = importlib.import_module("Sketcher")


def gui() -> Any | None:
    """`FreeCADGui` when FreeCAD runs with a GUI, else None (freecadcmd, headless servers)."""
    if not getattr(App, "GuiUp", 0):
        return None
    return importlib.import_module("FreeCADGui")


def vector(x: float, y: float, z: float) -> Any:
    return App.Vector(x, y, z)
