"""SOLUSDEV-331 T3 - the staged (installable) add-on carries the plan IR and loads the way FreeCAD
loads it: by file path under a private package name, with no sys.path change."""

import importlib.util
import json
import sys
import types
from collections.abc import Iterator
from pathlib import Path

import pytest
from solus_contracts.design import models

from ..solus.addon import build_addon
from .freecad_paths import SOLUS_DIR


@pytest.fixture
def staged(tmp_path: Path) -> Path:
    return build_addon.stage(tmp_path / "out")


def test_stage_copies_the_addon_and_the_plan_ir(staged: Path) -> None:
    root = staged / "SolusFreeCAD"
    package = root / build_addon.PACKAGE_DIRNAME

    for name in ("Init.py", "InitGui.py", "package.xml"):
        assert (root / name).is_file(), name
    for name in ("__init__.py", "rpc.py", "executor.py", "selectors.py", "inspect.py"):
        assert (package / name).is_file(), name
    for name in ("models.py", "validate.py", "rows.py", "fingerprint.py", "plan_schema.json"):
        assert (package / "ops" / name).is_file(), name
    assert (package / "ops" / "__init__.py").is_file()


def test_the_mod_folder_top_level_holds_only_the_entry_files_and_the_package(
    staged: Path,
) -> None:
    # FreeCAD puts every Mod folder on sys.path: a top-level `selectors.py` or `inspect.py` would
    # shadow the standard library for every other add-on in the session (found live, 26.3).
    top = {entry.name for entry in (staged / "SolusFreeCAD").iterdir()}

    assert top == {"Init.py", "InitGui.py", "package.xml", build_addon.PACKAGE_DIRNAME}
    assert build_addon.PACKAGE_DIRNAME not in sys.stdlib_module_names


def test_the_staged_ops_are_byte_identical_to_the_fork_ops_and_the_contract(staged: Path) -> None:
    ops = staged / "SolusFreeCAD" / build_addon.PACKAGE_DIRNAME / "ops"
    for source in (SOLUS_DIR / "ops").iterdir():
        if source.is_file() and source.suffix == ".py":
            assert (ops / source.name).read_bytes() == source.read_bytes(), source.name
    contract = Path(models.__file__).parent
    for source in contract.iterdir():
        if source.suffix in (".py", ".json") and source.name != "__init__.py":
            assert (ops / source.name).read_bytes() == source.read_bytes(), source.name
    assert build_addon.CONTRACT_DIR.resolve() == contract.resolve()


def test_stage_never_copies_caches_or_tests(staged: Path) -> None:
    names = {p.name for p in staged.rglob("*")}

    assert "__pycache__" not in names
    assert not any(n.startswith("test_") for n in names)


def test_stage_refuses_a_non_empty_destination(tmp_path: Path) -> None:
    (tmp_path / "x").write_text("keep", encoding="utf-8")

    with pytest.raises(FileExistsError):
        build_addon.stage(tmp_path)


def test_the_manifest_hashes_every_staged_file(staged: Path) -> None:
    manifest = build_addon.file_hashes(staged / "SolusFreeCAD")

    assert "Init.py" in manifest and "solus_freecad_addon/ops/models.py" in manifest
    assert all(len(digest) == 64 for digest in manifest.values())
    assert json.loads(json.dumps(manifest)) == manifest


