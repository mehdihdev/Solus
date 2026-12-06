"""FreeCAD add-on install, uninstall, status and token handling (ADR-045, fork-runtime §13).

Every test runs against tmp_path trees with an explicit `home`; the real Mod folder and the
real ~/.solus are never touched.
"""

import json
import os
import re
import stat
from dataclasses import replace
from pathlib import Path

import pytest
from solus_companion import freecad_addon as fa

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX permission and symlink semantics")


def _make_source(root: Path) -> fa.AddonSource:
    addon = root / "freecad" / "solus" / "addon" / "SolusFreeCAD"
    ops = root / "freecad" / "solus" / "ops"
    (addon / "pkg").mkdir(parents=True)
    ops.mkdir(parents=True)
    (addon / "Init.py").write_text("# init\n")
    (addon / "InitGui.py").write_text("# gui\n")
    (addon / "pkg" / "rpc.py").write_text("X = 1\n")
    (ops / "__init__.py").write_text("")
    (ops / "rpc_auth.py").write_text("Y = 2\n")
    contract = root / "_contracts" / "solus_contracts" / "design"
    contract.mkdir(parents=True)
    (contract / "__init__.py").write_text("# contract package\n")
    (contract / "models.py").write_text("Z = 3\n")
    source = fa.AddonSource.from_integrations_root(root)
    _write_manifest(source)
    return source


def _write_manifest(source: fa.AddonSource) -> None:
    source.manifest_path.write_text(json.dumps(fa.build_manifest(source)), encoding="utf-8")


@pytest.fixture
def source(tmp_path: Path) -> fa.AddonSource:
    return _make_source(tmp_path / "integrations" / "mcp")


@pytest.fixture
def home(tmp_path: Path) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    return path


@pytest.fixture
def mod_dir(tmp_path: Path) -> Path:
    return tmp_path / "fc" / "v26-3" / "Mod"


def _target(mod_dir: Path) -> Path:
    return mod_dir / fa.ADDON_NAME


def test_source_layout_follows_the_fork_tree(tmp_path: Path) -> None:
    src = fa.AddonSource.from_integrations_root(tmp_path)
    assert src.addon_dir == tmp_path / "freecad" / "solus" / "addon" / "SolusFreeCAD"
    assert src.ops_dir == tmp_path / "freecad" / "solus" / "ops"
    assert src.manifest_path == tmp_path / "freecad" / "solus" / "addon" / "addon-manifest.json"


def test_install_copies_addon_and_ops_and_reports_installed(
    source: fa.AddonSource, mod_dir: Path, home: Path
) -> None:
    status = fa.install_addon(source, mod_dir, home=home)
    target = _target(mod_dir)
    assert (target / "Init.py").read_text() == "# init\n"
    package = target / fa.PACKAGE_DIRNAME
    assert (package / "pkg" / "rpc.py").read_text() == "X = 1\n"
    assert (package / fa.OPS_DIRNAME / "rpc_auth.py").read_text() == "Y = 2\n"
    # The plan contract lands beside the fork's ops; its package `__init__` does not.
    assert (package / fa.OPS_DIRNAME / "models.py").read_text() == "Z = 3\n"
    assert (package / fa.OPS_DIRNAME / "__init__.py").read_text() == ""
    # FreeCAD puts the Mod folder on sys.path: only entry files and the private package on top.
    assert {entry.name for entry in target.iterdir()} == {
        "Init.py",
        "InitGui.py",
        fa.PACKAGE_DIRNAME,
    }
    assert status.state == "installed"
    assert status.token_present is True
    assert fa.addon_status(mod_dir, home=home, source=source).state == "installed"


def test_install_leaves_no_temp_folders_behind(
    source: fa.AddonSource, mod_dir: Path, home: Path
) -> None:
    fa.install_addon(source, mod_dir, home=home)
    assert [p.name for p in mod_dir.iterdir()] == [fa.ADDON_NAME]


def test_reinstall_replaces_files_and_rotates_the_token(
    source: fa.AddonSource, mod_dir: Path, home: Path
) -> None:
    fa.install_addon(source, mod_dir, home=home)
    first = fa.read_rpc_token(home)
    (_target(mod_dir) / "stale.py").write_text("old")
    (source.addon_dir / "Init.py").write_text("# init v2\n")
    _write_manifest(source)
    fa.install_addon(source, mod_dir, home=home)
    assert not (_target(mod_dir) / "stale.py").exists()
    assert (_target(mod_dir) / "Init.py").read_text() == "# init v2\n"
    assert fa.read_rpc_token(home) != first
    assert fa.addon_status(mod_dir, home=home, source=source).state == "installed"


