# mypy: ignore-errors
# ruff: noqa: N999, F821
"""FreeCAD runs this file at start (GUI and freecadcmd) with no package context.

It only registers the add-on package under the private name `solus_freecad_addon`, loaded by
file path so the add-on folder is never put on `sys.path` (its `inspect.py` would otherwise shadow
the standard library). It opens no port: the listener is started by InitGui in a GUI session.
"""

import importlib.util
import os
import sys

PACKAGE_NAME = "solus_freecad_addon"


def _addon_dir():
    try:
        return os.path.dirname(os.path.abspath(__file__))
    except NameError:  # FreeCAD exec()s Init.py without __file__ in some launch paths
        import inspect

        return os.path.dirname(os.path.abspath(inspect.getfile(inspect.currentframe())))


def _register():
    if PACKAGE_NAME in sys.modules:
        return
    here = _addon_dir()
    spec = importlib.util.spec_from_file_location(
        PACKAGE_NAME,
        os.path.join(here, "__init__.py"),
        submodule_search_locations=[here],
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[PACKAGE_NAME] = module
    spec.loader.exec_module(module)


try:
    _register()
except Exception as error:  # a broken add-on must never stop FreeCAD from starting
    FreeCAD.Console.PrintWarning(f"[Solus] add-on not loaded: {error}\n")