@pytest.fixture
def fake_freecad(monkeypatch: pytest.MonkeyPatch) -> Iterator[types.ModuleType]:
    freecad = types.ModuleType("FreeCAD")
    freecad.GuiUp = 0  # type: ignore[attr-defined]
    for name in ("Part", "PartDesign", "Sketcher"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setitem(sys.modules, "FreeCAD", freecad)
    before = set(sys.modules)
    yield freecad
    for name in set(sys.modules) - before:
        if name.startswith("solus_freecad_addon"):
            del sys.modules[name]


def test_the_staged_package_loads_by_path_and_imports_its_own_ops(
    staged: Path, fake_freecad: types.ModuleType
) -> None:
    root = staged / "SolusFreeCAD" / build_addon.PACKAGE_DIRNAME
    path_before = list(sys.path)
    spec = importlib.util.spec_from_file_location(
        "solus_freecad_addon", root / "__init__.py", submodule_search_locations=[str(root)]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["solus_freecad_addon"] = module
    spec.loader.exec_module(module)

    service = importlib.import_module("solus_freecad_addon.service")
    ops_models = importlib.import_module("solus_freecad_addon.ops.models")

    assert service.build_methods(
        service.AddonInfo(freecad_version="26.3", gui=False, workspace_allowed=lambda _w: True)
    )
    assert ops_models.SCHEMA_VERSION == 1
    assert sys.path == path_before


def test_committed_manifest_matches_the_staged_tree() -> None:
    committed = json.loads(build_addon.MANIFEST_PATH.read_text(encoding="utf-8"))

    assert committed == build_addon.staged_hashes(), (
        "addon-manifest.json is stale: run `python integrations/mcp/freecad/solus/addon/"
        "build_addon.py --write-manifest`"
    )


def test_write_manifest_round_trips(tmp_path: Path) -> None:
    target = tmp_path / "m.json"

    written = build_addon.write_manifest(target)

    assert json.loads(target.read_text(encoding="utf-8")) == written
    assert "Init.py" in written and "solus_freecad_addon/ops/models.py" in written
    assert all(len(h) == 64 for h in written.values())


def _exec_like_freecad(path: Path, injected: dict[str, object]) -> dict[str, object]:
    """FreeCAD exec()s Init.py / InitGui.py from inside one of ITS functions: the file's own
    top-level names land in a locals dict that the file's functions cannot see (found live, 26.3:
    `NameError: name 'PACKAGE_NAME' is not defined`). Reproduce that split here."""
    shared_globals: dict[str, object] = {"__builtins__": __builtins__, **injected}
    file_locals: dict[str, object] = {}
    exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), shared_globals, file_locals)
    return file_locals


def test_init_registers_the_package_under_split_exec_namespaces(
    staged: Path, fake_freecad: types.ModuleType
) -> None:
    root = staged / "SolusFreeCAD"
    warnings: list[str] = []
    fake_freecad.Console = types.SimpleNamespace(PrintWarning=warnings.append)  # type: ignore[attr-defined]
    path_before = list(sys.path)

    _exec_like_freecad(
        root / "Init.py", {"FreeCAD": fake_freecad, "__file__": str(root / "Init.py")}
    )

    assert warnings == []
    package = sys.modules["solus_freecad_addon"]
    assert Path(package.__file__ or "").parent == root / build_addon.PACKAGE_DIRNAME
    assert sys.path == path_before


def test_init_gui_starts_the_listener_under_split_exec_namespaces(
    staged: Path, fake_freecad: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = staged / "SolusFreeCAD"
    warnings: list[str] = []
    fake_freecad.Console = types.SimpleNamespace(PrintWarning=warnings.append)  # type: ignore[attr-defined]
    _exec_like_freecad(
        root / "Init.py", {"FreeCAD": fake_freecad, "__file__": str(root / "Init.py")}
    )
    started: list[bool] = []
    gui = types.ModuleType("solus_freecad_addon.gui")
    gui.start = lambda: started.append(True)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "solus_freecad_addon.gui", gui)
    qtcore = types.SimpleNamespace(
        QTimer=types.SimpleNamespace(singleShot=lambda _ms, callback: callback())
    )
    pyside = types.ModuleType("PySide")
    pyside.QtCore = qtcore  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "PySide", pyside)
    workbenches: list[object] = []

    _exec_like_freecad(
        root / "InitGui.py",
        {
            "FreeCAD": fake_freecad,
            "Gui": types.SimpleNamespace(addWorkbench=workbenches.append),
            "Workbench": object,
        },
    )

    assert warnings == []
    assert started == [True]
    assert len(workbenches) == 1
