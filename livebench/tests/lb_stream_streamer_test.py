"""The streamer's control loop over its stdio (P10-03; spec 1.5, 1.7).

The streamer runs in a thread over two `os.pipe` pairs with a scratch `HOME` and
`SSH_CONNECTION` naming 127.0.0.1; the test plays the laptop and checks every robot line
against the laptop's own strict models (`solus_api...link_types`). Each stop path ends it with
its exit code; every refused line ends it with an `error` line and changes nothing; the derived
keys never reach its stdout, and the session key appears there exactly once.
"""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import select
import socket
import stat
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from livebench.stream.robot import encoders, entry, streamer, wire
from livebench.stream.robot import link as link_mod
from solus_api.livebench.robot_link import link_keys
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link.link_types import (
    STREAMER_LINE,
    StreamerCounters,
    StreamerHello,
)
from solus_api.livebench.robot_link.link_wire import (
    CONTROL_CHANNEL,
    DatagramSender,
    DatagramType,
    InnerHeader,
    open_datagram,
    pack_hello,
)

NONCE = "0123456789abcdef0123456789abcdef"
SHA = "ab" * 32
LINK_HEX = "5011d0c0ffee0042"
SALT = bytes(range(32))
OPEN: dict[str, Any] = {
    "op": "open", "link_id": LINK_HEX, "laptop_salt": SALT.hex(), "carrier": "udp",
    "want": [], "cams": [], "images": [], "can": [], "lib": None,
}  # fmt: skip
OFFER = {"op": "offer", "ros": {"distro": "jazzy", "domain": None, "rmw": None, "workspace": None}}


_ST_TRIAL = encoders.trial_encoder  # the real trial runs a real encoder: opt-in tests only


def _st_untried(_choice: encoders.EncoderChoice, _deadline: float) -> bool:
    return True  # a present encoder counts as working, as before the trial existed


class _StLaptop:
    """The laptop's side of one streamer running in a thread over two pipes. No real encoder
    runs: unless the test put its own trial in, a present encoder counts as working."""

    def __init__(self, mode: str = "link") -> None:
        self.untried = encoders.trial_encoder is _ST_TRIAL
        if self.untried:
            setattr(encoders, "trial_encoder", _st_untried)  # noqa: B010 - a module's function
        self.in_r, self.in_w = os.pipe()
        self.out_r, self.out_w = os.pipe()
        self.code: int | None = None
        self.raw = b""
        self.buf = b""
        self.thread = threading.Thread(target=self._run, args=(mode,), daemon=True)
        self.thread.start()

    def _run(self, mode: str) -> None:
        self.code = streamer.serve_stream(NONCE, mode, SHA, self.in_r, self.out_w)

    def _fill(self, need: int, seconds: float) -> bool:
        end = time.monotonic() + seconds
        while len(self.buf) < need:
            left = end - time.monotonic()
            if left <= 0 or not select.select([self.out_r], [], [], left)[0]:
                return False
            chunk = os.read(self.out_r, 1 << 20)
            if not chunk:
                return False
            self.raw += chunk
            self.buf += chunk
        return True

    def hello(self) -> dict[str, Any]:
        while b"\n" not in self.buf:
            assert self._fill(len(self.buf) + 1, 10.0), "no hello"
        line, self.buf = self.buf.split(b"\n", 1)
        proto, nonce, body = line.decode("ascii").split(" ", 2)
        assert (proto, nonce) == ("SOLUS-STREAM/1", NONCE)
        return dict(json.loads(body))

    def send(self, obj: Any) -> None:
        self.send_raw(wire.wire_record(wire.KIND_JSON, json.dumps(obj).encode()))

    def send_raw(self, data: bytes) -> None:
        os.write(self.in_w, data)

    def record(self, seconds: float = 5.0) -> tuple[int, bytes] | None:
        if not self._fill(5, seconds):
            return None
        length = int.from_bytes(self.buf[1:5], "big")
        assert self._fill(5 + length, seconds), "a short record"
        kind, body = self.buf[0], self.buf[5 : 5 + length]
        self.buf = self.buf[5 + length :]
        return kind, body

    def line(self, seconds: float = 5.0) -> dict[str, Any]:
        """The next control line that is not `counters`, checked by the laptop's model."""
        while (got := self.record(seconds)) is not None:
            kind, body = got
            if kind != wire.KIND_JSON:
                continue
            STREAMER_LINE.validate_json(body)
            line = dict(json.loads(body))
            if line["op"] != "counters":
                return line
        raise AssertionError("the streamer went silent")

    def close_input(self) -> None:
        if self.in_w >= 0:
            os.close(self.in_w)
            self.in_w = -1

    def wait(self, seconds: float = 5.0) -> int | None:
        self.thread.join(seconds)
        return None if self.thread.is_alive() else self.code

    def finish(self) -> int | None:
        """End input, wait for the streamer, keep what it wrote, close the pipes (once)."""
        self.close_input()
        code = self.wait()
        if self.untried and not self.thread.is_alive():
            setattr(encoders, "trial_encoder", _ST_TRIAL)  # noqa: B010 - a module's function
            self.untried = False
        if self.out_r < 0:
            return code
        while self._fill(len(self.buf) + 1, 0.05):
            pass
        for fd in (self.in_r, self.out_r, self.out_w):
            os.close(fd)
        self.in_r = self.out_r = self.out_w = -1
        return code


