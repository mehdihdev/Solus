"""SOLUSDEV-326 P6-T5: the remote channel (RemoteHost/RemotePort) and the livebench.remote facade.

The REAL relay runs over real pipes, no sshd: a stand-in `ssh` execs the relay in-process
(`Relay` with injected sys/dev roots and an os.openpty() pair as the robot's serial port, so a
test can also make it misbehave), and the fake OpenSSH rig's exec_local runs the BUILT pyz and
the installer for real. Nothing here connects to a host or opens a real serial port.
"""

import base64
import errno
import fcntl
import hashlib
import importlib
import inspect
import json
import os
import select
import stat
import statistics
import sys
import threading
import time
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from livebench.deploy.host_keys import pin_host
from livebench.deploy.ssh import HostTarget, SshRunner
from livebench.deploy.ssh_discovery import find_hosts as real_find_hosts
from livebench.deploy.ssh_survey import RosEnv, restart_payload, script, state_payload
from livebench.hardware.channel import Frame
from livebench.hardware.interrogator import Interrogation, InterrogatorRegistry, Safety
from livebench.hardware.serial_owner import SerialOwner
from livebench.remote import build
from livebench.remote import replies as replies_mod
from livebench.remote.host import RemoteHost, RemotePort
from solus_api.hardware.config import TransportBinding, TransportKind
from solus_api.livebench.sessions import DeviceBusyError
from solus_contracts.ssh_known_hosts import HostKeyPin, fingerprint

from livebench import local, remote

# the package attribute `host` is the facade's function, so the module comes by name
host_mod = importlib.import_module("livebench.remote.host")
FIXTURES = Path(__file__).parent / "fixtures" / "openssh"
ED = "AAAAC3NzaC1lZDI1NTE5AAAAIB+Ry4Od7kOQPFhw1Fg9A6KJ6LGyfSMQCunE3zfb8PpN"
BRAIN = "0b6f1c2e-3d4a-4b5c-8d9e-0f1a2b3c4d5e"
PIN = HostKeyPin(BRAIN, "ssh-ed25519", ED)
FP = fingerprint(ED)
NONCE = "0123456789abcdef0123456789abcdef"
SHA = build.build_agent().sha256
AGENT_WORDS = ["/usr/bin/python3", "-I", "-S", "-B", f"~/.solus/agent/{SHA}.pyz", NONCE]
SH = ["/bin/sh", "-s"]
PYINST = ["/usr/bin/python3", "-I", "-S", "-"]

# The stand-in ssh. cfg.json: {"spawns": [{"mode", "on": [ops], "delay"}...], "roots", "idle"};
# the Nth spawn follows spawns[N-1] (the last one repeats).
WRAPPER = """#!{python}
import json, os, sys, time
home = os.environ["HOME"]
state = home + "/.wrap"
cfg = json.load(open(state + "/cfg.json"))
argv = sys.argv[1:]
words = argv[argv.index("--") + 2:]
with open(state + "/spawns.log", "a") as fh:
    fh.write(json.dumps(words) + "\\n")
n = sum(1 for _ in open(state + "/spawns.log"))
spec = cfg["spawns"][min(n, len(cfg["spawns"])) - 1]
mode, on = spec.get("mode", "ok"), spec.get("on", [])
if mode == "missing":
    sys.stderr.write("/usr/bin/python3: can't open file '/home/SECRETUSER/.solus/agent/x.pyz': "
                     "[Errno 2] No such file or directory\\n")
    sys.exit(2)
if mode in ("denied", "denied_other"):  # ssh's own verdict line: for this run, or for another
    who = "alice" if mode == "denied" else "mallory"
    sys.stderr.write(who + "@robot.example.org: Permission denied (publickey).\\n")
    sys.exit(255)
from livebench.remote import build
from livebench.remote import replies as replies_mod
from livebench.remote.relay.relay import Relay
sha = "0" * 64 if mode == "badsha" else build.build_agent().sha256
if mode == "junk":
    os.write(1, b"Welcome to the robot\\nlast login: never\\n")
if mode == "flood":
    for _ in range(700):
        os.write(1, b"x" * 99 + b"\\n")


class R(Relay):
    def handle(self, req):
        with open(state + "/ops.log", "a") as fh:
            fh.write(req["op"] + "\\n")
        hit = req["op"] in on
        if hit and mode == "eof":
            os._exit(0)
        if hit and mode == "hang":
            time.sleep(30)
        if hit and mode == "garbage":
            os.write(1, b"nope\\n")
            time.sleep(30)
        if hit and mode == "oversize":
            os.write(1, b"a" * (2 << 20))
            time.sleep(30)
        if hit and mode == "failwrite":
            return {{"id": req["id"], "ok": False, "error": "eio"}}
        if hit and mode == "reply":
            return {{"id": req["id"], "ok": True, **spec["reply"]}}
        if hit and mode == "slow":
            time.sleep(spec.get("delay", 0.3))
        out = super().handle(req)
        if hit and mode == "wrong_id":
            out["id"] += 100
        return out


roots = cfg["roots"]
relay = R(0, 1, sys_root=roots["sys"], dev_root=roots["dev"], proc_root=roots["proc"],
          systemd_dirs=(), idle=cfg.get("idle", 60.0))
sys.exit(relay.serve(words[-1], sha))
"""


def usb_tree(tmp: Path, slave_path: str) -> dict[str, Path]:
    """A /sys + /dev fixture shaped like a real USB serial adapter (serial A1B2, location 1-1)."""
    name = "ttyUSB0"
    sysr, dev = tmp / "sys", tmp / "dev"
    usbdev = sysr / "devices/pci0/usb1/1-1"
    iface = usbdev / "1-1:1.0"
    (iface / name).mkdir(parents=True)
    (usbdev / "power").mkdir()
    (usbdev / "power/connected_duration").write_text("1234\n")
    for key, val in {
        "idVendor": "0403", "idProduct": "6001", "serial": "A1B2",
        "manufacturer": "FTDI", "product": "FT232R USB UART",
    }.items():  # fmt: skip
        (usbdev / key).write_text(val + "\n")
    tty = sysr / "class/tty" / name
    tty.mkdir(parents=True)
    (tty / "device").symlink_to(iface / name)
    dev.mkdir(exist_ok=True)
    (dev / name).symlink_to(slave_path)
    (tmp / "proc").mkdir()
    return {"sys": sysr, "dev": dev, "usbdev": usbdev, "proc": tmp / "proc"}


class Env:
    def __init__(self, tmp: Path, slave_path: str) -> None:
        self.tmp = tmp
        self.home = tmp / "home"
        self.bin = tmp / "bin"
        self.state = self.home / ".wrap"
        self.state.mkdir(parents=True)
        self.bin.mkdir()
        self.tree = usb_tree(tmp, slave_path)
        self.made: list[RemoteHost] = []
        ssh = self.bin / "ssh"
        ssh.write_text(WRAPPER.format(python=sys.executable))
        ssh.chmod(0o755)
        pin_host(self.home, PIN)
        self.cfg()

    @property
    def tty(self) -> str:
        return str(self.tree["dev"] / "ttyUSB0")

    def cfg(self, *spawns: dict[str, Any], idle: float = 60.0) -> None:
        roots = {k: str(self.tree[k]) for k in ("sys", "dev", "proc")}
        document = {"spawns": list(spawns) or [{}], "roots": roots, "idle": idle}
        (self.state / "cfg.json").write_text(json.dumps(document))

    def spawns(self) -> int:
        log = self.state / "spawns.log"
        return len(log.read_text().splitlines()) if log.exists() else 0

    def ops(self) -> list[str]:
        log = self.state / "ops.log"
        return log.read_text().splitlines() if log.exists() else []

    def runner(self) -> SshRunner:
        return SshRunner(home=self.home, bin_dir=self.bin)

    def host(self, brain: str = BRAIN) -> RemoteHost:
        target = HostTarget(brain, "robot.example.org", "alice", 22)
        made = RemoteHost(target, FP, home=self.home, runner=self.runner())
        self.made.append(made)
        return made

    def open_port(self, made: RemoteHost, timeout: float = 0.2) -> RemotePort:
        return made._open(self.tty, 115200, timeout=timeout)


