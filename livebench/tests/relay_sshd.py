"""SOLUSDEV-330 P12-03 (test helper, opt-in): a private sshd on 127.0.0.1 as the current user, a
free port, throwaway keys, a private ssh-agent and scratch laptop and robot homes under tmp_path.
Argv only; every process it started (and theirs) is ended by its own pid. It snapshots the real
`~/.ssh` and `~/.solus` first, so a test can assert they are byte-for-byte unchanged."""

from __future__ import annotations

import hashlib
import os
import pwd
import re
import signal
import socket
import stat
import string
import subprocess
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from livebench.deploy.host_keys import pin_host
from solus_contracts.ssh_known_hosts import HostKeyPin, fingerprint

SSHD: Final = Path("/usr/sbin/sshd")
_KEYGEN, _AGENT, _ADD = "/usr/bin/ssh-keygen", "/usr/bin/ssh-agent", "/usr/bin/ssh-add"
TEMPLATE: Final = Path(__file__).parent / "fixtures" / "relay_sshd" / "sshd_config.template"
_TEMPLATE_PATHS: Final = {"host_key", "pid_file", "authorized_keys", "robot_home"}
_PLAIN_PATH: Final = re.compile(r"/[A-Za-z0-9/._-]+\Z")  # sshd expands % and splits on space
_LOGIN: Final = re.compile(r"[a-z_][a-z0-9_.-]{0,31}\Z")
_SOCK_MAX: Final = 100  # sun_path holds 108 bytes
_START_S, _STOP_S, _POLL_S = 10.0, 5.0, 0.02
_READY: Final = b"Server listening on 127.0.0.1"
_HOME_DIRS: Final = (".ssh", ".solus")
Digest = dict[str, tuple[int, str]]


def _plain_path(path: Path) -> str:
    if not _PLAIN_PATH.fullmatch(str(path)):
        raise ValueError("a config path is absolute and plain")
    return str(path)


def render_sshd_config(*, port: int, user: str, **paths: Path) -> str:
    """The template with every value checked: nothing can add a line or a word to it."""
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("a port is 1 to 65535")
    if not _LOGIN.fullmatch(user) or set(paths) != _TEMPLATE_PATHS:
        raise ValueError("a login name is plain; the paths are the template's")
    plain = {name: _plain_path(path) for name, path in paths.items()}
    return string.Template(TEMPLATE.read_text()).substitute(port=port, user=user, **plain)


def _digest_entry(path: Path) -> tuple[int, str]:
    mode = path.lstat().st_mode
    if stat.S_ISLNK(mode):
        return mode, os.readlink(path)
    if stat.S_ISREG(mode):
        return mode, hashlib.sha256(path.read_bytes()).hexdigest()
    return mode, ""


def tree_digest(root: Path) -> Digest:
    """Every entry under `root`: its mode and a content digest (only digests are kept)."""
    if not os.path.lexists(root):
        return {}
    found = {".": _digest_entry(root)}
    for folder, dirs, files in os.walk(root, followlinks=False):
        for path in (Path(folder) / name for name in [*dirs, *files]):
            found[str(path.relative_to(root))] = _digest_entry(path)
    return found


def _home_digest() -> dict[str, Digest]:
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)  # the account's own, whatever $HOME says
    return {name: tree_digest(home / name) for name in _HOME_DIRS}


@dataclass(frozen=True)
class FixtureProcess:  # a pid with its start time: a reused pid is never taken for ours
    pid: int
    start: int


