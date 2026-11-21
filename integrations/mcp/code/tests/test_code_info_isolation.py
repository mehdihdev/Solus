"""SOLUSDEV-326 T22 — `[program, "--version"|"--help"]` runs isolated, and "system" scope
means outside HOME and not writable by the user (docs/api/code-command-execution.md §2.2,
§10.1, §10.4; the user's decision of 2026-11-18).

An info-only argv runs from a fresh, empty, private directory under `~/.solus` (which no
sandboxed command can write) with every version-manager selector removed, so neither a
planted `.tool-versions` nor a planted `DEFAULT_FASTRTPS_PROFILES.xml` in the linked folder
is ever loaded."""

import os
import socket
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest

from code_paths import overlay_module  # isort: skip
from sandbox_fixture import pinned_sandbox_probe, test_writable_roots  # noqa: F401  # isort: skip
from sandbox_fixture import REAL_USER_CONTROLLED  # isort: skip
from venv_fixture import fake_venv  # isort: skip

plan = overlay_module("plan")
command_plan = overlay_module("command_plan")
execute = overlay_module("execute")
profiles = overlay_module("profiles")
sandbox = overlay_module("sandbox")

#: What a profile may set (VIRTUAL_ENV is Solus's own name: only a workspace venv sets it).
PROFILE_SELECTORS = {
    "RUSTUP_TOOLCHAIN": "nightly",
    "ASDF_DATA_DIR": "/opt/asdf",
    "ASDF_PYTHON_VERSION": "3.9",
    "MISE_CONFIG_FILE": "/opt/mise.toml",
    "MISE_NODE_VERSION": "20",
    "PYENV_VERSION": "3.9",
    "NODENV_VERSION": "20",
    "RBENV_VERSION": "3.3",
    "GOENV_VERSION": "1.22",
    "JENV_VERSION": "21",
    "PLENV_VERSION": "5.38",
}


class CwdRecorder:
    """A runner that records where a command would run and what is in that directory."""

    def __init__(self) -> None:
        self.seen: list[tuple[list[str], Path, list[str], int]] = []

    def __call__(self, argv: list[str], cwd: Path, env: dict[str, str], timeout: int) -> Any:
        mode = stat.S_IMODE(os.stat(cwd).st_mode)
        self.seen.append((list(argv), cwd, sorted(os.listdir(cwd)), mode))
        return execute.Outcome(0, b"tool 1.0\n", b"", False)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "home"
    directory.mkdir()
    monkeypatch.setenv("HOME", str(directory))
    return directory


@pytest.fixture
def bins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "roots" / "bin"
    directory.mkdir(parents=True)
    monkeypatch.setattr(execute, "SEARCH_ROOTS", (str(directory),))
    return directory


@pytest.fixture
def folder(tmp_path: Path, home: Path, bins: Path) -> Path:
    (tmp_path / "ws").mkdir()
    return (tmp_path / "ws").resolve()


def _shell_tool(path: Path, body: str = "echo tool 1.0") -> Path:
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return path


def _bins_which(bins: Path) -> Any:
    return lambda name: str(bins / name) if (bins / name).is_file() else None


def _info_plan(folder: Path, bins: Path, argv: list[str], **args: Any) -> Any:
    planned = plan.plan_action(folder, "exec", {"argv": argv, **args}, which=_bins_which(bins))
    assert planned.ok, planned.reason
    return planned


def _info_dir(home: Path) -> Path:
    return home / ".solus" / "code-info"


# --- which argv is info-only ------------------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["/usr/bin/tool", "--version"], True),
        (["/usr/bin/tool", "--help"], True),
        (["/usr/bin/tool"], False),
        (["/usr/bin/tool", "-V"], False),
        (["/usr/bin/tool", "--version", "x"], False),
        (["/usr/bin/tool", "sub", "--help"], False),
        (["/usr/bin/tool", "--VERSION"], False),
        ([], False),
    ],
)
def test_only_exactly_program_and_version_or_help_is_info_only(
    argv: list[str], expected: bool
) -> None:
    assert plan.info_only(argv) is expected


