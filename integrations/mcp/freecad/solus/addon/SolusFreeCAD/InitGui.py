# mypy: ignore-errors
# ruff: noqa: N999, N802, F821, E402
"""FreeCAD runs this file in a GUI session. It defines the (command-less) Solus workbench FreeCAD
needs in order to load the package and starts the loopback listener once the main window exists.
`Workbench`, `Gui` and `FreeCAD` are injected into this namespace by FreeCAD."""

import sys

PACKAGE_NAME = "solus_freecad_addon"


class SolusWorkbench(Workbench):
    MenuText = "Solus"
    ToolTip = "The Solus add-on (listens on 127.0.0.1 only; no commands to run)"

    def Initialize(self):
        pass

    def GetClassName(self):
        return "Gui::PythonWorkbench"


Gui.addWorkbench(SolusWorkbench())


def _start_solus_listener():
    package = sys.modules.get(PACKAGE_NAME)
    if package is None:
        FreeCAD.Console.PrintWarning("[Solus] add-on package not loaded; listener not started\n")
        return
    try:
        sys.modules[PACKAGE_NAME + ".gui"]
    except KeyError:
        import importlib

        importlib.import_module(PACKAGE_NAME + ".gui")
    try:
        sys.modules[PACKAGE_NAME + ".gui"].start()
    except Exception as error:  # a failing add-on must never break the FreeCAD session
        FreeCAD.Console.PrintWarning(f"[Solus] listener failed to start: {error}\n")


from PySide import QtCore

QtCore.QTimer.singleShot(0, _start_solus_listener)