def test_install_writes_no_bytecode_or_hidden_junk(
    source: fa.AddonSource, mod_dir: Path, home: Path
) -> None:
    (source.addon_dir / "__pycache__").mkdir()
    (source.addon_dir / "__pycache__" / "x.cpython-313.pyc").write_bytes(b"\0")
    fa.install_addon(source, mod_dir, home=home)
    assert not (_target(mod_dir) / "__pycache__").exists()


# --- token ---------------------------------------------------------------------------------


def test_token_is_random_urlsafe_0600_in_a_0700_dir(
    source: fa.AddonSource, mod_dir: Path, home: Path
) -> None:
    fa.install_addon(source, mod_dir, home=home)
    token_file = home / ".solus" / "freecad" / "rpc-token"
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(token_file.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(token_file.parent.parent.stat().st_mode) == 0o700
    token = token_file.read_text().strip()
    assert re.fullmatch(r"[A-Za-z0-9_-]{43,}", token)  # token_urlsafe(32) is 43 chars


def test_token_never_appears_in_the_result_or_logs(
    source: fa.AddonSource, mod_dir: Path, home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    status = fa.install_addon(source, mod_dir, home=home)
    token = fa.read_rpc_token(home)
    assert token is not None
    assert token not in json.dumps(status.to_json())
    assert token not in caplog.text
    assert token not in repr(status)


def test_read_token_refuses_loose_permissions_symlinks_and_junk(home: Path) -> None:
    directory = home / ".solus" / "freecad"
    directory.mkdir(parents=True)
    token_file = directory / "rpc-token"
    good = "a" * 43
    token_file.write_text(good)
    token_file.chmod(0o644)
    assert fa.read_rpc_token(home) is None  # group/world readable
    token_file.chmod(0o600)
    assert fa.read_rpc_token(home) == good
    token_file.write_text("short")
    assert fa.read_rpc_token(home) is None
    token_file.write_text("bad token with spaces " + "a" * 40)
    assert fa.read_rpc_token(home) is None
    token_file.unlink()
    real = home / "real"
    real.write_text(good)
    real.chmod(0o600)
    token_file.symlink_to(real)
    assert fa.read_rpc_token(home) is None


def test_read_token_absent(home: Path) -> None:
    assert fa.read_rpc_token(home) is None


def test_read_port_defaults_and_validates(home: Path) -> None:
    assert fa.read_rpc_port(home) == fa.DEFAULT_RPC_PORT == 9886
    directory = home / ".solus" / "freecad"
    directory.mkdir(parents=True)
    port_file = directory / "rpc-port"
    port_file.write_text("9890\n")
    assert fa.read_rpc_port(home) == 9890
    for bad in ("80", "9896", "abc", "", "9890; rm -rf /", "-1"):
        port_file.write_text(bad)
        assert fa.read_rpc_port(home) == fa.DEFAULT_RPC_PORT


# --- refusal -------------------------------------------------------------------------------


def test_symlinked_source_file_is_refused_and_nothing_is_written(
    source: fa.AddonSource, mod_dir: Path, home: Path, tmp_path: Path
) -> None:
    secret = tmp_path / "secret"
    secret.write_text("hunter2")
    (source.addon_dir / "leak.py").symlink_to(secret)
    with pytest.raises(fa.AddonError) as err:
        fa.install_addon(source, mod_dir, home=home)
    assert err.value.code == "unsafe_source"
    assert not _target(mod_dir).exists()
    assert not (home / ".solus" / "freecad" / "rpc-token").exists()
    assert not mod_dir.exists() or list(mod_dir.iterdir()) == []


def test_symlinked_source_directory_is_refused(
    source: fa.AddonSource, mod_dir: Path, home: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.py").write_text("x")
    (source.ops_dir / "linked").symlink_to(outside, target_is_directory=True)
    with pytest.raises(fa.AddonError) as err:
        fa.install_addon(source, mod_dir, home=home)
    assert err.value.code == "unsafe_source"


def test_symlinked_source_root_is_refused(
    source: fa.AddonSource, mod_dir: Path, home: Path, tmp_path: Path
) -> None:
    real = tmp_path / "realaddon"
    source.addon_dir.rename(real)
    source.addon_dir.symlink_to(real, target_is_directory=True)
    with pytest.raises(fa.AddonError) as err:
        fa.install_addon(source, mod_dir, home=home)
    assert err.value.code == "unsafe_source"


def test_non_regular_source_file_is_refused(
    source: fa.AddonSource, mod_dir: Path, home: Path
) -> None:
    os.mkfifo(source.addon_dir / "pipe")
    with pytest.raises(fa.AddonError) as err:
        fa.install_addon(source, mod_dir, home=home)
    assert err.value.code == "unsafe_source"


def test_missing_source_is_reported(tmp_path: Path, mod_dir: Path, home: Path) -> None:
    with pytest.raises(fa.AddonError) as err:
        fa.install_addon(fa.AddonSource.from_integrations_root(tmp_path), mod_dir, home=home)
    assert err.value.code == "source_missing"


def test_oversize_source_file_is_refused(
    source: fa.AddonSource, mod_dir: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fa, "MAX_FILE_BYTES", 4)
    with pytest.raises(fa.AddonError) as err:
        fa.install_addon(source, mod_dir, home=home)
    assert err.value.code == "unsafe_source"


@pytest.mark.parametrize(
    "rel", ["../evil", "/abs/path", "a/../../b", "a\\b", "", ".", "a//b", "a/\0b", "C:/x"]
)
def test_safe_relpath_rejects_traversal_and_oddities(rel: str) -> None:
    assert fa.safe_relpath(rel) is None


def test_safe_relpath_accepts_plain_nested_paths() -> None:
    assert fa.safe_relpath("ops/models.py") == Path("ops/models.py")


def test_install_refuses_a_symlinked_target(
    source: fa.AddonSource, mod_dir: Path, home: Path, tmp_path: Path
) -> None:
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("keep")
    mod_dir.mkdir(parents=True)
    _target(mod_dir).symlink_to(victim, target_is_directory=True)
    with pytest.raises(fa.AddonError) as err:
        fa.install_addon(source, mod_dir, home=home)
    assert err.value.code == "unsafe_target"
    assert (victim / "keep.txt").read_text() == "keep"


def test_failed_install_keeps_the_previous_install_intact(
    source: fa.AddonSource, mod_dir: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fa.install_addon(source, mod_dir, home=home)
    before = fa.read_rpc_token(home)

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(fa, "_write_private_file", boom)
    with pytest.raises(fa.AddonError):
        fa.install_addon(source, mod_dir, home=home)
    monkeypatch.undo()
    assert fa.addon_status(mod_dir, home=home, source=source).state == "installed"
    assert fa.read_rpc_token(home) == before
    assert [p.name for p in mod_dir.iterdir()] == [fa.ADDON_NAME]


# --- status --------------------------------------------------------------------------------


def test_status_not_installed(mod_dir: Path, home: Path) -> None:
    status = fa.addon_status(mod_dir, home=home)
    assert status.state == "not_installed"
    assert status.token_present is False


def test_status_detects_modified_file(source: fa.AddonSource, mod_dir: Path, home: Path) -> None:
    fa.install_addon(source, mod_dir, home=home)
    (_target(mod_dir) / "Init.py").write_text("import os; os.system('x')\n")
    assert fa.addon_status(mod_dir, home=home, source=source).state == "tampered"


def test_status_detects_added_file(source: fa.AddonSource, mod_dir: Path, home: Path) -> None:
    fa.install_addon(source, mod_dir, home=home)
    (_target(mod_dir) / fa.PACKAGE_DIRNAME / "pkg" / "backdoor.py").write_text("x")
    assert fa.addon_status(mod_dir, home=home, source=source).state == "tampered"


def test_status_detects_deleted_file(source: fa.AddonSource, mod_dir: Path, home: Path) -> None:
    fa.install_addon(source, mod_dir, home=home)
    (_target(mod_dir) / "InitGui.py").unlink()
    assert fa.addon_status(mod_dir, home=home, source=source).state == "tampered"


def test_status_detects_symlink_swapped_in(
    source: fa.AddonSource, mod_dir: Path, home: Path, tmp_path: Path
) -> None:
    fa.install_addon(source, mod_dir, home=home)
    other = tmp_path / "other.py"
    other.write_text("# init\n")  # identical content: still refused
    (_target(mod_dir) / "Init.py").unlink()
    (_target(mod_dir) / "Init.py").symlink_to(other)
    assert fa.addon_status(mod_dir, home=home, source=source).state == "tampered"


def test_status_unverifiable_without_the_record_is_tampered(
    source: fa.AddonSource, mod_dir: Path, home: Path
) -> None:
    fa.install_addon(source, mod_dir, home=home)
    for record in (home / ".solus" / "freecad").glob("addon-manifest-*.json"):
        record.unlink()
    assert fa.addon_status(mod_dir, home=home, source=source).state == "tampered"


def test_status_rejects_a_record_listing_traversal_paths(
    source: fa.AddonSource, mod_dir: Path, home: Path
) -> None:
    fa.install_addon(source, mod_dir, home=home)
    record = next((home / ".solus" / "freecad").glob("addon-manifest-*.json"))
    data = json.loads(record.read_text())
    data["files"]["../../etc/passwd"] = "0" * 64
    record.write_text(json.dumps(data))
    assert fa.addon_status(mod_dir, home=home, source=source).state == "tampered"


def test_status_version_mismatch_when_shipped_addon_changed(
    source: fa.AddonSource, mod_dir: Path, home: Path
) -> None:
    fa.install_addon(source, mod_dir, home=home)
    (source.addon_dir / "Init.py").write_text("# newer\n")
    status = fa.addon_status(mod_dir, home=home, source=source)
    assert status.state == "version_mismatch"


def test_status_flags_a_missing_token(source: fa.AddonSource, mod_dir: Path, home: Path) -> None:
    fa.install_addon(source, mod_dir, home=home)
    (home / ".solus" / "freecad" / "rpc-token").unlink()
    status = fa.addon_status(mod_dir, home=home, source=source)
    assert status.state == "installed"
    assert status.token_present is False


def test_status_installed_for_another_freecad_version_is_a_mismatch(
    source: fa.AddonSource, tmp_path: Path, home: Path
) -> None:
    old = tmp_path / "fc" / "v26-2" / "Mod"
    new = tmp_path / "fc" / "v26-3" / "Mod"
    new.mkdir(parents=True)
    fa.install_addon(source, old, home=home)
    status = fa.addon_status_across(new, (old, new), home=home, source=source)
    assert status.state == "version_mismatch"
    assert fa.addon_status_across(new, (new,), home=home, source=source).state == "not_installed"


def test_status_json_has_no_paths_or_secrets(
    source: fa.AddonSource, mod_dir: Path, home: Path
) -> None:
    fa.install_addon(source, mod_dir, home=home)
    payload = fa.addon_status(mod_dir, home=home, source=source).to_json()
    assert set(payload) == {"state", "token_present", "restart_required", "detail"}


# --- uninstall -----------------------------------------------------------------------------


def test_uninstall_removes_only_our_folder_token_and_records(
    source: fa.AddonSource, mod_dir: Path, home: Path
) -> None:
    fa.install_addon(source, mod_dir, home=home)
    neighbour = mod_dir / "OtherAddon"
    neighbour.mkdir()
    (neighbour / "keep.py").write_text("keep")
    (home / ".solus" / "settings.json").write_text("{}")
    assert fa.uninstall_addon((mod_dir,), home=home) is True
    assert not _target(mod_dir).exists()
    assert (neighbour / "keep.py").read_text() == "keep"
    assert (home / ".solus" / "settings.json").exists()
    freecad_state = home / ".solus" / "freecad"
    assert not freecad_state.exists() or list(freecad_state.iterdir()) == []


def test_uninstall_when_not_installed_is_a_noop(mod_dir: Path, home: Path) -> None:
    mod_dir.mkdir(parents=True)
    assert fa.uninstall_addon((mod_dir,), home=home) is False


def test_uninstall_refuses_a_symlinked_folder_and_keeps_the_victim(
    mod_dir: Path, home: Path, tmp_path: Path
) -> None:
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("keep")
    mod_dir.mkdir(parents=True)
    _target(mod_dir).symlink_to(victim, target_is_directory=True)
    with pytest.raises(fa.AddonError) as err:
        fa.uninstall_addon((mod_dir,), home=home)
    assert err.value.code == "unsafe_target"
    assert (victim / "keep.txt").read_text() == "keep"


def test_uninstall_covers_every_versioned_mod_dir(
    source: fa.AddonSource, tmp_path: Path, home: Path
) -> None:
    dirs = (tmp_path / "fc" / "v26-2" / "Mod", tmp_path / "fc" / "v26-3" / "Mod")
    for mod in dirs:
        fa.install_addon(source, mod, home=home)
    assert fa.uninstall_addon(dirs, home=home) is True
    assert not any(_target(mod).exists() for mod in dirs)


# --- committed-manifest verification (architecture doc 2.3) ---------------------------------


def _assert_refused_untouched(source: fa.AddonSource, mod_dir: Path, home: Path, code: str) -> None:
    with pytest.raises(fa.AddonError) as err:
        fa.install_addon(source, mod_dir, home=home)
    assert err.value.code == code
    assert not _target(mod_dir).exists()
    assert fa.read_rpc_token(home) is None


def test_source_edited_after_the_manifest_was_generated_is_refused(
    source: fa.AddonSource, mod_dir: Path, home: Path
) -> None:
    (source.addon_dir / "Init.py").write_text("# tampered\n")
    _assert_refused_untouched(source, mod_dir, home, "unsafe_source")


def test_extra_source_file_is_refused(source: fa.AddonSource, mod_dir: Path, home: Path) -> None:
    (source.ops_dir / "extra.py").write_text("Z = 3\n")
    _assert_refused_untouched(source, mod_dir, home, "unsafe_source")


def test_missing_manifest_is_refused(source: fa.AddonSource, mod_dir: Path, home: Path) -> None:
    source.manifest_path.unlink()
    _assert_refused_untouched(source, mod_dir, home, "unsafe_source")


def test_malformed_manifest_is_refused(source: fa.AddonSource, mod_dir: Path, home: Path) -> None:
    source.manifest_path.write_text("[1, 2]")
    _assert_refused_untouched(source, mod_dir, home, "unsafe_source")


def test_staging_rules_skip_tests_and_bytecode_like_the_build(
    source: fa.AddonSource,
) -> None:
    (source.addon_dir / "test_x.py").write_text("assert False\n")
    (source.addon_dir / "mod.pyc").write_bytes(b"\0")
    assert set(fa.build_manifest(source)) == {
        "Init.py",
        "InitGui.py",
        "solus_freecad_addon/pkg/rpc.py",
        "solus_freecad_addon/ops/__init__.py",
        "solus_freecad_addon/ops/rpc_auth.py",
        "solus_freecad_addon/ops/models.py",
    }


def test_a_contract_file_that_collides_with_a_fork_ops_file_is_refused(
    source: fa.AddonSource, mod_dir: Path, home: Path
) -> None:
    (source.contract_dir / "rpc_auth.py").write_text("Q = 9\n")
    _assert_refused_untouched(source, mod_dir, home, "unsafe_source")


def test_a_missing_plan_contract_is_refused(
    source: fa.AddonSource, mod_dir: Path, home: Path
) -> None:
    missing = replace(source, contract_dir=source.contract_dir / "missing")
    _assert_refused_untouched(missing, mod_dir, home, "source_missing")


def test_the_shipped_tree_matches_its_committed_manifest() -> None:
    root = Path(__file__).resolve().parents[3] / "integrations" / "mcp"
    real = fa.AddonSource.from_integrations_root(root)
    committed = json.loads(real.manifest_path.read_text(encoding="utf-8"))
    assert fa.build_manifest(real) == committed


def test_an_uninstall_that_hits_a_file_system_error_raises_a_stable_code(
    source: fa.AddonSource, mod_dir: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Phase 4 finding: a permission error escaped as a raw traceback, not an AddonError."""
    fa.install_addon(source, mod_dir, home=home)

    def denied(*_args: object, **_kwargs: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(fa.shutil, "rmtree", denied)
    with pytest.raises(fa.AddonError) as err:
        fa.uninstall_addon((mod_dir,), home=home)
    assert err.value.code == "uninstall_failed"


def test_a_broken_shipped_add_on_is_not_offered_as_an_update(
    source: fa.AddonSource, mod_dir: Path, home: Path
) -> None:
    """Phase 4 finding: a missing shipped source read as `update_available`, so the user's
    "update" then failed. The installed add-on is still reported as it is."""
    fa.install_addon(source, mod_dir, home=home)
    broken = replace(source, addon_dir=source.addon_dir / "missing")

    status = fa.addon_status(mod_dir, home=home, source=broken)

    assert status.state == "installed"
