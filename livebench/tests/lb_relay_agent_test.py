"""SOLUSDEV-326 P6-T4: the relay agent (stdlib-only, Python 3.8+) that runs on a robot computer.

In-process tests drive ``Relay`` over os.pipe pairs with injected sys/dev/proc roots and an
os.openpty() pair standing in for the serial port; subprocess tests run the BUILT pyz under
the interpreters in $SOLUS_RELAY_PYTHONS (3.8 / 3.10 on the dev box).
"""

import ast
import base64
import fcntl
import hashlib
import json
import os
import select
import shutil
import stat
import struct
import subprocess
import sys
import termios
import threading
import time
from collections.abc import Callable, Iterator
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
from livebench.remote import build
from livebench.remote.relay import relay as relay_mod
from livebench.remote.relay.relay import Relay

NONCE = "0123456789abcdef0123456789abcdef"
SHA = "ab" * 32
PYTHONS: list[Any] = [p for p in os.environ.get("SOLUS_RELAY_PYTHONS", "").split(":") if p]
GIT_ENV = {
    "PATH": os.environ["PATH"],
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


def source(name: str) -> str:
    return resources.files("livebench.remote.relay").joinpath(name).read_text()


# --------------------------------------------------------------------------- static law


@pytest.mark.parametrize("name", ["relay.py", "install.py"])
def test_parses_as_python_38(name: str) -> None:
    ast.parse(source(name), feature_version=(3, 8))


@pytest.mark.parametrize("name", ["relay.py", "install.py"])
def test_only_stdlib_imports_and_no_subprocess(name: str) -> None:
    mods: set[str] = set()
    for node in ast.walk(ast.parse(source(name))):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    assert mods <= set(sys.stdlib_module_names)
    assert not mods & {"subprocess", "socket", "ctypes"}


@pytest.mark.parametrize("name", ["relay.py", "install.py"])
def test_no_builtin_generic_is_subscripted_outside_an_annotation(name: str) -> None:
    tree = ast.parse(source(name))
    annotated: set[int] = set()
    for node in ast.walk(tree):
        notes = []
        if isinstance(node, ast.arg | ast.AnnAssign):
            notes.append(node.annotation)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            notes.append(node.returns)
        for note in notes:
            annotated |= {id(n) for n in ast.walk(note)} if note else set()
    generics = {"list", "dict", "set", "tuple", "frozenset", "type"}
    bad = [
        n.lineno
        for n in ast.walk(tree)
        if isinstance(n, ast.Subscript)
        and isinstance(n.value, ast.Name)
        and n.value.id in generics
        and id(n) not in annotated
    ]
    assert bad == []


# --------------------------------------------------------------------------- the harness


class Wire:
    """A Relay in a thread over two pipes; the test plays the host."""

    def __init__(self, **kw: Any) -> None:
        req_r, self.req = os.pipe()
        self.resp, resp_w = os.pipe()
        self.fds = [req_r, self.req, self.resp, resp_w]
        self.buf = b""
        self.code: int | None = None
        self.n = 0
        self.relay = Relay(req_r, resp_w, **kw)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        self.code = self.relay.serve(NONCE, SHA)

    def line(self) -> str | None:
        end = time.monotonic() + 5.0
        while b"\n" not in self.buf:
            left = end - time.monotonic()
            if left <= 0 or not select.select([self.resp], [], [], left)[0]:
                return None
            chunk = os.read(self.resp, 65536)
            if not chunk:
                return None
            self.buf += chunk
        out, _, self.buf = self.buf.partition(b"\n")
        return out.decode()

    def hello(self) -> list[str]:
        """The hello, skipping any junk a login shell printed before it."""
        while (line := self.line()) is not None:
            if line.startswith("SOLUS-RELAY/1 "):
                return line.split(" ", 2)
        raise AssertionError("no hello")

    def send(self, raw: bytes) -> None:
        os.write(self.req, raw)

    def call(self, op: str, **kw: Any) -> dict[str, Any]:
        self.n += 1
        self.send(json.dumps({"id": self.n, "op": op, **kw}).encode() + b"\n")
        reply = self.line()
        assert reply is not None, "relay went silent"
        out = json.loads(reply)
        assert out["id"] == self.n
        return out  # type: ignore[no-any-return]

    def close_request_side(self) -> None:
        if self.req in self.fds:
            self.fds.remove(self.req)
            os.close(self.req)

    def finish(self) -> int | None:
        self.close_request_side()  # EOF on stdin ends a live relay
        self.thread.join(5)
        for fd in self.fds:
            os.close(fd)
        self.fds = []
        return self.code


@pytest.fixture
def wire() -> Iterator[Callable[..., Wire]]:
    made: list[Wire] = []

    def make(**kw: Any) -> Wire:
        w = Wire(**kw)
        made.append(w)
        return w

    yield make
    for w in made:
        w.finish()


@pytest.fixture
def pty() -> Iterator[tuple[int, int, str]]:
    master, slave = os.openpty()
    yield master, slave, os.ttyname(slave)
    os.close(master)
    os.close(slave)


def usb_tree(tmp: Path, slave_path: str) -> dict[str, Path]:
    name = "ttyUSB0"
    """A /sys + /dev fixture shaped like a real USB serial adapter."""
    sysr, dev = tmp / "sys", tmp / "dev"
    usbdev = sysr / "devices/pci0/usb1/1-1"
    iface = usbdev / "1-1:1.0"
    (iface / name).mkdir(parents=True)
    (usbdev / "power").mkdir()
    (usbdev / "power/connected_duration").write_text("1234\n")
    for key, val in {
        "idVendor": "0403",
        "idProduct": "6001",
        "serial": "A1B2",
        "manufacturer": "FTDI",
        "product": "FT232R USB UART",
    }.items():
        (usbdev / key).write_text(val + "\n")
    tty = sysr / "class/tty" / name
    tty.mkdir(parents=True)
    (tty / "device").symlink_to(iface / name)
    dev.mkdir(exist_ok=True)
    (dev / name).symlink_to(slave_path)
    byid = dev / "serial/by-id"
    byid.mkdir(parents=True, exist_ok=True)
    (byid / f"usb-FTDI_Test-if00-{name}").symlink_to(f"../../{name}")
    return {"sys": sysr, "dev": dev, "usbdev": usbdev}


@pytest.fixture
def port(
    wire: Callable[..., Wire], pty: tuple[int, int, str], tmp_path: Path
) -> tuple[Wire, int, str, dict[str, Path]]:
    master, _slave, path = pty
    t = usb_tree(tmp_path, path)
    w = wire(sys_root=str(t["sys"]), dev_root=str(t["dev"]), proc_root=str(tmp_path / "proc"))
    w.hello()
    return w, master, str(t["dev"] / "ttyUSB0"), t


# --------------------------------------------------------------------------- protocol


def test_hello_carries_nonce_versions_and_clocks(wire: Callable[..., Wire]) -> None:
    w = wire()
    proto, nonce, payload = w.hello()
    info = json.loads(payload)
    assert (proto, nonce) == ("SOLUS-RELAY/1", NONCE)
    assert info["v"] == 1
    assert info["py"] == [sys.version_info.major, sys.version_info.minor, sys.version_info.micro]
    assert info["sha"] == SHA
    assert abs(info["time_ns"] - time.time_ns()) < 5_000_000_000
    assert info["mono_ns"] > 0


def test_ping_unknown_op_then_bye(wire: Callable[..., Wire]) -> None:
    w = wire()
    w.hello()
    ping = w.call("ping")
    assert ping["ok"] is True and ping["time_ns"] > 0 and ping["mono_ns"] > 0
    assert w.call("nope") == {"id": 2, "ok": False, "error": "unsupported"}
    assert w.call("bye")["ok"] is True
    assert w.finish() == 0


def test_bad_arguments_are_an_error_reply_not_a_crash(wire: Callable[..., Wire]) -> None:
    w = wire()
    w.hello()
    assert w.call("read", h="x", n=1, t=0)["error"] == "bad_args"
    assert w.call("ping")["ok"] is True


@pytest.mark.parametrize(
    "raw", [b"not json\n", b"[1]\n", b'{"id": "x", "op": "ping"}\n', b'{"id": 1}\n']
)
def test_protocol_violation_ends_the_relay(wire: Callable[..., Wire], raw: bytes) -> None:
    w = wire()
    w.hello()
    w.send(raw)
    assert w.finish() == 4


def test_oversize_request_line_ends_the_relay(wire: Callable[..., Wire]) -> None:
    w = wire()
    w.hello()
    w.send(b"x" * (relay_mod.MAX_LINE + 1))
    assert w.finish() == 4


def test_idle_and_stdin_eof_end_the_relay(wire: Callable[..., Wire]) -> None:
    idle = wire(idle=0.2)
    idle.hello()
    idle.thread.join(2)  # stdin is still open: only the idle limit can end it
    assert not idle.thread.is_alive() and idle.code == 0
    assert idle.finish() == 0
    eof = wire()
    eof.hello()
    eof.close_request_side()
    assert eof.finish() == 0


def test_requests_are_answered_strictly_in_order(wire: Callable[..., Wire]) -> None:
    w = wire()
    w.hello()
    w.send(b'{"id":1,"op":"ping"}\n{"id":2,"op":"ping"}\n{"id":3,"op":"ping"}\n')
    assert [json.loads(w.line() or "")["id"] for _ in range(3)] == [1, 2, 3]


# --------------------------------------------------------------------------- serial ports


def test_list_reports_a_usb_adapter_like_pyserial(
    port: tuple[Wire, int, str, dict[str, Path]],
) -> None:
    w, _m, dev_path, t = port
    (t["sys"] / "class/tty/ttyS0").mkdir()  # not a USB serial name: ignored
    (t["usbdev"] / "serial").write_text("A\x07B\n")  # control chars: dropped
    (t["usbdev"] / "product").write_text("p" * 129)  # too long: dropped
    ports = w.call("list")["ports"]
    assert len(ports) == 1
    p = ports[0]
    assert (p["name"], p["path"], p["vid"], p["pid"]) == ("ttyUSB0", dev_path, "0403", "6001")
    assert p["manufacturer"] == "FTDI" and p["location"] == "1-1"
    assert "serial" not in p and "product" not in p
    assert p["connected_ms"] == [1234] and p["by_id"] == "usb-FTDI_Test-if00-ttyUSB0"
    st = os.stat(dev_path)
    assert p["node"] == {"rdev": st.st_rdev, "ino": st.st_ino, "ctime_ns": st.st_ctime_ns}


def test_open_refuses_an_unlisted_path_and_a_non_character_node(
    port: tuple[Wire, int, str, dict[str, Path]],
) -> None:
    w, _m, _p, t = port
    assert w.call("open", path="/dev/null")["error"] == "not_listed"
    (t["sys"] / "class/tty/ttyACM0").mkdir()
    (t["sys"] / "class/tty/ttyACM0/device").symlink_to(t["usbdev"] / "1-1:1.0")
    (t["dev"] / "ttyACM0").write_text("regular file")
    assert w.call("open", path=str(t["dev"] / "ttyACM0"))["error"] == "not_char"


def test_open_makes_the_port_raw_with_hupcl_cleared(
    port: tuple[Wire, int, str, dict[str, Path]], pty: tuple[int, int, str]
) -> None:
    w, _m, dev_path, _t = port
    _master, slave, _ = pty
    before = termios.tcgetattr(slave)
    before[2] |= termios.HUPCL
    termios.tcsetattr(slave, termios.TCSANOW, before)
    assert before[3] & termios.ICANON
    opened = w.call("open", path=dev_path)
    assert opened["ok"] is True and opened["node"]["rdev"] == os.stat(dev_path).st_rdev
    iflag, oflag, cflag, lflag = termios.tcgetattr(slave)[:4]
    assert not lflag & (termios.ICANON | termios.ECHO | termios.ISIG)
    assert not oflag & termios.OPOST and not iflag & (termios.ICRNL | termios.IXON)
    assert not cflag & termios.HUPCL and cflag & termios.CSIZE == termios.CS8


def test_open_is_busy_when_a_same_user_process_has_the_node_open(
    port: tuple[Wire, int, str, dict[str, Path]], pty: tuple[int, int, str], tmp_path: Path
) -> None:
    w, _m, dev_path, _t = port
    fd_dir = tmp_path / "proc/4242/fd"
    fd_dir.mkdir(parents=True)
    (fd_dir / "3").symlink_to(pty[2])
    assert w.call("open", path=dev_path)["error"] == "busy"


def test_a_second_open_of_the_same_port_is_busy_and_close_frees_it(
    port: tuple[Wire, int, str, dict[str, Path]],
) -> None:
    w, _m, dev_path, _t = port
    h = w.call("open", path=dev_path)["h"]
    assert w.call("open", path=dev_path)["error"] == "busy"
    assert w.call("close", h=h)["ok"] is True
    assert w.call("read", h=h, n=1, t=0)["error"] == "bad_handle"
    assert w.call("open", path=dev_path)["ok"] is True


def test_handle_limit(
    port: tuple[Wire, int, str, dict[str, Path]], monkeypatch: pytest.MonkeyPatch
) -> None:
    w, _m, dev_path, _t = port
    monkeypatch.setattr(relay_mod, "MAX_HANDLES", 0)
    assert w.call("open", path=dev_path)["error"] == "too_many"


def test_standard_baud_rate_through_termios(
    port: tuple[Wire, int, str, dict[str, Path]], pty: tuple[int, int, str]
) -> None:
    w, _m, dev_path, _t = port
    h = w.call("open", path=dev_path)["h"]
    assert w.call("baud", h=h, rate=115200)["ok"] is True
    assert termios.tcgetattr(pty[1])[5] == termios.B115200


def test_nonstandard_baud_rate_through_termios2(
    port: tuple[Wire, int, str, dict[str, Path]], pty: tuple[int, int, str]
) -> None:
    w, _m, dev_path, _t = port
    h = w.call("open", path=dev_path)["h"]
    assert w.call("baud", h=h, rate=250000)["ok"] is True
    raw = fcntl.ioctl(pty[1], 0x802C542A, bytes(44))  # TCGETS2
    assert struct.unpack("IIIIB19sII", raw)[-2:] == (250000, 250000)


def test_nonstandard_baud_is_refused_off_asm_generic_machines(
    port: tuple[Wire, int, str, dict[str, Path]], monkeypatch: pytest.MonkeyPatch
) -> None:
    w, _m, dev_path, _t = port
    monkeypatch.setattr(w.relay, "machine", "mips")
    h = w.call("open", path=dev_path)["h"]
    assert w.call("baud", h=h, rate=250000)["error"] == "unsupported"
    assert w.call("baud", h=h, rate=9600)["ok"] is True


def test_read_returns_what_arrived_by_the_timeout_and_buffers_the_rest(
    port: tuple[Wire, int, str, dict[str, Path]],
) -> None:
    w, master, dev_path, _t = port
    h = w.call("open", path=dev_path)["h"]
    os.write(master, b"ab")
    start = time.monotonic()
    got = w.call("read", h=h, n=4, t=0.3)
    assert base64.b64decode(got["data"]) == b"ab" and time.monotonic() - start >= 0.25
    os.write(master, b"cdef")
    start = time.monotonic()
    got = w.call("read", h=h, n=4, t=5)
    assert base64.b64decode(got["data"]) == b"cdef" and time.monotonic() - start < 2
    assert base64.b64decode(w.call("read", h=h, n=4, t=0)["data"]) == b""
    assert w.call("read", h=h, n=4, t=6)["error"] == "bad_args"
    assert w.call("read", h=h, n=65537, t=0)["error"] == "bad_args"


def test_readline_stops_at_newline_or_max_and_keeps_the_remainder(
    port: tuple[Wire, int, str, dict[str, Path]],
) -> None:
    w, master, dev_path, _t = port
    h = w.call("open", path=dev_path)["h"]
    os.write(master, b"hello\nrest")
    assert base64.b64decode(w.call("readline", h=h, max=100, t=1)["data"]) == b"hello\n"
    assert base64.b64decode(w.call("read", h=h, n=4, t=1)["data"]) == b"rest"
    os.write(master, b"abcdef\n")
    assert base64.b64decode(w.call("readline", h=h, max=3, t=1)["data"]) == b"abc"


def test_write_flush_and_the_size_cap(port: tuple[Wire, int, str, dict[str, Path]]) -> None:
    w, master, dev_path, _t = port
    h = w.call("open", path=dev_path)["h"]
    sent = w.call("write", h=h, data=base64.b64encode(b"\x00\x01hi\r\n").decode())
    assert sent["ok"] is True and sent["n"] == 6
    assert w.call("flush", h=h)["ok"] is True
    assert os.read(master, 100) == b"\x00\x01hi\r\n"
    big = base64.b64encode(bytes(65537)).decode()
    assert w.call("write", h=h, data=big)["error"] == "bad_args"


# --------------------------------------------------------------------------- the file ops


def test_fs_stat_resolves_symlinks(wire: Callable[..., Wire], tmp_path: Path) -> None:
    real = tmp_path.resolve() / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    w = wire()
    w.hello()
    assert w.call("fs_stat", path=str(tmp_path / "link")) == {
        "id": 1,
        "ok": True,
        "realpath": str(real),
        "dir": True,
        "holds_home": False,
    }
    assert w.call("fs_stat", path=str(real / "missing"))["dir"] is False


def test_fs_stat_says_whether_the_folder_is_or_holds_the_login_home(
    wire: Callable[..., Wire], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pattern checks cannot see a home that lives off /home; the relay knows its own."""
    base = tmp_path.resolve()
    home = base / "mnt" / "nvme" / "pi"
    (home / "ws").mkdir(parents=True)
    (base / "home").mkdir()
    (base / "home" / "pi").symlink_to(home)
    monkeypatch.setenv("HOME", str(base / "home" / "pi"))  # the login names the link
    w = wire()
    w.hello()
    held = {
        str(home): True,  # the home itself
        str(base / "home" / "pi"): True,  # a link to it
        str(base / "mnt"): True,  # a parent of it
        "/": True,
        str(home / "ws"): False,  # a folder inside it
        str(base / "home"): False,  # a sibling that only contains the link
    }
    for path, expected in held.items():
        reply = w.call("fs_stat", path=path)
        assert reply["holds_home"] is expected, path


def test_the_home_is_matched_by_file_identity_not_by_path_text(tmp_path: Path) -> None:
    """Case, Unicode form and bind mounts name the same folder by other text; a link stands in."""
    base = tmp_path.resolve()
    home = base / "vol" / "pi"
    (home / "ws").mkdir(parents=True)
    (base / "alias").symlink_to(home)
    (base / "valias").symlink_to(base / "vol")
    same = relay_mod.same_file_up_the_tree
    assert same(str(base / "alias"), str(home))  # the home by another name
    assert same(str(base / "valias"), str(home))  # a parent of it by another name
    assert not same(str(home / "ws"), str(home))
    assert not same(str(base / "missing"), str(home))


@pytest.fixture
def tree(wire: Callable[..., Wire], tmp_path: Path) -> tuple[Wire, Path]:
    root = tmp_path.resolve() / "root"
    (root / "real").mkdir(parents=True)
    (root / "real/f.txt").write_text("hello")
    (root / "link").symlink_to(root / "real")
    (root / "flink.txt").symlink_to(root / "real/f.txt")
    w = wire()
    w.hello()
    return w, root


def test_fs_read_returns_bytes_and_sha(tree: tuple[Wire, Path]) -> None:
    w, root = tree
    out = w.call("fs_read", root=str(root), rel="real/f.txt", max=100)
    assert base64.b64decode(out["data"]) == b"hello"
    assert out["sha256"] == hashlib.sha256(b"hello").hexdigest()


@pytest.mark.parametrize("rel", ["link/f.txt", "flink.txt"])
def test_fs_read_never_follows_a_symlink(tree: tuple[Wire, Path], rel: str) -> None:
    w, root = tree
    out = w.call("fs_read", root=str(root), rel=rel, max=100)
    assert out["ok"] is False and "data" not in out


@pytest.mark.parametrize(
    "rel",
    ["../x", "real/../real/f.txt", "./real", "a//b", "/abs", "", "a\x00b", "x" * 256, "d/" * 33],
)
def test_fs_read_rejects_bad_relative_paths(tree: tuple[Wire, Path], rel: str) -> None:
    w, root = tree
    assert w.call("fs_read", root=str(root), rel=rel, max=100)["error"] == "bad_path"


def test_fs_read_rejects_a_root_that_is_not_absolute_and_normalised(
    tree: tuple[Wire, Path],
) -> None:
    w, root = tree
    for bad in ("real", str(root) + "/real/..", str(root) + "/"):
        assert w.call("fs_read", root=bad, rel="f.txt", max=100)["error"] == "bad_path"


def test_fs_read_size_cap_and_regular_files_only(tree: tuple[Wire, Path]) -> None:
    w, root = tree
    assert w.call("fs_read", root=str(root), rel="real/f.txt", max=4)["error"] == "too_big"
    assert w.call("fs_read", root=str(root), rel="real", max=100)["ok"] is False
    os.mkfifo(root / "fifo")
    assert w.call("fs_read", root=str(root), rel="fifo", max=100)["error"] == "not_regular"


def test_fs_write_replaces_atomically_with_a_backup_and_keeps_the_mode(
    tree: tuple[Wire, Path],
) -> None:
    w, root = tree
    target = root / "real/f.txt"
    target.chmod(0o640)
    new = base64.b64encode(b"HELLO WORLD").decode()
    out = w.call(
        "fs_write",
        root=str(root),
        rel="real/f.txt",
        data=new,
        expect_sha256=hashlib.sha256(b"hello").hexdigest(),
    )
    assert out["ok"] is True and out["sha256"] == hashlib.sha256(b"HELLO WORLD").hexdigest()
    assert target.read_bytes() == b"HELLO WORLD"
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
    assert (root / "real" / out["backup"]).read_bytes() == b"hello"
    assert out["backup"].startswith("f.txt.solus-backup-") and out["backup"].endswith("Z")
    assert sorted(p.name for p in (root / "real").iterdir()) == sorted(["f.txt", out["backup"]])


def test_fs_write_refuses_a_stale_sha_and_changes_nothing(tree: tuple[Wire, Path]) -> None:
    w, root = tree
    out = w.call(
        "fs_write",
        root=str(root),
        rel="real/f.txt",
        data=base64.b64encode(b"x").decode(),
        expect_sha256="0" * 64,
    )
    assert out == {"id": 1, "ok": False, "error": "stale"}
    assert [p.name for p in (root / "real").iterdir()] == ["f.txt"]
    assert (root / "real/f.txt").read_text() == "hello"


def test_fs_write_never_follows_a_symlink(tree: tuple[Wire, Path]) -> None:
    w, root = tree
    sha = hashlib.sha256(b"hello").hexdigest()
    for rel in ("link/f.txt", "flink.txt"):
        out = w.call(
            "fs_write",
            root=str(root),
            rel=rel,
            data=base64.b64encode(b"x").decode(),
            expect_sha256=sha,
        )
        assert out["ok"] is False
    assert (root / "real/f.txt").read_text() == "hello"


def put(w: Wire, root: Path, rel: str, data: bytes, old: bytes) -> dict[str, Any]:
    return w.call(
        "fs_write",
        root=str(root),
        rel=rel,
        data=base64.b64encode(data).decode(),
        expect_sha256=hashlib.sha256(old).hexdigest(),
    )


def test_fs_read_answers_not_regular_for_a_tty_without_opening_it_or_taking_it_as_ctty(
    pty: tuple[int, int, str],
) -> None:
    code = (
        "import sys\n"
        "from livebench.remote.relay import relay\n"
        "dirfd = relay.open_dir(['dev', 'pts'])\n"
        "try:\n"
        "    relay.read_plain_file(dirfd, sys.argv[1], 10)\n"
        "except relay.RequestError as exc:\n"
        "    print(exc.code)\n"
        "print(open('/proc/self/stat').read().rsplit(')', 1)[1].split()[4])\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code, os.path.basename(pty[2])],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        start_new_session=True,
    )
    assert done.stdout.split() == ["not_regular", "0"], done.stderr


def test_a_fifo_is_refused_without_being_opened(tree: tuple[Wire, Path]) -> None:
    w, root = tree
    fifo = root / "fifo"
    os.mkfifo(fifo)
    writer = threading.Thread(target=lambda: os.close(os.open(fifo, os.O_WRONLY)), daemon=True)
    writer.start()
    time.sleep(0.1)
    try:
        assert w.call("fs_read", root=str(root), rel="fifo", max=10)["error"] == "not_regular"
        assert put(w, root, "fifo", b"x", b"")["error"] == "not_regular"
        assert writer.is_alive()  # nobody opened the read side
    finally:
        os.close(os.open(fifo, os.O_RDONLY | os.O_NONBLOCK))
        writer.join(2)


def test_a_hard_linked_file_is_refused(tree: tuple[Wire, Path]) -> None:
    w, root = tree
    os.link(root / "real/f.txt", root / "second.txt")
    assert w.call("fs_read", root=str(root), rel="second.txt", max=100)["error"] == "linked"
    assert put(w, root, "second.txt", b"x", b"hello")["error"] == "linked"


def test_fs_read_max_is_capped_so_the_reply_fits_one_line(tree: tuple[Wire, Path]) -> None:
    w, root = tree
    cap = relay_mod.READ_MAX
    assert 4 * cap // 3 + 1024 <= relay_mod.MAX_LINE
    assert w.call("fs_read", root=str(root), rel="real/f.txt", max=cap + 1)["error"] == "bad_args"


@pytest.mark.parametrize(
    ("root", "rel"),
    [
        ("/proc/self", "environ"),
        ("/sys", "kernel/x"),
        ("/dev", "null"),
        ("/", "proc/self/environ"),
        ("/home/u/.ssh", "authorized_keys"),
        ("/home/u", ".gnupg/key"),
        ("/home/u", "d/.solus/agent/x.pyz"),
    ],
)
def test_the_relay_refuses_secret_and_system_paths_on_its_own(
    wire: Callable[..., Wire], root: str, rel: str
) -> None:
    w = wire()
    w.hello()
    assert w.call("fs_read", root=root, rel=rel, max=10)["error"] == "bad_path"
    assert put(w, Path(root), rel, b"x", b"")["error"] == "bad_path"


@pytest.mark.parametrize(
    ("root", "rel"),
    [
        ("/home/u", f"{d}/x")
        for d in (".aws", ".azure", ".kube", ".docker", ".password-store", ".netrc")
    ]
    + [("/home/u", f"d/{d}") for d in (".git-credentials", ".pgpass", ".npmrc", ".pypirc")]
    + [
        ("/home/u", ".config/gcloud/x"),
        ("/home/u/.config", "gh/hosts.yml"),
        ("/home/u/.config/gcloud", "x"),
        ("/home/u", ".local/share/keyrings/login.keyring"),
        ("/home/u/.local", "share/keyrings/x"),
        # automated review 2026-11-20: more stores of secrets
        ("/home/u", ".cargo/credentials.toml"),
        ("/home/u", ".vault-token"),
        ("/home/u", ".terraform.d/credentials.tfrc.json"),
        ("/home/u", ".config/git/credentials"),
        ("/home/u", ".config/rclone/rclone.conf"),
        ("/home/u", ".config/google-chrome/Default/Cookies"),
        ("/home/u", ".mozilla/firefox/p/cookies.sqlite"),
        ("/home/u", ".local/share/fish/fish_history"),
        ("/home/u", ".bash_history"),
        ("/home/u", ".zsh_history"),
        # automated review 2026-11-20: a case-insensitive volume opens .SSH as .ssh
        ("/home/u", ".SSH/id_ed25519"),
        ("/home/u", ".Config/GH/hosts.yml"),
        ("/home/u", ".config/bravesoftware/x"),
    ],
)
def test_the_relay_refuses_more_credential_stores_for_read_and_write(
    wire: Callable[..., Wire], root: str, rel: str
) -> None:
    w = wire()
    w.hello()
    assert w.call("fs_read", root=root, rel=rel, max=10)["error"] == "bad_path"
    assert put(w, Path(root), rel, b"x", b"")["error"] == "bad_path"


@pytest.mark.parametrize(
    ("root", "rel"),
    [("/home/u", f) for f in (".bashrc", ".bash_profile", ".bash_login", ".profile")]
    + [("/home/u", f) for f in (".zshrc", ".zprofile", ".zshenv", ".zlogin")]
    + [("/home/u", ".config/autostart/x.desktop"), ("/home/u/.config", "systemd/user/x.service")]
    # automated review 2026-11-20: git runs hooks and config; direnv, venvs and .pth run code
    + [("/home/u/repo", ".git/hooks/pre-commit"), ("/home/u/repo/.git", "config")]
    + [("/home/u", f) for f in (".gitconfig", ".bash_logout", ".zlogout", ".xprofile")]
    + [("/home/u", f) for f in (".xsessionrc", ".pam_environment", "p/.envrc")]
    + [("/home/u/p", "venv/bin/activate"), ("/home/u/p", "lib/site-packages/evil.pth")]
    + [("/home/u", ".local/bin/x"), ("/home/u", ".local/share/systemd/user/x.service")]
    + [("/home/u", ".config/fish/config.fish"), ("/home/u", ".config/environment.d/x.conf")]
    # automated review 2026-11-20: Python start-up files, any letter case, bare repos, hook dirs
    + [("/home/u/p", "lib/site-packages/sitecustomize.py"), ("/home/u", "p/usercustomize.py")]
    + [("/home/u/p", "venv/bin/Activate"), ("/home/u/p", "lib/X.PTH")]
    + [("/srv/git", "robot.git/hooks/post-receive"), ("/home/u/p", ".githooks/pre-commit")]
    + [("/home/u/p", ".husky/pre-commit")]
    + [("/home/u/p", ".GIT/hooks/x"), ("/home/u", ".BashRC"), ("/home/u", ".Local/Bin/x")],
)
def test_the_relay_refuses_writes_that_would_persist_but_still_reads_them(
    wire: Callable[..., Wire], root: str, rel: str
) -> None:
    w = wire()
    w.hello()
    assert put(w, Path(root), rel, b"x", b"")["error"] == "bad_path"
    assert w.call("fs_read", root=root, rel=rel, max=10)["error"] != "bad_path"


@pytest.mark.parametrize(
    ("root", "rel"),
    [
        ("/home/u", ".github/workflows/ci.yml"),
        ("/home/u", "p/.config/gh2/x"),
        ("/home/u", ".local/share/x"),
    ],
)
def test_the_relay_still_reads_ordinary_dot_directories(
    wire: Callable[..., Wire], root: str, rel: str
) -> None:
    w = wire()
    w.hello()
    assert w.call("fs_read", root=root, rel=rel, max=10)["error"] != "bad_path"


def test_two_writes_in_the_same_second_keep_distinct_backups(
    tree: tuple[Wire, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    w, root = tree
    monkeypatch.setattr(relay_mod, "utc_stamp", lambda: "20260101T000000Z")
    first = put(w, root, "real/f.txt", b"two", b"hello")
    second = put(w, root, "real/f.txt", b"three", b"two")
    assert first["ok"] and second["ok"] and first["backup"] != second["backup"]
    assert (root / "real" / first["backup"]).read_bytes() == b"hello"
    assert (root / "real" / second["backup"]).read_bytes() == b"two"


def test_fs_write_keeps_the_group_of_the_file(tree: tuple[Wire, Path]) -> None:
    other = [g for g in os.getgroups() if g != os.getegid()]
    if not other:
        pytest.skip("the user has no secondary group")
    w, root = tree
    target = root / "real/f.txt"
    os.chown(target, -1, other[0])
    assert put(w, root, "real/f.txt", b"new", b"hello")["ok"] is True
    assert target.stat().st_gid == other[0]


def test_fs_stat_refuses_what_fs_read_refuses(wire: Callable[..., Wire], tmp_path: Path) -> None:
    w = wire()
    w.hello()
    for path in ("/home/u/.ssh", "/home/u/.config/gcloud/x", "/proc/self"):
        assert w.call("fs_stat", path=path)["error"] == "bad_path", path
    (tmp_path / ".ssh").mkdir()
    (tmp_path / "keys").symlink_to(tmp_path / ".ssh")
    assert w.call("fs_stat", path=str(tmp_path / "keys"))["error"] == "bad_path"
    assert w.call("fs_stat", path=str(tmp_path))["dir"] is True


def test_remote_urls_lose_every_credential() -> None:
    def url(text: str) -> str | None:
        return relay_mod.remote_url(f'[remote "origin"]\n\turl = {text}\n')

    # automated review 2026-11-20: what precedes "://" must be a scheme name
    for leak in ("a:secret@host://x/y", "tok@host://x/y", "1http://h/r", "ht tp://h/r"):
        assert url(leak) is None, leak
    assert url("git+ssh://git@host/r.git") == "git+ssh://host/r.git"
    # doc verification 2026-11-20: scp form keeps only the git user, and an @ in its path fails
    assert url("TOKEN@host.example:o/r.git") == "host.example:o/r.git"
    assert url("oauth2:tok@gitlab.com:g/r.git") == "gitlab.com:g/r.git"  # as the local fork answers
    assert url("git@host.example:o/r.git") == "git@host.example:o/r.git"
    for leak in ("git@host:o/r@glpat-SECRET", "tok@host:o/r@x", "pi@host"):
        assert url(leak) is None, leak

    assert url("https://user:p@ss@host.example/r.git") == "https://host.example/r.git"
    assert url("https://h.example/r.git?private_token=glpat-SECRET#x") == "https://h.example/r.git"
    assert url("git@github.com:o/r.git") == "git@github.com:o/r.git"
    assert url("https://u:t@h.example:8443/r?x#y") == "https://h.example:8443/r"
    assert url("ssh://git@[::1]:22/r.git") == "ssh://[::1]:22/r.git"
    for secret in ("pa#ss", "pa?ss", "pa/ss", "pa#s?s/x"):
        got = url(f"https://user:{secret}@host.example/r.git")
        assert got is None or "user" not in got and "pa" not in got
    assert url("https://user:pa#ss@host/r") == "https://host/r"
    assert url("https://user:pa/ss@host/r") is None
    assert url("https://ho st/r") is None
    for leak in (
        "https://user:1234/s3cr3t@host.example/r.git",
        "https://tok/en@host.example/r.git",
        "https://tok#en/x@host.example/r.git",
        "https://user:12#ss/x@host/r",
        "file:///srv/git/r.git",  # fails closed: no host, so the fact is dropped
        "https://host.example/r.git ; oauth2:glpat-SECRET",
        "https://host.example/r.git token=glpat-SECRET",
    ):
        assert url(leak) is None, leak
    for tail in ("?t=/glpat-SECRET", "#/glpat-SECRET"):
        assert url(f"https://host.example{tail}") == "https://host.example"
    assert url("https://u:t@host.example?x=/glpat-SECRET") == "https://host.example"


def test_flush_times_out_instead_of_blocking_on_a_stuck_port(
    port: tuple[Wire, int, str, dict[str, Path]], monkeypatch: pytest.MonkeyPatch
) -> None:
    w, _m, dev_path, _t = port
    h = w.call("open", path=dev_path)["h"]
    monkeypatch.setattr(relay_mod, "MAX_WAIT", 0.2)
    monkeypatch.setattr(relay_mod, "out_queue", lambda fd: 1)
    start = time.monotonic()
    assert w.call("flush", h=h)["error"] == "timeout"
    assert time.monotonic() - start < 3


def test_a_termios_failure_is_a_coded_error_not_internal(
    port: tuple[Wire, int, str, dict[str, Path]], monkeypatch: pytest.MonkeyPatch
) -> None:
    w, _m, dev_path, _t = port
    h = w.call("open", path=dev_path)["h"]

    def boom(fd: int) -> None:
        raise termios.error(5, "Input/output error")

    monkeypatch.setattr(termios, "tcgetattr", boom)
    assert w.call("baud", h=h, rate=9600)["error"] == "tty_error"


def test_a_holder_is_detected_before_the_node_is_opened(
    port: tuple[Wire, int, str, dict[str, Path]],
    pty: tuple[int, int, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    w, _m, dev_path, _t = port
    fd_dir = tmp_path / "proc/4242/fd"
    fd_dir.mkdir(parents=True)
    (fd_dir / "3").symlink_to(pty[2])
    opened: list[str] = []
    real_open = os.open

    def spy(path: Any, *args: Any, **kw: Any) -> int:
        opened.append(str(path))
        return real_open(path, *args, **kw)

    monkeypatch.setattr(os, "open", spy)
    assert w.call("open", path=dev_path)["error"] == "busy"
    assert pty[2] not in opened


def test_the_relay_refuses_to_run_as_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert relay_mod.main(["/x/" + SHA + ".pyz", NONCE]) == relay_mod.EXIT_ROOT


# --------------------------------------------------------------------------- find_code


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=cwd, env=GIT_ENV, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def make_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    (path / "a.txt").write_text("one\n")
    (path / "sub").mkdir()
    (path / "sub/b.txt").write_text("two\n")
    time.sleep(0.05)  # keep git from smudging the index entries as racily clean
    git(path, "add", ".")
    git(path, "commit", "-q", "-m", "init")
    git(path, "remote", "add", "origin", "https://example.invalid/team/robot.git")
    return path


def test_find_code_reads_git_facts_from_files_only(
    wire: Callable[..., Wire], tmp_path: Path
) -> None:
    roots = tmp_path.resolve() / "roots"
    repo = make_repo(roots / "robot")
    ws = roots / "ws"
    (ws / "src/pkg").mkdir(parents=True)
    (ws / "src/pkg/package.xml").write_text("<package/>")
    (roots / "plain").mkdir()
    w = wire(proc_root=str(tmp_path / "noproc"), systemd_dirs=())
    w.hello()
    found = {
        e["path"]: e for e in w.call("find_code", roots=[str(roots)], depth=2, max=64)["found"]
    }
    assert set(found) == {str(repo), str(ws)}
    facts = found[str(repo)]["git"]
    assert facts == {
        "branch": "main",
        "commit": git(repo, "rev-parse", "HEAD"),
        "remote": "https://example.invalid/team/robot.git",
        "dirty": False,
    }
    assert found[str(ws)]["ros"] is True and found[str(ws)]["git"] is None
    # packed refs still resolve; a changed tracked file is dirty; v4 index is unknown
    git(repo, "pack-refs", "--all")
    (repo / "a.txt").write_text("changed size\n")
    again = w.call("find_code", roots=[str(roots)], depth=2, max=64)["found"]
    robot = next(e for e in again if e["path"] == str(repo))
    assert robot["git"]["commit"] == facts["commit"] and robot["git"]["dirty"] is True
    git(repo, "checkout", "-q", "--", "a.txt")
    git(repo, "update-index", "--index-version", "4")
    v4 = next(
        e
        for e in w.call("find_code", roots=[str(roots)], depth=2, max=64)["found"]
        if e["path"] == str(repo)
    )
    assert v4["git"]["dirty"] is None


def test_find_code_never_walks_a_root_that_is_or_runs_through_a_link(
    wire: Callable[..., Wire], tmp_path: Path
) -> None:
    """P6-T8 review: a root inside an approved folder that is a link (or runs through one) would
    take the walk out of the folder; such a root is skipped, a real one is walked."""
    base = tmp_path.resolve()
    outside = base / "outside"
    secret_repo = make_repo(outside / "private")
    approved = base / "approved"
    approved.mkdir()
    (approved / "link").symlink_to(outside)
    real_repo = make_repo(approved / "robot")
    w = wire(proc_root=str(base / "noproc"), systemd_dirs=())
    w.hello()
    for root in (approved / "link", approved / "link" / "private"):
        found = w.call("find_code", roots=[str(root)], depth=2, max=64)["found"]
        assert found == [], root
    found = w.call("find_code", roots=[str(approved)], depth=2, max=64)["found"]
    assert {e["path"] for e in found} == {str(real_repo)}
    assert str(secret_repo) not in str(found)


def test_find_code_takes_systemd_working_directories_and_process_cwds(
    wire: Callable[..., Wire], tmp_path: Path
) -> None:
    base = tmp_path.resolve()
    svc_repo = make_repo(base / "elsewhere/svc")
    proc_repo = make_repo(base / "elsewhere/proc")
    unit_dir = base / "units"
    unit_dir.mkdir()
    (unit_dir / "robot.service").write_text(
        f"[Service]\nWorkingDirectory=-{svc_repo}/sub\nExecStart=/bin/true\n"
    )
    (base / "proc/4242").mkdir(parents=True)
    (base / "proc/4242/cwd").symlink_to(proc_repo)
    (base / "proc/self").symlink_to(base)  # a non-numeric entry must be ignored
    w = wire(proc_root=str(base / "proc"), systemd_dirs=(str(unit_dir),))
    w.hello()
    found = {e["path"]: e["via"] for e in w.call("find_code", roots=[], depth=1, max=64)["found"]}
    assert found == {str(svc_repo): "systemd", str(proc_repo): "proc"}


def test_find_code_bounds(wire: Callable[..., Wire], tmp_path: Path) -> None:
    base = tmp_path.resolve()
    for n in range(3):
        (base / f"r{n}/.git").mkdir(parents=True)
    w = wire(proc_root=str(tmp_path / "noproc"), systemd_dirs=())
    w.hello()
    assert len(w.call("find_code", roots=[str(base)], depth=1, max=2)["found"]) == 2
    assert w.call("find_code", roots=[str(base)], depth=4, max=2)["error"] == "bad_args"
    assert w.call("find_code", roots=["relative"], depth=1, max=2)["error"] == "bad_args"


def test_find_code_computes_facts_only_for_the_entries_it_keeps(
    wire: Callable[..., Wire], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path.resolve()
    for n in range(6):
        (base / f"r{n}/.git").mkdir(parents=True)
    calls: list[str] = []
    real = relay_mod.git_facts

    def counting(repo: str, budget: Any) -> dict[str, Any]:
        calls.append(repo)
        return real(repo, budget)

    monkeypatch.setattr(relay_mod, "git_facts", counting)
    w = wire(proc_root=str(tmp_path / "noproc"), systemd_dirs=())
    w.hello()
    out = w.call("find_code", roots=[str(base)], depth=1, max=1)
    assert len(out["found"]) == 1 and out["truncated"] is True and len(calls) == 1


def test_find_code_stops_at_its_deadline_and_says_so(
    wire: Callable[..., Wire], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path.resolve()
    for n in range(4):
        (base / f"d{n}/sub").mkdir(parents=True)
    monkeypatch.setattr(relay_mod, "FIND_SECONDS", 0.0)
    w = wire(proc_root=str(tmp_path / "noproc"), systemd_dirs=())
    w.hello()
    out = w.call("find_code", roots=[str(base)], depth=3, max=64)
    assert out["ok"] is True and out["found"] == [] and out["truncated"] is True


def test_find_code_budgets_the_ros_walk_and_skips_node_modules(
    wire: Callable[..., Wire], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path.resolve()
    (base / "web/src/node_modules/pkg").mkdir(parents=True)
    (base / "web/src/node_modules/pkg/package.xml").write_text("<package/>")
    w = wire(proc_root=str(tmp_path / "noproc"), systemd_dirs=())
    w.hello()
    assert w.call("find_code", roots=[str(base)], depth=1, max=8)["found"] == []
    monkeypatch.setattr(relay_mod, "SCAN_DIRS_MAX", 1)
    assert w.call("find_code", roots=[str(base)], depth=3, max=8)["truncated"] is True


# --------------------------------------------------------------------------- the built pyz


def run_pyz(python: str, pyz: Path, requests: list[dict[str, Any]]) -> tuple[list[str], int]:
    stdin = "".join(json.dumps(r) + "\n" for r in requests)
    done = subprocess.run(
        [python, "-I", "-S", "-B", str(pyz), NONCE],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin"},
        check=False,
    )
    return done.stdout.splitlines(), done.returncode


@pytest.fixture
def pyz(tmp_path: Path) -> Path:
    built = build.build_agent()
    path = tmp_path / f"{built.sha256}.pyz"
    path.write_bytes(built.pyz)
    return path


UNSET = pytest.param("", marks=pytest.mark.skip(reason="SOLUS_RELAY_PYTHONS unset"))
PYTHON_PARAMS: list[Any] = [sys.executable, *(PYTHONS or [UNSET])]


@pytest.mark.parametrize("python", PYTHON_PARAMS)
def test_built_pyz_speaks_the_protocol_under_each_interpreter(
    python: str, pyz: Path, tmp_path: Path
) -> None:
    repo = make_repo(tmp_path.resolve() / "repo")
    requests = [
        {"id": 1, "op": "ping"},
        {"id": 2, "op": "list"},
        {"id": 3, "op": "fs_stat", "path": str(repo)},
        {"id": 4, "op": "find_code", "roots": [str(repo.parent)], "depth": 1, "max": 8},
        {"id": 5, "op": "bye"},
    ]
    lines, code = run_pyz(python, pyz, requests)
    assert code == 0
    start = next(i for i, ln in enumerate(lines) if ln.startswith("SOLUS-RELAY/1 "))
    proto, nonce, payload = lines[start].split(" ", 2)
    info = json.loads(payload)
    assert (proto, nonce, info["sha"]) == ("SOLUS-RELAY/1", NONCE, pyz.stem)
    replies = [json.loads(ln) for ln in lines[start + 1 :]]
    assert [r["id"] for r in replies] == [1, 2, 3, 4, 5] and all(r["ok"] for r in replies)
    assert isinstance(replies[1]["ports"], list)
    assert replies[3]["found"][0]["git"]["dirty"] is False


def test_built_pyz_exits_3_silently_when_its_name_is_not_its_hash(
    pyz: Path, tmp_path: Path
) -> None:
    wrong = tmp_path / ("0" * 64 + ".pyz")
    shutil.copy(pyz, wrong)
    lines, code = run_pyz(sys.executable, wrong, [{"id": 1, "op": "ping"}])
    assert (lines, code) == ([], 3)


def test_built_pyz_rejects_a_bad_nonce(pyz: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(pyz), "nothex"],
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert (done.stdout, done.returncode) == (b"", 2)


def test_stray_output_from_the_relay_process_cannot_reach_the_protocol_channel() -> None:
    # fd 1 is pointed at fd 2 after the protocol fd is dup'd, so a stray print is stderr.
    code = (
        "import os, sys\n"
        "from livebench.remote.relay import relay\n"
        "proto = relay.detach_stdout()\n"
        "print('stray', flush=True)\n"
        "os.write(proto, b'proto\\n')\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, check=False, timeout=60, text=True
    )
    assert done.stdout == "proto\n" and "stray" in done.stderr
