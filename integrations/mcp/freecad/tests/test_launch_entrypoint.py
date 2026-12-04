"""SOLUSDEV-331 T1 - the freecad fork's Solus-authored launch entrypoint.

Locks the ADR-031 launcher law: `bin/launch` is executable, a regular file inside
`integrations/mcp/`, has a FIXED argv, a scrubbed environment (`env -i` plus the declared
allowlist), a pinned PATH, zero network or installer commands, and takes its interpreter ONLY from
`SOLUS_MCP_PYTHON` (exit 78 otherwise). `bin/launch.cmd` is the Windows twin. The companion's
discovery accepts the fork.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from solus_companion.config import _launch_command, discover_servers

from .freecad_paths import FORK_DIR, LAUNCH, LAUNCH_CMD, MCP_ROOT, overlay_module  # isort: skip

from trusted_env import trusted_envs_root  # isort: skip

_env_allowlist = overlay_module("env_allowlist")
DECLARED_ENV_ALLOWLIST: frozenset[str] = _env_allowlist.CHILD_ENV_ALLOWLIST
COMPANION_SET_ENV: frozenset[str] = _env_allowlist.COMPANION_SET_ENV

ENTRYPOINT = "solus/server/__main__.py"

FORBIDDEN_TOKENS = (
    "npx",
    "uvx",
    "pip install",
    "uv ",
    "curl",
    "wget",
    "git clone",
    "nc -",
    "ftp",
    "rsync",
    "ssh ",
)

#: Names a POSIX /bin/sh sets on the process it execs (not secret- or path-bearing).
SHELL_INJECTED = frozenset({"PWD", "SHLVL", "_", "OLDPWD"})


def _launch_text() -> str:
    return LAUNCH.read_text(encoding="utf-8")


def _launch_commands() -> str:
    return "\n".join(
        line for line in _launch_text().splitlines() if not line.lstrip().startswith("#")
    )


def _cmd_text() -> str:
    return LAUNCH_CMD.read_text(encoding="utf-8")


def _cmd_commands() -> str:
    return "\n".join(
        line for line in _cmd_text().splitlines() if not line.lstrip().lower().startswith("rem")
    )


def _fake_interpreter(directory: Path) -> tuple[Path, Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "python3"
    argv_log = directory / "argv.txt"
    env_log = directory / "env.txt"
    script.write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$0" "$@" > "{argv_log}"\n/usr/bin/env > "{env_log}"\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script, argv_log, env_log


def _interpreter_value(tmp_path: Path, kind: str) -> str:
    if kind == "missing":
        return str(tmp_path / "absent" / "python3")
    if kind == "not-executable":
        plain = tmp_path / "plain-python3"
        plain.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        plain.chmod(0o644)
        return str(plain)
    if kind == "relative":
        return "python3"
    return kind


def _run_launch(env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(LAUNCH)], env=env, cwd=cwd, capture_output=True, text=True, timeout=30, check=False
    )


def _dumped_env(env_log: Path) -> dict[str, str]:
    lines = env_log.read_text(encoding="utf-8").splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line)


# --- bin/launch: existence, executability, containment ----------------------


def test_launch_exists_and_is_executable() -> None:
    assert LAUNCH.is_file(), "integrations/mcp/freecad/bin/launch is missing"
    assert os.access(LAUNCH, os.X_OK), "bin/launch is not executable"


def test_launch_is_a_regular_file_resolving_inside_mcp_root() -> None:
    assert not LAUNCH.is_symlink()
    assert LAUNCH.resolve().is_relative_to(MCP_ROOT.resolve())


def test_the_entrypoint_exists_and_is_not_upstream() -> None:
    entry = FORK_DIR / ENTRYPOINT
    assert entry.is_file(), "the Solus server entry is missing"
    assert "upstream" not in _launch_commands(), "bin/launch must not reach into upstream/"


# --- bin/launch: fixed argv, scrubbed env, no network ------------------------


def test_launch_has_fixed_argv_with_no_argument_passthrough() -> None:
    text = _launch_text()
    assert "$@" not in text and "$*" not in text
    assert f'"$PYTHON" "$FORK_DIR/{ENTRYPOINT}"' in text


def test_launch_scrubs_environment_to_the_declared_allowlist() -> None:
    commands = _launch_commands()
    marker = "/usr/bin/env -i"
    assert marker in commands, "bin/launch must clear the environment with env -i"
    env_block = commands.split(marker, 1)[1]
    passed = set(re.findall(r"^\s*([A-Z][A-Z0-9_]*)=", env_block, re.MULTILINE))
    assert passed == DECLARED_ENV_ALLOWLIST, (
        f"env allowlist drift: script passes {sorted(passed)}, "
        f"declared {sorted(DECLARED_ENV_ALLOWLIST)}"
    )


def test_launch_pins_path_to_a_constant_instead_of_inheriting_it() -> None:
    text = _launch_text()
    assert 'PATH="/usr/bin:/bin"' in text
    assert 'PATH="$PATH' not in text and 'PATH="${PATH' not in text


def test_launch_contains_no_network_or_installer_commands() -> None:
    text = _launch_text()
    for token in FORBIDDEN_TOKENS:
        assert token not in text, f"bin/launch contains forbidden token {token!r}"


def test_launch_takes_the_interpreter_only_from_solus_mcp_python() -> None:
    commands = _launch_commands()
    assert ".venv" not in _launch_text()
    assert 'PYTHON="${SOLUS_MCP_PYTHON:-}"' in commands
    assert re.search(r"^\s*exit 78$", commands, re.MULTILINE), "missing the exit-78 guard"
    assert not re.search(r"python", commands), "bare/PATH-resolved python in bin/launch"
    assert not re.search(r"(?:^|\s)node\b", commands)


@pytest.mark.parametrize("value", [None, "", "missing", "not-executable", "relative"])
def test_launch_exits_78_without_a_valid_solus_mcp_python(
    tmp_path: Path, value: str | None
) -> None:
    decoy, decoy_argv, _ = _fake_interpreter(tmp_path / "on-path")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    env = {"PATH": f"{decoy.parent}:/usr/bin:/bin", "SOLUS_MCP_WORKSPACE": str(workspace)}
    if value is not None:
        env["SOLUS_MCP_PYTHON"] = _interpreter_value(tmp_path, value)

    result = _run_launch(env, cwd=decoy.parent)

    assert result.returncode == 78, result.stderr
    assert "SOLUS_MCP_PYTHON" in result.stderr
    assert not decoy_argv.exists(), "the launcher resolved an interpreter from PATH/cwd"


def test_launch_execs_exactly_solus_mcp_python_with_a_scrubbed_env(tmp_path: Path) -> None:
    interpreter, argv_log, env_log = _fake_interpreter(tmp_path / "mcp-envs" / "freecad" / "bin")
    decoy, decoy_argv, _ = _fake_interpreter(tmp_path / "on-path")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    env = {
        "PATH": f"{decoy.parent}:/usr/bin:/bin",
        "SOLUS_MCP_PYTHON": str(interpreter),
        "SOLUS_MCP_WORKSPACE": str(workspace),
        "SOLUS_FREECAD_RPC_PORT": "9886",
        "SOLUS_FREECAD_RPC_TOKEN": "companion-delivered",
        "PYTHONPATH": "/must/not/forward",
        "AWS_SECRET_ACCESS_KEY": "must-not-forward",
    }

    result = _run_launch(env, cwd=decoy.parent)

    assert result.returncode == 0, result.stderr
    argv = argv_log.read_text(encoding="utf-8").splitlines()
    assert argv == [str(interpreter), str(FORK_DIR.resolve() / ENTRYPOINT)]
    child = _dumped_env(env_log)
    assert set(child) - DECLARED_ENV_ALLOWLIST - SHELL_INJECTED == set()
    assert child["PATH"] == "/usr/bin:/bin"
    assert child["SOLUS_MCP_WORKSPACE"] == str(workspace)
    assert child["SOLUS_FREECAD_RPC_PORT"] == "9886"
    assert child["SOLUS_FREECAD_RPC_TOKEN"] == "companion-delivered"
    assert not decoy_argv.exists()


def test_launch_cds_to_the_companion_passed_workspace() -> None:
    text = _launch_text()
    assert "SOLUS_MCP_WORKSPACE" in text
    assert re.search(r'^\s*cd\s+--\s*"\$WORKSPACE"', text, re.MULTILINE)


# --- the env declaration -------------------------------------------------------


def test_companion_set_values_are_declared_not_inherited() -> None:
    """The port and token are delivered by the companion (never inherited from the host), so
    they are in the launcher's block but NOT in env.allow (host pass-through names)."""
    allow = (FORK_DIR / "solus" / "env.allow").read_text(encoding="utf-8")
    names = {
        line.strip() for line in allow.splitlines() if line.strip() and not line.startswith("#")
    }
    assert COMPANION_SET_ENV <= DECLARED_ENV_ALLOWLIST
    assert names <= DECLARED_ENV_ALLOWLIST
    assert not names & COMPANION_SET_ENV
    assert {"SOLUS_FREECAD_RPC_PORT", "SOLUS_FREECAD_RPC_TOKEN"} <= COMPANION_SET_ENV