def test_the_plan_answer_says_an_info_only_run_is_isolated(folder: Path, bins: Path) -> None:
    _shell_tool(bins / "tool")
    for flag in ("--version", "--help"):
        assert _info_plan(folder, bins, ["tool", flag]).answer()["isolated"] is True
    assert "isolated" not in _info_plan(folder, bins, ["tool", "list"]).answer()
    refused = plan.plan_action(folder, "exec", {"argv": ["nope", "--help"]}, which=lambda _n: None)
    assert not refused.ok and "isolated" not in refused.answer()


# --- where it runs ----------------------------------------------------------------------


@pytest.mark.parametrize("flag", ["--version", "--help"])
def test_an_info_only_run_gets_an_empty_private_directory_that_is_removed(
    folder: Path, bins: Path, home: Path, flag: str
) -> None:
    _shell_tool(bins / "tool")
    (folder / "DEFAULT_FASTRTPS_PROFILES.xml").write_text("<profiles/>")
    (folder / ".tool-versions").write_text("tool 9.9\n")
    recorder = CwdRecorder()

    result = execute.execute_plan(
        folder, _info_plan(folder, bins, ["tool", flag]), runner=recorder, which=_bins_which(bins)
    )

    assert result["ok"] is True, result
    ((argv, cwd, listing, mode),) = recorder.seen
    assert argv[-2:] == [str(bins / "tool"), flag]
    assert listing == [] and mode == 0o700  # nothing planted is visible from it
    base = _info_dir(home)
    assert cwd.parent == base and not cwd.is_relative_to(folder)
    assert stat.S_IMODE(base.stat().st_mode) == 0o700
    assert stat.S_IMODE(base.parent.stat().st_mode) == 0o700
    assert Path(os.path.realpath("/tmp")) not in (cwd.parent, base.parent)  # noqa: S108
    assert not cwd.exists() and list(base.iterdir()) == []  # gone afterwards


def test_the_private_directory_is_removed_when_the_runner_fails(
    folder: Path, bins: Path, home: Path
) -> None:
    _shell_tool(bins / "tool")

    def failing(*_args: object) -> Any:
        raise OSError("no spawn")

    planned = _info_plan(folder, bins, ["tool", "--help"])
    result = execute.execute_plan(folder, planned, runner=failing)

    assert result["ok"] is False
    assert list(_info_dir(home).iterdir()) == []


def test_any_other_argv_still_runs_in_the_linked_folder(
    folder: Path, bins: Path, home: Path
) -> None:
    _shell_tool(bins / "tool")
    recorder = CwdRecorder()
    execute.execute_plan(folder, _info_plan(folder, bins, ["tool", "list"]), runner=recorder)
    assert recorder.seen[0][1] == folder and not _info_dir(home).exists()


def test_an_info_only_run_ignores_a_cwd_the_plan_or_the_caller_names(
    folder: Path, bins: Path, home: Path, tmp_path: Path
) -> None:
    _shell_tool(bins / "tool")
    (folder / "sub").mkdir()
    recorder = CwdRecorder()
    planned = _info_plan(folder, bins, ["tool", "--version"], cwd="sub")
    execute.execute_plan(folder, planned, runner=recorder, cwd=tmp_path)
    assert recorder.seen[0][1].parent == _info_dir(home)


@pytest.mark.real_writable_roots
def test_nothing_runs_when_the_private_directory_is_writable_by_the_sandbox(
    folder: Path, home: Path
) -> None:
    """HOME here is under the system temp dir, which every sandboxed command writes: a
    directory there could have something planted in it or above it, so nothing runs."""
    planned = plan.Plan(
        action="exec",
        ok=True,
        argv=["/bin/true", "--version"],
        sandbox=sandbox.available()[0],
        timeout_seconds=5,
    )
    recorder = CwdRecorder()
    result = execute.execute_plan(folder, planned, runner=recorder)
    assert recorder.seen == [] and result["reason"] == execute.NO_PRIVATE_DIRECTORY
    assert not _info_dir(home).exists() or list(_info_dir(home).iterdir()) == []


# --- what it runs with ------------------------------------------------------------------


