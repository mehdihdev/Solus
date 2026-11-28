"""The robot's end of the link over real loopback UDP (P10-03; spec 1.4, 1.5, 1.8).

The laptop here is the API's own code (`solus_api.livebench.robot_link`), so every datagram the
robot answers is also proved readable by the laptop. The robot sends nothing on UDP before an
authenticated hello from the SSH client's address whose sealed port is its source port; then
its socket is connected; it answers only authenticated laptop datagrams; it goes quiet on UDP
after `ROBOT_UDP_QUIET_S`; the SSH carrier carries the same sealed datagrams; and on every exit
path of a real streamer process its UDP port is gone.
"""

from __future__ import annotations

import json
import os
import select
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from livebench.stream.robot import link as link_mod
from livebench.stream.robot import wire
from solus_api.livebench.robot_link.link_keys import LinkDirection, ReplayWindow, derive_link_keys
from solus_api.livebench.robot_link.link_receive import LinkReceiver, ReceiveChannel
from solus_api.livebench.robot_link.link_types import LINK_BYTES_PER_S, LINK_DATAGRAMS_PER_S
from solus_api.livebench.robot_link.link_wire import (
    CONTROL_CHANNEL,
    Datagram,
    DatagramSender,
    DatagramType,
    InnerHeader,
    open_datagram,
    pack_echo,
    pack_hello,
    unpack_echo_reply,
    unpack_record,
)

LINK_ID = bytes.fromhex("5011d0c0ffee0042")
SALT = bytes(range(32))
NONCE = "0123456789abcdef0123456789abcdef"
LOOPBACK = ("127.0.0.1", "127.0.0.1")
CONTROL = InnerHeader(CONTROL_CHANNEL)


class _LtClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _LtLaptop:
    """The laptop's end: a socket on `host`, connected to the robot's port, and its keys."""

    def __init__(self, key_hex: str, port: int, host: str = "127.0.0.1") -> None:
        self.keys = derive_link_keys(bytes.fromhex(key_hex), LINK_ID, SALT)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((host, 0))
        self.sock.connect(("127.0.0.1", port))
        self.sender = DatagramSender(LinkDirection.L2R, LINK_ID, self.keys)
        self.window = ReplayWindow()

    @property
    def port(self) -> int:
        return int(self.sock.getsockname()[1])

    def hello(self, port: int | None = None) -> bytes:
        payload = pack_hello(time.monotonic_ns(), self.port if port is None else port)
        return self.sender.datagram(DatagramType.HELLO, CONTROL, payload)

    def echo(self, t1_ns: int) -> bytes:
        return self.sender.datagram(DatagramType.ECHO, CONTROL, pack_echo(t1_ns))

    def recv(self, seconds: float) -> bytes | None:
        """A datagram from the robot, or None. The kernel's ICMP "port unreachable" for a
        connected robot socket (a refused error here) is not a byte from the robot."""
        if not select.select([self.sock], [], [], seconds)[0]:
            return None
        try:
            return self.sock.recv(4096)
        except ConnectionRefusedError:
            return self.recv(seconds)

    def open(self, data: bytes) -> Datagram:
        return open_datagram(self.keys, LinkDirection.R2L, LINK_ID, self.window, data)

    def close(self) -> None:
        self.sock.close()


