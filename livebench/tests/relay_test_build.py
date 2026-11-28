"""SOLUSDEV-330 P12-02 (test helper): the test relay build, the fake USB tree, the stand-in ssh.

Without root a pty cannot appear in /sys/class/tty with a USB parent, and the relay lists nothing
else. So `test_agent` packs the SAME `relay.py` bytes as the product build plus a `__main__` that
repeats `main()`'s root, nonce, digest and file-name checks and then starts `Relay` on scratch
device roots (idle stays 60 s). It differs from the product build only in that entry point and
those roots. `use_test_build` points `livebench.remote.host.build_agent` at it in the test only
(no product seam). `standin_ssh` runs the relay's two python forms on this machine with a
scratch HOME, nothing else. `RelayRig` ties the emulator, the tree, the install of the test pyz
through `RemoteHost.install_agent` and a `RemoteHost` on the stand-in, and ends all of it.

Import this module by name (`import relay_test_build as rtb`): `test_agent` imported into a test
module would be collected as a test.
"""

from __future__ import annotations

import base64
import hashlib
import importlib
import struct
import zipfile
from importlib import resources
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from livebench.deploy.host_keys import pin_host
from livebench.deploy.ssh import HostTarget, SshRunner
from livebench.remote.build import AgentBuild
from livebench.remote.host import RemoteHost
from servo_bus_sim import SimServo
from servo_pty import ServoPty
from solus_contracts.ssh_known_hosts import HostKeyPin, fingerprint

_PACKAGE = "livebench.remote.relay"
_PORT = "ttyUSB9"
STANDIN_REFUSED = 127
RIG_BRAIN = "5d0c3a1e-7b2f-4c4e-9a61-2f8e0b7d1c90"
_RIG_USER = "robot"
_USB_FACTS = {
    "idVendor": "1a86",
    "idProduct": "7523",
    "serial": "EMU0P1202",
    "manufacturer": "Emulated",
    "product": "Servo bus emulator",
}

_ENTRY = """\
# The TEST entry point (livebench/tests/relay_test_build.py): main()'s checks, scratch roots.
import os
import re
import sys

import relay

ROOTS = {{"sys_root": {sys_root!r}, "dev_root": {dev_root!r}, "proc_root": {proc_root!r}}}


def main(argv):
    if os.geteuid() == 0:
        return relay.EXIT_ROOT
    if len(argv) != 2 or not re.fullmatch(r"[0-9a-f]{{32}}", argv[1]):
        return relay.EXIT_NONCE
    sha = relay.own_sha(argv[0])
    if sha is None or os.path.basename(argv[0]) != sha + ".pyz":
        return relay.EXIT_HASH
    return relay.Relay(0, relay.detach_stdout(), **ROOTS).serve(argv[1], sha)


sys.exit(main(sys.argv))
"""

_STANDIN = """\
#!/usr/bin/python3 -I
# The stand-in ssh (livebench/tests/relay_test_build.py): the relay's two python forms, run here.
import os
import sys

HOME = {home!r}
PYTHON = ["/usr/bin/python3", "-I", "-S"]
argv = sys.argv[1:]
words = argv[argv.index("--") + 2 :] if "--" in argv else []
env = {{"HOME": HOME, "PATH": "/usr/bin:/bin", "LC_ALL": "C"}}
if words == PYTHON + ["-"]:
    os.execve(PYTHON[0], words, env)
if len(words) == 6 and words[:4] == PYTHON + ["-B"] and words[4].startswith("~/"):
    os.execve(PYTHON[0], words[:4] + [HOME + words[4][1:], words[5]], env)
sys.stderr.write("stand-in ssh: not a relay form\\n")
sys.exit({refused})
"""


def _relay_source(name: str) -> bytes:
    return resources.files(_PACKAGE).joinpath(name).read_bytes()


def _zip(members: dict[str, bytes]) -> bytes:
    """The product build's member rules (fixed date, stored, 0644), so the bytes are pure."""
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, data in members.items():
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_STORED
            info.external_attr = 0o100644 << 16
            info.create_system = 3
            archive.writestr(info, data)
    return out.getvalue()


def test_agent(sys_root: Path, dev_root: Path, proc_root: Path) -> AgentBuild:
    """The test pyz: the product `relay.py` unchanged, an entry point on these device roots."""
    roots = {"sys_root": str(sys_root), "dev_root": str(dev_root), "proc_root": str(proc_root)}
    entry = _ENTRY.format(**roots).encode("utf-8")
    pyz = _zip({"__main__.py": entry, "relay.py": _relay_source("relay.py")})
    sha = hashlib.sha256(pyz).hexdigest()
    payload = base64.b64encode(pyz).decode("ascii")
    script = _relay_source("install.py").decode("utf-8")
    stdin = f"{script.rstrip()}\n\nmain({payload!r}, {sha!r})\n"
    return AgentBuild(pyz=pyz, sha256=sha, installer_stdin=stdin.encode("utf-8"))