def _stat(pid: int) -> tuple[str, int, int] | None:
    """(state, parent pid, start time) from /proc, or None when the pid is gone."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    fields = text[text.rindex(")") + 2 :].split()
    return fields[0], int(fields[1]), int(fields[19])


def _fixture_running(process: FixtureProcess) -> bool:
    found = _stat(process.pid)
    return found is not None and found[0] != "Z" and found[2] == process.start


def _with_descendants(roots: Iterable[FixtureProcess]) -> set[FixtureProcess]:
    by_parent: dict[int, list[FixtureProcess]] = {}
    for entry in Path("/proc").iterdir():
        found = _stat(int(entry.name)) if entry.name.isdigit() else None
        if found is not None:
            by_parent.setdefault(found[1], []).append(FixtureProcess(int(entry.name), found[2]))
    found_all = {process for process in roots if _fixture_running(process)}
    queue = list(found_all)
    while queue:
        children = set(by_parent.get(queue.pop().pid, [])) - found_all
        found_all |= children
        queue.extend(children)
    return found_all


def _signal_fixture(processes: Iterable[FixtureProcess], number: int) -> None:
    for process in processes:
        if _fixture_running(process):
            try:
                os.kill(process.pid, number)
            except OSError:  # gone, or not ours: the next one is still ended
                pass


def _sshd_wait(done: Callable[[], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not done():
        if time.monotonic() > deadline:
            return False
        time.sleep(_POLL_S)
    return True


class RelaySshd:
    """One private sshd, its ssh-agent and the scratch homes, under `root`."""

    def __init__(self, root: Path) -> None:
        self.root, self._sshd_dir, self._keys = root, root / "sshd", root / "keys"
        self.laptop_home, self.robot_home = root / "laptop_home", root / "robot_home"
        self.auth_sock = root / "agent.sock"
        self.user = pwd.getpwuid(os.getuid()).pw_name
        self.port, self.key_type, self.host_key, self.fingerprint = 0, "", "", ""
        self._popens: list[subprocess.Popen[bytes]] = []
        self._started: list[tuple[subprocess.Popen[bytes], FixtureProcess]] = []  # taken at spawn
        self._ended: set[FixtureProcess] | None = None
        self._home_before = _home_digest()

    @classmethod
    def start(cls, tmp_path: Path) -> RelaySshd:
        made = cls(tmp_path / "relay_sshd")
        try:
            made._prepare()
            made._start_agent()
            made._start_sshd()
        except BaseException:
            made.close()
            raise
        return made

    def _env(self, **extra: str) -> dict[str, str]:
        return {"HOME": str(self.laptop_home), "PATH": "/usr/bin:/bin", "LC_ALL": "C", **extra}

    def _run(self, *argv: str, **env: str) -> None:
        subprocess.run(  # noqa: S603 - pinned binaries, scratch paths
            argv, env=self._env(**env), stdin=subprocess.DEVNULL, capture_output=True,
            timeout=30, check=True,
        )  # fmt: skip

    def _prepare(self) -> None:
        if len(str(self.auth_sock)) > _SOCK_MAX:
            raise RuntimeError("tmp_path is too deep for an agent socket")
        for folder in (self.laptop_home, self.robot_home, self._keys, self._sshd_dir):
            folder.mkdir(mode=0o700, parents=True)
        host_key, login_key = self._sshd_dir / "host_ed25519", self._keys / "login_ed25519"
        for key, comment in ((host_key, "solus-test-host"), (login_key, "solus-test-login")):
            self._run(_KEYGEN, "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(key))
        self.key_type, self.host_key = Path(f"{host_key}.pub").read_text().split()[:2]
        self.fingerprint = fingerprint(self.host_key)
        authorized = self._sshd_dir / "authorized_keys"
        authorized.write_text(Path(f"{login_key}.pub").read_text())
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        config = render_sshd_config(
            port=self.port, user=self.user, host_key=host_key, authorized_keys=authorized,
            pid_file=self._sshd_dir / "sshd.pid", robot_home=self.robot_home,
        )  # fmt: skip
        (self._sshd_dir / "sshd_config").write_text(config)

    def _spawn(self, log_name: str, *argv: str) -> subprocess.Popen[bytes]:
        with (self.root / log_name).open("wb") as out:
            process = subprocess.Popen(  # noqa: S603 - pinned binaries, scratch paths
                argv, env=self._env(), stdin=subprocess.DEVNULL, stdout=out, stderr=out
            )
        self._popens.append(process)
        if found := _stat(process.pid):  # before anything can poll (and reap) it
            self._started.append((process, FixtureProcess(process.pid, found[2])))
        return process

    def _start_agent(self) -> None:
        agent = self._spawn("agent.log", _AGENT, "-D", "-a", str(self.auth_sock))
        if not _sshd_wait(lambda: self.auth_sock.exists() or agent.poll() is not None, _START_S):
            raise RuntimeError("the test ssh-agent did not start")
        login_key = str(self._keys / "login_ed25519")
        self._run(_ADD, "-q", login_key, SSH_AUTH_SOCK=str(self.auth_sock))

    def _start_sshd(self) -> None:
        sshd = self._spawn("sshd.log", str(SSHD), "-D", "-e", "-f", f"{self._sshd_dir}/sshd_config")
        said = self.root / "sshd.log"
        if not _sshd_wait(lambda: sshd.poll() is not None or _READY in said.read_bytes(), _START_S):
            raise RuntimeError("the test sshd did not start in time")
        if sshd.poll() is not None:
            tail = said.read_bytes()[-600:].decode(errors="replace")
            raise RuntimeError(f"the test sshd exited: {tail}")

    # ---- what a test uses

    def pin(self, brain_id: str) -> None:
        """Pin the throwaway host key under `brain_id` in the scratch laptop HOME only."""
        pin_host(self.laptop_home, HostKeyPin(brain_id, self.key_type, self.host_key))

    def _roots(self) -> list[FixtureProcess]:
        """Each child as recorded at spawn; a reaped one's pid may be anyone's now, so never."""
        return [ours for popen, ours in self._started if popen.poll() is None]

    def alive(self) -> list[int]:
        """The pids of this fixture's processes still running (after close: of those it ended)."""
        watched = self._ended if self._ended is not None else _with_descendants(self._roots())
        return sorted(process.pid for process in watched if _fixture_running(process))

    def real_home_unchanged(self) -> bool:
        return _home_digest() == self._home_before

    def close(self) -> list[int]:
        """End every process this fixture started, and theirs, by pid; returns the pids ended."""
        if self._ended is None:
            self._ended = _with_descendants(self._roots())
            for number in (signal.SIGTERM, signal.SIGKILL):
                _signal_fixture(self._ended, number)
                if _sshd_wait(lambda: not self.alive(), _STOP_S):
                    break
            for process in self._popens:
                process.wait(_STOP_S)
        return sorted(process.pid for process in self._ended)