class _LtRig:
    def __init__(self, aead: Any = ChaCha20Poly1305, limit: int | None = None) -> None:
        self.read_fd, write_fd = os.pipe()
        self.write_fd = write_fd
        self.writer = link_mod.StreamWriter(write_fd, limit)
        self.clock = _LtClock()
        self.link = link_mod.RobotLink(self.writer, aead, LOOPBACK, clock=self.clock)
        self.key_hex, port = self.link.open(LINK_ID, bytearray(SALT), "udp")
        self.port = port or 0
        self.laptops: list[_LtLaptop] = []

    def laptop(self, host: str = "127.0.0.1") -> _LtLaptop:
        made = _LtLaptop(self.key_hex, self.port, host)
        self.laptops.append(made)
        return made

    def pump(self, seconds: float = 0.2) -> None:
        """Let the robot read whatever arrives for `seconds`."""
        end = time.monotonic() + seconds
        fileno = self.link.fileno()
        assert fileno is not None
        while (left := end - time.monotonic()) > 0:
            if select.select([fileno], [], [], left)[0]:
                self.link.on_readable()

    def records(self) -> list[tuple[int, bytes]]:
        """Every SSH record the robot wrote so far."""
        self.writer.flush()
        data = b""
        while select.select([self.read_fd], [], [], 0)[0]:
            data += os.read(self.read_fd, 1 << 20)
        out = []
        while data:
            length = int.from_bytes(data[1:5], "big")
            kind, body = unpack_record(data[: 5 + length])
            out.append((int(kind), body))
            data = data[5 + length :]
        return out

    def connect(self, laptop: _LtLaptop, *, settle: bool = True) -> None:
        """The UDP path opened; `settle`: a second passes, so the link's bucket (empty at the
        path's opening, as the laptop's) holds its burst."""
        laptop.sock.send(laptop.hello())
        self.pump()
        ack = laptop.recv(1.0)
        assert ack is not None and laptop.open(ack).outer.type is DatagramType.ACK
        self.clock.now += 1.0 if settle else 0.0

    def close(self) -> None:
        self.link.close()
        for laptop in self.laptops:
            laptop.close()
        os.close(self.read_fd)
        os.close(self.write_fd)


@pytest.fixture
def lt_rig() -> Iterator[_LtRig]:
    rig = _LtRig()
    yield rig
    rig.close()


def test_the_robot_binds_the_ssh_server_address_on_a_kernel_port(lt_rig: _LtRig) -> None:
    assert lt_rig.port > 0
    assert lt_rig.port in _lt_udp_ports()


def test_no_datagram_is_sent_on_udp_before_an_authenticated_hello(lt_rig: _LtRig) -> None:
    laptop = lt_rig.laptop()
    assert lt_rig.link.send_unit(3, 0, 1, b"early")
    assert laptop.recv(0.3) is None
    (kind, body), *_rest = lt_rig.records()
    assert kind == wire.KIND_DATAGRAM and laptop.open(body).payload == b"early"


def test_a_hello_from_an_address_other_than_the_ssh_client_is_dropped(lt_rig: _LtRig) -> None:
    stranger, laptop = lt_rig.laptop("127.0.0.2"), lt_rig.laptop()
    stranger.sock.send(stranger.hello())
    lt_rig.pump()
    assert stranger.recv(0.3) is None
    lt_rig.connect(laptop)  # its counter 1 is still fresh: the stranger moved nothing


def test_a_hello_with_a_bad_tag_gets_no_reply(lt_rig: _LtRig) -> None:
    laptop = lt_rig.laptop()
    hello = laptop.hello()
    laptop.sock.send(hello[:-1] + bytes((hello[-1] ^ 1,)))
    lt_rig.pump()
    assert laptop.recv(0.5) is None


def test_a_captured_hello_replayed_from_another_port_moves_nothing(lt_rig: _LtRig) -> None:
    laptop = lt_rig.laptop()
    captured = laptop.hello()
    thief = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        thief.bind(("127.0.0.1", 0))
        thief.connect(("127.0.0.1", lt_rig.port))
        thief.send(captured)
        lt_rig.pump()
        assert not select.select([thief], [], [], 0.3)[0]
        assert laptop.recv(0.1) is None
        assert lt_rig.link.port_drops == 1
        laptop.sock.send(captured)  # the same bytes, from the port they sealed
        lt_rig.pump()
        reply = laptop.recv(1.0)
        assert reply is not None and laptop.open(reply).outer.type is DatagramType.ACK
    finally:
        thief.close()


