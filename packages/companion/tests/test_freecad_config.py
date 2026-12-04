"""The companion hands the freecad fork its RPC port and token (ADR-045, fork-runtime §13)."""

import os
from pathlib import Path

import pytest
from solus_companion import freecad_addon as fa
from solus_companion.config import discover_servers
from solus_companion.supervisor import child_env

TOKEN_ENV = "SOLUS_FREECAD_RPC_TOKEN"  # noqa: S105 - an env var name
PORT_ENV = "SOLUS_FREECAD_RPC_PORT"

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX permission semantics")


def _fork_root(tmp_path: Path, name: str = "freecad") -> Path:
    server = tmp_path / "root" / name
    (server / "bin").mkdir(parents=True)
    (server / "allowlist.yaml").write_text(f"server: {name}\nlaunched_by: companion\n")
    launch = server / "bin" / "launch"
    launch.write_text("#!/bin/sh\nexit 0\n")
    launch.chmod(0o755)
    return tmp_path / "root"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("HOME", str(path))
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    monkeypatch.delenv(PORT_ENV, raising=False)
    return path


def _write_state(home: Path, token: str | None, port: str | None = None) -> None:
    directory = home / ".solus" / "freecad"
    directory.mkdir(parents=True)
    if token is not None:
        (directory / "rpc-token").write_text(token)
        (directory / "rpc-token").chmod(0o600)
    if port is not None:
        (directory / "rpc-port").write_text(port)


def test_freecad_fork_gets_token_and_default_port(tmp_path: Path, home: Path) -> None:
    token = "t" * 43
    _write_state(home, token)
    env = discover_servers(_fork_root(tmp_path))[0].env
    assert env[TOKEN_ENV] == token
    assert env[PORT_ENV] == "9886"


def test_freecad_fork_gets_the_port_the_addon_recorded(tmp_path: Path, home: Path) -> None:
    _write_state(home, "t" * 43, "9889")
    assert discover_servers(_fork_root(tmp_path))[0].env[PORT_ENV] == "9889"


def test_no_token_file_means_nothing_is_delivered(tmp_path: Path, home: Path) -> None:
    env = discover_servers(_fork_root(tmp_path))[0].env
    assert TOKEN_ENV not in env and PORT_ENV not in env


def test_loose_permission_token_is_not_delivered(tmp_path: Path, home: Path) -> None:
    _write_state(home, "t" * 43)
    (home / ".solus" / "freecad" / "rpc-token").chmod(0o644)
    env = discover_servers(_fork_root(tmp_path))[0].env
    assert TOKEN_ENV not in env


def test_workspace_still_delivered_alongside(tmp_path: Path, home: Path) -> None:
    _write_state(home, "t" * 43)
    ws = tmp_path / "ws"
    ws.mkdir()
    env = discover_servers(_fork_root(tmp_path), workspace=str(ws))[0].env
    assert env["SOLUS_MCP_WORKSPACE"] == str(ws) and env[TOKEN_ENV] == "t" * 43


def test_other_forks_never_get_the_freecad_token(tmp_path: Path, home: Path) -> None:
    _write_state(home, "t" * 43)
    env = discover_servers(_fork_root(tmp_path, name="kicad"))[0].env
    assert TOKEN_ENV not in env and PORT_ENV not in env


def test_hostile_ambient_values_never_reach_the_child(tmp_path: Path, home: Path) -> None:
    server = discover_servers(_fork_root(tmp_path))[0]
    ambient = {"PATH": "/usr/bin", "HOME": str(home), TOKEN_ENV: "evil", PORT_ENV: "1"}
    child = child_env(server.env, server.env_passthrough, source=ambient)
    assert TOKEN_ENV not in child and PORT_ENV not in child


def test_token_installed_by_the_addon_flows_to_the_fork(tmp_path: Path, home: Path) -> None:
    src = tmp_path / "src"
    addon = src / "freecad" / "solus" / "addon" / "SolusFreeCAD"
    ops = src / "freecad" / "solus" / "ops"
    addon.mkdir(parents=True)
    ops.mkdir(parents=True)
    (addon / "Init.py").write_text("#\n")
    (ops / "__init__.py").write_text("")
    fa.install_addon(fa.AddonSource.from_integrations_root(src), tmp_path / "Mod", home=home)
    env = discover_servers(_fork_root(tmp_path))[0].env
    assert env[TOKEN_ENV] == fa.read_rpc_token(home)


def test_token_is_never_logged_at_discovery(
    tmp_path: Path, home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    _write_state(home, "secrettoken" + "x" * 32)
    discover_servers(_fork_root(tmp_path))
    assert "secrettoken" not in caplog.text
