"""FreeCAD install, version and user Mod directory discovery (ADR-045)."""

import os
import plistlib
import subprocess
from pathlib import Path

import pytest
from solus_companion import freecad_discovery as fd


def _exe(path: Path, body: str = "#!/bin/sh\nexit 0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)
    return path


def _banner(text: str):  # type: ignore[no-untyped-def]
    def run(args: list[str], **_k: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 0, text, "")

    return run


def test_parse_version_reads_the_banner() -> None:
    parsed = fd.parse_version("FreeCAD 26.3.0 Revision: 20261203 (Git shallow)")
    assert parsed == fd.FreecadVersion(26, 3, 0)
    assert parsed is not None and parsed.mod_dirname == "v26-3"


@pytest.mark.parametrize(
    "text", ["", "garbage", "FreeCAD x.y", "FreeCAD 1", "\x00" * 10, "FreeCAD 999999999.1.0"]
)
def test_parse_version_rejects_junk(text: str) -> None:
    assert fd.parse_version(text) is None


def test_parse_version_without_patch() -> None:
    assert fd.parse_version("FreeCAD 1.0") == fd.FreecadVersion(1, 0, 0)


def test_candidates_are_absolute_and_os_specific(tmp_path: Path) -> None:
    mac = fd.candidates("darwin", tmp_path)
    assert str(mac[0].command).startswith("/Applications/FreeCAD.app/")
    assert any(str(c.command).startswith(str(tmp_path / "Applications")) for c in mac)
    assert any(str(c.command).endswith("freecadcmd") for c in fd.candidates("linux", tmp_path))
    assert fd.candidates("freebsd", tmp_path) == ()


def test_windows_candidates_cover_program_files(tmp_path: Path) -> None:
    pf = tmp_path / "Program Files"
    cmd = _exe(pf / "FreeCAD 1.0" / "bin" / "freecadcmd.exe")
    old = _exe(pf / "FreeCAD 0.21" / "bin" / "freecadcmd.exe")
    found = fd.candidates("win32", tmp_path, program_files=(pf,))
    assert [c.command for c in found] == [cmd, old]


def test_macos_version_from_info_plist_without_running_anything(tmp_path: Path) -> None:
    app = tmp_path / "FreeCAD.app"
    cmd = _exe(app / "Contents" / "Resources" / "bin" / "freecadcmd", "#!/bin/sh\nexit 9\n")
    plist = app / "Contents" / "Info.plist"
    plist.write_bytes(plistlib.dumps({"CFBundleShortVersionString": "26.3.0"}))

    def boom(*_a: object, **_k: object) -> object:
        raise AssertionError("must not spawn")

    found = fd.find_freecad(candidate_list=(fd.Candidate(command=cmd, plist=plist),), run=boom)  # type: ignore[arg-type]
    assert found is not None and found.version == fd.FreecadVersion(26, 3, 0)


def test_version_from_command_uses_argument_list_and_timeout(tmp_path: Path) -> None:
    cmd = _exe(tmp_path / "freecadcmd")
    seen: dict[str, object] = {}

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen["args"], seen["kwargs"] = args, kwargs
        return subprocess.CompletedProcess(args, 0, "FreeCAD 1.0.2 Revision: 1\n", "")

    found = fd.find_freecad(candidate_list=(fd.Candidate(command=cmd),), run=fake_run)
    assert found is not None and found.version == fd.FreecadVersion(1, 0, 2)
    assert seen["args"] == [os.path.realpath(cmd), "--version"]
    kwargs = seen["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["timeout"] == fd.VERSION_TIMEOUT_SECONDS
    assert kwargs.get("shell", False) is False


def test_version_probe_failure_still_reports_install_without_version(tmp_path: Path) -> None:
    cmd = _exe(tmp_path / "freecadcmd")

    def hang(args: list[str], **_k: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(args, 1)

    found = fd.find_freecad(candidate_list=(fd.Candidate(command=cmd),), run=hang)
    assert found is not None and found.version is None


def test_skips_missing_nonexecutable_and_relative(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.write_text("x")
    plain.chmod(0o644)
    good = _exe(tmp_path / "good" / "freecadcmd")
    cands = (
        fd.Candidate(command=tmp_path / "nope"),
        fd.Candidate(command=plain),
        fd.Candidate(command=Path("freecadcmd")),
        fd.Candidate(command=good),
    )
    found = fd.find_freecad(candidate_list=cands, run=_banner("FreeCAD 1.0\n"))
    assert found is not None and found.command == Path(os.path.realpath(good))


def test_none_when_nothing_installed(tmp_path: Path) -> None:
    assert fd.find_freecad(candidate_list=(fd.Candidate(command=tmp_path / "x"),)) is None


def test_ambient_environment_cannot_redirect_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    evil = _exe(tmp_path / "evil" / "freecadcmd")
    monkeypatch.setenv("PATH", str(evil.parent))
    monkeypatch.setenv("FREECAD_CMD", str(evil))
    assert fd.find_freecad(candidate_list=(fd.Candidate(command=tmp_path / "nope"),)) is None


def test_user_mod_dir_per_platform(tmp_path: Path) -> None:
    v = fd.FreecadVersion(26, 3, 0)
    assert fd.user_mod_dir("darwin", v, tmp_path) == (
        tmp_path / "Library" / "Application Support" / "FreeCAD" / "v26-3" / "Mod"
    )
    assert fd.user_mod_dir("linux", v, tmp_path) == (
        tmp_path / ".local" / "share" / "FreeCAD" / "v26-3" / "Mod"
    )
    appdata = tmp_path / "AppData" / "Roaming"
    assert fd.user_mod_dir("win32", v, tmp_path, env={"APPDATA": str(appdata)}) == (
        appdata / "FreeCAD" / "v26-3" / "Mod"
    )
    assert fd.user_mod_dir("win32", v, tmp_path, env={}) == (
        tmp_path / "AppData" / "Roaming" / "FreeCAD" / "v26-3" / "Mod"
    )
    assert fd.user_mod_dir("freebsd", v, tmp_path) is None


def test_relative_appdata_is_ignored(tmp_path: Path) -> None:
    v = fd.FreecadVersion(1, 0, 0)
    got = fd.user_mod_dir("win32", v, tmp_path, env={"APPDATA": "relative\\dir"})
    assert got == tmp_path / "AppData" / "Roaming" / "FreeCAD" / "v1-0" / "Mod"


def test_existing_mod_dirs_lists_versioned_dirs_only(tmp_path: Path) -> None:
    base = tmp_path / "Library" / "Application Support" / "FreeCAD"
    (base / "v26-3" / "Mod").mkdir(parents=True)
    (base / "v1-0" / "Mod").mkdir(parents=True)
    (base / "v1-0x" / "Mod").mkdir(parents=True)
    (base / "notes" / "Mod").mkdir(parents=True)
    (base / "v0-21").mkdir()  # no Mod dir
    assert fd.existing_mod_dirs("darwin", tmp_path) == (
        base / "v1-0" / "Mod",
        base / "v26-3" / "Mod",
    )