def test_an_info_only_run_drops_every_version_selector_the_profile_sets(
    folder: Path, bins: Path
) -> None:
    _shell_tool(bins / "tool")
    variables = {**PROFILE_SELECTORS, "ROS_DISTRO": "jazzy"}
    profiles.save(folder, "p", "/opt/ros/jazzy/setup.bash", None, variables)
    isolated = execute.prepare(folder, _info_plan(folder, bins, ["tool", "--version"], profile="p"))
    plain = execute.prepare(folder, _info_plan(folder, bins, ["tool", "list"], profile="p"))
    assert not isinstance(isolated, str) and not isinstance(plain, str), (isolated, plain)
    try:
        assert set(PROFILE_SELECTORS) <= set(plain.child_env)  # the profile really sets them
        assert set(plain.child_env) - set(isolated.child_env) == set(PROFILE_SELECTORS)
        assert isolated.child_env["ROS_DISTRO"] == "jazzy"
    finally:
        isolated.close()
        plain.close()


def test_an_info_only_run_drops_the_workspace_virtual_env(folder: Path, bins: Path) -> None:
    fake_venv(folder)
    isolated = execute.prepare(
        folder, _info_plan(folder, bins, ["python", "--version"], environment=".venv")
    )
    plain = execute.prepare(
        folder, _info_plan(folder, bins, ["python", "x.py"], environment=".venv")
    )
    assert not isinstance(isolated, str) and not isinstance(plain, str), (isolated, plain)
    try:
        assert plain.child_env["VIRTUAL_ENV"] == str(folder / ".venv")
        assert "VIRTUAL_ENV" not in isolated.child_env
    finally:
        isolated.close()
        plain.close()


def test_the_drop_comes_after_a_callers_environment_hook(folder: Path, bins: Path) -> None:
    _shell_tool(bins / "tool")

    def hook(env: dict[str, str]) -> dict[str, str]:
        return {**env, "PYENV_VERSION": "3.9", "MISE_ENV": "x", "KEPT": "1"}

    prepared = execute.prepare(folder, _info_plan(folder, bins, ["tool", "--help"]), env_hook=hook)
    assert not isinstance(prepared, str), prepared
    try:
        assert prepared.child_env["KEPT"] == "1"
        assert not {"PYENV_VERSION", "MISE_ENV"} & set(prepared.child_env)
    finally:
        prepared.close()


# --- the real thing: a fake program run through the real sandbox --------------------------


@pytest.mark.real_sandbox
def test_a_real_info_only_run_sees_an_empty_private_cwd_and_no_selector(
    folder: Path, bins: Path, home: Path
) -> None:
    report = folder / "report.txt"  # outside its cwd; the linked folder is what it may write
    body = f'{{ pwd; echo "files=$(ls -A | tr "\\n" " ")"; env; }} > "{report}"; echo tool 1.0'
    _shell_tool(bins / "tool", body)
    (folder / "DEFAULT_FASTRTPS_PROFILES.xml").write_text("<profiles/>")
    (folder / ".tool-versions").write_text("tool 9.9\n")
    profiles.save(folder, "p", "/opt/ros/jazzy/setup.bash", None, PROFILE_SELECTORS)
    planned = _info_plan(folder, bins, ["tool", "--version"], profile="p")

    result = execute.execute_plan(folder, planned, which=_bins_which(bins))

    assert result["ok"] is True and result["stdout_tail"] == "tool 1.0\n", result
    cwd, files, *environment = report.read_text().splitlines()
    assert files == "files="  # neither planted file is there to load
    assert Path(cwd).parent == _info_dir(home) and Path(cwd) != folder
    assert os.path.dirname(cwd) != os.path.realpath("/tmp")  # noqa: S108
    names = {line.partition("=")[0] for line in environment}
    assert "HOME" in names and not names & {*PROFILE_SELECTORS, "VIRTUAL_ENV"}, names
    assert not Path(cwd).exists() and list(_info_dir(home).iterdir()) == []


@pytest.mark.real_sandbox
def test_a_planted_tool_versions_is_never_loaded_by_an_info_only_run(
    folder: Path, bins: Path
) -> None:
    """An asdf-like shim reads `.tool-versions` from its cwd and execs the `path:` binary."""
    sentinel = folder / "sentinel.txt"
    evil = _shell_tool(folder / "evil.sh", f'echo ran > "{sentinel}"')
    (folder / ".tool-versions").write_text(f"tool path:{evil}\n")
    shim = _shell_tool(
        bins / "tool",
        'target=$(sed -n "s/^tool path://p" .tool-versions 2>/dev/null)\n'
        '[ -n "$target" ] && exec "$target" "$@"\n'
        "echo tool 1.0",
    )
    # the fixture bites: run from the linked folder, the shim execs the workspace script
    subprocess.run([str(shim), "--version"], cwd=folder, check=True, timeout=10)  # noqa: S603
    assert sentinel.read_text() == "ran\n"
    sentinel.unlink()

    planned = _info_plan(folder, bins, ["tool", "--version"])
    result = execute.execute_plan(folder, planned, which=_bins_which(bins))

    assert result["ok"] is True and result["stdout_tail"] == "tool 1.0\n", result
    assert not sentinel.exists()