# --- bin/launch.cmd: the Windows twin ------------------------------------------


def test_launch_cmd_takes_the_interpreter_only_from_solus_mcp_python() -> None:
    commands = _cmd_commands()
    assert ".venv" not in _cmd_text()
    assert r'"%SOLUS_MCP_PYTHON%" "%FORK_DIR%\solus\server\__main__.py"' in commands
    assert 'if "%SOLUS_MCP_PYTHON%"==""' in commands
    assert 'if not exist "%SOLUS_MCP_PYTHON%"' in commands
    assert "exit /b 78" in commands
    assert not re.search(r"python", commands)


def test_launch_cmd_refuses_an_empty_workspace_and_has_a_fixed_argv() -> None:
    commands = _cmd_commands()
    assert 'if "%SOLUS_MCP_WORKSPACE%"==""' in commands
    assert "exit /b 1" in commands
    assert not re.search(r"%[0-9*]", commands), "launch.cmd must not forward caller arguments"
    assert 'set "PATH=%SystemRoot%\\System32;%SystemRoot%"' in commands
    assert "%PATH%" not in _cmd_text()


def test_launch_cmd_contains_no_network_or_installer_commands() -> None:
    for token in FORBIDDEN_TOKENS:
        assert token not in _cmd_text(), f"bin/launch.cmd contains forbidden token {token!r}"


