"""SOLUSDEV-326 T21 — a command that names a device keeps its card
(docs/api/code-command-execution.md §3, §10.1): `program_scope` answers "device"
when any argv value resolves to a character or block device, whatever the spelling
or the symlink in between, and the pre-spawn re-check refuses a path swapped to one.

A pseudo-terminal stands in for every device; it is only ever stat'ed, never a
serial node."""

import os
import pty
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from code_paths import overlay_module  # isort: skip
from sandbox_fixture import pinned_sandbox_probe, test_writable_roots  # noqa: F401  # isort: skip

plan = overlay_module("plan")
command_plan = overlay_module("command_plan")
execute = overlay_module("execute")
profiles = overlay_module("profiles")


@pytest.fixture
def pty_node() -> Iterator[str]:
    controller, terminal = pty.openpty()
    try:
        yield os.ttyname(terminal)
    finally:
        os.close(controller)
        os.close(terminal)


@pytest.fixture
def linked_folder(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    (root / "src").mkdir(parents=True)
    (root / "plain.txt").write_text("hello\n")
    return root.resolve()


def _argv_scope(root: Path, *args: str, cwd: str = ".") -> Any:
    planned = plan.plan_action(
        root, "exec", {"argv": ["/bin/cat", *args], "cwd": cwd}, which=lambda _n: None
    )
    assert planned.ok, planned.reason
    return planned.program_scope


def test_a_plainly_named_device_is_device_scope(linked_folder: Path, pty_node: str) -> None:
    assert _argv_scope(linked_folder, pty_node) == "device"


def test_a_workspace_symlink_to_a_device_is_device_scope(
    linked_folder: Path, pty_node: str
) -> None:
    (linked_folder / "notes.txt").symlink_to(pty_node)
    assert _argv_scope(linked_folder, "notes.txt") == "device"
    assert _argv_scope(linked_folder, "../notes.txt", cwd="src") == "device"


@pytest.mark.parametrize(
    "spell",
    [
        lambda d: d.replace("/dev/", "/dev/./", 1),
        lambda d: d.replace("/dev/", "/dev//", 1),
        lambda d: "/" + d,
        lambda d: d.replace("/dev/", "/dev/../dev/", 1),
        lambda d: "/proc/self/root" + d,
        lambda d: "--file=" + d,
        lambda d: "-f" + d,
        lambda d: "-n5f" + d,
    ],
    ids=["dot", "slashes", "leading", "dotdot", "proc-root", "long", "short", "cluster"],
)
def test_every_spelling_of_a_device_is_device_scope(
    linked_folder: Path, pty_node: str, spell: Any
) -> None:
    assert _argv_scope(linked_folder, spell(pty_node)) == "device"


def test_a_relative_path_that_escapes_to_a_device_is_device_scope(
    linked_folder: Path, pty_node: str
) -> None:
    escape = os.path.relpath(pty_node, linked_folder / "src")
    assert escape.startswith("../")
    assert _argv_scope(linked_folder, escape, cwd="src") == "device"


def test_a_directory_link_then_dotdot_is_judged_as_the_kernel_walks_it(
    linked_folder: Path, pty_node: str
) -> None:
    """`lnk/../pts/<n>` is the device for open(2); normpath says the missing `<ws>/pts/<n>`,
    so only the as-written walk can answer."""
    (linked_folder / "lnk").symlink_to(os.path.dirname(pty_node))
    hop = os.path.basename(os.path.dirname(pty_node))
    assert not (linked_folder / hop).exists()
    spelled = f"lnk/../{hop}/{os.path.basename(pty_node)}"
    assert _argv_scope(linked_folder, spelled) == "device"


def test_a_path_a_program_would_normalise_first_is_judged_that_way_too(
    linked_folder: Path, pty_node: str
) -> None:
    """open(2) walks `deep/../notes.txt` to the missing `src/notes.txt`; a program that
    normalises first opens `notes.txt`, so only the normpath walk can answer."""
    (linked_folder / "src" / "inner").mkdir()
    (linked_folder / "deep").symlink_to("src/inner")
    (linked_folder / "notes.txt").symlink_to(pty_node)
    assert _argv_scope(linked_folder, "deep/../notes.txt") == "device"
    assert _argv_scope(linked_folder, "missing/../notes.txt") == "device"
    assert _argv_scope(linked_folder, "plain.txt/../notes.txt") == "device"


# --- a device that is not there yet (review of T21) -------------------------------------


@pytest.fixture
def closed_pty() -> str:
    controller, terminal = pty.openpty()
    name = os.ttyname(terminal)
    os.close(controller)
    os.close(terminal)
    if os.path.exists(name):
        pytest.skip("the pty name was taken again")
    return name


def test_a_link_to_a_device_name_that_is_not_there_yet_is_device_scope(
    linked_folder: Path, closed_pty: str
) -> None:
    """`tail -F notes.txt` opens the target as soon as the board enumerates."""
    (linked_folder / "notes.txt").symlink_to(closed_pty)
    assert _argv_scope(linked_folder, "notes.txt") == "device"
    assert _argv_scope(linked_folder, closed_pty) == "device"
    assert _argv_scope(linked_folder, "--file=notes.txt") == "device"


def test_a_missing_name_under_a_link_to_dev_is_device_scope(linked_folder: Path) -> None:
    (linked_folder / "devdir").symlink_to("/dev")
    assert _argv_scope(linked_folder, "devdir/solus-no-such-node") == "device"
    assert _argv_scope(linked_folder, "/dev/solus-no-such-node") == "device"
    assert _argv_scope(linked_folder, "/dev/null/x") == "device"


# --- a path that means something else in the child (review of T21) ----------------------


def test_a_link_through_the_running_process_is_device_scope(
    linked_folder: Path, pty_node: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`a -> /proc/self/cwd` is the CHILD's directory when it runs, not this process's."""
    monkeypatch.chdir(linked_folder)
    (linked_folder / "src" / "notes.txt").symlink_to(pty_node)
    (linked_folder / "src" / "a").symlink_to("/proc/self/cwd")
    assert _argv_scope(linked_folder, "a/notes.txt", cwd="src") == "device"
    assert _argv_scope(linked_folder, "/proc/self/cwd/notes.txt", cwd="src") == "device"


@pytest.mark.parametrize(
    "target",
    ["/proc/self", "/proc/thread-self", "/proc/1/cwd", "/proc/1/root", "/proc/1/exe"]
    + ["/proc/1/fd", "/dev/fd", "/dev/stdin", "/dev/stdout", "/dev/stderr"],
)
def test_every_process_relative_link_fails_closed(linked_folder: Path, target: str) -> None:
    (linked_folder / "a").symlink_to(target)
    assert _argv_scope(linked_folder, "a/x") == "device"
    assert _argv_scope(linked_folder, f"{target}/x") == "device"
    (linked_folder / "b").symlink_to("a")  # a link to the link
    assert _argv_scope(linked_folder, "b") == "device"


def test_a_symlink_chain_too_long_to_follow_is_device_scope_and_never_raises(
    linked_folder: Path,
) -> None:
    chain = linked_folder / "chain"
    chain.mkdir()
    for index in range(1100):
        (chain / f"l{index}").symlink_to(f"l{index + 1}")
    (chain / "l1100").write_text("")
    assert _argv_scope(linked_folder, "missing/../chain/l0") == "device"
    assert _argv_scope(linked_folder, "chain/l0") == "device"


def _count_readlinks(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    real = os.readlink

    def counting(path: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append(str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", counting)
    return seen


def test_a_committed_symlink_bomb_costs_one_bounded_walk_and_is_device_scope(
    linked_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 39 links (under the kernel's 40), each a 4 KiB target of `x/..` pairs: every
    # candidate that reaches L0 costs ~64 000 components, and one argument makes 512.
    padding = "x/../" * 815
    for index in range(38):
        (linked_folder / f"L{index}").symlink_to(f"{padding}L{index + 1}")
    (linked_folder / "L38").symlink_to("plain.txt")
    seen = _count_readlinks(monkeypatch)
    assert _argv_scope(linked_folder, "-q" + "./" * 509 + "L0") == "device"
    assert len(seen) <= command_plan.MAX_WALK_STEPS


def test_the_walk_budget_is_one_per_plan_not_one_per_candidate(
    linked_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(command_plan, "MAX_WALK_STEPS", 200)
    seen = _count_readlinks(monkeypatch)
    assert _argv_scope(linked_folder, *["plain.txt"] * 60) == "device"
    assert len(seen) <= 200
    monkeypatch.setattr(command_plan, "MAX_WALK_STEPS", 20_000)
    assert _argv_scope(linked_folder, *["plain.txt"] * 60) == "system"


def test_the_applied_profile_spends_the_same_walk_budget(
    linked_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = profiles.Profile(
        name="p",
        setup_file="/opt/setup.bash",
        extends=None,
        captured_at="2026-11-18T00:00:00Z",
        variables=tuple((f"V{index}", f"/usr/share/a{index}") for index in range(60)),
        digest="0" * 64,
    )
    assert command_plan.names_device(linked_folder, ".", ["/bin/cat"], profile) is False
    monkeypatch.setattr(command_plan, "MAX_WALK_STEPS", 100)
    seen = _count_readlinks(monkeypatch)
    assert command_plan.names_device(linked_folder, ".", ["/bin/cat"], profile) is True
    assert len(seen) <= 100


# --- the applied profile (review of T21) ------------------------------------------------


@pytest.fixture
def stored(linked_folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The linked folder, with profiles stored under a private HOME."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return linked_folder


def _profile_scope(root: Path, profile: str, *argv: str) -> Any:
    args = {"argv": list(argv or ("/bin/ls", "-l")), "profile": profile}
    planned = plan.plan_action(root, "exec", args, which=lambda _n: None)
    assert planned.ok, planned.reason
    return planned.program_scope


def _system_setup(name: str = "setup.bash") -> str:
    return f"/opt/ros/jazzy/{name}"


def test_a_profile_value_naming_a_device_is_device_scope(stored: Path, pty_node: str) -> None:
    """The profile's variables reach the child: glibc opens TZ, pip its config file."""
    climb = os.path.relpath(pty_node, "/usr/share/zoneinfo")
    values = {
        "tz": {"TZ": f":{pty_node}"},
        "tzplain": {"TZ": pty_node},
        "tzclimb": {"TZ": f":{climb}"},
        "tzdir": {"TZDIR": os.path.dirname(pty_node), "TZ": os.path.basename(pty_node)},
        "pip": {"PIP_CONFIG_FILE": pty_node},
        "entry": {"SOME_LIST": f"/usr/lib:{pty_node}"},
        "option": {"TOOL_FLAGS": f"--port={pty_node} -v"},
    }
    for name, variables in values.items():
        profiles.save(stored, name, _system_setup(), None, variables)
        assert _profile_scope(stored, name) == "device", name
        assert _profile_scope(stored, name, "/bin/cat", "plain.txt") == "device", name
    profiles.save(
        stored, "plain", _system_setup(), None, {"TZ": "UTC", "LANG": "C", "N": "/dev/null"}
    )
    assert _profile_scope(stored, "plain") == "system"


def test_a_profile_link_to_a_device_is_device_scope(stored: Path, pty_node: str) -> None:
    (stored / "notes.txt").symlink_to(pty_node)
    profiles.save(stored, "rel", _system_setup(), None, {"PIP_CONFIG_FILE": "notes.txt"})
    assert _profile_scope(stored, "rel") == "device"


def test_past_the_profile_candidate_cap_the_answer_is_device(
    stored: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profiles.save(stored, "wide", _system_setup(), None, {"A": "/usr/a:/usr/b:/usr/c:/usr/d"})
    assert _profile_scope(stored, "wide") == "system"
    monkeypatch.setattr(command_plan, "MAX_PROFILE_DEVICE_CANDIDATES", 3)
    assert _profile_scope(stored, "wide") == "device"


def test_a_profile_chain_too_long_to_follow_never_raises(stored: Path) -> None:
    chain = stored / "chain"
    chain.mkdir()
    for index in range(1100):
        (chain / f"l{index}").symlink_to(f"l{index + 1}")
    (chain / "l1100").write_text("")
    outside = {"CONFIG": f"{stored.parent}/missing/../ws/chain/l0"}
    profiles.save(stored, "chain", _system_setup(), None, outside)
    assert _profile_scope(stored, "chain") in ("device", "workspace")
    # realpath recurses once per link and gives up: the workspace judge answers closed
    loaded = profiles.load(stored, "chain")
    assert command_plan._profile_reaches_workspace(stored, loaded) is True


def test_a_profile_captured_from_the_linked_folder_is_never_system_scope(
    stored: Path, tmp_path: Path
) -> None:
    """The linked folder is `repo/firmware`; its setup file computes `<repo>/tools/bin`."""
    tools = tmp_path / "tools" / "bin"
    tools.mkdir(parents=True)
    cat = tools / "cat"
    cat.write_text("#!/bin/sh\n")
    cat.chmod(0o755)
    path = {"PATH": f"{tools}:/usr/bin:/bin"}
    profiles.save(stored, "repo", str(stored / "setup.bash"), None, path)
    planned = plan.plan_action(
        stored, "exec", {"argv": ["cat", "plain.txt"], "profile": "repo"}, which=lambda _n: None
    )
    assert planned.ok and planned.argv[0] == str(cat), planned.reason
    assert planned.program_scope == "workspace"
    # a profile captured on top of it carries what that one prepended
    profiles.save(stored, "child", _system_setup("local_setup.bash"), "repo", {"LANG": "C"})
    profiles.save(stored, "grandchild", _system_setup(), "child", {"LANG": "C"})
    profiles.save(stored, "orphan", _system_setup(), "deleted", {"LANG": "C"})
    profiles.save(stored, "loop", _system_setup(), "loop", {"LANG": "C"})
    profiles.save(stored, "relative", "install/setup.bash", None, {"LANG": "C"})
    for name in ("repo", "child", "grandchild", "orphan", "loop", "relative"):
        assert _profile_scope(stored, name) == "workspace", name
    profiles.save(stored, "ros", _system_setup(), None, {"LANG": "C"})
    profiles.save(stored, "underlay", _system_setup("local_setup.bash"), "ros", {"LANG": "C"})
    assert _profile_scope(stored, "ros") == "system"
    assert _profile_scope(stored, "underlay") == "system"


def test_an_open_descriptor_path_to_a_device_is_device_scope(
    linked_folder: Path, pty_node: str
) -> None:
    held = os.open(pty_node, os.O_RDWR | os.O_NOCTTY)
    try:
        assert _argv_scope(linked_folder, f"/proc/{os.getpid()}/fd/{held}") == "device"
    finally:
        os.close(held)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads through a closed directory")
def test_a_path_that_cannot_be_stat_ed_fails_closed(linked_folder: Path) -> None:
    locked = linked_folder / "locked"
    locked.mkdir()
    (locked / "x").write_text("")
    locked.chmod(0)
    try:
        assert _argv_scope(linked_folder, "locked/x") == "device"
    finally:
        locked.chmod(0o700)


@pytest.mark.parametrize(
    "arg", ["/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom", "--out=/dev/null"]
)
def test_the_harmless_devices_are_not_devices(linked_folder: Path, arg: str) -> None:
    """T33: not a device, but a path outside the linked folder like any other."""
    assert _argv_scope(linked_folder, arg) == "outside"
    assert not command_plan.names_device(linked_folder, ".", ["/bin/cat", arg])


def test_ordinary_and_missing_paths_stay_system_scope(linked_folder: Path) -> None:
    plain = ("plain.txt", "src", "missing.txt", "plain.txt/x", "-la")
    assert _argv_scope(linked_folder, *plain) == "system"
    flags = ("--file=plain.txt", "-n5", "/etc/solus-no-such-file")  # T22: /dev is "device"
    assert _argv_scope(linked_folder, *flags) == "system"
    (linked_folder / "null").symlink_to("/dev/null")
    assert _argv_scope(linked_folder, "null") == "outside"  # T33
    assert not command_plan.names_device(linked_folder, ".", ["/bin/cat", "null", "/etc/hostname"])


def test_past_the_candidate_cap_the_answer_is_device(
    linked_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _argv_scope(linked_folder, *["-" + "x" * 20] * 60) == "device"
    monkeypatch.setattr(command_plan, "MAX_DEVICE_CANDIDATES", 3)  # the program, then two
    assert _argv_scope(linked_folder, "a", "b") == "system"
    assert _argv_scope(linked_folder, "a", "b", "c") == "device"


def test_a_name_too_long_to_stat_fails_closed(linked_folder: Path) -> None:
    assert _argv_scope(linked_folder, "x" * 300) == "device"


def test_device_is_checked_before_workspace_and_system(linked_folder: Path, pty_node: str) -> None:
    script = linked_folder / "tool.sh"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    planned = plan.plan_action(
        linked_folder, "exec", {"argv": ["./tool.sh", pty_node]}, which=lambda _n: None
    )
    assert planned.ok and planned.program_scope == "device", planned.reason
    assert planned.answer()["program_scope"] == "device"


def test_a_check_that_raises_anything_never_escapes_the_plan(
    linked_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_path: Any) -> Any:
        raise ValueError("embedded null byte")

    monkeypatch.setattr(command_plan, "_is_device", boom)
    assert command_plan.names_device(linked_folder, ".", ["/bin/cat", "x"]) is True


# --- the pre-spawn re-check ------------------------------------------------------------


class _SpawnRecorder:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], cwd: Path, env: dict[str, str], timeout: int) -> Any:
        self.calls.append(list(argv))
        return execute.Outcome(0, b"", b"", False)


def _planned_cat(root: Path) -> Any:
    args = {"argv": ["/bin/cat", "notes.txt"]}
    planned = plan.plan_action(root, "exec", args, which=lambda _n: None)
    assert planned.ok and planned.program_scope == "system", planned.reason
    return planned


def test_an_unswapped_file_still_runs(linked_folder: Path) -> None:
    (linked_folder / "notes.txt").write_text("calibration\n")
    recorder = _SpawnRecorder()
    result = execute.execute_plan(linked_folder, _planned_cat(linked_folder), runner=recorder)
    assert result["ok"] is True and len(recorder.calls) == 1


def test_a_file_swapped_for_a_device_link_before_spawn_is_refused(
    linked_folder: Path, pty_node: str
) -> None:
    notes = linked_folder / "notes.txt"
    notes.write_text("calibration\n")
    planned = _planned_cat(linked_folder)
    notes.unlink()
    notes.symlink_to(pty_node)
    recorder = _SpawnRecorder()
    result = execute.execute_plan(linked_folder, planned, runner=recorder)
    assert recorder.calls == [] and result["ok"] is False
    assert result["reason"] == execute.PROGRAM_CHANGED