@pytest.fixture
def pty() -> Iterator[tuple[int, int, str]]:
    master, slave = os.openpty()
    yield master, slave, os.ttyname(slave)
    os.close(master)
    os.close(slave)


@pytest.fixture
def env(tmp_path: Path, pty: tuple[int, int, str]) -> Iterator[Env]:
    e = Env(tmp_path, pty[2])
    yield e
    for made in e.made:
        made.close()


@pytest.fixture(autouse=True)
def quick_deadlines(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host_mod, "REQUEST_S", 1.5)
    monkeypatch.setattr(host_mod, "HANDSHAKE_S", 8.0)


# --------------------------------------------------------------------------- handshake


def test_hello_after_junk_keeps_the_python_version_and_the_clock_data(env: Env) -> None:
    env.cfg({"mode": "junk"})
    info = env.host().handshake()
    assert info["sha256"] == SHA
    assert info["python"] == ".".join(map(str, sys.version_info[:3]))
    assert env.spawns() == 1
    (words,) = (json.loads(line) for line in (env.state / "spawns.log").read_text().splitlines())
    assert words[:5] == AGENT_WORDS[:5] and len(words[5]) == 32  # a fresh 32-hex nonce


def test_more_than_64_kib_of_preamble_is_a_protocol_error(env: Env) -> None:
    env.cfg({"mode": "flood"})
    with pytest.raises(remote.HostError) as caught:
        env.host().handshake()
    assert caught.value.outcome == "protocol"


def test_a_hello_with_another_sha_is_agent_mismatch(env: Env) -> None:
    env.cfg({"mode": "badsha"})
    with pytest.raises(remote.HostError) as caught:
        env.host().handshake()
    assert caught.value.outcome == "agent_mismatch"


@pytest.mark.parametrize(
    ("mode", "outcome"),
    [
        ("missing", "agent_missing"),
        ("denied", "auth_refused"),
        # a verdict that names another user is not this run's: no "key refused", the general
        # failure instead (the facade's word for ssh_failed)
        ("denied_other", "unreachable"),
    ],
)
def test_ssh_exit_and_stderr_are_classified_and_never_shown(
    env: Env, mode: str, outcome: str
) -> None:
    env.cfg({"mode": mode})
    with pytest.raises(remote.HostError) as caught:
        env.host().handshake()
    assert caught.value.outcome == outcome
    shown = str(caught.value)
    assert shown.endswith(".") and not any(w in shown for w in ("SECRETUSER", "alice", "mallory"))


def test_a_host_that_was_never_pinned_is_refused_before_any_spawn(env: Env) -> None:
    (env.home / ".solus/ssh/known_hosts").write_text("")
    with pytest.raises(remote.HostError) as caught:
        env.host().handshake()
    assert caught.value.outcome == "refused" and env.spawns() == 0


# --------------------------------------------------------------------------- the serial port


def binding(serial: str = "A1B2") -> TransportBinding:
    return TransportBinding(kind=TransportKind.USB_SERIAL, binding=serial, vid=0x0403, pid=0x6001)


class PingInterrogator:
    interrogator_id = "test-ping"
    transports = frozenset({TransportKind.USB_SERIAL})
    safety = Safety.PING
    heard: list[bytes] = []

    def probe(self, channel: Any, *, budget_s: float) -> Interrogation | None:
        channel.send(Frame(payload=b"PING\n"))
        for _ in range(10):
            frame = channel.recv(64)
            if frame is not None and b"PONG" in frame.payload:
                type(self).heard.append(frame.payload)
                return Interrogation("test-ping", None, {}, [], [], 0.5, "answered PONG")
        return None


@pytest.fixture
def answering_line(pty: tuple[int, int, str]) -> Iterator[None]:
    """The far end of the serial line: answers PING with PONG."""
    master = pty[0]
    stop = threading.Event()

    def run() -> None:
        while not stop.is_set():
            if select.select([master], [], [], 0.05)[0]:
                try:
                    data = os.read(master, 256)
                except OSError:
                    return
                if b"PING" in data:
                    os.write(master, b"PONG\n")

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    yield
    stop.set()
    thread.join(2)


def test_an_interrogation_runs_through_the_per_host_registries(
    env: Env, answering_line: None
) -> None:
    made = env.host()
    regs = made.registries
    made.registries = type(regs)(
        regs.transports, regs.drivers, InterrogatorRegistry(), regs.repo_parsers
    )
    made.registries.interrogators.register(PingInterrogator)  # type: ignore[arg-type]
    PingInterrogator.heard = []
    proposal = made.propose_device("usb:A1B2", budget_s=1.0)
    assert proposal is not None and proposal["device_ref"] == "usb:A1B2"
    assert PingInterrogator.heard and b"PONG" in PingInterrogator.heard[0]
    assert "write" in env.ops() and "close" in env.ops()  # the open port was closed again


def test_the_host_has_its_own_transports_and_owner(env: Env) -> None:
    a, b = env.host(), env.host()
    assert a.registries is not b.registries
    assert a.registries.transports is not b.registries.transports
    assert a.registries.drivers is b.registries.drivers  # the shared drivers
    assert isinstance(a.owner, SerialOwner) and a.owner is not b.owner


def test_write_and_flush_are_pipelined_and_acks_are_drained_by_the_next_blocking_call(
    env: Env, pty: tuple[int, int, str]
) -> None:
    env.cfg({"mode": "slow", "on": ["write", "flush"], "delay": 0.4})
    port = env.open_port(env.host())
    started = time.monotonic()
    assert port.write(b"hello\n") == 6
    port.flush()
    assert time.monotonic() - started < 0.3  # neither waited for its ack
    assert port.read(1) == b""  # the blocking call drains both acks first
    assert time.monotonic() - started >= 0.8
    assert os.read(pty[0], 64).endswith(b"hello\n")
    port.close()


def test_a_failed_pipelined_write_is_raised_at_the_next_blocking_call(env: Env) -> None:
    env.cfg({"mode": "failwrite", "on": ["write"]})
    port = env.open_port(env.host())
    port.write(b"x")  # accepted: its ack has not come yet
    with pytest.raises(OSError) as caught:
        port.read(1)
    assert caught.value.errno == errno.EIO
    assert port.read(1) == b""  # the error was reported once; the port is alive


def test_baud_get_and_set_go_through_the_baud_op(env: Env) -> None:
    port = env.open_port(env.host())
    assert port.baudrate == 115200
    port.baudrate = 57600
    assert port.baudrate == 57600 and "baud" in env.ops()
    assert not hasattr(port, "fileno")  # a fileno would make _clear_hupcl run termios locally


