"""SOLUSDEV-326 T33 — Build auto-run keeps every path it names inside the linked folder
(ADR-031 amendment 2026-11-19, docs/api/code-command-execution.md §2.2):
`program_scope` answers "outside" when an argument, its `=value` or a value attached
to a short option exists and resolves outside the linked folder, symlinks followed.

Temp directories only; nothing is opened."""

from pathlib import Path
from typing import Any

import pytest

from code_paths import overlay_module  # isort: skip
from sandbox_fixture import pinned_sandbox_probe, test_writable_roots  # noqa: F401  # isort: skip

plan = overlay_module("plan")
command_plan = overlay_module("command_plan")


@pytest.fixture
def linked_folder(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    (root / "src").mkdir(parents=True)
    (root / "plain.txt").write_text("hello\n")
    return root.resolve()


@pytest.fixture
def secret(tmp_path: Path) -> Path:
    """A file outside the linked folder, standing in for ~/.ssh/id_ed25519."""
    path = tmp_path / "elsewhere" / "id_ed25519"
    path.parent.mkdir()
    path.write_text("key\n")
    return path


def _argv_scope(root: Path, *args: str, cwd: str = ".") -> Any:
    planned = plan.plan_action(
        root, "exec", {"argv": ["/bin/cat", *args], "cwd": cwd}, which=lambda _n: None
    )
    assert planned.ok, planned.reason
    return planned.program_scope


def test_a_workspace_symlink_to_a_file_outside_is_outside_scope(
    linked_folder: Path, secret: Path
) -> None:
    (linked_folder / "notes.txt").symlink_to(secret)
    assert _argv_scope(linked_folder, "notes.txt") == "outside"
    assert _argv_scope(linked_folder, "--file=notes.txt") == "outside"
    assert _argv_scope(linked_folder, "-fnotes.txt") == "outside"
    assert _argv_scope(linked_folder, "-n5fnotes.txt") == "outside"
    assert _argv_scope(linked_folder, "../notes.txt", cwd="src") == "outside"


def test_a_plainly_named_path_outside_is_outside_scope(linked_folder: Path, secret: Path) -> None:
    assert _argv_scope(linked_folder, str(secret)) == "outside"
    assert _argv_scope(linked_folder, f"--file={secret}") == "outside"
    assert _argv_scope(linked_folder, f"-f{secret}") == "outside"
    assert _argv_scope(linked_folder, "../elsewhere/id_ed25519") == "outside"
    assert _argv_scope(linked_folder, "..") == "outside"
    assert _argv_scope(linked_folder, "/") == "outside"


def test_an_existing_relative_path_inside_is_system_scope(linked_folder: Path) -> None:
    (linked_folder / "src" / "main.c").write_text("")
    (linked_folder / "inner.txt").symlink_to("plain.txt")
    for arg in ("plain.txt", "src/main.c", "src/../plain.txt", "inner.txt", ".", "-fplain.txt"):
        assert _argv_scope(linked_folder, arg) == "system", arg
    assert _argv_scope(linked_folder, str(linked_folder / "plain.txt")) == "system"
    assert _argv_scope(linked_folder, "../plain.txt", "main.c", cwd="src") == "system"


def test_a_nonexistent_relative_name_is_system_scope(linked_folder: Path) -> None:
    for arg in ("missing.txt", "src/missing.c", "std_msgs/msg/String", "-la", "--color=auto"):
        assert _argv_scope(linked_folder, arg) == "system", arg


def test_a_symlinked_directory_chain_out_of_the_folder_is_outside_scope(
    linked_folder: Path, secret: Path
) -> None:
    (linked_folder / "a").symlink_to("b")
    (linked_folder / "b").symlink_to("src/c")
    (linked_folder / "src" / "c").symlink_to(secret.parent)
    assert _argv_scope(linked_folder, "a/id_ed25519") == "outside"
    assert _argv_scope(linked_folder, "a") == "outside"
    assert _argv_scope(linked_folder, "a/missing/..") == "outside"
    assert _argv_scope(linked_folder, "a/missing") == "system"  # names nothing that exists


def test_a_device_is_answered_before_outside_and_the_program_is_not_a_candidate(
    linked_folder: Path,
) -> None:
    assert _argv_scope(linked_folder, "/dev/solus-no-such-node") == "device"
    assert _argv_scope(linked_folder) == "system"  # /bin/cat itself is outside the folder


def test_workspace_code_is_answered_before_outside(linked_folder: Path, secret: Path) -> None:
    tool = linked_folder / "tool.sh"
    tool.write_text("#!/bin/sh\n")
    tool.chmod(0o755)
    planned = plan.plan_action(
        linked_folder, "exec", {"argv": ["./tool.sh", str(secret)]}, which=lambda _n: None
    )
    assert planned.ok and planned.answer()["program_scope"] == "workspace", planned.reason


def test_the_outside_check_spends_the_device_checks_walk_budget(
    linked_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The smallest budget the device check gets through leaves nothing for the second walk.
    for steps in range(1, 400):
        monkeypatch.setattr(command_plan, "MAX_WALK_STEPS", steps)
        if _argv_scope(linked_folder, "plain.txt") != "device":
            break
    assert _argv_scope(linked_folder, "plain.txt") == "outside"  # spent: fail closed
    monkeypatch.setattr(command_plan, "MAX_WALK_STEPS", 20_000)
    assert _argv_scope(linked_folder, "plain.txt") == "system"


def test_past_the_candidate_cap_the_answer_is_outside(
    linked_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(command_plan, "names_device", lambda *_a, **_k: False)
    monkeypatch.setattr(command_plan, "MAX_DEVICE_CANDIDATES", 3)
    assert _argv_scope(linked_folder, "a", "b", "c") == "system"
    assert _argv_scope(linked_folder, "a", "b", "c", "d") == "outside"


def test_the_outside_check_fails_closed_and_never_raises(
    linked_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    budget = iter(range(100))
    assert command_plan.names_outside(linked_folder, ".", ["plain.txt"], budget) is False
    assert command_plan.names_outside(linked_folder, ".", ["plain.txt"], iter(())) is True
    missing = linked_folder / "gone"
    assert command_plan.names_outside(missing, ".", ["x"], iter(range(100))) is False
    assert command_plan.names_outside(missing, ".", ["/"], iter(range(100))) is True

    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise ValueError("embedded null byte")

    monkeypatch.setattr(command_plan, "_walk", boom)
    assert command_plan.names_outside(linked_folder, ".", ["x"], iter(range(100))) is True
    monkeypatch.setattr(command_plan, "_walk", lambda *_a: (_ for _ in ()).throw(RecursionError()))
    assert command_plan.names_outside(linked_folder, ".", ["x"], iter(range(100))) is True
