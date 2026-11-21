"""SOLUSDEV-326 P6-T4: the reproducible relay build and the stdlib installer."""

import hashlib
import os
import stat
import subprocess
import sys
import zipfile
from importlib import resources
from io import BytesIO
from pathlib import Path

import pytest
from livebench.remote import build

OLD_NAME = f"{'0' * 64}.pyz"


def relay_source() -> bytes:
    return resources.files("livebench.remote.relay").joinpath("relay.py").read_bytes()


# --------------------------------------------------------------------------- the build


def test_build_is_one_main_member_holding_relay_py() -> None:
    built = build.build_agent()
    with zipfile.ZipFile(BytesIO(built.pyz)) as zf:
        assert zf.namelist() == ["__main__.py"]
        assert zf.read("__main__.py") == relay_source()
    assert not relay_source().startswith(b"#!")
    assert built.sha256 == hashlib.sha256(built.pyz).hexdigest()


def test_build_member_metadata_is_fixed() -> None:
    with zipfile.ZipFile(BytesIO(build.build_agent().pyz)) as zf:
        info = zf.infolist()[0]
    assert info.date_time == (1980, 1, 1, 0, 0, 0)
    assert info.compress_type == zipfile.ZIP_STORED
    assert info.external_attr == 0o100644 << 16
    assert info.create_system == 3


def test_two_builds_are_byte_identical_whatever_the_mtime_or_umask() -> None:
    first = build.build_agent()
    src = Path(str(resources.files("livebench.remote.relay").joinpath("relay.py")))
    old = os.stat(src)
    old_umask = os.umask(0o077)
    try:
        os.utime(src, (1_000_000_000, 1_000_000_000))
        second = build.build_agent()
    finally:
        os.umask(old_umask)
        os.utime(src, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert first.pyz == second.pyz and first.sha256 == second.sha256


def test_installer_stdin_is_the_constant_script_plus_one_last_line_with_payload_and_sha() -> None:
    built = build.build_agent()
    script = resources.files("livebench.remote.relay").joinpath("install.py").read_bytes()
    assert built.installer_stdin.startswith(script)
    tail = built.installer_stdin[len(script) :].decode()
    assert tail.count("\n") <= 2 and built.sha256 in tail
    assert built.installer_stdin.endswith(b"\n")


# --------------------------------------------------------------------------- the installer


def run_installer(home: Path, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-I", "-S", "-"],
        input=stdin if stdin is not None else build.build_agent().installer_stdin,
        capture_output=True,
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        check=False,
        timeout=60,
    )


@pytest.fixture
def home(tmp_path: Path) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    return h


def mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


def test_installer_writes_the_content_addressed_pyz_with_tight_modes(home: Path) -> None:
    built = build.build_agent()
    done = run_installer(home)
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")
    agent = home / ".solus/agent"
    pyz = agent / f"{built.sha256}.pyz"
    assert pyz.read_bytes() == built.pyz
    assert (mode(home / ".solus"), mode(agent), mode(pyz)) == (0o700, 0o700, 0o600)
    assert [p.name for p in agent.iterdir()] == [pyz.name]


def test_installer_is_idempotent_and_skips_a_correct_file(home: Path) -> None:
    run_installer(home)
    pyz = next((home / ".solus/agent").iterdir())
    before = pyz.stat()
    assert run_installer(home).returncode == 0
    assert (pyz.stat().st_ino, pyz.stat().st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_installer_tightens_loose_directories_but_never_loosens(home: Path) -> None:
    (home / ".solus/agent").mkdir(parents=True)
    (home / ".solus").chmod(0o755)
    (home / ".solus/agent").chmod(0o755)
    assert run_installer(home).returncode == 0
    assert (mode(home / ".solus"), mode(home / ".solus/agent")) == (0o700, 0o700)
    (home / ".solus").chmod(0o500)
    try:
        assert run_installer(home).returncode == 0
        assert mode(home / ".solus") == 0o500
    finally:
        (home / ".solus").chmod(0o700)


@pytest.mark.parametrize("link_at", [".solus", ".solus/agent"])
def test_installer_refuses_a_symlinked_directory(home: Path, tmp_path: Path, link_at: str) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    if link_at == ".solus/agent":
        (home / ".solus").mkdir(mode=0o700)
    (home / link_at).symlink_to(elsewhere)
    done = run_installer(home)
    assert done.returncode == 10 and done.stdout == b""
    assert str(elsewhere).encode() not in done.stderr
    assert list(elsewhere.iterdir()) == []


def test_a_wrong_sha_leaves_nothing_behind(home: Path) -> None:
    built = build.build_agent()
    bad = built.installer_stdin.replace(built.sha256.encode(), b"f" * 64)
    done = run_installer(home, bad)
    assert done.returncode == 11 and done.stdout == b""
    assert list(home.iterdir()) == []


def test_the_old_pyz_is_removed_and_foreign_files_are_kept(home: Path) -> None:
    agent = home / ".solus/agent"
    agent.mkdir(parents=True)
    (agent / OLD_NAME).write_bytes(b"old")
    (agent / "notes.txt").write_text("mine")
    built = build.build_agent()
    assert run_installer(home).returncode == 0
    assert sorted(p.name for p in agent.iterdir()) == sorted([f"{built.sha256}.pyz", "notes.txt"])


def test_a_corrupt_pyz_of_the_right_name_is_replaced(home: Path) -> None:
    built = build.build_agent()
    agent = home / ".solus/agent"
    agent.mkdir(parents=True)
    (agent / f"{built.sha256}.pyz").write_bytes(b"corrupt")
    assert run_installer(home).returncode == 0
    assert (agent / f"{built.sha256}.pyz").read_bytes() == built.pyz


def agent_file(home: Path) -> Path:
    return home / ".solus/agent" / f"{build.build_agent().sha256}.pyz"


def test_a_fifo_a_loose_file_and_a_linked_file_at_the_target_are_replaced(home: Path) -> None:
    built = build.build_agent()
    agent = home / ".solus/agent"
    agent.mkdir(parents=True)
    target = agent_file(home)
    os.mkfifo(target)
    assert run_installer(home).returncode == 0
    assert (target.read_bytes(), mode(target)) == (built.pyz, 0o600)
    target.chmod(0o644)
    assert run_installer(home).returncode == 0 and mode(target) == 0o600
    os.link(target, agent / "alias")
    assert run_installer(home).returncode == 0
    assert target.stat().st_nlink == 1 and target.read_bytes() == built.pyz


def test_the_old_pyz_is_removed_even_when_the_target_is_already_right(home: Path) -> None:
    run_installer(home)
    old = home / ".solus/agent" / OLD_NAME
    old.write_bytes(b"old")
    assert run_installer(home).returncode == 0
    assert not old.exists()


def test_a_home_anyone_can_write_is_refused(home: Path) -> None:
    home.chmod(0o757)
    done = run_installer(home)
    assert done.returncode == 10 and done.stdout == b""
    assert list(home.iterdir()) == []


def test_the_installer_refuses_to_run_as_root(home: Path) -> None:
    patched = (
        "import os, sys\nos.geteuid = lambda: 0\nexec(compile(sys.stdin.read(), 'i', 'exec'))\n"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-c", patched],
        input=build.build_agent().installer_stdin,
        capture_output=True,
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        check=False,
        timeout=60,
    )
    assert (done.returncode, done.stdout) == (10, b"")
    assert list(home.iterdir()) == []
