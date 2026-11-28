"""SOLUSDEV-330 P12-02: the test relay build, the fake USB tree, the stand-in ssh and `RelayRig`.

The product `relay.py` runs unchanged, from a test pyz whose entry point only adds the scratch
device roots; the serial port is `servo_pty.ServoPty`'s slave. No sshd, no network, no real
device, and nothing is written under the real home directory.
"""

import base64
import hashlib
import io
import json
import os
import select
import subprocess
import time
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import relay_test_build as rtb  # by module: `rtb.test_agent` must not be collected as a test
from livebench.remote import build
from servo_bus_sim import SimServo, sim_status_reply
from servo_pty import ServoPty

NONCE = "0123456789abcdef0123456789abcdef"
PING = b"\xff\xff\x01\x02\x01\xfb"
_WAIT_S = 5.0


def members(pyz: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(pyz)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def placed(home: Path, agent: build.AgentBuild, name: str | None = None) -> Path:
    folder = home / ".solus" / "agent"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (name or f"{agent.sha256}.pyz")
    path.write_bytes(agent.pyz)
    return path


def argv(path: Path, nonce: str) -> list[str]:
    return ["/usr/bin/python3", "-I", "-S", "-B", str(path), nonce]


def scratch_env(home: Path) -> dict[str, str]:
    return {"HOME": str(home), "PATH": "/usr/bin:/bin", "LC_ALL": "C"}


class RelayChild:
    """The relay as a child of this test, spoken to over its stdio."""

    def __init__(self, path: Path, home: Path) -> None:
        self.proc = subprocess.Popen(
            argv(path, NONCE),
            env=scratch_env(home),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.buf = b""
        self.next_id = 0

    def line(self) -> str:
        assert self.proc.stdout is not None
        fd, end = self.proc.stdout.fileno(), time.monotonic() + _WAIT_S
        while b"\n" not in self.buf:
            left = end - time.monotonic()
            assert left > 0 and select.select([fd], [], [], left)[0], "the relay went quiet"
            chunk = os.read(fd, 65536)
            assert chunk, "the relay ended"
            self.buf += chunk
        line, _, self.buf = self.buf.partition(b"\n")
        return line.decode("ascii")

    def ask(self, op: str, **args: Any) -> dict[str, Any]:
        assert self.proc.stdin is not None
        self.next_id += 1
        request = {"id": self.next_id, "op": op, **args}
        self.proc.stdin.write(json.dumps(request).encode("ascii") + b"\n")
        self.proc.stdin.flush()
        reply: dict[str, Any] = json.loads(self.line())
        assert reply["id"] == self.next_id and reply["ok"] is True, reply
        return reply

    def end(self) -> int:
        """Close its input (the relay exits on EOF); kill it by its own pid if it does not."""
        try:
            assert self.proc.stdin is not None
            self.proc.stdin.close()
            return self.proc.wait(timeout=_WAIT_S)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait(timeout=_WAIT_S)
            if self.proc.stdout is not None:
                self.proc.stdout.close()


def wait_until(check: Callable[[], bool], timeout: float = _WAIT_S) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        select.select([], [], [], 0.01)
    return check()


def snapshot(path: Path) -> list[tuple[str, int, int, int]]:
    """What a stat says of `path` and everything under it (empty when it does not exist)."""
    if not path.exists():
        return []
    found = []
    for each in [path, *sorted(path.rglob("*"))]:
        st = each.lstat()
        found.append((str(each), st.st_ino, st.st_mtime_ns, st.st_size))
    return found


@pytest.fixture
def emulator() -> Iterator[ServoPty]:
    with ServoPty([SimServo(1)]) as bus:
        yield bus
    assert not bus.running


@pytest.fixture
def tree(tmp_path: Path, emulator: ServoPty) -> dict[str, Path]:
    return rtb.fake_usb_tree(tmp_path / "robot", emulator.slave_path)


@pytest.fixture
def agent(tree: dict[str, Path]) -> build.AgentBuild:
    return rtb.test_agent(tree["sys"], tree["dev"], tree["proc"])


@pytest.fixture
def home(tmp_path: Path) -> Path:
    folder = tmp_path / "robot-home"
    folder.mkdir()
    return folder


# --------------------------------------------------------------------------- the build


def test_the_test_pyz_holds_the_product_relay_bytes(agent: build.AgentBuild) -> None:
    product = build.build_agent()
    mine = members(agent.pyz)
    assert set(mine) == {"__main__.py", "relay.py"}
    assert mine["relay.py"] == members(product.pyz)["__main__.py"]
    assert agent.sha256 == hashlib.sha256(agent.pyz).hexdigest()
    assert agent.sha256 != product.sha256


def test_the_installer_input_is_the_product_installer_for_this_pyz(
    agent: build.AgentBuild,
) -> None:
    payload = base64.b64encode(agent.pyz).decode("ascii")
    tail = f"\n\nmain({payload!r}, {agent.sha256!r})\n".encode()
    product = build.build_agent().installer_stdin
    script = product[: product.rindex(b"\n\nmain(")]
    assert agent.installer_stdin == script + tail


def test_the_build_is_a_pure_function_of_its_roots(tree: dict[str, Path]) -> None:
    first = rtb.test_agent(tree["sys"], tree["dev"], tree["proc"])
    assert rtb.test_agent(tree["sys"], tree["dev"], tree["proc"]) == first
    assert rtb.test_agent(tree["sys"], tree["dev"], tree["sys"]).sha256 != first.sha256


def test_the_fake_tree_lists_only_ttyusb9(tree: dict[str, Path], emulator: ServoPty) -> None:
    assert os.listdir(tree["sys"] / "class" / "tty") == ["ttyUSB9"]
    assert os.listdir(tree["dev"]) == ["ttyUSB9"]
    assert os.readlink(tree["dev"] / "ttyUSB9") == emulator.slave_path
    assert os.listdir(tree["proc"]) == []


# --------------------------------------------------------------------------- the entry point


@pytest.mark.parametrize(
    ("nonce", "name", "code"),
    [
        ("not-a-nonce", None, 2),
        (NONCE.upper(), None, 2),
        (NONCE, "relay.pyz", 3),
        (NONCE, "0" * 64 + ".pyz", 3),
    ],
)
def test_the_entry_checks_nonce_and_file_name(
    agent: build.AgentBuild, home: Path, nonce: str, name: str | None, code: int
) -> None:
    path = placed(home, agent, name)
    done = subprocess.run(
        argv(path, nonce),
        env=scratch_env(home),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_WAIT_S,
        check=False,
    )
    assert done.returncode == code
    assert done.stdout == b""  # no hello before the checks pass


def test_hello_list_open_and_write_reach_the_emulator(
    agent: build.AgentBuild, home: Path, emulator: ServoPty
) -> None:
    child = RelayChild(placed(home, agent), home)
    try:
        proto, nonce, info = child.line().split(" ", 2)
        assert (proto, nonce, json.loads(info)["sha"]) == ("SOLUS-RELAY/1", NONCE, agent.sha256)
        ports = child.ask("list")["ports"]
        assert [port["name"] for port in ports] == ["ttyUSB9"]
        handle = child.ask("open", path=ports[0]["path"])["h"]
        child.ask("baud", h=handle, rate=1_000_000)
        assert child.ask("write", h=handle, data=base64.b64encode(PING).decode())["n"] == 6
        assert wait_until(lambda: emulator.frames("in") == [PING])
        answer = child.ask("read", h=handle, n=6, t=2.0)["data"]
        assert base64.b64decode(answer) == sim_status_reply(1)
    finally:
        assert child.end() == 0


# --------------------------------------------------------------------------- the stand-in, the rig


def test_the_standin_runs_only_the_two_python_forms(tmp_path: Path, home: Path) -> None:
    ssh = rtb.standin_ssh(tmp_path / "bin", home)
    for words in (["/bin/sh", "-s"], ["/usr/bin/python3", "-c", "pass"]):
        done = subprocess.run(
            [str(ssh), "-T", "--", "127.0.0.1", *words],
            env=scratch_env(tmp_path),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_WAIT_S,
            check=False,
        )
        assert done.returncode == rtb.STANDIN_REFUSED and done.stdout == b""


def test_the_rig_installs_into_the_scratch_home_and_its_host_pings_and_lists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Path.home() / ".solus"
    before = snapshot(real)
    with rtb.RelayRig(tmp_path, monkeypatch) as rig:
        sha = rig.build.sha256
        assert rig.installed["sha256"] == sha
        assert (rig.robot_home / ".solus" / "agent" / f"{sha}.pyz").read_bytes() == rig.build.pyz
        assert isinstance(rig.host.clock()["offset_ms"], float)
        assert [d.identity.device for d in rig.host.list_devices()] == [rig.tty]
    assert not rig.pty.running
    assert snapshot(real) == before
