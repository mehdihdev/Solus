"""Fixtures shared by the add-on test modules."""

import sys
import types
from collections.abc import Iterator
from importlib import import_module

import pytest

PACKAGE = "integrations.mcp.freecad.solus.addon.SolusFreeCAD"


@pytest.fixture
def addon_modules(monkeypatch: pytest.MonkeyPatch) -> Iterator[types.ModuleType]:
    """Import `service` against fake FreeCAD modules, then forget everything that imported them."""
    for name in ("FreeCAD", "Part", "PartDesign", "Sketcher", "FreeCADGui"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    before = set(sys.modules)
    service = import_module(f"{PACKAGE}.service")
    yield service
    for name in set(sys.modules) - before:
        if name.startswith(PACKAGE):
            del sys.modules[name]