def test_an_authenticated_echo_or_bye_before_a_hello_moves_nothing(lt_rig: _LtRig) -> None:
    laptop = lt_rig.laptop()
    hello, echo = laptop.hello(), laptop.echo(77)
    bye = laptop.sender.datagram(DatagramType.BYE, CONTROL, b"")
    laptop.sock.send(echo)  # sealed by the laptop, from its own address and port
    laptop.sock.send(bye)
    lt_rig.pump()
    assert laptop.recv(0.3) is None
    assert lt_rig.link._peer is None and lt_rig.link.ended is None
    laptop.sock.send(hello)  # counter 1, sealed before them: still fresh
    lt_rig.pump()
    ack = laptop.recv(1.0)
    assert ack is not None and laptop.open(ack).outer.type is DatagramType.ACK
    laptop.sock.send(echo)  # nothing was committed: the same bytes are fresh now
    lt_rig.pump()
    reply = laptop.recv(1.0)
    assert reply is not None and laptop.open(reply).outer.type is DatagramType.ECHO_REPLY


def test_a_good_hello_gets_one_ack_then_only_that_port_is_heard(lt_rig: _LtRig) -> None:
    laptop, other = lt_rig.laptop(), lt_rig.laptop()
    lt_rig.connect(laptop)
    assert laptop.recv(0.2) is None  # exactly one ack
    other.sock.send(laptop.echo(5))  # sealed by the laptop, sent from another port
    lt_rig.pump()
    assert other.recv(0.3) is None and laptop.recv(0.1) is None
    laptop.sock.send(laptop.echo(6))
    lt_rig.pump()
    assert laptop.recv(1.0) is not None


def test_an_echo_gets_a_reply_of_exactly_its_length(lt_rig: _LtRig) -> None:
    laptop = lt_rig.laptop()
    lt_rig.connect(laptop)
    echo = laptop.echo(123_456)
    laptop.sock.send(echo)
    lt_rig.pump()
    reply = laptop.recv(1.0)
    assert reply is not None and len(reply) == len(echo)
    opened = laptop.open(reply)
    assert opened.outer.type is DatagramType.ECHO_REPLY
    t1, t2, t3 = unpack_echo_reply(opened.payload)
    assert t1 == 123_456 and t2 <= t3


# --- a big unit on UDP: paced, whole or counted once ---------------------------------------


class _LtFullSocket:
    """The robot's real socket, but its send buffer holds only `room` more datagrams."""

    def __init__(self, sock: socket.socket, room: int) -> None:
        self.sock, self.room, self.sent = sock, room, 0

    def send(self, data: bytes) -> int:
        if self.room <= 0:
            raise BlockingIOError(11, "full")
        self.room -= 1
        self.sent += 1
        return self.sock.send(data)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.sock, name)


def _lt_full(rig: _LtRig, room: int) -> _LtFullSocket:
    laptop = rig.laptop()
    rig.connect(laptop)
    full = _LtFullSocket(rig.link._sock, room)  # type: ignore[arg-type]
    rig.link._sock = full  # type: ignore[assignment]
    return full


def _lt_drain(laptop: _LtLaptop) -> list[Datagram]:
    got = []
    while (data := laptop.recv(0.05)) is not None:
        got.append(laptop.open(data))
    return got


