"""SOLUSDEV-326 — Build auto-run confinement (docs/api/code-command-execution.md §3.1):
a `confine: true` exec runs in a bubblewrap namespace with a minimal /dev, no home, no
/run and no session sockets, the linked folder read-only, and Landlock still inside. The
plan says whether it can (`confinable`); where it cannot, nothing runs unconfined.

The real-namespace tests need a trusted /usr/bin/bwrap and skip cleanly without one. A
pseudo-terminal stands in for a device: never a serial node."""

import json
import os
import shutil
import site
import socket
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from code_paths import SOLUS_DIR, overlay_module  # isort: skip
from sandbox_fixture import pinned_sandbox_probe, test_writable_roots  # noqa: F401  # isort: skip
from sandbox_fixture import FAKE_KIND, skip_or_fail  # isort: skip

confine = overlay_module("confine")
execute = overlay_module("execute")
plan = overlay_module("plan")
profiles = overlay_module("profiles")
sandbox = overlay_module("sandbox")
server = overlay_module("server")
arduino_process = overlay_module("arduino_process")

HELPER = str(SOLUS_DIR / "landlock_exec.py")
PYTHON = "/usr/bin/python3"
NO_BWRAP = "no trusted /usr/bin/bwrap"
#: Every bwrap option the confined argv may use: nothing that binds writable or a device.
ALLOWED_FLAGS = {
    "--unshare-all",
    "--die-with-parent",
    "--new-session",
    "--cap-drop",
    "--ro-bind-try",
    "--ro-bind",
    "--proc",
    "--dev",
    "--tmpfs",
    "--chdir",
}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("HOME", str(path))
    return path


@pytest.fixture
def ws(tmp_path: Path, home: Path) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "notes.txt").write_text("hello\n")
    return root.resolve()


# --- the argv ------------------------------------------------------------------------


def _namespace_parts(argv: list[str]) -> tuple[list[str], list[str], list[str]]:
    """(bwrap options, helper argv, program argv)."""
    first = argv.index("--")
    second = argv.index("--", first + 1)
    return argv[:first], argv[first + 1 : second], argv[second + 1 :]


def _flag_values(options: list[str], flag: str) -> list[str]:
    return [options[i + 1] for i, option in enumerate(options) if option == flag]


def test_the_argv_is_a_closed_namespace_around_the_landlock_helper(ws: Path, home: Path) -> None:
    argv = confine.namespace_argv(["/usr/bin/ls", "-la"], root=ws, workdir=ws, env_fd=7)
    options, helper, program = _namespace_parts(argv)
    assert options[:6] == [
        "/usr/bin/bwrap",
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
    ]
    assert {option for option in options if option.startswith("--")} <= ALLOWED_FLAGS
    assert _flag_values(options, "--ro-bind-try") == list(confine.SYSTEM_ROOTS)
    assert _flag_values(options, "--dev") == ["/dev"]
    assert _flag_values(options, "--proc") == ["/proc"]
    assert _flag_values(options, "--tmpfs") == ["/tmp", str(home)]
    # System binds, then the empty /dev, /tmp and HOME, then the folder: bwrap applies in order.
    assert options.index("--dev") < options.index("--tmpfs") < options.index("--ro-bind")
    assert _flag_values(options, "--ro-bind") == [str(ws), HELPER]
    assert _flag_values(options, "--chdir") == [str(ws)]
    python = os.path.realpath(sys.executable)
    keyring = "--new-session-keyring"  # confined runs only: an approved run keeps its keyring
    assert helper[:9] == [python, "-I", "-S", HELPER, keyring, "--env-fd", "7", "--home", str(home)]
    assert keyring not in sandbox.wrap(sandbox.KIND_LINUX, program, workspace=ws, env_fd=7)
    # HOME is under the temp dir here, and a path that holds HOME is never granted.
    assert _flag_values(helper, "--rw") == ["/dev/null", "/dev/zero"]
    assert program == ["/usr/bin/ls", "-la"]


def test_tmp_is_writable_inside_when_it_does_not_hold_home(ws: Path) -> None:
    argv = confine.namespace_argv(
        ["/usr/bin/true"], root=ws, workdir=ws, home=Path("/home/u"), env_fd=3
    )
    assert _flag_values(_namespace_parts(argv)[1], "--rw") == ["/tmp", "/dev/null", "/dev/zero"]


def test_the_private_directory_is_bound_read_only_and_entered(ws: Path, tmp_path: Path) -> None:
    private = tmp_path / "private"
    private.mkdir()
    argv = confine.namespace_argv(
        ["/usr/bin/true"], root=ws, workdir=private, private=private, env_fd=3
    )
    options = _namespace_parts(argv)[0]
    assert _flag_values(options, "--ro-bind") == [str(ws), HELPER, str(private)]
    assert _flag_values(options, "--chdir") == [str(private)]


def test_any_other_workdir_outside_the_folder_is_refused(
    ws: Path, tmp_path: Path, home: Path
) -> None:
    private, other = tmp_path / "private", tmp_path / "other"
    private.mkdir()
    other.mkdir()
    for workdir, given in ((other, private), (other, None), (home, None), (private, None)):
        with pytest.raises(ValueError):
            confine.namespace_argv(
                ["/usr/bin/true"], root=ws, workdir=workdir, private=given, env_fd=3
            )


def test_a_workdir_swapped_for_a_link_out_of_the_folder_is_refused(ws: Path, home: Path) -> None:
    (ws / "sub").symlink_to(home)  # the swap a concurrent writer wins: `sub` now leads to HOME
    with pytest.raises(ValueError):
        confine.namespace_argv(["/usr/bin/true"], root=ws, workdir=ws / "sub", env_fd=3)