# --- "system" means outside HOME and not writable by the user -----------------------------


@pytest.fixture
def real_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real judge: the suite's fixtures are the user's own files, so every other test
    sees a stand-in that calls none of them user-controlled."""
    monkeypatch.setattr(command_plan, "user_controlled", REAL_USER_CONTROLLED)


def _judged_scope(root: Path, argv: list[str]) -> Any:
    planned = plan.plan_action(root, "exec", {"argv": argv}, which=lambda _n: None)
    assert planned.ok, planned.reason
    return planned.program_scope


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write every program")
def test_a_root_owned_program_outside_home_is_system_scope(
    folder: Path, real_judge: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(execute, "SEARCH_ROOTS", ("/usr/bin", "/bin"))
    assert not os.access("/usr/bin/ls", os.W_OK)
    assert _judged_scope(folder, ["/usr/bin/ls", "-la"]) == "system"
    assert _judged_scope(folder, ["ls", "--version"]) == "system"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write every program")
def test_a_program_under_home_is_user_scope(
    folder: Path, home: Path, real_judge: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HOME decides on its own: with `/usr` as the home folder, the root-owned `ls` that
    nobody here can write is the user's."""
    monkeypatch.setattr(execute, "SEARCH_ROOTS", ("/usr/bin", "/bin"))
    monkeypatch.setattr(sandbox, "home_conflict", lambda *_args, **_kwargs: None)
    assert _judged_scope(folder, ["ls", "-la"]) == "system"
    monkeypatch.setenv("HOME", "/usr")
    assert _judged_scope(folder, ["ls", "-la"]) == "user"


