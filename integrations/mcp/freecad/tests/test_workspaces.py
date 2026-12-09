"""Phase 4 security M-2: the add-on only works inside workspace roots the companion registered.

Without this, any caller holding the token could name `/` or `~` as the workspace, and the add-on's
own path confinement would then confine to nothing.
"""

import json
import os
import types
from pathlib import Path
from typing import Any

import pytest

from ..solus.addon.SolusFreeCAD import protocol, workspaces


def _registry(state: Path, roots: list[str], mode: int = 0o600) -> Path:
    state.mkdir(parents=True, exist_ok=True)
    path: Path = state / workspaces.REGISTRY_FILENAME
    path.write_text(json.dumps({"roots": roots}), encoding="utf-8")
    os.chmod(path, mode)
    return path


def test_a_registered_root_is_allowed_by_its_real_path(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    link = tmp_path / "ws-link"
    link.symlink_to(root, target_is_directory=True)
    _registry(tmp_path / "state", [str(root.resolve())])
    gate = workspaces.RootGate(tmp_path / "state")

    assert gate.allows(str(root))
    assert gate.allows(str(link))  # the same directory, reached another way


@pytest.mark.parametrize("asked", ["/", "~", "relative/ws", "", None, 5])
def test_anything_else_is_refused(tmp_path: Path, asked: Any) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    _registry(tmp_path / "state", [str(root.resolve())])

    assert not workspaces.RootGate(tmp_path / "state").allows(asked)


def test_a_parent_or_child_of_a_registered_root_is_not_that_root(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    (root / "inner").mkdir(parents=True)
    _registry(tmp_path / "state", [str(root.resolve())])
    gate = workspaces.RootGate(tmp_path / "state")

    assert not gate.allows(str(tmp_path))
    assert not gate.allows(str(root / "inner"))


def test_no_registry_allows_nothing(tmp_path: Path) -> None:
    assert workspaces.load_roots(tmp_path / "state") == frozenset()


@pytest.mark.parametrize(
    "content",
    ["not json", "[]", '{"roots": "x"}', '{"roots": [1]}', '{"roots": ["relative"]}'],
)
def test_a_malformed_registry_allows_nothing(tmp_path: Path, content: str) -> None:
    state = tmp_path / "state"
    state.mkdir()
    path = state / workspaces.REGISTRY_FILENAME
    path.write_text(content, encoding="utf-8")
    os.chmod(path, 0o600)

    assert workspaces.load_roots(state) == frozenset()


def test_a_loose_or_linked_or_oversized_registry_allows_nothing(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    loose = _registry(tmp_path / "loose", [str(root)], mode=0o644)
    assert workspaces.load_roots(loose.parent) == frozenset()

    real = _registry(tmp_path / "real", [str(root)])
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / workspaces.REGISTRY_FILENAME).symlink_to(real)
    assert workspaces.load_roots(linked) == frozenset()

    big = _registry(tmp_path / "big", [str(root)] + ["/x" * 40_000])
    assert workspaces.load_roots(big.parent) == frozenset()


def test_the_method_table_refuses_an_unregistered_workspace_before_the_method_runs(
    addon_modules: types.ModuleType,
) -> None:
    service = addon_modules
    info = service.AddonInfo(freecad_version="26.3", gui=False, workspace_allowed=lambda w: False)
    listing = service.build_methods(info)["solus.list_documents"]

    with pytest.raises(protocol.AddonError) as refused:
        listing.handler({"workspace": "/"}, protocol.Deadline.after(5))

    assert refused.value.code == protocol.CODE_PATH_OUTSIDE


def test_the_guard_passes_a_registered_workspace_through(addon_modules: types.ModuleType) -> None:
    service = addon_modules
    seen: list[dict[str, Any]] = []

    def method(params: dict[str, Any], _deadline: protocol.Deadline) -> dict[str, Any]:
        seen.append(params)
        return {}

    guarded = service.guard_workspace(service.MethodSpec(method, 5), lambda w: w == "/ok")

    guarded.handler({"workspace": "/ok"}, protocol.Deadline.after(5))
    with pytest.raises(protocol.AddonError):
        guarded.handler({"workspace": "/elsewhere"}, protocol.Deadline.after(5))
    guarded.handler({}, protocol.Deadline.after(5))  # methods without a workspace are unchanged

    assert seen == [{"workspace": "/ok"}, {}]


def test_the_guard_hands_the_method_the_root_it_checked(
    addon_modules: types.ModuleType, tmp_path: Path
) -> None:
    """Re-check LOW: the method must use the canonical root the guard approved, so a symlink
    swapped in between the check and the use cannot move it."""
    service = addon_modules
    root = tmp_path / "ws"
    root.mkdir()
    link = tmp_path / "link"
    link.symlink_to(root, target_is_directory=True)
    seen: list[dict[str, Any]] = []

    def method(params: dict[str, Any], _deadline: protocol.Deadline) -> dict[str, Any]:
        seen.append(params)
        return {}

    allowed = {str(root.resolve())}
    guarded = service.guard_workspace(service.MethodSpec(method, 5), lambda w: w in allowed)
    guarded.handler({"workspace": str(link)}, protocol.Deadline.after(5))

    assert seen == [{"workspace": str(root.resolve())}]
