# mypy: ignore-errors
# ruff: noqa: N999, F821
"""FreeCAD runs this file at start (GUI and freecadcmd) with no package context.

It only registers the add-on package, which the installer puts in `solus_freecad_addon/` next to
this file (`build_addon.py`), under that private name, loaded by file path. Only FreeCAD's entry
files sit at the Mod folder's top level, because FreeCAD puts every Mod folder on `sys.path`. It
opens no port: the listener is started by InitGui in a GUI session.

FreeCAD exec()s this file from inside one of its own functions, so the names defined here are not
visible to functions or comprehensions defined here. The file is therefore straight-line code
with plain loops only.
"""

import importlib.util
import os
import sys

if "solus_freecad_addon" not in sys.modules:
    try:
        _solus_dirs = []
        try:
            _solus_dirs.append(os.path.dirname(os.path.abspath(__file__)))
        except NameError:  # some launch paths exec this file without __file__
            pass
        for _solus_entry in sys.path:  # plain loops: a comprehension's scope cannot see `os`
            if os.path.basename(_solus_entry.rstrip("/\\")) == "SolusFreeCAD":
                _solus_dirs.append(_solus_entry)
        _solus_package = None
        for _solus_entry in _solus_dirs:
            _solus_candidate = os.path.join(_solus_entry, "solus_freecad_addon")
            if os.path.isfile(os.path.join(_solus_candidate, "__init__.py")):
                _solus_package = _solus_candidate
                break
        if _solus_package is None:
            raise ImportError("the solus_freecad_addon package is not next to Init.py")
        _solus_spec = importlib.util.spec_from_file_location(
            "solus_freecad_addon",
            os.path.join(_solus_package, "__init__.py"),
            submodule_search_locations=[_solus_package],
        )
        _solus_module = importlib.util.module_from_spec(_solus_spec)
        sys.modules["solus_freecad_addon"] = _solus_module
        try:
            _solus_spec.loader.exec_module(_solus_module)
        except BaseException:
            del sys.modules["solus_freecad_addon"]
            raise
    except Exception as error:  # a broken add-on must never stop FreeCAD from starting
        FreeCAD.Console.PrintWarning(f"[Solus] add-on not loaded: {error}\n")
