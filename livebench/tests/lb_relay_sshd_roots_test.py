"""SOLUSDEV-330 P12-03 review: the test sshd helper never signals a process it did not start.

Pure Python: `_stat`, `os.kill` and `Popen` are doubles. No process is started, no sshd, no
agent, and `SOLUS_LIVE_SSHD` is never set. The pids are far above any real pid in use here."""

from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path

import pytest
import relay_sshd
from relay_sshd import FixtureProcess, RelaySshd

PID_A, PID_B = 4_190_001, 4_190_002


class _World:
    """The doubles' view of /proc: pid -> (state, parent, start time), and every signal sent."""

    def __init__(self) -> None:
        self.procs: dict[int, tuple[str, int, int]] = {}
        self.sent: list[tuple[int, int]] = []
        self.refuse: set[int] = set()

    def stat(self, pid: int) -> tuple[str, int, int] | None:
        return self.procs.get(pid)

    def kill(self, pid: int, number: int) -> None:
        self.sent.append((pid, number))
        if pid in self.refuse:
            raise PermissionError(1, "not ours")
        self.procs.pop(pid, None)


class _FakePopen:
    """A Popen double: `pids` hands out the next pid; `returncode` set means already reaped."""

    pids: list[int] = []
    made: list[_FakePopen] = []

    def __init__(self, *_argv: object, **_kwargs: object) -> None:
        self.pid = _FakePopen.pids.pop(0)
        self.returncode: int | None = None
        _FakePopen.made.append(self)

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, _timeout: float | None = None) -> int:
        return self.returncode or 0


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> _World:
    made = _World()
    monkeypatch.setattr(relay_sshd, "_stat", made.stat)
    monkeypatch.setattr(os, "kill", made.kill)
    monkeypatch.setattr(subprocess, "Popen", _FakePopen)
    monkeypatch.setattr(relay_sshd, "_home_digest", dict)
    monkeypatch.setattr(relay_sshd, "_STOP_S", 0.2)
    return made


def _spawned(tmp_path: Path, world: _World, *pids: int) -> tuple[RelaySshd, list[_FakePopen]]:
    fixture = RelaySshd(tmp_path)
    tmp_path.mkdir(exist_ok=True)
    _FakePopen.pids, _FakePopen.made = list(pids), []
    for pid in pids:
        world.procs[pid] = ("S", 1, 100)
        fixture._spawn(f"{pid}.log", "/bin/true")
    return fixture, _FakePopen.made


def test_a_reaped_child_is_never_a_root_and_its_reused_pid_is_not_signalled(
    tmp_path: Path, world: _World
) -> None:
    fixture, (popen,) = _spawned(tmp_path, world, PID_A)
    popen.returncode = 0  # poll() reaped it during start
    world.procs[PID_A] = ("S", 1, 100)  # a stranger now holds the pid (even with the same start)

    assert fixture._roots() == []
    assert fixture.close() == []
    assert world.sent == []


def test_the_start_time_is_taken_at_spawn_so_a_new_holder_of_the_pid_is_not_ours(
    tmp_path: Path, world: _World
) -> None:
    fixture, _ = _spawned(tmp_path, world, PID_A)
    world.procs[PID_A] = ("S", 1, 200)  # same pid, another process

    assert not relay_sshd._fixture_running(FixtureProcess(PID_A, 100))
    assert fixture.close() == []
    assert world.sent == []


def test_a_live_child_recorded_at_spawn_is_ended_by_its_pid(tmp_path: Path, world: _World) -> None:
    fixture, _ = _spawned(tmp_path, world, PID_A, PID_B)

    assert fixture._roots() == [FixtureProcess(PID_A, 100), FixtureProcess(PID_B, 100)]
    assert fixture.close() == [PID_A, PID_B]
    assert sorted(world.sent) == [(PID_A, signal.SIGTERM), (PID_B, signal.SIGTERM)]


def test_a_refused_signal_does_not_stop_the_next_process_being_signalled(world: _World) -> None:
    world.procs = {PID_A: ("S", 1, 100), PID_B: ("S", 1, 100)}
    world.refuse = {PID_A}
    ours = [FixtureProcess(PID_A, 100), FixtureProcess(PID_B, 100)]

    relay_sshd._signal_fixture(ours, signal.SIGTERM)

    assert world.sent == [(PID_A, signal.SIGTERM), (PID_B, signal.SIGTERM)]