@pytest.fixture
def st_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / ".solus" / "stream").mkdir(parents=True, mode=0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SSH_CONNECTION", "127.0.0.1 40000 127.0.0.1 22")
    return home


@pytest.fixture
def st_cipher(st_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wire, "load_aead", lambda *a, **k: ChaCha20Poly1305)


@pytest.fixture
def st_sockets(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    made: list[int] = []
    real = link_mod.udp_socket

    def spy(family: int) -> Any:
        made.append(family)
        return real(family)

    monkeypatch.setattr(link_mod, "udp_socket", spy)
    return made


@pytest.fixture
def laptop(st_cipher: None) -> Iterator[_StLaptop]:
    made = _StLaptop()
    yield made
    made.finish()


def _st_keys(session_key_hex: str) -> link_keys.LinkKeys:
    return link_keys.derive_link_keys(bytes.fromhex(session_key_hex), bytes.fromhex(LINK_HEX), SALT)


def _st_ack(port: int, keys: link_keys.LinkKeys) -> bytes | None:
    """A laptop hello from 127.0.0.1 to the robot's port, and the robot's answer, if any."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.connect(("127.0.0.1", port))
        sender = DatagramSender(link_keys.LinkDirection.L2R, bytes.fromhex(LINK_HEX), keys)
        hello = pack_hello(time.monotonic_ns(), sock.getsockname()[1])
        sock.send(sender.datagram(DatagramType.HELLO, InnerHeader(CONTROL_CHANNEL), hello))
        if not select.select([sock], [], [], 3.0)[0]:
            return None
        return bytes(sock.recv(4096))


# --- the hello and the checks before it -----------------------------------------------------


def test_the_hello_line_is_the_laptops_model(laptop: _StLaptop) -> None:
    hello = laptop.hello()
    parsed = StreamerHello.model_validate_json(json.dumps(hello))  # as the laptop reads it
    assert (parsed.sha, parsed.mode, parsed.cipher) == (SHA, "link", "chacha20poly1305")
    assert len(parsed.py) == 3 and parsed.v == 1


def test_a_computer_with_no_cipher_says_none(
    st_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wire, "load_aead", lambda *a, **k: None)
    peer = _StLaptop("pull")
    try:
        hello = StreamerHello.model_validate_json(json.dumps(peer.hello()))
        assert (hello.cipher, hello.mode) == ("none", "pull")
    finally:
        assert peer.finish() == 0


@pytest.mark.parametrize(
    ("case", "code"), [("root", 5), ("argv", 2), ("digest", 3)]
)  # fmt: skip
def test_root_argv_and_digest_are_refused_before_a_byte_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, code: int
) -> None:
    path = tmp_path / (SHA + ".pyz")
    path.write_bytes(b"not the bytes of that digest")
    monkeypatch.setattr(os, "geteuid", lambda: 0 if case == "root" else 1000)
    argv = [str(path), NONCE, "link" if case != "argv" else "stream"]
    read_fd, write_fd = os.pipe()
    try:
        assert entry.stream_main(argv, 0, write_fd) == code
        assert not select.select([read_fd], [], [], 0)[0]
    finally:
        os.close(read_fd)
        os.close(write_fd)


# --- the control lines ----------------------------------------------------------------------


def test_offer_before_open_is_answered(laptop: _StLaptop) -> None:
    laptop.hello()
    laptop.send(OFFER)
    assert laptop.line()["op"] == "offered"


def test_defs_are_answered_for_every_type_asked(laptop: _StLaptop) -> None:
    laptop.hello()
    laptop.send({"op": "defs", "types": ["sensor/msg/A", "pkg/msg/B"]})
    answer = laptop.line()
    assert answer["op"] == "defs"
    assert [d["type"] for d in answer["defs"]] == ["sensor/msg/A", "pkg/msg/B"]


def test_ping_is_answered_and_hb_is_not(laptop: _StLaptop) -> None:
    laptop.hello()
    laptop.send({"op": "hb"})
    laptop.send({"op": "ping"})
    pong = laptop.line()
    assert pong["op"] == "pong" and isinstance(pong["time_ns"], int)


def test_open_answers_a_session_key_and_a_udp_port_on_loopback(
    laptop: _StLaptop, st_sockets: list[int]
) -> None:
    laptop.hello()
    laptop.send(OPEN)
    opened = laptop.line()
    assert opened["op"] == "opened" and len(opened["session_key"]) == 64
    assert opened["video"] == [] and opened["refused"] == []
    assert st_sockets == [2]  # one AF_INET socket
    ack = _st_ack(opened["udp_port"], _st_keys(opened["session_key"]))
    assert ack is not None  # 127.0.0.1 answered: the derived keys are the laptop's


def test_the_session_key_comes_from_the_os_random_source(
    laptop: _StLaptop, monkeypatch: pytest.MonkeyPatch
) -> None:
    known = bytes(range(100, 132))
    monkeypatch.setattr(secrets, "token_bytes", lambda n: known[:n])
    laptop.hello()
    laptop.send(OPEN)
    assert laptop.line()["session_key"] == known.hex()


def test_a_second_open_gets_a_new_key_and_the_derived_keys_match_the_laptops(
    laptop: _StLaptop,
) -> None:
    laptop.hello()
    laptop.send(OPEN)
    first = laptop.line()
    laptop.send(OPEN)
    second = laptop.line()
    assert first["session_key"] != second["session_key"]
    keys = _st_keys(second["session_key"])
    ack = _st_ack(second["udp_port"], keys)
    assert ack is not None
    opened = open_datagram(
        keys, link_keys.LinkDirection.R2L, bytes.fromhex(LINK_HEX), link_keys.ReplayWindow(), ack
    )
    assert opened.outer.type is DatagramType.ACK


def test_carrier_is_answered_with_the_carrier_in_effect(laptop: _StLaptop) -> None:
    laptop.hello()
    laptop.send(OPEN)
    laptop.line()
    laptop.send({"op": "carrier", "to": "ssh"})
    assert laptop.line() == {"op": "carrier", "to": "ssh"}
    laptop.send({"op": "carrier", "to": "udp"})
    assert laptop.line() == {"op": "carrier", "to": "udp"}


def test_counters_come_once_a_second_in_the_laptops_shape(laptop: _StLaptop) -> None:
    laptop.hello()
    while (got := laptop.record(3.0)) is not None:
        if got[0] == wire.KIND_JSON and json.loads(got[1])["op"] == "counters":
            StreamerCounters.model_validate_json(got[1])
            return
    raise AssertionError("no counters line")


# --- stop paths -----------------------------------------------------------------------------


def test_end_of_input_ends_it(laptop: _StLaptop) -> None:
    laptop.hello()
    laptop.close_input()
    assert laptop.wait() == 0


def test_bye_ends_it(laptop: _StLaptop) -> None:
    laptop.hello()
    laptop.send({"op": "bye"})
    assert laptop.wait() == 0


@pytest.mark.parametrize(
    ("raw", "word"),
    [
        (b"\x4a\x00\x10\x00\x01", "protocol"),  # a J record over CONTROL_LINE_MAX
        (b"\x41\x00\x00\x00\x01\x00", "protocol"),  # an unknown kind
        (b"\x4a\x00\x00\x00\x00", "protocol"),  # an empty J record
        (b"\x44\x00\x00\x00\x38" + bytes(56), "protocol"),  # a datagram before any link
        (b'J\x00\x00\x00\x0d{"op":"push"}', "unknown_op"),
    ],
    ids=["over_1mib", "unknown_kind", "empty_line", "datagram_before_open", "unknown_op"],
)
def test_a_protocol_violation_ends_it_with_an_error_line(
    laptop: _StLaptop, raw: bytes, word: str
) -> None:
    laptop.hello()
    laptop.send_raw(raw)
    assert laptop.line() == {"op": "error", "code": word}
    assert laptop.wait() == 4


def test_no_heartbeat_ends_it(laptop: _StLaptop, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(streamer, "HEARTBEAT_LOST_S", 0.3)
    laptop.hello()
    assert laptop.line(3.0) == {"op": "error", "code": "heartbeat"}
    assert laptop.wait() == 0


_ST_ASKS = (
    ("want", {"c": 1, "topic": "/s", "type": "a/b", "kind": "numbers", "rate_hz": 20}),
    ("cams", {"c": 2, "dev": "/dev/video0", "width": 640, "height": 480, "fps": 30}),
    ("images", {"c": 3, "topic": "/i", "width": 640, "height": 480, "fps": 30}),
)
_ST_MOST = {"units_per_s": wire.CHANNEL_UNITS_MAX, "bytes_per_s": wire.CHANNEL_BYTES_MAX}
_ST_PAST: list[dict[str, Any]] = [
    {"units_per_s": 0}, {"bytes_per_s": 0}, {"bytes_per_s": wire.CHANNEL_BYTES_MAX + 1},
    {"units_per_s": wire.CHANNEL_UNITS_MAX + 1}, {"bytes_per_s": 1.5}, {"units_per_s": True},
    {"bytes_per_s": "1"},
]  # fmt: skip


@pytest.mark.parametrize(("key", "ask"), _ST_ASKS, ids=[a[0] for a in _ST_ASKS])
def test_open_carries_each_channels_agreed_budget_within_its_bounds(
    key: str, ask: dict[str, Any]
) -> None:
    """K34 (a): the offer's agreed units and bytes reach the robot; the robot reads them only
    within the laptop's own bounds (absent or null: the old rate only)."""
    for budget in ({}, {"units_per_s": None, "bytes_per_s": None}, _ST_MOST):
        assert streamer._st_open({**OPEN, key: [{**ask, **budget}]})
    for past in _ST_PAST:
        assert not streamer._st_open({**OPEN, key: [{**ask, **past}]}), past
    assert (wire.CHANNEL_UNITS_MAX, wire.CHANNEL_BYTES_MAX) == (
        lt.LINK_AGREED_DATAGRAMS, lt.LINK_AGREED_BYTES
    )  # fmt: skip


def test_the_laptops_open_with_its_budgets_is_read_whole() -> None:
    want = lt.WantTopic(c=1, topic="/s", type="a/b", kind="numbers", rate_hz=20, units_per_s=20,
                        bytes_per_s=163_840)  # fmt: skip
    cam = lt.WantCamera(c=2, dev="/dev/video0", width=640, height=480, fps=30, units_per_s=65,
                        bytes_per_s=1 << 20)  # fmt: skip
    line = lt.LinkOpen(link_id=LINK_HEX, laptop_salt=SALT.hex(), carrier="udp", want=[want],
                       cams=[cam])  # fmt: skip
    req = streamer._st_parse(line.model_dump_json().encode())
    assert req["want"][0]["bytes_per_s"] == 163_840 and req["cams"][0]["units_per_s"] == 65


class _StWaitingLink:
    """A link with a unit waiting for its socket: its descriptor is a pipe that is writable;
    `wait` is how long until the laptop's link bucket has room for it (0: now)."""

    def __init__(self, wait: float = 0.0) -> None:
        self.read_fd, self.write_fd = os.pipe()
        self.ended: str | None = None
        self.flushes, self.wait = 0, wait

    def fileno(self) -> int:
        return self.write_fd

    def udp_wait_s(self) -> float:
        return self.wait

    def wants_write(self) -> bool:
        return self.wait == 0

    def flush_udp(self) -> None:
        self.flushes += 1

    def on_readable(self) -> None:
        raise AssertionError("nothing to read")

    def close(self) -> None:
        for fd in (self.read_fd, self.write_fd):
            os.close(fd)


_StSelect = list[tuple[list[int], list[int], float | None]]


@pytest.fixture
def st_selects(monkeypatch: pytest.MonkeyPatch) -> _StSelect:
    """Each `select` the loop makes (readers, writers, timeout), then the real one."""
    calls: _StSelect = []
    real = select.select

    def spy(readers: Any, writers: Any, errors: Any, timeout: float | None = None) -> Any:
        calls.append((list(readers), list(writers), timeout))
        return real(readers, writers, errors, timeout)

    monkeypatch.setattr(select, "select", spy)  # the module the streamer's loop calls
    return calls


def _st_one_step(waiting: _StWaitingLink) -> None:
    in_r, in_w = os.pipe()
    out_r, out_w = os.pipe()
    host = streamer.Streamer(NONCE, "pull", SHA, in_r, out_w)
    host.link = waiting  # type: ignore[assignment]
    try:
        host._step()
    finally:
        host.link = None
        waiting.close()
        for fd in (in_r, in_w, out_r, out_w):
            os.close(fd)


def test_the_loop_sends_a_waiting_unit_when_the_socket_is_writable(
    st_home: Path, st_selects: _StSelect
) -> None:
    """Finding 12: the socket is SELECTED for writing (a writable socket wakes the loop), and
    the wake sends one slice; with the socket left out of `select` this goes red."""
    waiting = _StWaitingLink()
    fd = waiting.fileno()
    _st_one_step(waiting)
    ((_, writers, _),) = st_selects
    assert fd in writers and waiting.flushes == 1


def test_a_unit_the_link_bucket_has_no_room_for_waits_on_a_timer_not_the_socket(
    st_home: Path, st_selects: _StSelect
) -> None:
    """K34 (b): no busy wake on an always-writable socket: the loop sleeps until the laptop's
    link bucket has room, then sends."""
    waiting = _StWaitingLink(wait=0.03)
    fd = waiting.fileno()
    _st_one_step(waiting)
    ((_, writers, timeout),) = st_selects
    assert fd not in writers and timeout is not None and timeout <= 0.03
    assert waiting.flushes == 1


def test_the_heartbeat_clock_starts_after_the_hello(
    st_cipher: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A probe that takes 16 s (of a fake clock) does not end the streamer with `heartbeat`."""
    now = [1000.0]
    fake = SimpleNamespace(
        monotonic=lambda: now[0], time_ns=time.time_ns, monotonic_ns=time.monotonic_ns
    )
    monkeypatch.setattr(streamer, "time", fake)

    def slow_probe(*_args: Any) -> tuple[None, dict[str, Any]]:
        now[0] += 16.0  # past HEARTBEAT_LOST_S, before the laptop could send any `hb`
        return None, {"h264": None, "vp8": False, "jpeg": False}

    monkeypatch.setattr(encoders, "probe_encoders", slow_probe)
    peer = _StLaptop()
    try:
        peer.hello()
        peer.send({"op": "hb"})
        peer.send({"op": "ping"})
        assert peer.line()["op"] == "pong"
        peer.send({"op": "bye"})
        assert peer.wait() == 0
    finally:
        peer.finish()


_ST_BAD_LINES = [
    b"[]",
    b'{"op": 1}',
    b'{"op": "ping", "extra": 1}',
    b'{"op": "ping", "op": "ping"}',
    b'{"op": "carrier", "to": "tcp"}',
    b'{"op": "offer", "ros": {"distro": "foxy", "domain": null, "rmw": null, "workspace": null}}',
    b'{"op": "offer", "ros": {"distro": "jazzy", "domain": 233, "rmw": null, "workspace": null}}',
    b'{"op": "offer", "ros": {"distro": "jazzy", "domain": null, "rmw": null,'
    b' "workspace": "/a/../b"}}',
    b'{"op": "offer", "ros": {"distro": "jazzy", "domain": true, "rmw": null, "workspace": null}}',
    b'{"op": "defs", "types": ["a b"]}',
    b'{"op": "open", "link_id": "5011D0C0FFEE0042", "laptop_salt": "' + b"0" * 64
    + b'", "carrier": "udp"}',
    b'{"op": "open", "link_id": "5011d0c0ffee0042", "laptop_salt": "00", "carrier": "udp"}',
    b'{"op": "open", "link_id": "5011d0c0ffee0042", "laptop_salt": "' + b"0" * 64
    + b'", "carrier": "udp", "lib": {"c": 1, "port": 80}}',
    b'{"op": "open", "link_id": "5011d0c0ffee0042", "laptop_salt": "' + b"0" * 64
    + b'", "carrier": "udp", "can": [{"c": 1, "iface": "can0"}], "lib": {"c": 1, "port": 9000}}',
    b'{"op": "open", "link_id": "5011d0c0ffee0042", "laptop_salt": "' + b"0" * 64
    + b'", "carrier": "udp", "want": [{"c": 1, "topic": "/s", "type": "a/b", "kind": "scan",'
    + b' "rate_hz": 11}]}',
    b'{"op": "rec_read", "run": "00000000-0000-0000-0000-000000000000", "name": "../x",'
    b' "offset": 0, "n": 1}',
    b'{"op": "rec_read", "run": "00000000-0000-0000-0000-000000000000", "name": "000001.mcap",'
    b' "offset": 0, "n": 0}',
    b'{"op": "record", "run": "not-a-uuid"}',
    b'{"op": "ping", "x": NaN}',
    b'{"op": "ping", "x": 1' + b"0" * 30 + b"}",
    '{"op": "ping", "x": "é"}'.encode(),
    b'{"op": "ping"',
]  # fmt: skip


@pytest.mark.parametrize("body", _ST_BAD_LINES, ids=[f"bad{i:02d}" for i in range(22)])
def test_a_refused_line_ends_it_and_changes_nothing(
    laptop: _StLaptop, st_sockets: list[int], st_home: Path, body: bytes
) -> None:
    laptop.hello()
    laptop.send_raw(wire.wire_record(wire.KIND_JSON, body))
    error = laptop.line()
    assert error["op"] == "error" and error["code"] in {"bad_line", "unknown_op"}
    assert laptop.wait() == 4
    assert st_sockets == []
    assert not (st_home / ".solus" / "stream" / "run" / LINK_HEX).exists()


# --- no cipher, pull mode, the keys ---------------------------------------------------------


def test_with_no_cipher_no_socket_is_opened_and_only_plain_records_follow(
    st_home: Path, monkeypatch: pytest.MonkeyPatch, st_sockets: list[int]
) -> None:
    monkeypatch.setattr(wire, "load_aead", lambda *a, **k: None)
    peer = _StLaptop()
    try:
        assert peer.hello()["cipher"] == "none"
        peer.send(OPEN)
        assert peer.line()["udp_port"] is None
        peer.send({"op": "carrier", "to": "udp"})
        assert peer.line() == {"op": "carrier", "to": "ssh"}
        peer.send({"op": "bye"})
        assert peer.wait() == 0
        kinds = [got[0] for got in iter(lambda: peer.record(0.5), None)]
        assert wire.KIND_PLAIN in kinds and wire.KIND_DATAGRAM not in kinds
        assert st_sockets == []
    finally:
        peer.finish()


def test_the_derived_keys_never_reach_stdout(laptop: _StLaptop) -> None:
    laptop.hello()
    laptop.send(OPEN)
    opened = laptop.line()
    key = bytes.fromhex(opened["session_key"])
    assert _st_ack(opened["udp_port"], _st_keys(opened["session_key"])) is not None
    laptop.send({"op": "carrier", "to": "ssh"})
    laptop.line()
    laptop.send({"op": "bye"})
    assert laptop.wait() == 0
    laptop.finish()
    salt = b"solus-link/1" + bytes.fromhex(LINK_HEX) + SALT
    for info in (link_keys.INFO_R2L, link_keys.INFO_L2R):
        derived = link_keys.hkdf_sha256(key, salt=salt, info=info, length=32)
        assert derived not in laptop.raw and derived.hex().encode() not in laptop.raw
    assert key not in laptop.raw
    assert laptop.raw.count(opened["session_key"].encode()) == 1


def test_pull_mode_opens_no_socket_and_starts_no_child(
    st_cipher: None, st_sockets: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[Any] = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append(a))
    peer = _StLaptop("pull")
    try:
        assert peer.hello()["mode"] == "pull"
        peer.send({"op": "ping"})
        assert peer.line()["op"] == "pong"
        peer.send(OPEN)
        assert peer.line() == {"op": "error", "code": "pull_mode"}
        assert peer.wait() == 4
        assert st_sockets == [] and started == []
    finally:
        peer.finish()


# --- the run folder -------------------------------------------------------------------------


def test_the_run_folder_lives_only_while_its_link_is_open(laptop: _StLaptop, st_home: Path) -> None:
    run = st_home / ".solus" / "stream" / "run"
    stale, live = run / "00000000000000aa", run / "00000000000000bb"
    run.mkdir(mode=0o700)
    for folder in (stale, live):
        folder.mkdir(mode=0o700)
        (folder / ".lock").write_bytes(b"")
    held = os.open(live / ".lock", os.O_RDONLY)
    fcntl.flock(held, fcntl.LOCK_EX)
    try:
        laptop.hello()
        laptop.send(OPEN)
        assert laptop.line()["op"] == "opened"
        mine = run / LINK_HEX
        assert stat.S_IMODE(mine.stat().st_mode) == 0o700
        assert not stale.exists() and live.exists()
        laptop.send({"op": "bye"})
        assert laptop.wait() == 0
        assert not mine.exists()
    finally:
        os.close(held)
