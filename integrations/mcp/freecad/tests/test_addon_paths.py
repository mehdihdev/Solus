"""SOLUSDEV-331 T3 - the add-on re-confines every path to the workspace (ADR-045.3, API doc 1)."""

import os
from pathlib import Path

import pytest
from solus_contracts.design import models

from ..solus.addon.SolusFreeCAD import paths, protocol


def _code(raised: pytest.ExceptionInfo[protocol.AddonError]) -> str:
    return raised.value.code


def test_a_relative_file_resolves_inside_the_workspace(tmp_path: Path) -> None:
    (tmp_path / "cad").mkdir()
    target = tmp_path / "cad" / "wrist.step"
    target.write_bytes(b"x")

    resolved = paths.existing_file(str(tmp_path), "cad/wrist.step", (".step", ".stp"))

    assert resolved == target.resolve()


@pytest.mark.parametrize(
    "relative",
    ["/etc/passwd", "../x.step", "a/../../x.step", "", ".", "a//b.step", "a\\b.step", "C:/x.step"],
)
def test_traversal_and_absolute_paths_are_refused(tmp_path: Path, relative: str) -> None:
    with pytest.raises(protocol.AddonError) as raised:
        paths.existing_file(str(tmp_path), relative, (".step",))

    assert _code(raised) == "path_outside_workspace"


def test_a_relative_workspace_is_refused() -> None:
    with pytest.raises(protocol.AddonError) as raised:
        paths.existing_file("relative/dir", "a.step", (".step",))

    assert _code(raised) == "path_outside_workspace"


def test_a_missing_workspace_is_refused(tmp_path: Path) -> None:
    with pytest.raises(protocol.AddonError) as raised:
        paths.existing_file(str(tmp_path / "nope"), "a.step", (".step",))

    assert _code(raised) == "path_outside_workspace"


def test_a_missing_file_is_file_not_found(tmp_path: Path) -> None:
    with pytest.raises(protocol.AddonError) as raised:
        paths.existing_file(str(tmp_path), "a.step", (".step",))

    assert _code(raised) == "file_not_found"


def test_the_wrong_extension_is_refused(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_bytes(b"x")

    with pytest.raises(protocol.AddonError) as raised:
        paths.existing_file(str(tmp_path), "a.txt", (".step",))

    assert _code(raised) == "path_outside_workspace"


@pytest.mark.skipif(os.name != "posix", reason="symlinks")
def test_a_symlinked_file_is_refused_even_when_it_points_inside(tmp_path: Path) -> None:
    (tmp_path / "real.step").write_bytes(b"x")
    (tmp_path / "link.step").symlink_to(tmp_path / "real.step")

    with pytest.raises(protocol.AddonError) as raised:
        paths.existing_file(str(tmp_path), "link.step", (".step",))

    assert _code(raised) == "path_outside_workspace"


@pytest.mark.skipif(os.name != "posix", reason="symlinks")
def test_a_symlinked_directory_component_is_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.step").write_bytes(b"x")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "dir").symlink_to(outside)

    with pytest.raises(protocol.AddonError) as raised:
        paths.existing_file(str(workspace), "dir/a.step", (".step",))

    assert _code(raised) == "path_outside_workspace"


@pytest.mark.skipif(os.name != "posix", reason="symlinks")
def test_a_workspace_reached_through_a_symlink_still_works(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "a.step").write_bytes(b"x")
    alias = tmp_path / "alias"
    alias.symlink_to(real)

    assert paths.existing_file(str(alias), "a.step", (".step",)) == (real / "a.step").resolve()


def test_a_directory_is_not_a_file(tmp_path: Path) -> None:
    (tmp_path / "d.step").mkdir()

    with pytest.raises(protocol.AddonError) as raised:
        paths.existing_file(str(tmp_path), "d.step", (".step",))

    assert _code(raised) == "path_outside_workspace"


def test_a_file_over_the_size_cap_is_refused(tmp_path: Path) -> None:
    (tmp_path / "big.step").write_bytes(b"x" * 64)

    with pytest.raises(protocol.AddonError) as raised:
        paths.existing_file(str(tmp_path), "big.step", (".step",), max_bytes=10)

    assert _code(raised) == "invalid_plan"


def test_a_new_file_path_is_confined_and_never_overwrites(tmp_path: Path) -> None:
    target = paths.new_file(str(tmp_path), "cad/out.FCStd", (".fcstd",), create_parents=True)

    assert target == tmp_path.resolve() / "cad" / "out.FCStd"
    assert (tmp_path / "cad").is_dir()
    target.write_bytes(b"x")
    with pytest.raises(protocol.AddonError) as raised:
        paths.new_file(str(tmp_path), "cad/out.FCStd", (".fcstd",), create_parents=True)
    assert _code(raised) == "file_exists"


def test_a_new_file_may_overwrite_when_asked(tmp_path: Path) -> None:
    (tmp_path / "out.FCStd").write_bytes(b"x")

    target = paths.new_file(str(tmp_path), "out.FCStd", (".fcstd",), overwrite=True)

    assert target == tmp_path.resolve() / "out.FCStd"


def test_a_new_file_without_parents_needs_the_directory(tmp_path: Path) -> None:
    with pytest.raises(protocol.AddonError) as raised:
        paths.new_file(str(tmp_path), "missing/out.FCStd", (".fcstd",))

    assert _code(raised) == "path_outside_workspace"


def test_relative_name_of_a_file_inside_and_outside(tmp_path: Path) -> None:
    inside = tmp_path / "cad" / "m.FCStd"

    assert paths.relative_to_workspace(str(tmp_path), str(inside)) == "cad/m.FCStd"
    assert paths.relative_to_workspace(str(tmp_path), "/elsewhere/m.FCStd") is None
    assert paths.relative_to_workspace(str(tmp_path), "") is None


def test_the_artifact_directory_must_be_the_workspace_artifact_folder(tmp_path: Path) -> None:
    """Phase 4 security: any absolute directory let a token holder export a copy anywhere."""
    own = tmp_path / models.ARTIFACT_DIR_NAME
    own.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    assert paths.artifact_directory(str(own), str(tmp_path)) == own.resolve()
    for bad in ("relative", str(tmp_path / "nope"), "", str(elsewhere), str(tmp_path), "/tmp"):
        with pytest.raises(protocol.AddonError):
            paths.artifact_directory(bad, str(tmp_path))


def test_a_dry_run_new_file_check_creates_nothing(tmp_path: Path) -> None:
    target = paths.new_file(str(tmp_path), "a/b/out.FCStd", (".fcstd",), create_parents=None)

    assert target == tmp_path.resolve() / "a" / "b" / "out.FCStd"
    assert not (tmp_path / "a").exists()
