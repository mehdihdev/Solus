"""`solus-companion freecad addon install|uninstall|status` (ADR-045)."""

import json
import os
import sys
from pathlib import Path

import pytest
from solus_companion import cli
from solus_companion import freecad_addon as fa
from solus_companion import freecad_discovery as fd
from solus_companion.__main__ import main as companion_main

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX semantics")

VERSION = fd.FreecadVersion(26, 3, 0)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    base = tmp_path / "integrations" / "mcp"
    addon = base / "freecad" / "solus" / "addon" / "SolusFreeCAD"
    ops = base / "freecad" / "solus" / "ops"
    addon.mkdir(parents=True)
    ops.mkdir(parents=True)
    (addon / "Init.py").write_text("# init\n")
    (ops / "__init__.py").write_text("")
    (base / "_contracts" / "solus_contracts" / "design").mkdir(parents=True)
    source = fa.AddonSource.from_integrations_root(base)
    source.manifest_path.write_text(json.dumps(fa.build_manifest(source)), encoding="utf-8")
    return base


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("HOME", str(path))
    monkeypatch.delenv("SOLUS_COMPANION_INTEGRATIONS_ROOT", raising=False)
    return path


def _found(monkeypatch: pytest.MonkeyPatch, version: fd.FreecadVersion | None = VERSION) -> None:
    install = fd.FreecadInstall(command=Path("/x/freecadcmd"), version=version)
    monkeypatch.setattr(cli, "find_freecad", lambda **_k: install)


def _run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict[str, object]]:
    code = cli.main(["freecad", "addon", *args])
    out = capsys.readouterr().out
    return code, json.loads(out.strip().splitlines()[-1])


def _mod(home: Path) -> Path:
    mod = fd.user_mod_dir(sys.platform, VERSION, home)
    assert mod is not None
    return mod


def test_install_status_uninstall_round_trip(
    root: Path, home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _found(monkeypatch)
    code, out = _run(capsys, "install", "--integrations-root", str(root))
    assert code == 0 and out["ok"] is True
    assert (_mod(home) / "SolusFreeCAD" / "Init.py").is_file()
    package = _mod(home) / "SolusFreeCAD" / "solus_freecad_addon"
    assert (package / "ops" / "__init__.py").is_file()
    status = out["status"]
    assert isinstance(status, dict)
    assert status["state"] == "installed" and status["restart_required"] is True

    code, out = _run(capsys, "status", "--integrations-root", str(root))
    assert code == 0 and out["status"]["state"] == "installed"  # type: ignore[index]
    assert out["freecad"] == {"found": True, "version": "26.3.0"}

    code, out = _run(capsys, "uninstall")
    assert code == 0 and out == {"ok": True, "action": "uninstall", "removed": True}
    assert not (_mod(home) / "SolusFreeCAD").exists()


def test_output_never_contains_the_token_or_paths(
    root: Path, home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _found(monkeypatch)
    cli.main(["freecad", "addon", "install", "--integrations-root", str(root)])
    printed = capsys.readouterr()
    token = fa.read_rpc_token(home)
    assert token is not None
    assert token not in printed.out + printed.err
    assert str(home) not in printed.out + printed.err


def test_install_without_freecad_is_a_clear_error(
    root: Path, home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "find_freecad", lambda **_k: None)
    code, out = _run(capsys, "install", "--integrations-root", str(root))
    assert code == 1
    assert out["ok"] is False and out["error"]["code"] == "freecad_not_found"  # type: ignore[index]
    assert not (home / ".solus").exists()


def test_install_with_unknown_version_refuses(
    root: Path, home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _found(monkeypatch, version=None)
    code, out = _run(capsys, "install", "--integrations-root", str(root))
    assert code == 1 and out["error"]["code"] == "freecad_version_unknown"  # type: ignore[index]


def test_install_refusal_surfaces_the_code(
    root: Path, home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _found(monkeypatch)
    (root / "freecad" / "solus" / "addon" / "SolusFreeCAD" / "leak").symlink_to("/etc/hosts")
    code, out = _run(capsys, "install", "--integrations-root", str(root))
    assert code == 1 and out["error"]["code"] == "unsafe_source"  # type: ignore[index]


def test_missing_integrations_root_is_an_error(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _found(monkeypatch)
    monkeypatch.setattr(cli, "default_integrations_root", lambda: None)
    code, out = _run(capsys, "install")
    assert code == 1 and out["error"]["code"] == "source_missing"  # type: ignore[index]


def test_integrations_root_comes_from_the_environment(
    root: Path, home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _found(monkeypatch)
    monkeypatch.setenv("SOLUS_COMPANION_INTEGRATIONS_ROOT", str(root))
    code, _ = _run(capsys, "install")
    assert code == 0


def test_status_without_freecad_still_reports(
    root: Path, home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "find_freecad", lambda **_k: None)
    code, out = _run(capsys, "status", "--integrations-root", str(root))
    assert code == 0
    assert out["freecad"] == {"found": False, "version": None}
    assert out["status"]["state"] == "not_installed"  # type: ignore[index]


def test_status_reports_tampering(
    root: Path, home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _found(monkeypatch)
    cli.main(["freecad", "addon", "install", "--integrations-root", str(root)])
    capsys.readouterr()
    (_mod(home) / "SolusFreeCAD" / "Init.py").write_text("evil")
    code, out = _run(capsys, "status", "--integrations-root", str(root))
    assert code == 0 and out["status"]["state"] == "tampered"  # type: ignore[index]


def test_uninstall_with_nothing_installed(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out = _run(capsys, "uninstall")
    assert code == 0 and out["removed"] is False


@pytest.mark.parametrize(
    "argv",
    [
        ["freecad"],
        ["freecad", "addon"],
        ["freecad", "addon", "explode"],
        ["freecad", "nope", "install"],
        ["freecad", "addon", "install", "--bogus"],
        ["freecad", "addon", "install", "--integrations-root"],
    ],
)
def test_bad_usage_exits_2_without_side_effects(
    argv: list[str], home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(argv) == 2
    assert not (home / ".solus").exists()
    capsys.readouterr()


def test_main_dispatches_the_freecad_command_before_any_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []

    def fake_main(argv: list[str]) -> int:
        seen.append(list(argv))
        return 0

    monkeypatch.setattr(cli, "main", fake_main)
    monkeypatch.setattr(sys, "argv", ["solus-companion", "freecad", "addon", "status"])
    assert companion_main() == 0
    assert seen == [["freecad", "addon", "status"]]