def test_a_big_unit_that_fills_the_socket_waits_and_goes_out_whole(lt_rig: _LtRig) -> None:
    full = _lt_full(lt_rig, 90)
    laptop = lt_rig.laptops[0]
    unit = bytes(range(256)) * (300 * wire.PAYLOAD_MAX // 256)
    count = len(wire.wire_fragments(unit))
    assert lt_rig.link.send_unit(7, 0, 1, unit)  # the socket filled: the rest waits, not dropped
    got = _lt_drain(laptop)
    for _ in range(200):
        if not lt_rig.link.wants_write():
            break
        full.room += 40  # the kernel's buffer drains
        lt_rig.link.flush_udp()
        got += _lt_drain(laptop)
    data = [d for d in got if d.outer.type is DatagramType.DATA]
    assert sorted(d.inner.frag_index for d in data) == list(range(count))
    assert b"".join(d.payload for d in sorted(data, key=lambda d: d.inner.frag_index)) == unit
    assert lt_rig.link.drops["queue"] == 0 and full.sent == count


def test_a_unit_that_waits_past_its_bound_is_dropped_and_counted_once(lt_rig: _LtRig) -> None:
    full = _lt_full(lt_rig, 10)
    assert lt_rig.link.send_unit(7, 0, 1, bytes(100 * wire.PAYLOAD_MAX))
    lt_rig.clock.now += link_mod.UDP_WAIT_S + 0.01
    full.room = 1000
    lt_rig.link.flush_udp()
    assert lt_rig.link.drops["queue"] == 1 and not lt_rig.link.wants_write()
    assert full.sent == 10  # nothing of the stale unit went out after its bound
    assert lt_rig.link.send_unit(7, 1, 2, b"next")  # the link goes on
    assert full.sent == 11


def test_the_udp_queue_takes_a_whole_unit_or_none(lt_rig: _LtRig) -> None:
    _lt_full(lt_rig, 0)
    biggest = bytes(wire.UNIT_MAX_BYTES)
    assert lt_rig.link.send_unit(7, 0, 1, biggest)  # one largest unit always fits
    assert not lt_rig.link.send_unit(7, 1, 2, biggest)  # a second does not: refused whole
    assert lt_rig.link.drops["queue"] == 1
    assert lt_rig.link.udp_waiting() == wire.FRAG_MAX <= link_mod.UDP_QUEUE_DATAGRAMS


def test_an_echo_reply_is_not_queued_behind_a_big_unit(lt_rig: _LtRig) -> None:
    laptop = lt_rig.laptop()
    lt_rig.connect(laptop)
    assert lt_rig.link.send_unit(7, 0, 1, bytes(400 * wire.PAYLOAD_MAX))
    laptop.sock.send(laptop.echo(5))
    lt_rig.pump(0.1)
    got = _lt_drain(laptop)
    kinds = [d.outer.type for d in got]
    assert DatagramType.ECHO_REPLY in kinds
    assert kinds.index(DatagramType.ECHO_REPLY) <= link_mod.UDP_SLICE  # after one slice at most
    while lt_rig.link.wants_write():
        lt_rig.link.flush_udp()
        got += _lt_drain(laptop)
    assert sum(d.outer.type is DatagramType.DATA for d in got) == 400


def test_the_agreed_bucket_keeps_its_rates_with_one_second_of_burst() -> None:
    clock = _LtClock()
    bucket = link_mod.AgreedBucket(10, 1000, clock)
    assert [bucket.take(100) for _ in range(11)] == [True] * 10 + [False]  # a second's burst
    clock.now += 0.5
    assert [bucket.take(50) for _ in range(6)] == [True] * 5 + [False]  # half a second's units
    assert not link_mod.AgreedBucket(10, 1000, clock).take(1001)  # past a second's bytes: never
    empty = link_mod.AgreedBucket(10, 1000, clock, full=False)
    assert not empty.take(1) and empty.wait_s(1, 1) == pytest.approx(0.1)
    clock.now += 0.1
    assert empty.take(1) and not empty.take(1)


def test_udp_is_paced_to_the_laptops_link_bucket_so_its_step_3_drops_nothing() -> None:
    """K34 (b): a 1 MiB unit at the path's opening leaves spread at the laptop's link rates; the
    laptop's own receiver, its bucket empty from the same instant, refuses none of it, and no
    wake sends more than one slice."""
    rig = _LtRig()
    try:
        laptop = rig.laptop()
        channels = {7: ReceiveChannel("video", 20_000)}
        receiver = LinkReceiver(LINK_ID, laptop.keys, channels, rig.clock.now)
        rig.connect(laptop, settle=False)
        unit, start, got = bytes(range(256)) * (wire.UNIT_MAX_BYTES // 256), rig.clock.now, []
        assert rig.link.send_unit(7, 0, 1, unit, wire.FLAG_KEY_UNIT)
        assert rig.link.sent["udp"] == 1  # the ack only: nothing before the bucket has room
        for _ in range(400):
            before = rig.link.sent["udp"]
            rig.link.flush_udp()
            assert rig.link.sent["udp"] - before <= link_mod.UDP_SLICE  # one slice a wake
            for data in iter(lambda: laptop.recv(0.005), None):
                got += receiver.feed(data, "udp", rig.clock.now)
            if rig.link.udp_waiting() == 0:
                break
            rig.clock.now += 0.002
        assert receiver.counters.rejected == 0 and [u.payload for u in got] == [unit]
        assert rig.clock.now - start >= wire.FRAG_MAX * wire.DATAGRAM_MAX / 1.1 / (8 << 20)
        assert rig.link.drops["queue"] == 0
    finally:
        rig.close()


def test_the_loop_is_told_how_long_until_the_link_bucket_has_room(lt_rig: _LtRig) -> None:
    lt_rig.connect(lt_rig.laptop(), settle=False)
    assert lt_rig.link.udp_wait_s() is None  # nothing waits
    assert lt_rig.link.send_unit(7, 0, 1, bytes(64 * wire.PAYLOAD_MAX))
    wait = lt_rig.link.udp_wait_s()
    assert wait is not None and 0 < wait < link_mod.UDP_WAIT_S and not lt_rig.link.wants_write()
    lt_rig.clock.now += wait + 1e-6
    assert lt_rig.link.udp_wait_s() == 0 and lt_rig.link.wants_write()
    lt_rig.clock.now += link_mod.UDP_WAIT_S  # stale: its drop is due now
    assert lt_rig.link.udp_wait_s() == 0


def test_the_link_rates_the_robot_paces_to_are_the_laptops() -> None:
    assert (link_mod.LINK_DATAGRAMS_PER_S, link_mod.LINK_BYTES_PER_S) == (
        LINK_DATAGRAMS_PER_S, LINK_BYTES_PER_S
    )  # fmt: skip


def test_a_flood_of_unauthenticated_datagrams_gets_nothing_back(lt_rig: _LtRig) -> None:
    laptop = lt_rig.laptop()
    good = laptop.hello()
    for index in range(5000):
        junk = good[:20] + bytes((index + i) & 0xFF for i in range(len(good) - 20))
        laptop.sock.send(junk if index % 2 else bytes(index % 1300))
    lt_rig.pump(0.5)
    assert laptop.recv(0.5) is None
    assert lt_rig.records() == []


def test_after_the_quiet_bound_the_robot_stops_sending_udp(lt_rig: _LtRig) -> None:
    laptop = lt_rig.laptop()
    lt_rig.connect(laptop)
    assert lt_rig.link.send_unit(1, 0, 0, b"live")
    first = laptop.recv(1.0)
    assert first is not None and laptop.open(first).payload == b"live"
    lt_rig.clock.now += link_mod.ROBOT_UDP_QUIET_S + 0.1
    assert lt_rig.link.send_unit(1, 1, 0, b"quiet")
    assert laptop.recv(0.3) is None
    assert [kind for kind, _ in lt_rig.records()] == [wire.KIND_DATAGRAM]


def test_carrier_ssh_moves_the_same_sealed_datagrams_to_d_records(lt_rig: _LtRig) -> None:
    laptop = lt_rig.laptop()
    lt_rig.connect(laptop)
    assert lt_rig.link.set_carrier("ssh") == "ssh"
    assert lt_rig.link.send_unit(2, 7, 9, b"over ssh")
    assert laptop.recv(0.3) is None
    (kind, body), *_rest = lt_rig.records()
    assert kind == wire.KIND_DATAGRAM
    opened = laptop.open(body)
    assert (opened.inner.channel, opened.inner.channel_seq, opened.payload) == (2, 7, b"over ssh")
    assert lt_rig.link.set_carrier("udp") == "udp"
    assert lt_rig.link.send_unit(2, 8, 9, b"back")
    again = laptop.recv(1.0)
    assert again is not None and laptop.open(again).payload == b"back"


def test_a_large_unit_goes_out_in_fragments_of_one_sequence(lt_rig: _LtRig) -> None:
    laptop = lt_rig.laptop()
    lt_rig.connect(laptop)
    unit = bytes(range(256)) * 12
    assert lt_rig.link.send_unit(4, 11, 5, unit, wire.FLAG_KEY_UNIT)
    parts = [laptop.open(d) for d in iter(lambda: laptop.recv(0.5), None)]
    assert [(p.inner.channel_seq, p.inner.frag_index, p.inner.frag_count) for p in parts] == [
        (11, 0, 3), (11, 1, 3), (11, 2, 3),
    ]  # fmt: skip
    assert b"".join(p.payload for p in parts) == unit
    assert all(p.inner.flags == wire.FLAG_KEY_UNIT for p in parts)


def test_a_unit_that_does_not_fit_the_ssh_queue_is_dropped_whole() -> None:
    rig = _LtRig(limit=4096)
    try:
        assert not rig.link.send_unit(1, 0, 0, bytes(10_000))
        assert rig.link.drops["queue"] == 1 and rig.records() == []
    finally:
        rig.close()


def test_the_sender_stops_at_counter_max(lt_rig: _LtRig, monkeypatch: pytest.MonkeyPatch) -> None:
    laptop = lt_rig.laptop()
    lt_rig.connect(laptop)  # the ack took counter 1
    monkeypatch.setattr(wire, "COUNTER_MAX", 5)
    sent = [lt_rig.link.send_unit(1, seq, 0, b"n") for seq in range(6)]
    assert sent == [True, True, True, False, False, False]
    assert lt_rig.link.ended == "counter_exhausted"
    counters = [laptop.open(d).outer.counter for d in iter(lambda: laptop.recv(0.3), None)]
    assert counters == [2, 3, 4]


def test_an_echo_over_ssh_is_answered_over_ssh(lt_rig: _LtRig) -> None:
    laptop = lt_rig.laptop()
    lt_rig.link.on_record(wire.KIND_DATAGRAM, laptop.echo(77))
    (kind, body), *_rest = lt_rig.records()
    assert kind == wire.KIND_DATAGRAM
    assert unpack_echo_reply(laptop.open(body).payload)[0] == 77


def test_a_plain_record_on_a_link_with_a_cipher_is_refused(lt_rig: _LtRig) -> None:
    with pytest.raises(wire.StreamRefusalError):
        lt_rig.link.on_record(wire.KIND_PLAIN, bytes(40))


def test_with_no_cipher_no_socket_is_made_and_data_goes_as_plain_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made: list[int] = []
    monkeypatch.setattr(link_mod, "udp_socket", lambda family: made.append(family))
    rig = _LtRig(aead=None)
    try:
        assert rig.port == 0 and made == [] and rig.link.fileno() is None
        assert rig.link.set_carrier("udp") == "ssh"
        assert rig.link.send_unit(1, 0, 0, b"plain")
        (kind, body), *_rest = rig.records()
        assert kind == wire.KIND_PLAIN and body.endswith(b"plain")
    finally:
        rig.close()


def test_close_forgets_the_keys_and_closes_the_port(lt_rig: _LtRig) -> None:
    port = lt_rig.port
    lt_rig.link.close()
    assert port not in _lt_udp_ports()
    assert not lt_rig.link.send_unit(1, 0, 0, b"after")


# --- every exit path of a real streamer process -------------------------------------------

_LT_CHILD = r"""
import sys
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from livebench.stream.robot import encoders, streamer, wire
wire.load_aead = lambda *args, **kwargs: ChaCha20Poly1305
encoders.trial_encoder = lambda choice, deadline: True  # no real encoder runs in this test
streamer.HEARTBEAT_LOST_S = float(sys.argv[1])
sys.exit(streamer.serve_stream(sys.argv[2], "link", "ab" * 32, 0, 1))
"""
_LT_OPEN = {"op": "open", "link_id": LINK_ID.hex(), "laptop_salt": SALT.hex(), "carrier": "udp"}


def _lt_udp_ports() -> set[int]:
    ports = set()
    for name in ("/proc/net/udp", "/proc/net/udp6"):
        try:
            lines = Path(name).read_text().splitlines()[1:]
        except OSError:
            continue
        ports |= {int(line.split()[1].rsplit(":", 1)[1], 16) for line in lines if line.strip()}
    return ports


class _LtStreamer:
    """A real streamer process; the test plays the laptop on its stdio."""

    def __init__(self, home: Path, heartbeat_s: float) -> None:
        env = {
            "HOME": str(home),
            "PATH": "/usr/bin:/bin",
            "SSH_CONNECTION": "127.0.0.1 40000 127.0.0.1 22",
        }
        self.proc = subprocess.Popen(
            [sys.executable, "-c", _LT_CHILD, str(heartbeat_s), NONCE],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
        )  # fmt: skip
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.stdin, self.out = self.proc.stdin, self.proc.stdout.fileno()
        self.buf = b""

    def _fill(self, need: int, deadline: float) -> None:
        while len(self.buf) < need:
            left = deadline - time.monotonic()
            assert left > 0 and select.select([self.out], [], [], left)[0], (
                "the streamer went silent"
            )
            chunk = os.read(self.out, 65536)
            assert chunk, "the streamer closed its stdout"
            self.buf += chunk

    def hello(self) -> None:
        deadline = time.monotonic() + 15.0
        while b"\n" not in self.buf:
            self._fill(len(self.buf) + 1, deadline)
        self.buf = self.buf.split(b"\n", 1)[1]

    def send(self, obj: dict[str, Any]) -> None:
        self.stdin.write(wire.wire_record(wire.KIND_JSON, json.dumps(obj).encode()))
        self.stdin.flush()

    def reply(self, op: str) -> dict[str, Any]:
        deadline = time.monotonic() + 10.0
        while True:
            self._fill(5, deadline)
            length = int.from_bytes(self.buf[1:5], "big")
            self._fill(5 + length, deadline)
            kind, body = self.buf[0], self.buf[5 : 5 + length]
            self.buf = self.buf[5 + length :]
            line = json.loads(body) if kind == wire.KIND_JSON else {}
            if line.get("op") == op:
                return dict(line)

    def finish(self) -> int:
        try:
            return self.proc.wait(timeout=10)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait(timeout=5)
            self.stdin.close() if not self.stdin.closed else None
            assert self.proc.stdout is not None
            self.proc.stdout.close()


@pytest.mark.parametrize(
    ("path", "code"),
    [("stdin_end", 0), ("bye", 0), ("heartbeat", 0), ("protocol", 4), ("sigterm", 0)],
)
def test_every_exit_path_ends_the_streamer_and_frees_its_port(
    tmp_path: Path, path: str, code: int
) -> None:
    (tmp_path / ".solus" / "stream").mkdir(parents=True, mode=0o700)
    child = _LtStreamer(tmp_path, 0.5 if path == "heartbeat" else 30.0)
    try:
        child.hello()
        child.send(_LT_OPEN)
        port = child.reply("opened")["udp_port"]
        assert isinstance(port, int) and port in _lt_udp_ports()
        if path == "stdin_end":
            child.stdin.close()
        elif path == "bye":
            child.send({"op": "bye"})
        elif path == "protocol":
            child.stdin.write(b"\x41\x00\x00\x00\x01\x00")
            child.stdin.flush()
        elif path == "sigterm":
            child.proc.send_signal(signal.SIGTERM)
    finally:
        assert child.finish() == code
    end = time.monotonic() + 1.0
    while port in _lt_udp_ports() and time.monotonic() < end:
        time.sleep(0.05)
    assert port not in _lt_udp_ports()