def test_read_and_readline_return_what_the_robot_sent(env: Env, pty: tuple[int, int, str]) -> None:
    port = env.open_port(env.host(), timeout=0.5)
    os.write(pty[0], b"abc\ndef")
    assert port.readline(100) == b"abc\n"
    assert port.read(10) == b"def"
    os.write(pty[0], b"stale")
    port.reset_input_buffer()
    assert port.read(10) == b""


def test_a_port_another_open_holds_is_a_device_busy_error(
    env: Env, pty: tuple[int, int, str]
) -> None:
    other = os.open(pty[2], os.O_RDWR | os.O_NOCTTY)
    try:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(DeviceBusyError):
            env.host().registries.transports.open(binding(), {"baud": 115200})
    finally:
        os.close(other)


@pytest.mark.parametrize("mode", ["garbage", "wrong_id", "oversize", "eof", "hang"])
def test_any_desync_makes_every_port_dead_and_the_next_call_respawns(env: Env, mode: str) -> None:
    env.cfg({"mode": mode, "on": ["read"]}, {})
    made = env.host()
    first = env.open_port(made)
    for _ in range(2):  # the desync (garbage, an id slip, an oversize line, EOF, a hang), then dead
        with pytest.raises(OSError) as dead:
            first.read(1)
        assert dead.value.errno == errno.EIO
    with pytest.raises(OSError) as caught:
        first.write(b"x")
    assert caught.value.errno == errno.EIO
    assert made.clock()["offset_ms"] is not None  # respawned
    assert env.spawns() == 2
    with pytest.raises(OSError):
        first.readline()  # the old handle stays dead
    first.close()
    first.reset_input_buffer()  # these two stay silent on a dead port
    env.open_port(made).close()


def test_a_deadline_kills_the_whole_process_group(env: Env) -> None:
    env.cfg({"mode": "hang", "on": ["ping"]})
    made = env.host()
    made.handshake()
    proc = made._proc
    assert proc is not None
    with pytest.raises(remote.HostError) as caught:
        made.clock()
    assert caught.value.outcome == "timeout"
    assert proc.poll() is not None


def test_a_relay_that_exited_idle_is_respawned_by_the_next_call(env: Env) -> None:
    env.cfg({}, idle=0.3)
    made = env.host()
    made.clock()
    time.sleep(0.8)
    assert made.clock()["jitter_ms"] >= 0
    assert env.spawns() == 2


def test_close_ends_the_relay_and_a_later_call_starts_another(env: Env) -> None:
    made = env.host()
    made.handshake()
    proc = made._proc
    assert proc is not None
    made.close()
    assert proc.poll() is not None
    made.clock()
    assert env.spawns() == 2


# --------------------------------------------------------------------------- devices


def test_ports_are_host_qualified_and_serial_refs_stay_global(env: Env) -> None:
    made = env.host()
    (row,) = made.list_devices()
    assert row.identity.serial == "A1B2" and row.identity.location == "0b6f1c2e.1-1"
    assert [d["device_ref"] for d in made.detect_devices()] == ["usb:A1B2"]
    (env.tree["usbdev"] / "serial").unlink()  # a serial-less adapter: its port position names it
    assert [d["device_ref"] for d in made.detect_devices()] == ["usb:port-0b6f1c2e.1-1"]
    other_id = "ffffffff-3d4a-4b5c-8d9e-0f1a2b3c4d5e"
    pin_host(env.home, HostKeyPin(other_id, "ssh-ed25519", ED))
    other = env.host(other_id)
    assert [d["device_ref"] for d in other.detect_devices()] == ["usb:port-ffffffff.1-1"]


def test_list_devices_never_resolves_an_alias_the_relay_did_not_list(env: Env) -> None:
    (row,) = env.host().list_devices()
    assert row.by_id_path is None and row.identity.device == env.tty


def test_listen_restarts_is_answered_from_relay_data_only(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: Any, **_k: Any) -> bool:
        raise AssertionError("a remote path reached the laptop's own checks")

    monkeypatch.setattr(SerialOwner, "opening_restarts", boom)
    made = env.host()
    assert made.listen_restarts("usb:nobody") is False  # not plugged in
    assert made.listen_restarts("usb:A1B2") is False  # connected 1.2 s ago: a board just powered up
    (env.tree["usbdev"] / "power/connected_duration").write_text("999999\n")
    assert made.listen_restarts("usb:A1B2") is True  # plugged in long ago, never opened here
    env.open_port(made).close()
    assert made.listen_restarts("usb:A1B2") is False  # the relay cleared HUPCL on this node
    made.close()
    assert made.listen_restarts("usb:A1B2") is True  # a new session: nothing vouches for it


def test_clock_on_loopback_is_about_zero_with_small_jitter(env: Env) -> None:
    clock = env.host().clock()
    assert abs(clock["offset_ms"]) < 100
    assert 0 <= clock["jitter_ms"] < 2000  # one stalled ping under full load is not a failure
    assert env.ops().count("ping") == 8


