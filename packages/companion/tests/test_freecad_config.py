"""The companion hands the freecad fork its RPC port and token (ADR-045, fork-runtime §13)."""

import json
import os
from pathlib import Path

import pytest
from solus_companion import freecad_addon as fa
from solus_companion.config import ServerLaunch, discover_servers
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


def _env(launch: ServerLaunch) -> dict[str, str]:
    """What the fork would be spawned with: the static env plus the per-spawn provider values."""
    provided = launch.env_provider() if launch.env_provider is not None else {}
    return {**launch.env, **provided}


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
    env = _env(discover_servers(_fork_root(tmp_path))[0])
    assert env[TOKEN_ENV] == token
    assert env[PORT_ENV] == "9886"


def test_freecad_fork_gets_the_port_the_addon_recorded(tmp_path: Path, home: Path) -> None:
    _write_state(home, "t" * 43, "9889")
    assert _env(discover_servers(_fork_root(tmp_path))[0])[PORT_ENV] == "9889"


def test_no_token_file_means_nothing_is_delivered(tmp_path: Path, home: Path) -> None:
    env = _env(discover_servers(_fork_root(tmp_path))[0])
    assert TOKEN_ENV not in env and PORT_ENV not in env


def test_loose_permission_token_is_not_delivered(tmp_path: Path, home: Path) -> None:
    _write_state(home, "t" * 43)
    (home / ".solus" / "freecad" / "rpc-token").chmod(0o644)
    env = _env(discover_servers(_fork_root(tmp_path))[0])
    assert TOKEN_ENV not in env


def test_workspace_still_delivered_alongside(tmp_path: Path, home: Path) -> None:
    _write_state(home, "t" * 43)
    ws = tmp_path / "ws"
    ws.mkdir()
    env = _env(discover_servers(_fork_root(tmp_path), workspace=str(ws))[0])
    assert env["SOLUS_MCP_WORKSPACE"] == str(ws) and env[TOKEN_ENV] == "t" * 43


def test_other_forks_never_get_the_freecad_token(tmp_path: Path, home: Path) -> None:
    _write_state(home, "t" * 43)
    env = _env(discover_servers(_fork_root(tmp_path, name="kicad"))[0])
    assert TOKEN_ENV not in env and PORT_ENV not in env


def test_hostile_ambient_values_never_reach_the_child(tmp_path: Path, home: Path) -> None:
    server = discover_servers(_fork_root(tmp_path))[0]
    ambient = {"PATH": "/usr/bin", "HOME": str(home), TOKEN_ENV: "evil", PORT_ENV: "1"}
    child = child_env(_env(server), server.env_passthrough, source=ambient)
    assert TOKEN_ENV not in child and PORT_ENV not in child


def test_token_installed_by_the_addon_flows_to_the_fork(tmp_path: Path, home: Path) -> None:
    src = tmp_path / "src"
    addon = src / "freecad" / "solus" / "addon" / "SolusFreeCAD"
    ops = src / "freecad" / "solus" / "ops"
    addon.mkdir(parents=True)
    ops.mkdir(parents=True)
    (addon / "Init.py").write_text("#\n")
    (ops / "__init__.py").write_text("")
    (src / "_contracts" / "solus_contracts" / "design").mkdir(parents=True)
    source = fa.AddonSource.from_integrations_root(src)
    source.manifest_path.write_text(json.dumps(fa.build_manifest(source)), encoding="utf-8")
    fa.install_addon(source, tmp_path / "Mod", home=home)
    env = _env(discover_servers(_fork_root(tmp_path))[0])
    assert env[TOKEN_ENV] == fa.read_rpc_token(home)


def test_token_is_never_logged_at_discovery(
    tmp_path: Path, home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    _write_state(home, "secrettoken" + "x" * 32)
    discover_servers(_fork_root(tmp_path))
    assert "secrettoken" not in caplog.text


def test_freecad_launch_rereads_the_token_at_every_spawn(tmp_path: Path, home: Path) -> None:
    launch = discover_servers(_fork_root(tmp_path))[0]
    assert launch.env_provider is not None and launch.env_provider() == {}
    _write_state(home, "n" * 43, "9890")
    assert launch.env_provider() == {TOKEN_ENV: "n" * 43, PORT_ENV: "9890"}


def test_other_forks_have_no_dynamic_env(tmp_path: Path, home: Path) -> None:
    assert discover_servers(_fork_root(tmp_path, name="kicad"))[0].env_provider is None


def _registered(home: Path) -> list[str]:
    path = home / ".solus" / "freecad" / "workspaces.json"
    assert path.stat().st_mode & 0o077 == 0
    roots: list[str] = json.loads(path.read_text())["roots"]
    return roots


def test_spawning_the_fork_registers_its_workspace_for_the_add_on(
    tmp_path: Path, home: Path
) -> None:
    """Phase 4 security M-2: the add-on only works in roots the companion handed the fork."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write_state(home, "n" * 43)

    _env(discover_servers(_fork_root(tmp_path), workspace=str(workspace))[0])

    assert _registered(home) == [str(workspace.resolve())]


def test_no_token_means_nothing_is_registered(tmp_path: Path, home: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()

    _env(discover_servers(_fork_root(tmp_path), workspace=str(workspace))[0])

    assert not (home / ".solus" / "freecad" / "workspaces.json").exists()


def test_registration_is_deduplicated_and_bounded(home: Path, tmp_path: Path) -> None:
    _write_state(home, "n" * 43)
    roots = []
    for index in range(fa.MAX_WORKSPACE_ROOTS + 3):
        root = tmp_path / f"ws{index}"
        root.mkdir()
        roots.append(str(root.resolve()))
        fa.register_workspace(str(root), home=home)
        fa.register_workspace(str(root), home=home)

    assert _registered(home) == roots[-fa.MAX_WORKSPACE_ROOTS :]


@pytest.mark.parametrize("workspace", ["relative/ws", "/definitely/not/here", ""])
def test_a_bad_workspace_is_never_registered(home: Path, workspace: str) -> None:
    _write_state(home, "n" * 43)

    fa.register_workspace(workspace, home=home)

    assert not (home / ".solus" / "freecad" / "workspaces.json").exists()


def test_uninstall_forgets_the_registered_workspaces(tmp_path: Path, home: Path) -> None:
    _write_state(home, "n" * 43)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    fa.register_workspace(str(workspace), home=home)

    fa.uninstall_addon((tmp_path / "Mod",), home=home)

    assert not (home / ".solus" / "freecad" / "workspaces.json").exists()


def test_a_loosely_permissioned_registry_is_rewritten_private(home: Path, tmp_path: Path) -> None:
    """Re-check LOW: the add-on refuses a loose registry, so the companion must repair it even
    when the root is already listed."""
    _write_state(home, "n" * 43)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    fa.register_workspace(str(workspace), home=home)
    registry = home / ".solus" / "freecad" / "workspaces.json"
    registry.chmod(0o644)

    fa.register_workspace(str(workspace), home=home)

    assert _registered(home) == [str(workspace.resolve())]