def test_a_workdir_inside_the_folder_is_judged_on_its_resolved_path(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (ws / "sub").mkdir()
    ok = confine.namespace_argv(["/usr/bin/true"], root=ws, workdir=ws / "sub", env_fd=3)
    assert _flag_values(_namespace_parts(ok)[0], "--chdir") == [str(ws / "sub")]
    runtime = confine.exposes_runtime
    monkeypatch.setattr(confine, "exposes_runtime", lambda path: path != str(ws) or runtime(path))
    with pytest.raises(ValueError, match=confine.UNAVAILABLE):
        confine.namespace_argv(["/usr/bin/true"], root=ws, workdir=ws / "sub", env_fd=3)
    monkeypatch.undo()
    monkeypatch.setattr(sandbox, "holds_home", lambda path, _home: path.endswith("sub"))
    with pytest.raises(ValueError, match="home"):
        confine.namespace_argv(["/usr/bin/true"], root=ws, workdir=ws / "sub", env_fd=3)


def test_a_namespace_that_cannot_be_built_closes_the_descriptor_and_never_raises(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> list[str]:
        raise OSError(22, "Invalid argument")

    monkeypatch.setattr(confine, "namespace_argv", broken)
    before = set(os.listdir("/proc/self/fd"))
    result = execute.execute_plan(ws, _exec_plan(confine=True))
    assert result["ok"] is False and result["exit_code"] is None
    assert set(os.listdir("/proc/self/fd")) == before


def test_an_interpreter_outside_the_system_roots_gets_its_prefix_bound(
    ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix = tmp_path / "uv" / "cpython"
    (prefix / "bin").mkdir(parents=True)
    python = prefix / "bin" / "python3"
    python.write_text("")
    monkeypatch.setattr(confine.sys, "executable", str(python))
    monkeypatch.setattr(confine.sys, "_base_executable", str(python), raising=False)
    monkeypatch.setattr(confine.sys, "base_prefix", str(prefix))
    monkeypatch.setattr(confine.sys, "prefix", str(prefix))
    argv = confine.namespace_argv(["/usr/bin/true"], root=ws, workdir=ws, env_fd=3)
    options, helper, _ = _namespace_parts(argv)
    assert _flag_values(options, "--ro-bind") == [str(ws), HELPER, str(prefix)]
    assert helper[0] == str(python)


def test_a_copied_interpreter_outside_its_prefix_and_the_system_roots_is_bound_itself(
    ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `venv --copies` copy whose base interpreter is not a system one (sys._base_executable is
    the copy itself): the copy and its pyvenv.cfg are bound. The shipped layout, a copy of a
    system interpreter, runs the helper under the base instead (the next test)."""
    python = tmp_path / "fork" / ".venv" / "bin" / "python3"
    python.parent.mkdir(parents=True)
    python.write_text("")
    monkeypatch.setattr(confine.sys, "executable", str(python))
    monkeypatch.setattr(confine.sys, "_base_executable", str(python), raising=False)
    monkeypatch.setattr(confine.sys, "base_prefix", "/usr")
    monkeypatch.setattr(confine.sys, "prefix", str(tmp_path / "fork" / ".venv"))
    (tmp_path / "fork" / ".venv" / "pyvenv.cfg").write_text("")
    options, helper, _ = _namespace_parts(
        confine.namespace_argv(["/usr/bin/true"], root=ws, workdir=ws, env_fd=3)
    )
    cfg = str(tmp_path / "fork" / ".venv" / "pyvenv.cfg")
    assert _flag_values(options, "--ro-bind") == [str(ws), HELPER, "/usr", str(python), cfg]
    assert helper[0] == str(python)


def test_a_venv_whose_base_interpreter_is_a_system_one_runs_the_helper_under_the_base(
    ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    python = tmp_path / "fork" / ".venv" / "bin" / "python3"
    python.parent.mkdir(parents=True)
    python.write_text("")
    monkeypatch.setattr(confine.sys, "executable", str(python))
    monkeypatch.setattr(confine.sys, "_base_executable", "/usr/bin/python3", raising=False)
    options, helper, _ = _namespace_parts(
        confine.namespace_argv(["/usr/bin/true"], root=ws, workdir=ws, env_fd=3)
    )
    assert _flag_values(options, "--ro-bind") == [str(ws), HELPER]
    assert helper[0] == os.path.realpath("/usr/bin/python3")


def _appdata_env(
    base_parent: Path, data: Path, monkeypatch: pytest.MonkeyPatch, base_name: str = "base"
) -> tuple[Path, Path, Path]:
    """The server as SOLUSDEV-329 runs it: a `venv --copies` copy in <data>/mcp-envs/code over a
    base Python outside the system roots. (env, base prefix, the copy)."""
    prefix = base_parent / base_name
    (prefix / "bin").mkdir(parents=True)
    (prefix / "bin" / "python3").write_text("")
    env = data / "mcp-envs" / "code"
    (env / "bin").mkdir(parents=True)
    copy = env / "bin" / "python"
    copy.write_text("")
    (env / "pyvenv.cfg").write_text(f"home = {prefix}/bin\n")
    monkeypatch.setattr(confine.sys, "executable", str(copy))
    monkeypatch.setattr(
        confine.sys, "_base_executable", str(prefix / "bin" / "python3"), raising=False
    )
    monkeypatch.setattr(confine.sys, "base_prefix", str(prefix))
    monkeypatch.setattr(confine.sys, "prefix", str(env))
    return env.resolve(), prefix.resolve(), copy.resolve()


def test_an_app_data_env_over_a_user_base_binds_the_base_the_copy_and_its_cfg(
    ws: Path, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, prefix, copy = _appdata_env(home, tmp_path / "data", monkeypatch, "conda")
    options, helper, _ = _namespace_parts(
        confine.namespace_argv(["/usr/bin/true"], root=ws, workdir=ws, env_fd=3)
    )
    binds = [str(ws), HELPER, str(prefix), str(copy), str(env / "pyvenv.cfg")]
    assert _flag_values(options, "--ro-bind") == binds
    assert helper[0] == str(copy)


def test_a_failed_smoke_run_logs_the_first_line_of_bwraps_stderr(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    done = subprocess.CompletedProcess([], 1, b"", b"bwrap: execvp: No such file\nsecond line\n")
    monkeypatch.setattr(confine.subprocess, "run", lambda *_a, **_k: done)
    with caplog.at_level("WARNING", logger="solus.code.confine"):
        assert confine.bwrap_smoke() is False
    assert "bwrap: execvp: No such file" in caplog.text and "second line" not in caplog.text


def test_the_argv_refuses_a_folder_that_holds_home(home: Path) -> None:
    with pytest.raises(ValueError, match="home folder"):
        confine.namespace_argv(["/usr/bin/true"], root=home, workdir=home, env_fd=3)


# --- a folder that would bring the session's sockets back in --------------------------

#: A read-only bind does not stop connect(): X11 and tmux listen in /tmp, the user bus
#: and systemd in /run/user/$UID, docker in /run.
RUNTIME_ROOTS = [
    "/tmp",  # noqa: S108 - never written: a root the plan must refuse to confine
    "/var/tmp",  # noqa: S108
    "/var",
    "/run",
    "/var/run",
    "/run/user/1000/project",
    "/run/docker",  # anywhere inside /run: the docker socket lives at /run/docker.sock
    "/var/run/project",
    "/dev",
    "/dev/shm",  # noqa: S108
    "/proc",
    "/proc/self",
    "/sys",
    "/sys/kernel",
    "/mnt/wslg",  # WSLg's runtime directory and X11 sockets, with no systemd to put it in /run
    "/mnt/wslg/runtime-dir",
    "/mnt/wsl",  # WSL2's shared tmpfs: Docker Desktop's integration sockets
    "/mnt/wsl/docker-desktop/shared-sockets",
]
ELSEWHERE = "/home/solus-test-nobody"  # a HOME none of those roots holds


@pytest.fixture
def can_confine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Confinement is available and HOME is out of the way: only the folder decides."""
    monkeypatch.setattr(confine, "unavailable", lambda: None)
    monkeypatch.setenv("HOME", ELSEWHERE)


@pytest.mark.parametrize("folder", RUNTIME_ROOTS)
def test_a_folder_that_holds_a_runtime_tree_is_never_confined(
    folder: str, tmp_path: Path, can_confine: None
) -> None:
    root = Path(folder)
    assert confine.confinable(tmp_path, _exec_plan()) is True  # the control
    assert confine.confinable(root, _exec_plan()) is False
    with pytest.raises(ValueError, match=confine.UNAVAILABLE):
        confine.namespace_argv(["/usr/bin/true"], root=root, workdir=root, env_fd=3)


def test_a_folder_at_around_or_inside_the_session_runtime_directory_is_never_confined(
    tmp_path: Path, can_confine: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = tmp_path / "run" / "user"
    inside = session / "app"
    inside.mkdir(parents=True)
    folders = (session.parent, session, inside)
    assert all(confine.confinable(folder, _exec_plan()) for folder in folders)  # the control
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(session))
    for folder in folders:
        assert confine.confinable(folder, _exec_plan()) is False
        with pytest.raises(ValueError, match=confine.UNAVAILABLE):
            confine.namespace_argv(["/usr/bin/true"], root=folder, workdir=folder, env_fd=3)
    sibling = tmp_path / "ws"
    sibling.mkdir()  # a temp-tree folder is walked for sockets, so it must exist
    assert confine.confinable(sibling, _exec_plan()) is True  # a sibling is untouched


def _listen(path: Path) -> socket.socket:
    """A live unix socket at `path`, standing in for a tmux or X11 server's."""
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(1)
    return server


def test_a_temp_folder_that_holds_a_socket_is_never_confined(
    can_confine: None,
) -> None:
    """Inside /tmp only a folder with no socket beneath it is confined: tmux, X11 and ssh
    agents keep theirs there, and a read-only bind does not stop connect()."""
    with tempfile.TemporaryDirectory(dir="/tmp") as top:  # noqa: S108 - a short socket path
        root = Path(top)
        (root / "src").mkdir()
        assert confine.confinable(root, _exec_plan()) is True  # the control: no socket
        server = _listen(root / "src" / "s")
        try:
            assert confine.confinable(root, _exec_plan()) is False
            with pytest.raises(ValueError, match=confine.UNAVAILABLE):
                confine.namespace_argv(["/usr/bin/true"], root=root, workdir=root, env_fd=3)
        finally:
            server.close()


def test_a_temp_folder_that_holds_a_fifo_is_never_confined(
    tmp_path: Path, can_confine: None
) -> None:
    """Landlock's /tmp grant covers a /tmp folder, so only the folder's own read-only bind
    stands, and it does not stop open(O_WRONLY) on a FIFO."""
    root = Path(tempfile.mkdtemp(prefix="solus-fifo-"))
    try:
        assert confine.confinable(root, _exec_plan()) is True  # the control
        os.mkfifo(root / "ctl")
        assert confine.confinable(root, _exec_plan()) is False
        with pytest.raises(ValueError, match=confine.UNAVAILABLE):
            confine.namespace_argv(["/usr/bin/true"], root=root, workdir=root, env_fd=3)
    finally:
        shutil.rmtree(root)


def test_the_socket_walk_fails_closed(can_confine: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """More entries than the bound, or a directory the walk cannot read, is not confined."""
    with tempfile.TemporaryDirectory(dir="/tmp") as top:  # noqa: S108
        root = Path(top)
        for name in ("a", "b", "c"):
            (root / name).write_text("x")
        assert confine.confinable(root, _exec_plan()) is True
        monkeypatch.setattr(confine, "SOCKET_WALK_LIMIT", 2)
        assert confine.holds_socket(str(root), limit=2) is True
        monkeypatch.undo()
        monkeypatch.setattr(confine, "unavailable", lambda: None)
        monkeypatch.setenv("HOME", ELSEWHERE)
        closed = root / "closed"
        closed.mkdir(mode=0o000)
        try:
            assert confine.holds_socket(str(root)) is True
            assert confine.confinable(root, _exec_plan()) is False
        finally:
            closed.chmod(0o700)


def test_a_folder_outside_the_temp_trees_is_not_walked(
    can_confine: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The walk is for temp-tree folders only: an ordinary project is never walked."""
    walked: list[str] = []
    monkeypatch.setattr(confine, "holds_socket", lambda root, limit=0: walked.append(root))
    assert confine.exposes_runtime("/home/solus-test-nobody/project") is False
    assert walked == []


def test_the_plan_refuses_to_confine_a_runtime_folder(can_confine: None) -> None:
    root = Path("/tmp")  # noqa: S108 - planned, never run
    plain = _planned(root, {"argv": ["ls"]})
    assert plain.ok and plain.answer()["confinable"] is False, plain.reason
    refused = _planned(root, {"argv": ["ls"], "confine": True})
    assert refused.ok is False and refused.reason == confine.UNAVAILABLE


# --- availability --------------------------------------------------------------------


def test_the_probe_names_why_confinement_is_unavailable() -> None:
    yes, no = (lambda: True), (lambda: False)
    assert confine.bwrap_unavailable("linux", trusted=yes, smoke=yes) is None
    assert "platform" in confine.bwrap_unavailable("darwin", trusted=yes, smoke=yes)
    assert "bwrap" in confine.bwrap_unavailable("linux", trusted=no, smoke=yes)
    assert "namespace" in confine.bwrap_unavailable("linux", trusted=yes, smoke=no)


def test_a_missing_bwrap_makes_confinement_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(arduino_process, "BWRAP", tmp_path / "no-bwrap")
    assert arduino_process.trusted_bwrap() is False
    assert "bwrap" in confine.bwrap_unavailable("linux")
    assert confine.bwrap_smoke() is False  # and the smoke run cannot start


def test_a_bwrap_the_user_could_replace_is_not_trusted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = tmp_path / "bwrap"
    mine.write_text('#!/bin/sh\nexec "$@"\n')
    mine.chmod(0o755)
    monkeypatch.setattr(arduino_process, "BWRAP", mine)
    assert arduino_process.trusted_bwrap() is False  # not root-owned


def test_a_smoke_run_that_fails_or_hangs_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing(*_args: object, **_kwargs: object) -> Any:
        return subprocess.CompletedProcess([], 1)

    def hanging(*_args: object, **_kwargs: object) -> Any:
        raise subprocess.TimeoutExpired([], 10)

    for run in (failing, hanging):
        monkeypatch.setattr(confine.subprocess, "run", run)
        assert confine.bwrap_smoke() is False


# --- the plan ------------------------------------------------------------------------


def _planned(root: Path, args: dict[str, Any], action: str = "exec") -> Any:
    return plan.plan_action(root, action, args, which=execute.pinned_which)


def test_an_exec_plan_answers_confinable_and_no_other_action_does(ws: Path) -> None:
    planned = _planned(ws, {"argv": ["/usr/bin/ls"]})
    assert planned.ok and planned.confinable is True and planned.confine is False
    assert planned.answer()["confinable"] is True
    started = _planned(ws, {"argv": ["/usr/bin/ls"]}, "process_start")
    assert started.ok and "confinable" not in started.answer()
    assert "confinable" not in _planned(ws, {"argv": ["bash", "-c", "x"]}).answer()  # refused


def test_no_confinement_means_not_confinable_and_a_confined_call_is_refused(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(confine, "unavailable", lambda: NO_BWRAP)
    plain = _planned(ws, {"argv": ["/usr/bin/ls"]})
    assert plain.ok and plain.answer()["confinable"] is False
    refused = _planned(ws, {"argv": ["/usr/bin/ls"], "confine": True})
    assert refused.ok is False and refused.reason == confine.UNAVAILABLE
    assert refused.reason == "confinement unavailable: the command was not run"


def test_confine_is_a_real_boolean_and_exec_only(ws: Path) -> None:
    for value in ("true", 1, None, [True]):
        refused = _planned(ws, {"argv": ["/usr/bin/ls"], "confine": value})
        assert refused.ok is False and "confine" in refused.reason
    assert _planned(ws, {"argv": ["/usr/bin/ls"], "confine": True}).confine is True
    started = _planned(ws, {"argv": ["/usr/bin/ls"], "confine": True}, "process_start")
    assert started.ok is False and started.reason == "unexpected argument: confine"


def _exec_plan(**fields: Any) -> Any:
    base = {"action": "exec", "ok": True, "argv": ["/usr/bin/ls"], "sandbox": FAKE_KIND}
    base["program_realpath"] = os.path.realpath("/usr/bin/ls")
    return plan.Plan(**{**base, **fields})


def _env_profile(*variables: tuple[str, str]) -> Any:
    return profiles.Profile(
        name="p", setup_file="/x.sh", extends=None, captured_at="t", variables=variables, digest="d"
    )


def test_not_confinable_when_the_namespace_cannot_see_what_the_command_needs(
    ws: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert confine.confinable(ws, _exec_plan()) is True
    tool = home / "bin" / "tool"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\n")
    hidden = _exec_plan(argv=[str(tool)], program_realpath=str(tool))
    assert confine.confinable(ws, hidden) is False
    # A link in a system-looking place to a program the namespace hides.
    assert confine.confinable(ws, _exec_plan(program_realpath=str(tool))) is False
    assert confine.confinable(ws, _exec_plan(program_realpath=None)) is False
    overlay = _env_profile(("AMENT_PREFIX_PATH", f"/opt:{home}/bin"))
    assert confine.confinable(ws, _exec_plan(profile=overlay)) is False
    system = _env_profile(("AMENT_PREFIX_PATH", "/opt:/usr/share"), ("X", "/no/such/path"))
    assert confine.confinable(ws, _exec_plan(profile=system)) is True
    inside = ws / "tool.sh"
    inside.write_text("#!/bin/sh\n")
    assert confine.confinable(ws, _exec_plan(argv=[str(inside)], program_realpath=str(inside)))
    monkeypatch.setenv("HOME", "/")
    assert confine.confinable(ws, _exec_plan()) is False


# --- a folder that holds what the helper runs from ----------------------------------------


@pytest.fixture
def user_base(
    can_confine: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Path]:
    """An app-data env over a base outside the system roots, a fake helper script, and a
    sibling folder that holds none of them."""
    env, prefix, _copy = _appdata_env(tmp_path / "pyroot", tmp_path / "data", monkeypatch)
    fork = tmp_path / "fork" / "solus"
    fork.mkdir(parents=True)
    (fork / "landlock_exec.py").write_text("")
    monkeypatch.setattr(confine.sandbox, "LANDLOCK_HELPER", fork / "landlock_exec.py")
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    return {"env": env, "prefix": prefix, "fork": fork, "sibling": sibling, "data": env.parents[1]}


def _system_base(monkeypatch: pytest.MonkeyPatch, user_base: dict[str, Path]) -> None:
    monkeypatch.setattr(confine.sys, "_base_executable", "/usr/bin/python3", raising=False)


def test_a_folder_that_holds_or_is_the_user_env_or_base_is_not_confinable(
    user_base: dict[str, Path],
) -> None:
    assert confine.confinable(user_base["sibling"], _exec_plan()) is True  # the control
    prefix, env = user_base["prefix"], user_base["env"]
    for folder in (user_base["data"], env.parent, env, prefix.parent, prefix, prefix / "bin"):
        assert confine.confinable(folder, _exec_plan()) is False, folder
    inside = prefix / "lib" / "python3.12"
    inside.mkdir(parents=True)
    assert confine.confinable(inside, _exec_plan()) is False


def test_a_copy_without_its_pyvenv_cfg_cannot_confine_any_folder(
    user_base: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Final review of the merge: without pyvenv.cfg CPython looks for its standard library in
    every ancestor of the copy, so no list of paths bounds what the helper could start from."""
    assert confine.confinable(user_base["sibling"], _exec_plan()) is True  # the control
    (user_base["env"] / "pyvenv.cfg").unlink()
    monkeypatch.setattr(confine.sys, "prefix", str(user_base["prefix"]))  # as CPython then sets it
    assert confine.confinable(user_base["sibling"], _exec_plan()) is False
    with pytest.raises(ValueError, match="confinement unavailable"):
        confine.namespace_argv(
            ["/usr/bin/true"], root=user_base["sibling"], workdir=user_base["sibling"], env_fd=3
        )


def test_the_lib_folder_above_a_user_base_is_not_confinable(
    user_base: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """CPython looks for `lib/pythonXY.zip` in every ancestor of the base's bin directory before
    it looks anywhere else (measured in the final review), so a folder that IS such a `lib` could
    supply the helper's standard library. A folder inside it cannot make that file."""
    above = user_base["prefix"].parent  # holds the base: refused already
    lib, beside, inner = above / "lib", above / "lib2", above / "lib" / "project"
    higher = above.parent / "lib"
    for folder in (inner, beside, higher):
        folder.mkdir(parents=True)
    assert confine.confinable(beside, _exec_plan()) is True  # the control
    assert confine.confinable(lib, _exec_plan()) is False
    assert confine.confinable(higher, _exec_plan()) is False
    assert confine.confinable(inner, _exec_plan()) is True
    link = above.parent / "elsewhere"
    link.symlink_to(lib)
    assert confine.confinable(link, _exec_plan()) is False  # a symlink to it is it
    _system_base(monkeypatch, user_base)  # a system base's ancestors are not the user's to write
    assert confine.confinable(lib, _exec_plan()) is True


@pytest.mark.parametrize("base", ["system", "user"])
def test_a_folder_that_holds_or_lies_in_the_helper_scripts_directory_is_not_confinable(
    user_base: dict[str, Path], monkeypatch: pytest.MonkeyPatch, base: str
) -> None:
    if base == "system":
        _system_base(monkeypatch, user_base)
    fork = user_base["fork"]
    assert confine.confinable(user_base["sibling"], _exec_plan()) is True
    (fork / "deeper").mkdir()
    for folder in (fork, fork.parent, fork.parent.parent, fork / "deeper"):
        assert confine.confinable(folder, _exec_plan()) is False, folder


def test_a_confined_call_on_such_a_folder_is_refused_and_nothing_runs(
    user_base: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(folder: Path) -> None:
        with pytest.raises(ValueError, match=confine.UNAVAILABLE):
            confine.namespace_argv(["/usr/bin/true"], root=folder, workdir=folder, env_fd=3)

    refused(user_base["data"])  # holds the env (a)
    _system_base(monkeypatch, user_base)
    refused(user_base["fork"].parent)  # holds the helper script (b), system base


def test_a_symlink_does_not_get_around_it(
    user_base: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    linked = tmp_path / "linked"
    linked.symlink_to(user_base["data"])  # the folder is given through a link
    assert confine.confinable(linked, _exec_plan()) is False
    fork_link = tmp_path / "fork_link"
    fork_link.symlink_to(user_base["fork"].parent)
    assert confine.confinable(fork_link, _exec_plan()) is False
    # The env is reached through a symlinked data folder.
    data_link = tmp_path / "data_link"
    data_link.symlink_to(user_base["data"])
    env = data_link / "mcp-envs" / "code"
    monkeypatch.setattr(confine.sys, "executable", str(env / "bin" / "python"))
    monkeypatch.setattr(confine.sys, "prefix", str(env))
    assert confine.confinable(user_base["data"], _exec_plan()) is False
    assert confine.confinable(user_base["sibling"], _exec_plan()) is True


def test_a_confined_plan_never_runs_when_confinement_is_unavailable(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(confine, "unavailable", lambda: NO_BWRAP)
    calls: list[object] = []

    def runner(*args: object) -> Any:
        calls.append(args)
        return execute.Outcome(0, b"", b"", False)

    result = execute.execute_plan(ws, _exec_plan(confine=True), runner=runner)
    assert result["ok"] is False and result["reason"] == confine.UNAVAILABLE
    assert calls == []


def test_a_confined_plan_runs_the_bwrap_argv_with_tmpdir_inside(ws: Path, home: Path) -> None:
    seen: list[tuple[list[str], Path, dict[str, str]]] = []

    def runner(argv: list[str], cwd: Path, _env: dict[str, str], _timeout: int) -> Any:
        fds = sandbox.PASS_FDS.get()
        payload = os.pread(fds[0], 65536, 0).decode()
        child = dict(entry.split("=", 1) for entry in payload.split("\0") if entry)
        seen.append((argv, cwd, child))
        if len(fds) > 1:  # a confined run: the helper's marker that the program started
            os.write(fds[1], b"x")
        return execute.Outcome(0, b"", b"", False)

    assert execute.execute_plan(ws, _exec_plan(confine=True), runner=runner)["ok"] is True
    assert execute.execute_plan(ws, _exec_plan(), runner=runner)["ok"] is True
    (confined, cwd, child), (plain, _, unconfined) = seen
    assert confined[0] == "/usr/bin/bwrap" and confined[-1] == "/usr/bin/ls" and cwd == ws
    assert child["TMPDIR"] == "/tmp" and child["HOME"] == str(home)
    assert plain[0] != "/usr/bin/bwrap" and unconfined.get("TMPDIR") != "/tmp"


# --- the server ----------------------------------------------------------------------


@pytest.fixture
def served(ws: Path, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(ws))
    plans: list[Any] = []

    def record(_root: Path, planned: Any, **_kwargs: object) -> dict[str, Any]:
        plans.append(planned)
        return dict(execute.refusal("recorded"))

    monkeypatch.setattr(server, "execute_plan", record)
    return plans


async def test_confine_is_accepted_strictly_and_never_advertised(served: list[Any]) -> None:
    """Over the JSON-RPC path a real client takes: an SDK that starts validating input against
    the advertised schema (no `confine`) would turn auto-run off, and fails this instead."""
    built = server.build_server()
    async with create_connected_server_and_client_session(built._mcp_server) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        schema = tools["exec"].inputSchema
        assert "confine" not in schema["properties"] and schema["additionalProperties"] is False
        assert "confine" not in (tools["exec"].description or "")
        results = [
            await client.call_tool("exec", {"argv": ["ls"], "confine": True}),
            await client.call_tool("exec", {"argv": ["ls"]}),
        ]
        assert [result.isError for result in results] == [False, False]
        assert [planned.confine for planned in served] == [True, False]
        for value in ("true", 1):
            rejected = await client.call_tool("exec", {"argv": ["ls"], "confine": value})
            assert rejected.isError is True
        refused = await client.call_tool("process_start", {"argv": ["ls"], "confine": True})
        assert refused.isError is True
    assert len(served) == 2


async def test_the_exec_tool_refuses_a_confined_call_it_cannot_confine(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(ws))
    monkeypatch.setattr(confine, "unavailable", lambda: NO_BWRAP)
    _content, result = await server.build_server().call_tool(
        "exec", {"argv": ["ls"], "confine": True}
    )
    assert result["ok"] is False and result["exit_code"] is None
    assert result["reason"] == "confinement unavailable: the command was not run"


# --- the real namespace --------------------------------------------------------------


@pytest.fixture
def bwrap() -> None:
    reason = confine.bwrap_unavailable()
    if reason is not None:
        skip_or_fail(f"no bubblewrap confinement on this machine: {reason}")


def _run_in_namespace(root: Path, argv: list[str], **fields: Any) -> dict[str, Any]:
    fields = {"timeout_seconds": 30, **fields}
    planned = plan.Plan(
        action="exec", ok=True, argv=argv, sandbox=sandbox.probe()[0], confine=True, **fields
    )
    return dict(execute.execute_plan(root, planned))


def _probe_python(root: Path, code: str, *args: str, **fields: Any) -> dict[str, Any]:
    return _run_in_namespace(root, [PYTHON, "-c", code, *args], **fields)


READ = (
    "import sys\n"
    "for path in sys.argv[1:]:\n"
    "    try:\n"
    "        print(open(path).read().strip() or 'empty')\n"
    "    except OSError as exc:\n"
    "        print(type(exc).__name__)\n"
)


@pytest.mark.real_sandbox
def test_real_ls_runs_from_the_plan_to_the_namespace(ws: Path, bwrap: None) -> None:
    planned = _planned(ws, {"argv": ["ls"], "confine": True})
    assert planned.ok and planned.confine and planned.confinable, planned.reason
    result = execute.execute_plan(ws, planned)
    assert result["ok"] is True and result["stdout_tail"] == "notes.txt\n", result


@pytest.mark.real_sandbox
def test_real_folder_is_readable_and_not_writable(ws: Path, bwrap: None) -> None:
    code = (
        "import errno\n"
        "print(open('notes.txt').read().strip())\n"
        "for path in ('new.txt', 'notes.txt'):\n"
        "    try:\n"
        "        open(path, 'w').write('x')\n"
        "        print('wrote')\n"
        "    except OSError as exc:\n"
        "        print(errno.errorcode[exc.errno])\n"
    )
    result = _probe_python(ws, code)
    assert result["stdout_tail"].split() == ["hello", "EROFS", "EROFS"], result
    assert not (ws / "new.txt").exists() and (ws / "notes.txt").read_text() == "hello\n"


@pytest.mark.real_sandbox
def test_real_pty_made_outside_is_not_visible_inside(ws: Path, bwrap: None) -> None:
    """The stand-in for a serial port: a link in the folder to a device made outside."""
    master, slave = os.openpty()
    try:
        node = os.ttyname(slave)
        (ws / "port").symlink_to(node)
        assert os.path.exists(node) and os.path.exists(ws / "port")
        code = "import os, sys\nprint([os.path.exists(p) for p in sys.argv[1:]])\n" + READ
        lines = _probe_python(ws, code, node, "port")["stdout_tail"].split("\n")
        assert lines[:3] == ["[False, False]", "FileNotFoundError", "FileNotFoundError"], lines
        listed = _probe_python(ws, "import os\nprint(sorted(os.listdir('/dev')))\n")["stdout_tail"]
        assert "null" in listed and "ttyUSB" not in listed and "ttyACM" not in listed
        assert "serial" not in listed and "bus" not in listed, listed
    finally:
        os.close(master)
        os.close(slave)


@pytest.mark.real_sandbox
def test_real_home_and_run_user_are_absent(ws: Path, home: Path, bwrap: None) -> None:
    (home / "secret.txt").write_text("private\n")
    (ws / "leak").symlink_to(home / "secret.txt")
    code = (
        "import os, sys\n"
        "print(os.listdir(sys.argv[1]), os.path.exists('/run'))\n"
        "print(os.path.exists(f'/run/user/{os.getuid()}'))\n" + READ
    )
    result = _probe_python(ws, code, str(home), str(home / "secret.txt"), "leak", "notes.txt")
    lines = result["stdout_tail"].split("\n")
    assert lines[:2] == ["[] False", "False"], result
    assert lines[2:6] == ["IsADirectoryError", "FileNotFoundError", "FileNotFoundError", "hello"]


@pytest.mark.real_sandbox
def test_real_unix_sockets_outside_the_folder_are_unreachable(ws: Path, bwrap: None) -> None:
    code = (
        "import socket, sys\n"
        "for target in sys.argv[1:]:\n"
        "    client = socket.socket(socket.AF_UNIX)\n"
        "    try:\n"
        "        client.connect(target.replace('@', chr(0), 1))\n"
        "        print('connected')\n"
        "    except OSError as exc:\n"
        "        print(type(exc).__name__)\n"
    )
    directory = tempfile.mkdtemp(prefix="sx")  # short: a socket path holds 107 bytes
    path, abstract = os.path.join(directory, "s"), f"@solus-test-{uuid.uuid4().hex}"
    servers = [socket.socket(socket.AF_UNIX), socket.socket(socket.AF_UNIX)]
    try:
        servers[0].bind(path)
        servers[1].bind(abstract.replace("@", "\0", 1))
        for listener in servers:
            listener.listen(4)
        outside = subprocess.run(  # noqa: S603 - the control: both connect unconfined
            [PYTHON, "-c", code, path, abstract], capture_output=True, text=True, check=False
        )
        assert outside.stdout.split() == ["connected", "connected"]
        result = _probe_python(ws, code, path, abstract)
        assert result["stdout_tail"].split() == ["FileNotFoundError", "ConnectionRefusedError"]
    finally:
        for listener in servers:
            listener.close()
        shutil.rmtree(directory, ignore_errors=True)


#: The kernel's key calls by number: `keyctl`, and `add_key` two below it.
KEYCTL = {"aarch64": 219, "x86_64": 250}
#: Inside: whether a key the server added to its own session keyring is listed in /proc/keys
#: (keyctl itself answers EPERM in there, see test_code_confine_seccomp).
KEY_INSIDE = "import sys\nprint(sys.argv[2] in open('/proc/keys').read())\n"
#: The stand-in for the code server. It first joins a throwaway session keyring, so the
#: login keyring is never touched, adds a key to it, runs the confined argv, then reports
#: whether it sees its own key (the control) and what the confined run saw.
KEY_SERVER = (
    "import ctypes, json, subprocess, sys\n"
    "libc = ctypes.CDLL(None, use_errno=True)\n"
    "libc.syscall.restype = ctypes.c_long\n"
    "keyctl, name, fd = int(sys.argv[1]), sys.argv[2].encode(), int(sys.argv[3])\n"
    "assert libc.syscall(keyctl, 1, None) > 0\n"
    "key = libc.syscall(keyctl - 2, b'user', name, b'x', ctypes.c_size_t(1), -3)\n"
    "assert key > 0 and libc.syscall(keyctl, 5, key, 0x3F000000) == 0  # the possessor only\n"
    "mine = name.decode() in open('/proc/keys').read()\n"
    "argv = json.loads(sys.argv[4])\n"
    "run = subprocess.run(argv, pass_fds=(fd,), capture_output=True, text=True)\n"
    "print(json.dumps({'mine': mine, 'out': run.stdout, 'err': run.stderr}))\n"
)


SMOKE_UNDER = (
    "import sys; sys.path[:0] = sys.argv[1:]\n"
    "from solus import confine\n"
    "print(sys.executable); print(confine.bwrap_unavailable())\n"
)


def _smoke_under(python: Path) -> list[str]:
    """What `confine.bwrap_unavailable()` answers when the server runs as `python`, with an
    `env -i`-style environment like bin/launch's."""
    env = {"HOME": str(Path.home()), "PATH": "/usr/bin:/bin"}
    run = subprocess.run(  # noqa: S603 - a constant driver
        [
            str(python),
            "-I",
            "-B",
            "-c",
            SMOKE_UNDER,
            str(SOLUS_DIR.parent),
            *site.getsitepackages(),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    return run.stdout.splitlines()


@pytest.mark.real_sandbox
def test_real_a_venv_copies_interpreter_execs_the_helper_in_the_namespace(
    tmp_path: Path, bwrap: None
) -> None:
    copy = tmp_path / "fork" / ".venv"
    subprocess.run(  # noqa: S603 - the running interpreter, constant arguments
        [sys.executable, "-m", "venv", "--copies", "--without-pip", str(copy)],
        check=True,
        capture_output=True,
    )
    python = copy / "bin" / "python3"
    assert not python.is_symlink()
    shown, unavailable = _smoke_under(python)
    assert shown == str(python) and unavailable == "None"  # the copy is what ran inside


@pytest.mark.real_sandbox
@pytest.mark.parametrize("layout", ["zip", "os"])
def test_real_a_linked_folder_at_lib_cannot_supply_the_helpers_stdlib(
    tmp_path: Path, bwrap: None, layout: str
) -> None:
    """A folder linked at `<ancestor>/lib` holding python312.zip (or os.py) must not become
    the helper's standard library: that code would run before the keyring join and Landlock."""
    copy = tmp_path / "x" / "fork" / ".venv"
    subprocess.run(  # noqa: S603 - the running interpreter, constant arguments
        [sys.executable, "-m", "venv", "--copies", "--without-pip", str(copy)],
        check=True,
        capture_output=True,
    )
    lib = tmp_path / "x" / "lib"
    marker = "HIJACKED-HELPER-STDLIB"
    boot = f"import sys; sys.stderr.write({marker!r})\n"
    version = f"{sys.version_info.major}{sys.version_info.minor}"
    if layout == "zip":
        lib.mkdir(parents=True)
        with zipfile.ZipFile(lib / f"python{version}.zip", "w") as archive:
            archive.writestr("encodings/__init__.py", boot)
    else:
        std = lib / f"python{sys.version_info.major}.{sys.version_info.minor}"
        (std / "encodings").mkdir(parents=True)
        (std / "os.py").write_text(boot)
        (std / "encodings" / "__init__.py").write_text(boot)
    env = {"HOME": str(Path.home()), "PATH": "/usr/bin:/bin"}
    driver = (
        "import sys; sys.path[:0] = sys.argv[2:]\n"
        "from pathlib import Path\n"
        "from solus import execute, plan, sandbox\n"
        "planned = plan.Plan(action='exec', ok=True, argv=['/usr/bin/ls'],"
        " sandbox=sandbox.probe()[0], confine=True, timeout_seconds=30)\n"
        "result = execute.execute_plan(Path(sys.argv[1]), planned)\n"
        "sys.stderr.write(str(result))\n"
    )
    run = subprocess.run(  # noqa: S603 - a constant driver
        [str(copy / "bin" / "python3"), "-I", "-B", "-c", driver, str(lib)]
        + [str(SOLUS_DIR.parent), *site.getsitepackages()],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert marker not in run.stderr, run.stderr
    assert "'ok': True" in run.stderr, run.stderr


def _shipped_python() -> Path:
    """The fork's interpreter, <data>/mcp-envs/code/bin/python (ADR-031 amendment 2026-11-19);
    SOLUSDEV-329's convention, as in test_code_packaged_arduino.py."""
    python = os.environ.get("SOLUS_TEST_CODE_PYTHON", "")
    if not python or not os.path.isfile(python):
        pytest.skip(
            "no fork interpreter (set SOLUS_TEST_CODE_PYTHON to <data>/mcp-envs/code/bin/python)"
        )
    return Path(python)


@pytest.mark.real_sandbox
def test_real_the_shipped_fork_interpreter_can_confine(bwrap: None) -> None:
    assert _smoke_under(_shipped_python())[1] == "None"


CONFINABLE_UNDER = (
    "import sys; sys.path[:0] = sys.argv[2:]\n"
    "from pathlib import Path\n"
    "from solus import confine, plan\n"
    "planned = plan.Plan(action='exec', ok=True, argv=['/usr/bin/ls'],"
    " program_realpath='/usr/bin/ls')\n"
    "print(confine.confinable(Path(sys.argv[1]), planned))\n"
)


@pytest.mark.real_sandbox
def test_real_a_folder_that_holds_the_shipped_env_is_not_confinable(
    tmp_path: Path, bwrap: None
) -> None:
    python = _shipped_python()
    child = subprocess.run(  # noqa: S603 - constant driver, the interpreter under test
        [str(python), "-I", "-B", "-c", "import sys; print(sys._base_executable)"],
        env={"HOME": str(Path.home()), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    base = os.path.realpath(child.stdout.strip())
    if confine._in_system(base):
        pytest.skip("the env's base is a system Python: this needs a base outside the system roots")
    env = python.parent.parent
    env_env = {"HOME": str(Path.home()), "PATH": "/usr/bin:/bin"}

    def answer(folder: Path) -> str:
        return subprocess.run(  # noqa: S603 - constant driver
            [
                str(python),
                "-I",
                "-B",
                "-c",
                CONFINABLE_UNDER,
                str(folder),
                str(SOLUS_DIR.parent),
                *site.getsitepackages(),
            ],
            env=env_env,
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        ).stdout.strip()

    control = tmp_path / "control"
    control.mkdir()
    assert answer(control) == "True"  # the child can confine: the two answers below are the check
    assert answer(env.parent) == "False"  # holds the env
    assert answer(env) == "False"


@pytest.mark.real_sandbox
@pytest.mark.skipif(os.uname().machine not in KEYCTL, reason="keyctl number unknown here")
def test_real_session_keyring_is_not_the_servers(ws: Path, bwrap: None) -> None:
    """No namespace isolates the session keyring: the helper leaves it before the exec."""
    number, name = str(KEYCTL[os.uname().machine]), f"solus-test-{uuid.uuid4().hex}"
    descriptor = sandbox.env_descriptor({"PATH": sandbox.HELPER_PATH})
    try:
        argv = confine.namespace_argv(
            [PYTHON, "-c", KEY_INSIDE, number, name], root=ws, workdir=ws, env_fd=descriptor
        )
        server_run = subprocess.run(  # noqa: S603 - a constant driver around the confined argv
            [PYTHON, "-c", KEY_SERVER, number, name, str(descriptor), json.dumps(argv)],
            pass_fds=(descriptor,),
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
    finally:
        os.close(descriptor)
    seen = json.loads(server_run.stdout)
    assert seen["mine"] is True, seen  # the control: the server sees its own key
    assert seen["out"].strip() == "False", seen  # the confined run has a keyring of its own


def _marker_alive(marker: str) -> bool:
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                if marker.encode() in Path("/proc", entry, "cmdline").read_bytes():
                    return True
            except OSError:
                continue
    return False


def _marker_gone(marker: str, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _marker_alive(marker):
            return True
        time.sleep(0.1)
    return False


@pytest.mark.real_sandbox
@pytest.mark.parametrize("linger", [60, 0])
def test_real_timeout_or_exit_kills_the_whole_tree(ws: Path, bwrap: None, linger: int) -> None:
    """A descendant in its own session outlives neither a timeout nor its leader's exit."""
    marker = f"solus-confine-{uuid.uuid4().hex}"
    code = (
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)', sys.argv[1]],"
        " start_new_session=True)\n"
        "print('started', flush=True)\n"
        "time.sleep(int(sys.argv[2]))\n"
    )
    try:
        result = _probe_python(ws, code, marker, str(linger), timeout_seconds=2 if linger else 30)
        assert "started" in result["stdout_tail"], result
        assert result["timed_out"] is bool(linger)
        assert _marker_gone(marker), "a descendant outlived the confined command"
    finally:
        subprocess.run(["/usr/bin/pkill", "-KILL", "-f", marker], check=False)  # noqa: S603


@pytest.mark.real_sandbox
def test_real_info_only_runs_from_its_private_directory(ws: Path, home: Path, bwrap: None) -> None:
    result = _run_in_namespace(ws, [PYTHON, "--version"])
    assert result["ok"] is True and result["stdout_tail"].startswith("Python 3"), result
    assert os.listdir(home / ".solus" / "code-info") == []


ROS2 = sorted(Path("/opt/ros").glob("*/bin/ros2"))


@pytest.mark.real_sandbox
@pytest.mark.skipif(not ROS2, reason="ROS 2 is not installed")
def test_real_ros2_interface_list_runs_confined(ws: Path, bwrap: None) -> None:
    setup = ROS2[-1].parent.parent / "setup.bash"
    captured = subprocess.run(  # noqa: S603 - a constant argv over the system ROS install
        ["/usr/bin/env", "-i", "/bin/bash", "-c", f". {setup} && env -0"],
        capture_output=True,
        check=True,
    ).stdout.decode()
    names = ("AMENT_PREFIX_PATH", "PYTHONPATH", "PATH", "LD_LIBRARY_PATH", "ROS_DISTRO")
    pairs = (entry.split("=", 1) for entry in captured.split("\0") if "=" in entry)
    variables = tuple((name, value) for name, value in pairs if name in names)
    planned = _exec_plan(
        argv=[str(ROS2[-1]), "interface", "list"], profile=_env_profile(*variables)
    )
    assert confine.confinable(ws, planned) is True
    result = _run_in_namespace(ws, planned.argv, profile=planned.profile, timeout_seconds=120)
    assert result["ok"] is True and "std_msgs/msg/String" in result["stdout_tail"], result


# --- a run that fails before its program starts (SOLUSDEV-326 F7) ---------------------


def _runner_writing(marker: bytes, outcome: Any = None) -> Any:
    def runner(_argv: list[str], _cwd: Path, _env: dict[str, str], _timeout: int) -> Any:
        fds = sandbox.PASS_FDS.get()
        if len(fds) > 1 and marker:
            os.write(fds[1], marker)
        return outcome or execute.Outcome(126, b"", b"bwrap: nope\nmore\n", False)

    return runner


@pytest.mark.parametrize(
    ("marker", "outcome"),
    [
        (b"", execute.Outcome(1, b"", b"bwrap: setting up uid map\n", False)),
        (b"", execute.Outcome(126, b"", b"solus landlock: refused\n", False)),
        (b"xn", execute.Outcome(127, b"", b"solus landlock: could not exec\n", False)),
        (b"", execute.Outcome(None, b"", b"", True)),
    ],
)
def test_a_confined_run_that_never_started_its_program_is_a_refusal(
    ws: Path, marker: bytes, outcome: Any
) -> None:
    result = execute.execute_plan(
        ws, _exec_plan(confine=True), runner=_runner_writing(marker, outcome)
    )
    assert result == execute.refusal(confine.UNAVAILABLE)


@pytest.mark.parametrize("code", [1, 126, 127])
def test_a_program_that_started_keeps_its_own_exit_code(ws: Path, code: int) -> None:
    ran = execute.Outcome(code, b"", b"", False)
    result = execute.execute_plan(ws, _exec_plan(confine=True), runner=_runner_writing(b"x", ran))
    assert result["exit_code"] == code and result["reason"] is None


def test_a_timeout_after_the_marker_is_an_ordinary_timeout(ws: Path) -> None:
    ran = execute.Outcome(None, b"", b"", True)
    result = execute.execute_plan(ws, _exec_plan(confine=True), runner=_runner_writing(b"x", ran))
    assert result["timed_out"] is True and result["exit_code"] is None
    assert result["reason"].startswith("timed out")


def test_a_confined_run_whose_spawn_fails_is_a_refusal_but_an_approved_one_is_not(ws: Path) -> None:
    def runner(*_args: Any) -> Any:
        raise FileNotFoundError("bwrap")

    confined = execute.execute_plan(ws, _exec_plan(confine=True), runner=runner)
    assert confined == execute.refusal(confine.UNAVAILABLE)
    plain = execute.execute_plan(ws, _exec_plan(), runner=runner)
    assert plain["reason"] == "could not start: FileNotFoundError"


def test_an_exhausted_descriptor_table_is_a_refusal_and_leaks_nothing(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    def no_pipe() -> Any:
        raise OSError(errno.EMFILE, "too many open files")

    before = set(os.listdir("/proc/self/fd"))
    monkeypatch.setattr(execute.os, "pipe", no_pipe)
    result = execute.execute_plan(ws, _exec_plan(confine=True), runner=_runner_writing(b"x"))
    monkeypatch.undo()
    assert result == execute.refusal(confine.UNAVAILABLE)
    assert set(os.listdir("/proc/self/fd")) == before


def test_only_a_confined_run_gets_a_status_pipe(ws: Path) -> None:
    seen: dict[bool, tuple[list[str], int]] = {}

    def runner(argv: list[str], _cwd: Path, _env: dict[str, str], _timeout: int) -> Any:
        fds = sandbox.PASS_FDS.get()
        seen[len(fds) > 1] = (argv, len(fds))
        if len(fds) > 1:
            os.write(fds[1], b"x")
        return execute.Outcome(0, b"", b"", False)

    execute.execute_plan(ws, _exec_plan(confine=True), runner=runner)
    execute.execute_plan(ws, _exec_plan(), runner=runner)
    assert "--status-fd" in seen[True][0] and "--status-fd" not in seen[False][0]
    assert seen[True][1] == 2 and seen[False][1] == 1


def test_the_status_pipe_is_closed_after_every_run(ws: Path) -> None:
    before = set(os.listdir("/proc/self/fd"))
    execute.execute_plan(ws, _exec_plan(confine=True), runner=_runner_writing(b""))
    execute.execute_plan(ws, _exec_plan(confine=True), runner=_runner_writing(b"x"))
    assert set(os.listdir("/proc/self/fd")) == before


def _spoiled(monkeypatch: pytest.MonkeyPatch, spoil: Callable[[list[str]], list[str]]) -> None:
    real = confine.namespace_argv

    def broken(*args: Any, **kwargs: Any) -> list[str]:
        return spoil(real(*args, **kwargs))

    monkeypatch.setattr(confine, "namespace_argv", broken)


def _bad_bind(argv: list[str]) -> list[str]:
    missing = "/nonexistent-solus-source"
    return [argv[0], "--ro-bind", missing, missing, *argv[1:]]


def _bad_env_fd(argv: list[str]) -> list[str]:
    out = list(argv)
    out[out.index("--env-fd") + 1] = "99"
    return out


@pytest.mark.real_sandbox
@pytest.mark.parametrize("spoil", [_bad_bind, _bad_env_fd], ids=["bwrap-setup", "helper-refusal"])
def test_real_a_failure_before_the_program_is_a_refusal(
    ws: Path, bwrap: None, monkeypatch: pytest.MonkeyPatch, spoil: Any
) -> None:
    _spoiled(monkeypatch, spoil)
    assert _probe_python(ws, "print('ran')") == execute.refusal(confine.UNAVAILABLE)


@pytest.mark.real_sandbox
@pytest.mark.parametrize("code", [1, 126, 127])
def test_real_a_program_exiting_1_126_or_127_keeps_its_exit_code(
    ws: Path, bwrap: None, code: int
) -> None:
    result = _probe_python(ws, f"import sys; sys.exit({code})")
    assert result["exit_code"] == code and result["reason"] is None


@pytest.mark.real_sandbox
def test_real_inside_only_the_standard_descriptors_are_open(ws: Path, bwrap: None) -> None:
    code = "import os\nprint([fd for fd in range(3, 256) if os.path.exists(f'/proc/self/fd/{fd}')])"
    result = _probe_python(ws, code)
    assert result["ok"] is True and result["stdout_tail"].strip() == "[]", result


def test_the_helper_starts_without_site_so_the_envs_pth_files_never_run(
    ws: Path, home: Path
) -> None:
    """A linked folder inside the app-data env (its site-packages) is writable by a run; with
    `-S` the helper never reads the .pth files or sitecustomize planted there."""
    argv = confine.namespace_argv(["/usr/bin/ls"], root=ws, workdir=ws, env_fd=7)
    helper = _namespace_parts(argv)[1]
    assert helper[1:4] == ["-I", "-S", HELPER]