def test_clock_is_the_min_rtt_offset_and_the_population_stdev(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = env.host()
    made.handshake()
    ms = 1_000_000
    samples = [(100 * ms, 1000 * ms), (10 * ms, 5000 * ms), (40 * ms, 2000 * ms)]
    samples += [(80 * ms, 3000 * ms)] * 5  # (round trip, robot time) with the laptop at 0..rtt
    stamps = iter(t for rtt, _ in samples for t in (0, rtt))
    replies = iter(robot for _, robot in samples)
    monkeypatch.setattr(host_mod, "_now_ns", lambda: next(stamps))
    monkeypatch.setattr(replies_mod, "_now_ns", lambda: 3000 * ms)  # the clock-span check
    monkeypatch.setattr(made, "_ping", lambda: {"time_ns": next(replies)})
    clock = made.clock()
    offsets = [(robot - rtt / 2) / ms for rtt, robot in samples]
    assert clock["offset_ms"] == pytest.approx(offsets[1], abs=1e-3)  # the 10 ms sample
    assert clock["jitter_ms"] == pytest.approx(statistics.pstdev(offsets), abs=1e-3)


# --------------------------------------------------------------------------- files


def test_stat_read_write_backup_and_the_changed_underneath_refusal(env: Env) -> None:
    work = (env.tmp / "work").resolve()
    work.mkdir()
    (work / "cfg.yaml").write_text("a: 1\n")
    made = env.host()
    assert made.stat_dir(str(work)) == {"realpath": str(work), "holds_home": False}
    with pytest.raises(remote.HostError) as nope:
        made.stat_dir(str(work / "cfg.yaml"))
    assert nope.value.outcome == "not_found"
    got = made.read_file(str(work), "cfg.yaml", max_bytes=1024)
    assert got["data"] == b"a: 1\n" and got["size"] == 5 and len(got["sha256"]) == 64
    done = made.write_file(str(work), "cfg.yaml", b"a: 2\n", expect_sha256=got["sha256"])
    assert (work / "cfg.yaml").read_text() == "a: 2\n"
    assert (work / done["backup"]).read_text() == "a: 1\n"
    (work / "cfg.yaml").write_text("a: 3\n")  # changed underneath
    with pytest.raises(remote.HostError) as stale:
        made.write_file(str(work), "cfg.yaml", b"a: 4\n", expect_sha256=done["sha256"])
    assert stale.value.outcome == "refused" and (work / "cfg.yaml").read_text() == "a: 3\n"
    with pytest.raises(remote.HostError) as missing:
        made.read_file(str(work), "nope.yaml", max_bytes=10)
    assert missing.value.outcome == "not_found"
    with pytest.raises(remote.HostError) as big:
        made.read_file(str(work), "cfg.yaml", max_bytes=2)
    assert big.value.outcome == "refused"
    with pytest.raises(remote.HostError) as huge:
        made.write_file(str(work), "cfg.yaml", b"x" * (1 << 20), expect_sha256=got["sha256"])
    assert huge.value.outcome == "refused"  # would not fit one request line


def test_find_code_lists_repos_with_their_facts(env: Env) -> None:
    root = (env.tmp / "code").resolve()
    repo = root / "robot"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git/HEAD").write_text("ref: refs/heads/main\n")
    url = "https://u:tok@example.invalid/t/r.git"
    (repo / ".git/config").write_text(f'[remote "origin"]\n\turl = {url}\n')
    ws = root / "ws"
    (ws / "src/pkg").mkdir(parents=True)
    (ws / "src/pkg/package.xml").write_text("<package/>")
    found = {e["path"]: e for e in env.host().find_code([str(root)])}
    assert found[str(repo)]["kind"] == "repo" and found[str(repo)]["branch"] == "main"
    assert found[str(repo)]["remote"] == "https://example.invalid/t/r.git"
    assert "tok" not in json.dumps(found)
    assert found[str(ws)]["kind"] == "ros_workspace" and found[str(ws)]["remote"] is None
    assert set(found[str(ws)]) == {"path", "kind", "remote", "branch", "commit", "dirty"}


# --------------------------------------------------------------------------- the rig


class Rig:
    """The fake OpenSSH rig: its exec_local runs the installer and the BUILT pyz for real."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.home = tmp / "rig-home"
        self.state = self.home / ".fake-openssh"
        self.state.mkdir(parents=True)
        pin_host(self.home, PIN)
        rigged = partial(SshRunner, bin_dir=FIXTURES)
        monkeypatch.setattr(host_mod, "SshRunner", rigged)
        monkeypatch.setattr(remote, "SshRunner", rigged)
        monkeypatch.setattr(host_mod, "_nonce", lambda: NONCE)
        self.target = {"brain_id": BRAIN, "host": "robot.example.org", "user": "alice", "port": 22}

    def script(self, *calls: dict[str, Any], **tools: list[dict[str, Any]]) -> None:
        (self.state / "session.json").write_text(json.dumps({"ssh": list(calls), **tools}))

    def calls(self) -> list[dict[str, Any]]:
        path = self.state / "calls.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Rig]:
    yield Rig(tmp_path, monkeypatch)
    remote.close_all()


INSTALL = {"remote": PYINST, "exec_local": True}
RELAY = {"remote": AGENT_WORDS, "exec_local": True}


def test_install_agent_is_idempotent_and_ends_in_a_handshake_and_a_clock(rig: Rig) -> None:
    rig.script(INSTALL, RELAY, INSTALL, RELAY)
    first = remote.install_agent(rig.target, FP, home=rig.home)
    pyz = rig.home / ".solus/agent" / f"{SHA}.pyz"
    assert first["sha256"] == SHA and first["python"].count(".") == 2
    assert set(first["clock"]) == {"offset_ms", "jitter_ms"}
    assert abs(first["clock"]["offset_ms"]) < 100
    assert stat.S_IMODE(pyz.stat().st_mode) == 0o600
    again = remote.install_agent(rig.target, FP, home=rig.home)
    assert again["sha256"] == SHA and pyz.read_bytes() == build.build_agent().pyz
    assert [p.name for p in pyz.parent.iterdir()] == [pyz.name]  # nothing else was written


def test_the_real_pyz_serves_reads_over_the_rig_and_its_hello_matches(
    rig: Rig, tmp_path: Path
) -> None:
    rig.script(RELAY)
    work = (tmp_path / "w").resolve()
    work.mkdir()
    (work / "f.txt").write_text("hi")
    (rig.home / ".solus/agent").mkdir(parents=True)
    (rig.home / ".solus/agent" / f"{SHA}.pyz").write_bytes(build.build_agent().pyz)
    made = remote.host(rig.target, FP, home=rig.home)
    assert made.read_file(str(work), "f.txt", max_bytes=10)["data"] == b"hi"


def test_the_agent_starts_from_home_even_when_the_login_shell_changes_directory(
    rig: Rig, tmp_path: Path
) -> None:
    """A ~/.zshenv ending in `cd ~/ros2_ws` must not read as 'install the agent first'."""
    elsewhere = tmp_path / "ros2_ws"
    elsewhere.mkdir()
    rig.script({**RELAY, "login_cwd": str(elsewhere)})
    (rig.home / ".solus/agent").mkdir(parents=True)
    (rig.home / ".solus/agent" / f"{SHA}.pyz").write_bytes(build.build_agent().pyz)
    assert remote.host(rig.target, FP, home=rig.home).handshake()["sha256"] == SHA


def test_survey_restart_and_state_feed_sh_the_exact_payload_bytes(rig: Rig) -> None:
    survey_out = '@@SOLUS os@@\nPRETTY_NAME="Ubuntu 24.04 LTS"\nARCH=aarch64\n'
    rig.script(
        {"remote": SH, "stdout": survey_out},
        {"remote": SH, "stdout": ""},
        {"remote": SH, "stdout": "motd\n@@SOLUS state@@\nactive\nstarted robot\n"},
        {"remote": SH, "stdout": "@@SOLUS state@@\nfailed\nboom\n"},
        {"remote": SH, "stdout": ""},
    )
    ros = {"distro": "jazzy", "domain_id": 7, "rmw": "rmw_cyclonedds_cpp"}
    parsed = remote.survey(rig.target, FP, ["os", "ros_nodes"], ros, home=rig.home)
    assert set(parsed) == {"os", "ros_nodes"} and parsed["os"]
    done = remote.restart_unit(rig.target, FP, "robot.service", home=rig.home)
    assert done == {"exit": 0, "active": "active", "log": ["started robot"]}
    state = remote.unit_state(rig.target, FP, "robot.service", "system", home=rig.home)
    assert state == {"active": "failed", "log": ["boom"]}
    remote.probe(rig.target, FP, home=rig.home)
    stdin = [bytes.fromhex(c["stdin_hex"]) for c in rig.calls()]
    expected_survey = script(["os", "ros_nodes"], RosEnv(7, "rmw_cyclonedds_cpp", "jazzy"))
    assert stdin[0] == expected_survey.encode()
    assert stdin[1] == restart_payload("robot.service")
    assert stdin[2] == state_payload("robot.service", user=True)  # the state after the restart
    assert stdin[3] == state_payload("robot.service", user=False)
    assert all(c["argv"][-2:] == SH for c in rig.calls())


@pytest.mark.parametrize(
    "bad", [lambda t: {**t, "host": "-oProxyCommand=x"}, lambda t: {**t, "port": 0}, lambda t: {}]
)
def test_a_malformed_target_is_refused_not_raised_as_a_value_error(
    rig: Rig, bad: Callable[[dict[str, Any]], dict[str, Any]]
) -> None:
    with pytest.raises(remote.HostError) as caught:
        remote.probe(bad(rig.target), FP, home=rig.home)
    assert caught.value.outcome == "refused"


def test_an_ssh_refusal_reaches_the_facade_as_a_host_error_with_a_fixed_sentence(
    rig: Rig,
) -> None:
    denied = "alice@robot.example.org: Permission denied (publickey).\n"
    rig.script({"remote": SH, "exit": 255, "stderr": denied})
    with pytest.raises(remote.HostError) as caught:
        remote.probe(rig.target, FP, home=rig.home)
    assert caught.value.outcome == "auth_refused" and "alice" not in str(caught.value)


def test_host_is_one_per_brain_id_and_replaced_when_the_fingerprint_changes(rig: Rig) -> None:
    a = remote.host(rig.target, FP, home=rig.home)
    assert remote.host(dict(rig.target), FP, home=rig.home) is a
    b = remote.host(rig.target, "SHA256:other", home=rig.home)
    assert b is not a and remote.host(rig.target, "SHA256:other", home=rig.home) is b


class _Closes:
    """A stand-in host for the facade's bookkeeping: counts its closes, and may fail them."""

    def __init__(self, fails: bool = False) -> None:
        self.fails, self.closed = fails, 0

    def close(self) -> None:
        self.closed += 1
        if self.fails:
            raise OSError("the relay could not be closed")

    retire = close


def test_close_all_closes_the_others_when_one_close_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    broken, fine, last = _Closes(fails=True), _Closes(), _Closes()
    monkeypatch.setattr(
        remote, "_hosts", {"a": (broken, None), "b": (fine, None), "c": (last, None)}
    )

    remote.close_all()  # teardown: one host that cannot be closed must not strand the rest

    assert (broken.closed, fine.closed, last.closed) == (1, 1, 1)
    assert remote._hosts == {}


def test_a_replaced_host_whose_close_fails_still_gives_way_to_the_new_one(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _Closes(fails=True)
    checked = remote._target(rig.target)
    monkeypatch.setattr(
        remote, "_hosts", {checked.brain_id: (old, (checked, "SHA256:old", rig.home))}
    )

    made = remote.host(rig.target, FP, home=rig.home)

    assert old.closed == 1 and isinstance(made, remote.RemoteHost)  # the host for the new key
    assert remote._hosts[checked.brain_id][0] is made


def test_scan_key_pinned_pin_and_find_hosts(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    scan = {"remote": [], "stdout": f"robot.example.org ssh-ed25519 {ED}\n"}
    rig.script(**{"ssh-keyscan": [scan]})
    assert remote.scan_key("robot.example.org", 22, home=rig.home) == {
        "key_type": "ssh-ed25519", "key": ED, "fingerprint": FP,
    }  # fmt: skip
    assert remote.pinned(BRAIN, home=rig.home) == {"key_type": "ssh-ed25519", "fingerprint": FP}
    fresh = "11111111" + BRAIN[8:]
    assert remote.pinned(fresh, home=rig.home) is None
    remote.pin(fresh, "ssh-ed25519", ED, replaces=None, home=rig.home)
    assert remote.pinned(fresh, home=rig.home) == {"key_type": "ssh-ed25519", "fingerprint": FP}
    ec = "AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBHx6gfcy6WFK0rLp9OUQCJGTPaOcw+NCEfZZ"
    ec += "dVnqUrx7U12BkpMx8jMMqxwS6rT3yEMQy2/zWBX5CBLmVTy1/M8="
    with pytest.raises(remote.HostError) as caught:  # a brain id names one key for life
        remote.pin(fresh, "ecdsa-sha2-nistp256", ec, replaces=FP, home=rig.home)
    assert caught.value.outcome == "refused"
    offline = partial(real_find_hosts, proc=rig.home / "proc", avahi=rig.home / "no-avahi")
    monkeypatch.setattr(
        "livebench.remote._find_hosts", offline
    )  # no mDNS, no /proc of this machine
    found = remote.find_hosts(named="robot.example.org", home=rig.home)
    assert any(c["source"] == "named" and c["host"] == "robot.example.org" for c in found)
    assert set(found[0]) == {"source", "host", "user", "port", "label", "address", "note"}


# --------------------------------------------------------------------------- the frozen facade


def test_the_facade_signatures_are_pinned() -> None:
    assert set(remote.__all__) >= {
        "HostError", "find_hosts", "scan_key", "pinned", "pin", "probe", "survey",
        "install_agent", "host", "restart_unit", "unit_state", "RemoteHost",
    }  # fmt: skip
    functions = {
        "find_hosts": "(*, named: 'str | None', home: 'Path | None' = None) "
        "-> 'list[dict[str, Any]]'",
        "scan_key": "(host: 'str', port: 'int', *, home: 'Path | None' = None) -> 'dict[str, str]'",
        "pinned": "(brain_id: 'str', *, home: 'Path | None' = None) -> 'dict[str, str] | None'",
        "pin": "(brain_id: 'str', key_type: 'str', key: 'str', *, replaces: 'str | None', "
        "home: 'Path | None' = None) -> 'None'",
        "probe": "(target: 'Target', fingerprint: 'str', *, home: 'Path | None' = None) -> 'None'",
        "survey": "(target: 'Target', fingerprint: 'str', items: 'list[str]', "
        "ros: 'dict[str, Any]', *, home: 'Path | None' = None) -> 'dict[str, Any]'",
        "install_agent": "(target: 'Target', fingerprint: 'str', *, home: 'Path | None' = None) "
        "-> 'dict[str, Any]'",
        "host": "(target: 'Target', fingerprint: 'str', *, home: 'Path | None' = None) "
        "-> 'RemoteHost'",
        "restart_unit": "(target: 'Target', fingerprint: 'str', unit: 'str', *, "
        "home: 'Path | None' = None) -> 'dict[str, Any]'",
        "unit_state": "(target: 'Target', fingerprint: 'str', unit: 'str', scope: 'str', *, "
        "home: 'Path | None' = None) -> 'dict[str, Any]'",
    }  # fmt: skip
    for name, expected in functions.items():
        assert str(inspect.signature(getattr(remote, name))) == expected, name
    methods = {
        "detect_devices": "(self) -> 'list[dict[str, Any]]'",
        "listen_restarts": "(self, device_ref: 'str') -> 'bool'",
        "propose_device": "(self, device_ref: 'str', **options: 'Any') -> 'dict[str, Any] | None'",
        "clock": "(self) -> 'dict[str, float]'",
        "stat_dir": "(self, path: 'str') -> 'dict[str, Any]'",
        "read_file": "(self, root: 'str', rel: 'str', *, max_bytes: 'int') -> 'dict[str, Any]'",
        "write_file": "(self, root: 'str', rel: 'str', data: 'bytes', *, expect_sha256: 'str') "
        "-> 'dict[str, str]'",
        "find_code": "(self, roots: 'list[str]') -> 'list[dict[str, Any]]'",
        "close": "(self) -> 'None'",
    }
    for name, expected in methods.items():
        assert str(inspect.signature(getattr(RemoteHost, name))) == expected, name


def test_host_error_carries_an_outcome_and_a_fixed_sentence_for_each_outcome() -> None:
    outcomes = (
        "host_keys_unreadable host_key_changed auth_refused too_many_keys unreachable "
        "agent_missing agent_mismatch busy not_found refused protocol timeout"
    ).split()
    sentences = set()
    for outcome in outcomes:
        error = remote.HostError(outcome)
        assert error.outcome == outcome and str(error).endswith(".")
        sentences.add(str(error))
    assert len(sentences) == len(outcomes)
    with pytest.raises(ValueError):
        remote.HostError("anything else")


# --------------------------------------------------------------------------- livebench.local


def test_local_exposes_the_facade_lazily_and_the_defaults_are_unchanged() -> None:
    assert local.hosts() is remote
    assert "by_id" in inspect.signature(local.list_devices).parameters
    params = inspect.signature(local.propose_device).parameters
    assert params["list_devices"].default is None and params["registries"].default is None
    assert inspect.signature(local.detect_devices).parameters["list_devices"].default is None


def test_list_devices_takes_an_injected_by_id_map_instead_of_reading_dev() -> None:
    from livebench.recognition.passive import identify_port

    one = identify_port(device="/dev/ttyUSB0", vid=0x0403, pid=0x6001, serial="A1")
    (row,) = local.list_devices(identities=[one], by_id={"/dev/ttyUSB0": "/dev/serial/by-id/x"})
    assert row.by_id_path == "/dev/serial/by-id/x"
    (bare,) = local.list_devices(identities=[one], by_id={})
    assert bare.by_id_path is None


def test_a_remote_enumeration_never_touches_a_laptop_serial_port(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    import serial.tools.list_ports as laptop_ports

    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the laptop's own ports were enumerated")

    monkeypatch.setattr(laptop_ports, "comports", boom)
    assert [d["device_ref"] for d in env.host().detect_devices()] == ["usb:A1B2"]


# ------------------------------------------------------------------- hostile relay (review)

GOOD_ROW: dict[str, Any] = {
    "path": "/dev/ttyUSB0", "vid": "0403", "pid": "6001", "serial": "A1B2", "location": "1-1",
    "node": {"rdev": 1, "ino": 2, "ctime_ns": 3}, "connected_ms": [5000],
}  # fmt: skip


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def reply_with(env: Env, op: str, **reply: Any) -> None:
    """Every `op` is answered with this reply instead of the relay's own."""
    env.cfg({"mode": "reply", "on": [op], "reply": reply})


def add_usb_port(env: Env, name: str, slave: str) -> str:
    sysr, usbdev = env.tree["sys"], env.tree["sys"] / "devices/pci0/usb1/1-2"
    iface = usbdev / "1-2:1.0"
    (iface / name).mkdir(parents=True)
    for key, val in {"idVendor": "0403", "idProduct": "6001", "serial": "C3D4"}.items():
        (usbdev / key).write_text(val + "\n")
    (sysr / "class/tty" / name).mkdir(parents=True)
    (sysr / "class/tty" / name / "device").symlink_to(iface / name)
    (env.tree["dev"] / name).symlink_to(slave)
    return str(env.tree["dev"] / name)


def test_a_dead_port_raises_and_a_packet_source_over_it_ends(env: Env) -> None:
    from livebench.telemetry.serial_source import SerialPacketSource

    env.cfg({"mode": "garbage", "on": ["readline"]}, {})
    port = env.open_port(env.host())
    with pytest.raises(OSError):
        port.readline(10)  # the desync
    calls: list[Any] = []
    real = port.readline

    def counted(*a: Any) -> bytes:
        calls.append(a)
        return real(*a)

    port.readline = counted  # type: ignore[method-assign]
    source = SerialPacketSource(port)

    async def drain() -> list[Any]:
        return [p async for p in source]

    import asyncio

    assert asyncio.run(asyncio.wait_for(drain(), 5)) == [] and len(calls) <= 2


def test_a_failed_pipelined_write_belongs_to_its_own_port_only(env: Env) -> None:
    master, slave = os.openpty()
    try:
        env.cfg({"mode": "failwrite", "on": ["write"]})
        second = add_usb_port(env, "ttyUSB1", os.ttyname(slave))
        made = env.host()
        a, b = env.open_port(made), made._open(second, 115200, timeout=0.1)
        a.write(b"x")  # its ack will fail
        assert b.read(1) == b""  # B's blocking call reaps A's ack and is not told of it
        b.close()  # and closing B does not consume A's error
        with pytest.raises(OSError) as caught:
            a.read(1)
        assert caught.value.errno == errno.EIO
        assert a.read(1) == b""
    finally:
        os.close(master)
        os.close(slave)


@pytest.mark.parametrize("code", ["<script>alert(1)</script>", "AB", "x" * 33, "bad\nline", ""])
def test_a_relay_error_code_outside_the_grammar_is_protocol_and_never_shown(
    env: Env, code: str, caplog: pytest.LogCaptureFixture
) -> None:
    reply_with(env, "list", ok=False, error=code)
    made = env.host()
    with pytest.raises(remote.HostError) as protocol:
        made.propose_device("usb:A1B2")
    assert protocol.value.outcome == "protocol" and made._proc is None  # the channel is dead
    assert not code or (code not in str(protocol.value) and code not in caplog.text)


def test_a_refusal_with_a_valid_code_never_quotes_the_relay_in_its_message(env: Env) -> None:
    made = env.host()
    reply_with(env, "read", ok=False, error="robot_says_hi")
    with pytest.raises(OSError) as caught:
        env.open_port(made).read(1)
    assert "robot_says_hi" not in str(caught.value)


def rows_case(**changes: Any) -> list[dict[str, Any]]:
    return [{**GOOD_ROW, **changes}]


@pytest.mark.parametrize(
    "rows",
    [
        rows_case(vid="-1"),
        rows_case(vid="fffff"),
        rows_case(serial=7),
        rows_case(location=["x"]),
        rows_case(path="/etc/passwd"),
        rows_case(path="/dev/" + "ttyUSB" + "9" * 600),
        rows_case(connected_ms=["a"]),
        rows_case(connected_ms=5),
        rows_case(node=[1, 2, 3]),
        [7, None, "x"],
    ],
)
def test_hostile_list_rows_are_dropped(env: Env, rows: list[Any]) -> None:
    reply_with(env, "list", ports=rows)
    made = env.host()
    assert made.list_devices() == [] and made.detect_devices() == []
    assert made.listen_restarts("usb:A1B2") is False
    assert made.propose_device("usb:A1B2") is None


def test_a_good_row_survives_the_validator(env: Env) -> None:
    reply_with(env, "list", ports=[{**GOOD_ROW, "path": env.tty, "junk": "x" * 10}])
    (row,) = env.host().list_devices()
    assert row.identity.serial == "A1B2"


@pytest.mark.parametrize("reply", [{}, {"ports": "x"}, {"ports": [GOOD_ROW] * 65}])
def test_a_list_without_ports_or_over_the_cap_is_protocol(env: Env, reply: dict[str, Any]) -> None:
    reply_with(env, "list", **reply)
    made = env.host()
    for call in (made.list_devices, made.detect_devices, lambda: made.listen_restarts("usb:A1B2")):
        with pytest.raises(remote.HostError) as caught:
            call()
        assert caught.value.outcome == "protocol"


def test_replies_longer_than_asked_are_protocol(env: Env) -> None:
    work = (env.tmp / "w").resolve()
    work.mkdir()
    (work / "f").write_text("hello")
    made = env.host()
    wrong = b"x" * 500
    reply_with(env, "fs_read", data=b64(wrong), sha256=hashlib.sha256(wrong).hexdigest())
    with pytest.raises(remote.HostError) as caught:
        made.read_file(str(work), "f", max_bytes=10)
    assert caught.value.outcome == "protocol"
    for op, size in (("read", 1), ("readline", 4)):
        reply_with(env, op, data=b64(b"y" * 60000))
        made._kill()
        port = env.open_port(made)
        with pytest.raises(OSError):
            getattr(port, op)(size)
        assert made._proc is None


def test_write_file_checks_the_sha_and_the_backup_name_itself(env: Env) -> None:
    made = env.host()
    data = b"a: 2\n"
    sha = hashlib.sha256(data).hexdigest()
    good = "cfg.yaml.solus-backup-20260102T030405Z"
    cases = [
        (sha, good, True),
        (sha, good + "-2", True),
        ("0" * 64, good, False),
        ("not-a-sha\nIGNORE", good, False),
        (sha, "../../.bashrc\nIGNORE PREVIOUS", False),
        (sha, "other.solus-backup-20260102T030405Z", False),
        (sha, good + "x", False),
    ]
    for reply_sha, backup, valid in cases:
        reply_with(env, "fs_write", sha256=reply_sha, backup=backup)
        made._kill()  # the next spawn reads the new reply
        if valid:
            assert made.write_file("/w", "cfg.yaml", data, expect_sha256="0" * 64) == {
                "sha256": sha, "backup": backup,
            }  # fmt: skip
        else:
            with pytest.raises(remote.HostError) as caught:
                made.write_file("/w", "cfg.yaml", data, expect_sha256="0" * 64)
            assert caught.value.outcome == "protocol"


@pytest.mark.parametrize(
    "real", ["rel/x", "/a/../b", "/a//b", "/a\nSYSTEM", "/" + "a" * 4096, 5, "/a/\x00"]
)
def test_stat_dir_checks_the_realpath(env: Env, real: Any) -> None:
    reply_with(env, "fs_stat", realpath=real, dir=True, holds_home=False)
    with pytest.raises(remote.HostError) as caught:
        env.host().stat_dir("/a")
    assert caught.value.outcome == "protocol"


@pytest.mark.parametrize("holds", [None, "yes", 1, 0, [], "MISSING"])
def test_stat_dir_requires_holds_home_to_be_a_bool(env: Env, holds: Any) -> None:
    fields: dict[str, Any] = {"realpath": "/a", "dir": True}
    if holds != "MISSING":
        fields["holds_home"] = holds
    reply_with(env, "fs_stat", **fields)
    made = env.host()
    with pytest.raises(remote.HostError) as caught:
        made.stat_dir("/a")
    assert caught.value.outcome == "protocol" and made._proc is None  # out of step: killed
    reply_with(env, "fs_stat", realpath="/a", dir=True, holds_home=True)
    assert made.stat_dir("/a") == {"realpath": "/a", "holds_home": True}


@pytest.mark.parametrize(
    "bad",
    ["MISSING", None, 5, "", "ABCDEF" * 10 + "abcd", "z" * 64, "0" * 64, "a" * 63, "a" * 65],
)
def test_fs_read_requires_the_hash_of_the_data_it_carries(env: Env, bad: Any) -> None:
    data = b"hello"
    good = hashlib.sha256(data).hexdigest()
    fields: dict[str, Any] = {"data": b64(data)}
    if bad != "MISSING":
        fields["sha256"] = bad
    reply_with(env, "fs_read", **fields)
    made = env.host()
    with pytest.raises(remote.HostError) as caught:
        made.read_file("/w", "f", max_bytes=10)
    assert caught.value.outcome == "protocol" and made._proc is None  # out of step: killed
    reply_with(env, "fs_read", data=b64(data), sha256=good)
    assert made.read_file("/w", "f", max_bytes=10)["sha256"] == good


def test_find_code_drops_malformed_entries(env: Env) -> None:
    good = {"path": "/g", "via": "root", "git": {"branch": "main", "remote": 5, "dirty": True}}
    junk = [1, {"path": 5}, {"path": "/x", "git": 5}, {"git": {}}, {"path": "/\nx"}]
    reply_with(env, "find_code", found=[*junk, good])
    (row,) = env.host().find_code(["/"])
    assert row == {
        "path": "/g", "kind": "repo", "remote": None, "branch": "main", "commit": None,
        "dirty": True,
    }  # fmt: skip
    reply_with(env, "find_code", found=[good] * 65)
    with pytest.raises(remote.HostError):
        env.host().find_code(["/"])


@pytest.mark.parametrize("reply", [{}, {"time_ns": 10**400}, {"time_ns": "1"}, {"time_ns": True}])
def test_a_ping_without_a_sane_time_is_protocol(env: Env, reply: dict[str, Any]) -> None:
    reply_with(env, "ping", **reply)
    with pytest.raises(remote.HostError) as caught:
        env.host().clock()
    assert caught.value.outcome == "protocol"


@pytest.mark.parametrize("py", [[1000, 0, 0], [3, -1, 0], [3, 8, 10**9]])
def test_hello_python_components_are_bounded(env: Env, py: list[int]) -> None:
    made = env.host()
    read, write = os.pipe()
    made._proc = SimpleNamespace(stdout=os.fdopen(read, "rb"))  # type: ignore[assignment]
    hello = {"v": 1, "sha": SHA, "py": py, "time_ns": 1, "mono_ns": 1}
    os.write(write, f"SOLUS-RELAY/1 {NONCE} {json.dumps(hello)}\n".encode())
    try:
        with pytest.raises(remote.HostError) as caught:
            made._read_hello(NONCE, SHA)
        assert caught.value.outcome == "protocol"
    finally:
        os.close(write)
        made._proc.stdout.close()  # type: ignore[union-attr]
        made._proc = None


def test_a_non_host_error_during_a_request_kills_the_relay(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = env.host()
    made.handshake()
    proc = made._proc
    assert proc is not None

    def boom(*_a: Any, **_k: Any) -> Any:
        raise ValueError("filedescriptor out of range in select()")

    monkeypatch.setattr(RemoteHost, "_reply", boom)
    with pytest.raises(remote.HostError) as caught:
        made.clock()
    assert caught.value.outcome == "protocol" and proc.poll() is not None


def test_a_non_host_error_during_a_spawn_kills_the_ssh_it_started(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = env.host()
    started: list[Any] = []

    def boom(self: RemoteHost, *_a: Any) -> Any:
        started.append(self._proc)
        raise ValueError("out of range")

    monkeypatch.setattr(RemoteHost, "_read_hello", boom)
    with pytest.raises(remote.HostError) as caught:
        made.handshake()
    assert caught.value.outcome == "protocol"
    assert started[0].poll() is not None and made._proc is None


def test_a_call_succeeds_with_more_than_1024_open_fds(env: Env) -> None:
    import resource

    if resource.getrlimit(resource.RLIMIT_NOFILE)[0] < 1400:
        pytest.skip("the soft fd limit is too low")
    held = [os.open("/dev/null", os.O_RDONLY) for _ in range(1100)]
    try:
        assert env.host().clock()["jitter_ms"] >= 0
    finally:
        for fd in held:
            os.close(fd)


def test_kill_signals_nothing_after_the_leader_was_reaped(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = env.host()
    made.handshake()
    proc = made._proc
    assert proc is not None
    proc.kill()
    proc.wait()
    sent: list[Any] = []
    monkeypatch.setattr(host_mod.os, "killpg", lambda *a: sent.append(a))
    made.close()
    assert sent == []


def test_a_replaced_host_refuses_further_calls(rig: Rig) -> None:
    old = remote.host(rig.target, FP, home=rig.home)
    remote.host(rig.target, "SHA256:other", home=rig.home)
    with pytest.raises(remote.HostError) as caught:
        old.clock()
    assert caught.value.outcome == "refused"
    assert rig.calls() == []  # no second relay was started for the brain id


# --------------------------------------------------------------------------- the bounded lock


def _start_slow_stat(env: Env, made: RemoteHost) -> threading.Thread:
    """A stat the relay (already up, spawned under a slow config) sits in: the lock is held."""
    first = threading.Thread(target=lambda: made.stat_dir("/nowhere"), daemon=True)
    first.start()
    deadline = time.monotonic() + 5
    while "fs_stat" not in env.ops() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert "fs_stat" in env.ops()  # the relay is inside the first call: its lock is held
    return first


def _hold_the_lock_with_a_slow_stat(env: Env, made: RemoteHost) -> threading.Thread:
    env.cfg({"mode": "slow", "on": ["fs_stat"], "delay": 1.5})
    made.handshake()  # the relay reads its config at spawn: it must be spawned after the cfg
    return _start_slow_stat(env, made)


@pytest.mark.parametrize(
    "call",
    [
        lambda h: h.read_file("/r", "a", max_bytes=10),
        lambda h: h.write_file("/r", "a", b"x", expect_sha256="0" * 64),
        lambda h: h.find_code(["/r"]),
        lambda h: h.handshake(),
    ],
    ids=["read", "write", "find", "handshake"],
)
def test_a_call_that_cannot_get_the_host_lock_in_time_is_a_timeout_and_sends_nothing(
    env: Env, monkeypatch: pytest.MonkeyPatch, call: Callable[[RemoteHost], Any]
) -> None:
    monkeypatch.setattr(host_mod, "LOCK_WAIT_S", 0.2)
    made = env.host()
    first = _hold_the_lock_with_a_slow_stat(env, made)
    seen = env.ops()

    started = time.monotonic()
    with pytest.raises(remote.HostError) as caught:
        call(made)

    assert caught.value.outcome == "timeout" and time.monotonic() - started < 1.2
    first.join(5)
    assert env.ops() == seen  # the queued call sent nothing, and no later worker writes it


def _alive(proc: Any) -> bool:
    return proc.poll() is None


def test_a_close_under_a_held_lock_kills_the_relay_and_the_slow_request_ends(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host_mod, "LOCK_WAIT_S", 0.2)
    made = env.host()
    outcome: list[str] = []

    def slow() -> None:
        try:
            made.stat_dir("/nowhere")
        except remote.HostError as exc:
            outcome.append(exc.outcome)

    env.cfg({"mode": "slow", "on": ["fs_stat"], "delay": 30})
    made.handshake()
    proc = made._proc
    assert proc is not None
    worker = threading.Thread(target=slow, daemon=True)
    worker.start()
    deadline = time.monotonic() + 5
    while "fs_stat" not in env.ops() and time.monotonic() < deadline:
        time.sleep(0.02)

    started = time.monotonic()
    made.close()  # does not wait for the 30 s request, does not time out

    worker.join(5)
    assert time.monotonic() - started < 5 and not worker.is_alive()
    assert outcome and not _alive(proc) and made._proc is None
    assert env.spawns() == 1


def test_a_host_replaced_while_busy_leaves_no_relay_and_its_ports_fail(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host_mod, "LOCK_WAIT_S", 0.2)
    made = env.host()
    env.cfg({"mode": "slow", "on": ["fs_stat"], "delay": 1.5})
    port = env.open_port(made)  # spawns the relay under the slow config
    first = _start_slow_stat(env, made)
    proc = made._proc
    assert proc is not None
    seen = env.ops()

    made.retire()

    assert not _alive(proc)  # killed now, not when the slow stat finished
    first.join(5)
    with pytest.raises(OSError):
        port.write(b"x")
    with pytest.raises(remote.HostError) as caught:
        made.handshake()
    assert caught.value.outcome == "refused"
    assert env.ops() == seen and env.spawns() == 1


def test_close_all_closes_every_host_even_while_one_is_busy(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host_mod, "LOCK_WAIT_S", 0.2)
    busy, idle = env.host(), env.host()
    idle.handshake()
    idle_proc = idle._proc
    _hold_the_lock_with_a_slow_stat(env, busy)
    busy_proc = busy._proc
    assert idle_proc is not None and busy_proc is not None
    monkeypatch.setattr(remote, "_hosts", {"a": (busy, None), "b": (idle, None)})

    remote.close_all()

    assert not _alive(busy_proc) and not _alive(idle_proc)


def test_close_returns_at_once_while_a_request_holds_the_lock_for_its_whole_deadline(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host_mod, "REQUEST_S", 20.0)  # a close that waited would wait this long
    made = env.host()
    env.cfg({"mode": "slow", "on": ["fs_stat"], "delay": 30})
    made.handshake()
    proc = made._proc
    assert proc is not None
    outcome: list[str] = []

    def slow() -> None:
        with pytest.raises(remote.HostError) as caught:
            made.stat_dir("/nowhere")
        outcome.append(caught.value.outcome)

    worker = threading.Thread(target=slow, daemon=True)
    worker.start()
    deadline = time.monotonic() + 5
    while "fs_stat" not in env.ops() and time.monotonic() < deadline:
        time.sleep(0.02)

    started = time.monotonic()
    made.close()
    took = time.monotonic() - started
    worker.join(5)

    assert took < 2.0 and not _alive(proc)
    assert outcome and not worker.is_alive()


def test_a_request_queued_before_a_close_is_refused_and_sends_nothing(env: Env) -> None:
    made = env.host()
    outcome: list[str] = []

    def queued() -> None:
        with pytest.raises(remote.HostError) as caught:
            made.read_file("/r", "a", max_bytes=10)
        outcome.append(caught.value.outcome)

    with made._lock:  # a request holds the lock; ours queues behind it
        waiter = threading.Thread(target=queued, daemon=True)
        waiter.start()
        deadline = time.monotonic() + 5
        while made._waiting < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert made._waiting == 1
        made._closing += 1  # a close began while it waited
    waiter.join(5)
    made._closing -= 1

    assert outcome == ["refused"]
    assert env.spawns() == 0 and env.ops() == []


def test_a_port_closed_while_a_slow_request_holds_the_lock_is_closed_on_the_relay_next(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host_mod, "LOCK_WAIT_S", 0.2)
    made = env.host()
    env.cfg({"mode": "slow", "on": ["fs_stat"], "delay": 0.8})
    port = env.open_port(made)
    first = _start_slow_stat(env, made)

    port.close()  # cannot get the lock: the laptop side is closed at once, the relay owes a close
    first.join(5)
    assert "close" not in env.ops()

    made.stat_dir("/")  # the next request that gets the lock sends the owed close first
    assert env.ops().count("close") == 1
    env.open_port(made)  # the node is free again, not EBUSY


def test_nothing_is_owed_once_the_host_is_torn_down(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host_mod, "LOCK_WAIT_S", 0.2)
    made = env.host()
    env.cfg({"mode": "slow", "on": ["fs_stat"], "delay": 0.8})
    port = env.open_port(made)
    first = _start_slow_stat(env, made)
    port.close()
    first.join(5)

    made.close()
    made.stat_dir("/")  # a new session and a real request: the dead session's handle is not closed
    assert env.ops().count("close") == 0
