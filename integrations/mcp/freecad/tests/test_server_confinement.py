"""Workspace confinement: outside, traversal, symlink escapes and artifact publishing."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest

from .freecad_paths import overlay_module  # isort: skip
from .test_server_support import PNG, make_server, text_of  # isort: skip


def _workspace(root: Path | None) -> Any:
    return overlay_module("server.confinement").Workspace(None if root is None else str(root))


def _refusal(action: Any) -> str:
    errors = overlay_module("server.errors")
    with pytest.raises(errors.FreeCADToolError) as caught:
        action()
    return caught.value.code  # type: ignore[no-any-return]


@pytest.mark.parametrize(
    "bad",
    ["/etc/passwd", "../x.step", "a/../../x.step", "a\\b.step", "", ".", "a//b.step", "C:/x.step"],
)
def test_outside_or_malformed_paths_are_refused(tmp_path: Path, bad: str) -> None:
    args = {"path": bad}
    result = asyncio.run(make_server(None, tmp_path).call("inspect_step", args))

    assert result.isError is True
    assert text_of(result).startswith("path_outside_workspace: ")


def test_a_symlinked_file_is_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.step").write_bytes(b"ISO-10303")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    os.symlink(outside / "x.step", workspace / "link.step")

    assert _refusal(lambda: _workspace(workspace).confine("link.step", must_exist=True)) == (
        "path_outside_workspace"
    )


def test_a_symlinked_directory_component_is_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.step").write_bytes(b"ISO-10303")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    os.symlink(outside, workspace / "cad")

    assert _refusal(lambda: _workspace(workspace).confine("cad/x.step", must_exist=True)) == (
        "path_outside_workspace"
    )
    assert _refusal(lambda: _workspace(workspace).confine("cad/new.step", must_exist=False)) == (
        "path_outside_workspace"
    )


def test_a_missing_file_is_file_not_found_when_it_must_exist(tmp_path: Path) -> None:
    assert _refusal(lambda: _workspace(tmp_path).confine("cad/none.step", must_exist=True)) == (
        "file_not_found"
    )


def test_a_valid_nested_path_resolves_inside_the_workspace(tmp_path: Path) -> None:
    (tmp_path / "cad").mkdir()
    (tmp_path / "cad" / "a.step").write_bytes(b"x")

    found = _workspace(tmp_path).confine("cad/a.step", must_exist=True)
    absent = _workspace(tmp_path).confine("cad/new.step", must_exist=False)

    assert found.exists and found.absolute == (tmp_path / "cad" / "a.step").resolve()
    assert not absent.exists


def test_a_missing_workspace_fails_closed() -> None:
    assert _refusal(lambda: _workspace(None).confine("a.step", must_exist=False)) == (
        "path_outside_workspace"
    )
    assert _refusal(lambda: _workspace(None).artifact_dir()) == "path_outside_workspace"


def test_a_relative_workspace_root_is_refused() -> None:
    assert _refusal(lambda: overlay_module("server.confinement").Workspace("rel/dir").root) == (
        "path_outside_workspace"
    )


def test_publish_writes_a_private_regular_file_in_the_artifact_directory(tmp_path: Path) -> None:
    relative = _workspace(tmp_path).publish("view-a.png", PNG)

    assert relative == "solus-artifacts/view-a.png"
    assert (tmp_path / relative).read_bytes() == PNG
    assert (tmp_path / "solus-artifacts").stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("name", ["../x.png", "a/b.png", ".hidden.png", "", "a\\b.png"])
def test_publish_refuses_unsafe_file_names(tmp_path: Path, name: str) -> None:
    assert _refusal(lambda: _workspace(tmp_path).publish(name, b"x")) == "path_outside_workspace"


def test_publish_refuses_a_symlinked_artifact_directory(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    workspace = tmp_path / "ws"
    workspace.mkdir()
    os.symlink(outside, workspace / "solus-artifacts")

    assert _refusal(lambda: _workspace(workspace).publish("a.png", b"x")) == (
        "path_outside_workspace"
    )
    assert list(outside.iterdir()) == []


def test_artifact_size_reads_only_regular_files_and_bounds_them(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    directory = workspace.artifact_dir()
    (directory / "a.step").write_bytes(b"12345")
    os.symlink(tmp_path, directory / "l.step")

    assert workspace.artifact_size("a.step", 10) == 5
    assert _refusal(lambda: workspace.artifact_size("a.step", 4)) == "op_failed"
    assert _refusal(lambda: workspace.artifact_size("l.step", 10)) == "path_outside_workspace"
    assert _refusal(lambda: workspace.artifact_size("zz.step", 10)) == "file_not_found"