def test_launch_cmd_is_flagged_for_human_security_review() -> None:
    assert "PENDING human security review" in _cmd_text()


def test_companion_picks_launch_cmd_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("solus_companion.config.sys", SimpleNamespace(platform="win32"))
    root = MCP_ROOT.resolve()
    assert _launch_command(root, root / "freecad", "freecad") == LAUNCH_CMD.resolve()


# --- companion discovery ------------------------------------------------------


def test_discover_servers_finds_the_freecad_launch(tmp_path: Path) -> None:
    fork = tmp_path / "freecad"
    (fork / "bin").mkdir(parents=True)
    (fork / "allowlist.yaml").write_text("server: freecad\n", encoding="utf-8")
    copied = fork / "bin" / "launch"
    shutil.copy2(LAUNCH, copied)

    servers = discover_servers(tmp_path)

    assert [server.name for server in servers] == ["freecad"]
    assert servers[0].command == copied.resolve()
    assert servers[0].args == ()


@pytest.mark.skipif(os.name == "nt", reason="the trusted-env fixture is POSIX only")
def test_discover_servers_finds_freecad_in_the_real_tree(tmp_path: Path) -> None:
    servers = discover_servers(MCP_ROOT, envs_root=trusted_envs_root(tmp_path, FORK_DIR))
    by_name = {server.name: server for server in servers}
    assert "freecad" in by_name
    assert by_name["freecad"].command == LAUNCH.resolve()
    assert by_name["freecad"].unavailable_reason is None
