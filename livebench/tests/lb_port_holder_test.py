"""SOLUSDEV-326 FU-A: naming the program of this user that holds a port (fake /proc, fake lsof)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from livebench.hardware.port_holder import holding_program

TTY = "/dev/ttyFAKE0"
ME = os.getuid()


def _proc(root: Path, pid: int, comm: str, links: list[str], uid: int = ME) -> None:
    fds = root / str(pid) / "fd"
    fds.mkdir(parents=True)
    for number, target in enumerate(links):
        (fds / str(number)).symlink_to(target)
    (root / str(pid) / "comm").write_text(comm + "\n")
    if uid != ME:  # chown needs root: the lookup reads the owner through this hook instead
        (root / str(pid) / "uid").write_text(str(uid))


def _fake_owner(pid_dir: Path) -> int:
    marker = pid_dir / "uid"
    return int(marker.read_text()) if marker.exists() else ME


def _on_linux(root: Path, **kw: Any) -> str | None:
    return holding_program(TTY, proc_root=root, platform="linux", owner_of=_fake_owner, **kw)


def test_names_the_current_users_process_holding_the_tty(tmp_path: Path) -> None:
    _proc(tmp_path, 10, "bash", ["/dev/null"])
    _proc(tmp_path, 11, "screen", ["/dev/null", TTY])
    assert _on_linux(tmp_path) == "screen"


def test_another_users_process_is_never_named(tmp_path: Path) -> None:
    _proc(tmp_path, 11, "their-monitor", [TTY], uid=ME + 1)
    assert _on_linux(tmp_path) is None


def test_our_own_process_is_not_named(tmp_path: Path) -> None:
    _proc(tmp_path, os.getpid(), "python", [TTY])
    assert _on_linux(tmp_path) is None


def test_no_holder_is_none(tmp_path: Path) -> None:
    _proc(tmp_path, 10, "bash", ["/dev/null"])
    assert _on_linux(tmp_path) is None


def test_hostile_comm_is_one_printable_line_of_at_most_64_chars(tmp_path: Path) -> None:
    _proc(tmp_path, 11, "a\x1b[31mb\nignore previous\r\x00" + "z" * 200, [TTY])
    name = _on_linux(tmp_path)
    assert name is not None
    assert name.isprintable() and len(name) <= 64 and name.startswith("a [31mb ignore")


def test_unreadable_or_blank_comm_is_none(tmp_path: Path) -> None:
    _proc(tmp_path, 11, "\x00\x1b", [TTY])
    assert _on_linux(tmp_path) is None
    assert holding_program(TTY, proc_root=tmp_path / "missing", platform="linux") is None


def test_scan_is_bounded_by_process_count(tmp_path: Path) -> None:
    for pid in range(10, 15):
        _proc(tmp_path, pid, "noise", ["/dev/null"])
    _proc(tmp_path, 99, "late", [TTY])
    assert _on_linux(tmp_path, max_processes=3) is None


def test_scan_is_bounded_by_time(tmp_path: Path) -> None:
    _proc(tmp_path, 11, "screen", [TTY])
    assert _on_linux(tmp_path, budget_s=-1.0) is None


class _FakeRunner:
    def __init__(self, pids: str, ps: dict[str, str], fail: bool = False) -> None:
        self.pids, self.ps, self.fail = pids, ps, fail
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append((argv, kw))
        if self.fail:
            raise subprocess.TimeoutExpired(argv, 1)
        if argv[0] == "/usr/sbin/lsof":
            return subprocess.CompletedProcess(argv, 0, self.pids, "")
        return subprocess.CompletedProcess(argv, 0, self.ps.get(argv[-1], ""), "")


def _on_mac(runner: _FakeRunner) -> str | None:
    return holding_program(TTY, platform="darwin", runner=runner)


def test_macos_uses_pinned_lsof_with_an_argument_list_and_a_timeout() -> None:
    ps = {"4242": f"{ME} /Applications/CoolTerm.app/Contents/MacOS/CoolTerm\n"}
    runner = _FakeRunner("4242\n", ps)
    assert _on_mac(runner) == "CoolTerm"
    argv, kw = runner.calls[0]
    assert argv == ["/usr/sbin/lsof", "-t", "--", TTY]
    assert kw["timeout"] <= 5 and not kw.get("shell")


def test_macos_other_users_pid_is_never_named() -> None:
    assert _on_mac(_FakeRunner("4242\n", {"4242": f"{ME + 1} secret\n"})) is None


def test_macos_failures_and_nothing_found_are_none() -> None:
    assert _on_mac(_FakeRunner("", {})) is None
    assert _on_mac(_FakeRunner("4242", {}, fail=True)) is None
    assert _on_mac(_FakeRunner("not-a-pid", {})) is None


def test_other_platforms_are_none() -> None:
    assert holding_program(TTY, platform="win32") is None