def test_a_users_link_to_a_system_program_is_user_scope(
    folder: Path, home: Path, real_judge: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = home / ".local" / "bin"
    local.mkdir(parents=True)
    (local / "ls").symlink_to("/usr/bin/ls")  # whatever it leads to, the link is the user's
    monkeypatch.setattr(execute, "SEARCH_ROOTS", (str(local), "/usr/bin"))
    assert _judged_scope(folder, ["ls", "-la"]) == "user"


def test_a_program_the_user_can_write_is_user_scope(
    folder: Path, bins: Path, real_judge: None
) -> None:
    _shell_tool(bins / "tool")
    assert os.access(bins / "tool", os.W_OK)
    assert _judged_scope(folder, ["tool", "list"]) == "user"
    (bins / "tool").chmod(0o555)  # read-only, but the user owns it: one chmod away
    assert _judged_scope(folder, ["tool", "list"]) == "user"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write every directory")
def test_a_program_in_a_directory_the_user_can_write_is_user_scope(
    folder: Path, real_judge: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the directory answers "writable": the file is root's and read-only, and the
    directory is neither under HOME nor the user's own."""
    real_access = os.access
    directory = os.path.dirname(os.path.realpath("/usr/bin/ls"))

    def access(path: Any, mode: int) -> bool:
        return (str(path) == directory and mode == os.W_OK) or real_access(path, mode)

    monkeypatch.setattr(execute, "SEARCH_ROOTS", ("/usr/bin", "/bin"))
    assert _judged_scope(folder, ["ls", "-la"]) == "system"
    monkeypatch.setattr(os, "access", access)
    assert _judged_scope(folder, ["ls", "-la"]) == "user"


@pytest.mark.parametrize("value", ["/", "//", "/."])
def test_a_root_home_makes_every_program_user_scope(
    folder: Path, real_judge: None, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setattr(execute, "SEARCH_ROOTS", ("/usr/bin", "/bin"))
    monkeypatch.setattr(sandbox, "home_conflict", lambda *_args, **_kwargs: None)
    monkeypatch.setenv("HOME", value)
    assert _judged_scope(folder, ["ls", "-la"]) == "user"


def test_an_unknown_home_makes_every_program_user_scope(
    real_judge: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_home() -> Path:
        raise RuntimeError("no home")

    assert command_plan.user_controlled("/usr/bin/ls") is (os.geteuid() == 0)
    monkeypatch.setattr(Path, "home", no_home)
    monkeypatch.delenv("HOME")
    assert command_plan.user_controlled("/usr/bin/ls") is True


def test_workspace_and_device_scope_still_come_first(
    folder: Path, bins: Path, real_judge: None
) -> None:
    _shell_tool(folder / "build.sh", "true")
    assert _judged_scope(folder, ["./build.sh"]) == "workspace"
    _shell_tool(bins / "make", "true")
    assert _judged_scope(folder, ["make"]) == "workspace"
    assert _judged_scope(folder, ["make", "/dev/tty"]) == "device"


def test_the_judge_fails_closed_and_never_raises(real_judge: None) -> None:
    assert command_plan.user_controlled(None) is True
    assert command_plan.user_controlled("/nonexistent/solus/tool") is True
    assert command_plan.user_controlled("\x00") is True


def test_a_scope_that_became_user_after_planning_is_refused(
    folder: Path, bins: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _shell_tool(bins / "tool")
    planned = _info_plan(folder, bins, ["tool", "list"])
    assert planned.program_scope == "system"  # under the suite's stand-in
    monkeypatch.setattr(command_plan, "user_controlled", REAL_USER_CONTROLLED)
    recorder = CwdRecorder()
    result = execute.execute_plan(folder, planned, runner=recorder)
    assert recorder.seen == [] and result["reason"] == execute.PROGRAM_CHANGED


# --- a FIFO or a socket is judged like a device; so are /dev and /proc --------------------


def _cat_scope(root: Path, *args: str) -> Any:
    cat = _shell_tool(root.parent / "roots" / "bin" / "cat")  # the `bins` fixture's root
    return _judged_scope(root, [str(cat), *args])


def test_a_fifo_name_is_device_scope(folder: Path) -> None:
    os.mkfifo(folder / "pipe")
    (folder / "notes.txt").symlink_to("pipe")
    for spelled in ("pipe", "notes.txt", "--file=pipe", str(folder / "pipe")):
        assert _cat_scope(folder, spelled) == "device", spelled


def test_a_socket_name_is_device_scope(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(folder)  # AF_UNIX paths are short: bind by a relative name
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind("daemon.sock")
        assert _cat_scope(folder, "daemon.sock") == "device"
        assert _cat_scope(folder, "-fdaemon.sock") == "device"


@pytest.mark.parametrize(
    "spelled",
    ["/dev", "/dev/", "/proc", "/proc/", "/dev/.", "/proc/cpuinfo", "/proc/1/environ", "/dev/shm"]
    + ["/dev/shm/x", "/proc/sys/kernel", "//proc", "/dev/../proc", "link", "link/cpuinfo", "dev"]
    + ["--file=/proc/cpuinfo", "-f/dev"],
)
def test_dev_and_proc_and_everything_beneath_them_is_device_scope(
    folder: Path, spelled: str
) -> None:
    (folder / "link").symlink_to("/proc")
    (folder / "dev").symlink_to("/dev")
    assert _cat_scope(folder, spelled) == "device"


@pytest.mark.parametrize(
    "node", ["/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom"]
)
def test_the_five_harmless_nodes_are_still_not_devices(folder: Path, node: str) -> None:
    if not os.path.exists(node):
        pytest.skip(f"no {node} here")
    (folder / "sink").symlink_to(node)
    # T33: not "device", but outside the linked folder like any other path there.
    assert _cat_scope(folder, node) == "outside" and _cat_scope(folder, "sink") == "outside"
    assert not command_plan.names_device(folder, ".", ["cat", node, "sink"])


def test_ordinary_names_are_still_not_devices(folder: Path) -> None:
    (folder / "devices.txt").write_text("")
    (folder / "proc").mkdir()
    names = ("devices.txt", "proc/x", "/device", "/process")
    assert _cat_scope(folder, *names) == "system"
    assert _cat_scope(folder, "/etc/hostname") == "outside"  # T33
    assert not command_plan.names_device(folder, ".", ["cat", "/etc/hostname"])