def fake_usb_tree(tmp: Path, slave_path: str) -> dict[str, Path]:
    """`sys/class/tty/ttyUSB9` with a USB parent and `dev/ttyUSB9` -> the pty slave; an empty
    `proc` (no other process seems to hold the port). Lists nothing else."""
    sys_root, dev, proc = tmp / "sys", tmp / "dev", tmp / "proc"
    usbdev = sys_root / "devices" / "pci0" / "usb1" / "1-1"
    iface = usbdev / "1-1:1.0"
    (iface / _PORT).mkdir(parents=True)
    (usbdev / "power").mkdir()
    (usbdev / "power" / "connected_duration").write_text("60000\n")
    for key, value in _USB_FACTS.items():
        (usbdev / key).write_text(value + "\n")
    tty = sys_root / "class" / "tty" / _PORT
    tty.mkdir(parents=True)
    (tty / "device").symlink_to(iface / _PORT)
    dev.mkdir(parents=True)
    (dev / _PORT).symlink_to(slave_path)
    proc.mkdir()
    return {"sys": sys_root, "dev": dev, "proc": proc, "usbdev": usbdev}


def use_test_build(monkeypatch: pytest.MonkeyPatch, build: AgentBuild) -> None:
    """`RemoteHost` installs and expects `build` (this test only)."""
    # the package attribute `livebench.remote.host` is the facade's function: the module by name
    host_module = importlib.import_module("livebench.remote.host")
    monkeypatch.setattr(host_module, "build_agent", lambda: build)


def standin_ssh(bin_dir: Path, robot_home: Path) -> Path:
    """An `ssh` that runs the installer form and the relay form here, with HOME=`robot_home`;
    every other form exits STANDIN_REFUSED and runs nothing."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    ssh = bin_dir / "ssh"
    ssh.write_text(_STANDIN.format(home=str(robot_home), refused=STANDIN_REFUSED))
    ssh.chmod(0o755)
    return ssh


def _rig_key() -> str:
    """A well-formed ed25519 public key from fixed bytes (the stand-in checks no key)."""
    blob = b"".join(struct.pack(">I", len(part)) + part for part in (b"ssh-ed25519", bytes(32)))
    return base64.b64encode(blob).decode("ascii")


class RelayRig:
    """The emulator, the fake tree, the test pyz installed into a scratch robot HOME through
    `RemoteHost.install_agent`, and `host`, a `RemoteHost` on the stand-in ssh. `close()` ends
    the relay and the emulator; nothing is written outside `tmp`."""

    def __init__(
        self,
        tmp: Path,
        monkeypatch: pytest.MonkeyPatch,
        servos: list[SimServo] | None = None,
        *,
        in_sync: bool = False,
    ) -> None:
        self.pty = ServoPty([SimServo(1)] if servos is None else servos, in_sync=in_sync)
        try:
            self.host = self._host(tmp, monkeypatch)
            self.installed: dict[str, Any] = self.host.install_agent()
        except BaseException:
            self.close()
            raise

    def _host(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> RemoteHost:
        self.tree = fake_usb_tree(tmp / "robot-tree", self.pty.slave_path)
        self.tty = str(self.tree["dev"] / _PORT)
        self.robot_home, self.laptop_home = tmp / "robot-home", tmp / "laptop-home"
        self.robot_home.mkdir(parents=True)
        self.laptop_home.mkdir(parents=True)
        self.build = test_agent(self.tree["sys"], self.tree["dev"], self.tree["proc"])
        use_test_build(monkeypatch, self.build)
        bin_dir = tmp / "laptop-bin"
        standin_ssh(bin_dir, self.robot_home)
        key = _rig_key()
        pin_host(self.laptop_home, HostKeyPin(RIG_BRAIN, "ssh-ed25519", key))
        target = HostTarget(RIG_BRAIN, "127.0.0.1", _RIG_USER, 22)
        runner = SshRunner(home=self.laptop_home, bin_dir=bin_dir)
        return RemoteHost(target, fingerprint(key), runner=runner)

    def close(self) -> None:
        host: RemoteHost | None = getattr(self, "host", None)
        if host is not None:
            host.close()
        self.pty.close()

    def __enter__(self) -> RelayRig:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
