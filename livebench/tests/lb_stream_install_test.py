"""P10-07: the streamer's installer (spec 1.5; docs/contracts/local-state.md, "On a robot
computer: Live Bench's streamer").

The installer runs as `/usr/bin/python3 -I -S -` on the robot computer, here as this test's own
Python against a scratch HOME. It writes only `~/.solus/stream/<sha256>.pyz` (directories 0700,
the file 0600), refuses root, a symlinked, foreign or group-writable `~/.solus` or `stream/` and
a payload whose digest differs, removes only older `stream/<64 hex>.pyz`, and never lists, opens
or removes anything in `agent/`.
"""

from __future__ import annotations

import base64
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from lb_stream_law_test import _law_violations
from livebench.stream import build
from livebench.stream.robot import install

import livebench

INSTALL_PY = Path(livebench.__file__).resolve().parent / "stream" / "robot" / "install.py"
OLD_NAME = f"{'0' * 64}.pyz"
AGENT_NAME = f"{'a' * 64}.pyz"


def _it_run(home: Path, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-I", "-S", "-"],
        input=stdin if stdin is not None else build.build_streamer().installer_stdin,
        capture_output=True,
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        check=False,
        timeout=60,
    )


def _it_tree(home: Path, *parts: str) -> Path:
    """`home/.solus/<parts>`, every level 0700 whatever this process's umask is."""
    path = home / ".solus"
    for part in ("", *parts):
        path = path / part if part else path
        path.mkdir(exist_ok=True)
        path.chmod(0o700)
    return path


def _it_mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    made = tmp_path / "home"
    made.mkdir(mode=0o700)
    return made


def test_the_installer_keeps_its_row_of_the_streamer_law() -> None:
    assert _law_violations("install.py", INSTALL_PY.read_text(encoding="utf-8")) == []


def test_it_writes_the_content_addressed_streamer_with_tight_modes(home: Path) -> None:
    built = build.build_streamer()
    done = _it_run(home)
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")
    stream = home / ".solus" / "stream"
    pyz = stream / f"{built.sha256}.pyz"
    assert pyz.read_bytes() == built.pyz
    assert (_it_mode(home / ".solus"), _it_mode(stream), _it_mode(pyz)) == (0o700, 0o700, 0o600)
    assert [p.name for p in stream.iterdir()] == [pyz.name]
    assert [p.name for p in (home / ".solus").iterdir()] == ["stream"]


def test_a_second_install_keeps_the_right_file(home: Path) -> None:
    assert _it_run(home).returncode == 0
    pyz = next((home / ".solus" / "stream").iterdir())
    before = pyz.stat()
    assert _it_run(home).returncode == 0
    assert (pyz.stat().st_ino, pyz.stat().st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_it_refuses_root_and_writes_nothing(home: Path) -> None:
    patched = (
        "import os, sys\nos.geteuid = lambda: 0\nexec(compile(sys.stdin.read(), 'i', 'exec'))\n"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-c", patched],
        input=build.build_streamer().installer_stdin,
        capture_output=True,
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        check=False,
        timeout=60,
    )
    assert done.returncode == install.EXIT_DIR and done.stdout == b""
    assert list(home.iterdir()) == []


@pytest.mark.parametrize("link_at", [".solus", ".solus/stream"])
def test_it_refuses_a_symlinked_directory(home: Path, tmp_path: Path, link_at: str) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    if link_at == ".solus/stream":
        (home / ".solus").mkdir(mode=0o700)
    (home / link_at).symlink_to(elsewhere)
    done = _it_run(home)
    assert done.returncode == install.EXIT_DIR and done.stdout == b""
    assert str(elsewhere).encode() not in done.stderr
    assert list(elsewhere.iterdir()) == []


@pytest.mark.parametrize("loose", [".solus", ".solus/stream"])
def test_it_refuses_a_group_writable_directory(home: Path, loose: str) -> None:
    _it_tree(home, "stream")
    (home / loose).chmod(0o770)
    done = _it_run(home)
    assert done.returncode == install.EXIT_DIR
    assert list((home / ".solus" / "stream").iterdir()) == []
    assert _it_mode(home / loose) == 0o770  # refused, not silently loosened or tightened


def test_it_refuses_a_home_anyone_can_write(home: Path) -> None:
    home.chmod(0o757)
    try:
        done = _it_run(home)
        assert done.returncode == install.EXIT_DIR
        assert list(home.iterdir()) == []
    finally:
        home.chmod(0o700)


@pytest.mark.parametrize("foreign", ["home", ".solus", ".solus/stream"])
def test_it_refuses_a_directory_another_user_owns(
    home: Path, monkeypatch: pytest.MonkeyPatch, foreign: str
) -> None:
    _it_tree(home, "stream")
    target = home if foreign == "home" else home / foreign
    owner = target.stat().st_ino
    real_fstat = os.fstat

    def fstat(fd: int) -> os.stat_result:
        found = real_fstat(fd)
        if found.st_ino != owner:
            return found
        fields = list(found)
        fields[stat.ST_UID] = os.getuid() + 1  # as if another user owned it
        return os.stat_result(fields)

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(os, "fstat", fstat)  # the installer's own `os`
    built = build.build_streamer()
    payload = base64.b64encode(built.pyz).decode("ascii")
    with pytest.raises(SystemExit) as ended:
        install.install_main(payload, built.sha256)
    assert ended.value.code == install.EXIT_DIR
    assert list((home / ".solus" / "stream").iterdir()) == []


def test_a_payload_whose_digest_differs_writes_nothing(home: Path) -> None:
    built = build.build_streamer()
    bad = built.installer_stdin.replace(built.sha256.encode(), b"f" * 64)
    done = _it_run(home, bad)
    assert done.returncode == install.EXIT_SHA and done.stdout == b""
    assert list(home.iterdir()) == []


def test_only_older_streamers_are_removed(home: Path) -> None:
    stream = _it_tree(home, "stream")
    (stream / "run" / "ab12").mkdir(parents=True, mode=0o700)
    (stream / OLD_NAME).write_bytes(b"old")
    (stream / "notes.txt").write_text("mine")
    (stream / f"{'b' * 63}.pyz").write_bytes(b"not a digest name")
    built = build.build_streamer()
    assert _it_run(home).returncode == 0
    kept = sorted(p.name for p in stream.iterdir())
    assert kept == sorted([f"{built.sha256}.pyz", "notes.txt", f"{'b' * 63}.pyz", "run"])
    assert (stream / "run" / "ab12").is_dir()


def test_a_corrupt_file_of_the_right_name_is_replaced(home: Path) -> None:
    built = build.build_streamer()
    stream = _it_tree(home, "stream")
    (stream / f"{built.sha256}.pyz").write_bytes(b"corrupt")
    assert _it_run(home).returncode == 0
    assert (stream / f"{built.sha256}.pyz").read_bytes() == built.pyz


def test_the_relay_agents_folder_is_never_listed_opened_or_touched(home: Path) -> None:
    agent = _it_tree(home, "agent")
    planted = agent / AGENT_NAME
    planted.write_bytes(b"the relay agent")
    before = planted.stat()
    agent.chmod(0o000)  # a listing or an open inside it would fail the install
    try:
        done = _it_run(home)
    finally:
        agent.chmod(0o700)
    assert done.returncode == 0
    assert [p.name for p in agent.iterdir()] == [AGENT_NAME]
    after = planted.stat()
    assert (after.st_ino, after.st_mtime_ns, planted.read_bytes()) == (
        before.st_ino,
        before.st_mtime_ns,
        b"the relay agent",
    )
