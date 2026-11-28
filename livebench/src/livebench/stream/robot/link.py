"""The robot's end of one link: its UDP socket and the SSH carrier's writer (P10-03; 1.4, 1.8).

One UDP socket on the SSH server address, port 0; nothing sent on it before a hello from the SSH
client's address with a good tag, a fresh counter and its source port sealed, then `connect()`
(the kernel drops other peers). Only authenticated datagrams are answered; after
`ROBOT_UDP_QUIET_S` without one, and on `carrier ssh`, the same sealed datagrams go as `D`
records (`P` with no cipher, and then no socket at all), through one bounded writer.
"""

from __future__ import annotations

import collections
import os
import secrets
import select
import socket
import time
from typing import Any, Callable

from . import wire

SSH_QUEUE_BYTES = 2 * 1024 * 1024  # past it a datagram is dropped (counted in `drops.queue`)
CONTROL_SLACK = 2 * wire.CONTROL_LINE_MAX + 65536  # control lines may pass the data bound by this
ROBOT_UDP_QUIET_S = 10.0  # no authenticated datagram for this long: no more UDP
OPENS_PER_S = 64  # laptop datagrams opened a second (hello 4/s, echo 1/s): a flood costs no more
READS_PER_WAKE = 256  # datagrams read in one wake, so stdin is never starved
UDP_QUEUE_DATAGRAMS = 1024  # data datagrams waiting for the socket: the largest unit fits whole
UDP_SLICE = 32  # data datagrams sent in one wake: control lines and replies go in between
UDP_WAIT_S = 0.25  # a unit waits this long for the socket (the laptop's reassembly), then drops
# the laptop's link-wide bucket (17.8 step 3), one second of burst: UDP is paced to it, from empty
LINK_DATAGRAMS_PER_S, LINK_BYTES_PER_S = 12_000, 8 * 1024 * 1024
_LN_CONTROL = wire.StreamInner(wire.CONTROL_CHANNEL)


class _LnUnit:
    """One unit's fragments waiting for the UDP socket; each is sealed only as it is sent."""

    def __init__(self, parts: list[tuple[wire.StreamInner, bytes]], at: float) -> None:
        self.parts, self.at, self.next = parts, at, 0


def udp_socket(family: int) -> socket.socket:
    """The robot's one UDP socket factory."""
    return socket.socket(family, socket.SOCK_DGRAM)


def _ln_numeric(address: str) -> bool:
    for family in (socket.AF_INET, socket.AF_INET6):
        try:
            socket.inet_pton(family, address)
            return True
        except (OSError, ValueError):
            continue
    return False


def ssh_addresses(value: str | None) -> tuple[str, str] | None:
    """`(client, server)` of `$SSH_CONNECTION`, both numeric; None when it is anything else."""
    parts = (value or "").split(" ")
    ports_ok = len(parts) == 4 and all(p.isdigit() and len(p) <= 5 for p in parts[1::2])
    return (parts[0], parts[2]) if ports_ok and all(_ln_numeric(p) for p in parts[0::2]) else None


class StreamWriter:
    """The streamer's one way out: a bounded queue on its stdout, written without blocking."""

    def __init__(self, fd: int, limit: int | None = None) -> None:
        self.fd, self.limit = fd, SSH_QUEUE_BYTES if limit is None else limit
        self._chunks: collections.deque[memoryview] = collections.deque()
        self.pending, self.broken = 0, False
        os.set_blocking(fd, False)

    def room(self, size: int) -> bool:
        return not self.broken and self.pending + size <= self.limit

    def put(self, data: bytes, droppable: bool = False) -> bool:
        """Queue `data`; a datagram past the bound is refused, a control line has some slack."""
        if not self.room(len(data) - (0 if droppable else CONTROL_SLACK)):
            return False
        self._chunks.append(memoryview(data))
        self.pending += len(data)
        return True

    def flush(self) -> None:
        """Write what the pipe takes now; a closed reader marks the writer broken."""
        while self._chunks and not self.broken:
            head = self._chunks[0]
            try:
                written = os.write(self.fd, head)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:  # EPIPE: the laptop is gone
                self.broken, self.pending = True, 0
                self._chunks.clear()
                return
            self.pending -= written
            if written < len(head):
                self._chunks[0] = head[written:]
                return
            self._chunks.popleft()

    def drain(self, seconds: float) -> None:
        """Flush for at most `seconds` (at exit, so a last error line reaches the laptop)."""
        end = time.monotonic() + seconds
        while self.pending and not self.broken and (left := end - time.monotonic()) > 0:
            select.select([], [self.fd], [], left)
            self.flush()


class _LnBucket:
    """A token bucket of `rate` a second, one second of burst."""

    def __init__(self, rate: int, clock: Callable[[], float]) -> None:
        self.rate, self.clock = rate, clock
        self.tokens, self.at = float(rate), clock()

    def take(self) -> bool:
        now = self.clock()
        self.tokens = min(float(self.rate), self.tokens + (now - self.at) * self.rate)
        self.at = now
        if self.tokens < 1:
            return False
        self.tokens -= 1
        return True


class AgreedBucket:
    """Token buckets of `count` items and `size` bytes a second, each of one second of burst: the
    laptop's shape, so what one lets go the laptop's never drops. `full` False starts them
    empty; a `spend` may go below zero (a control datagram is never held)."""

    def __init__(
        self, count: int, size: int, clock: Callable[[], float], full: bool = True
    ) -> None:
        self.rates, self.clock = (float(count), float(size)), clock
        self.levels, self.at = self.rates if full else (0.0, 0.0), clock()

    def wait_s(self, count: int, size: int) -> float:
        """How long until `count` items of `size` bytes in all may go (0: now)."""
        now = self.clock()
        gap, self.at = max(0.0, now - self.at), max(self.at, now)
        (items, held), (per_s, bytes_per_s) = self.levels, self.rates
        self.levels = (min(per_s, items + gap * per_s), min(bytes_per_s, held + gap * bytes_per_s))
        return max(0.0, (count - self.levels[0]) / per_s, (size - self.levels[1]) / bytes_per_s)

    def spend(self, size: int) -> None:
        self.levels = (self.levels[0] - 1, self.levels[1] - size)

    def take(self, size: int) -> bool:
        """One item of `size` bytes, spent when both buckets hold it; else nothing moves."""
        if self.wait_s(1, size) > 0:
            return False
        self.spend(size)
        return True


class RobotLink:
    """One link's robot end: its keys, its UDP socket (only with a cipher), the SSH carrier."""

    def __init__(
        self, writer: StreamWriter, aead: Any, addresses: tuple[str, str] | None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:  # fmt: skip
        self._writer, self._aead, self._addresses, self._clock = writer, aead, addresses, clock
        self._cipher: wire.StreamCipher | None = None
        self._sock: socket.socket | None = None
        self._peer: Any = None
        self._link_id, self._next, self._last_auth = b"", 1, 0.0
        self._window, self._opens = wire.StreamWindow(), _LnBucket(OPENS_PER_S, clock)
        self.carrier, self.port_drops = "ssh", 0
        self.ended: str | None = None  # "bye", "counter_exhausted" or "closed"
        self.sent = {"udp": 0, "ssh": 0}
        self.drops = {"queue": 0, "budget": 0, "reader": 0}
        self._units: collections.deque[_LnUnit] = collections.deque()
        self._waiting = 0  # data datagrams in `_units` not sent yet
        self._pace: AgreedBucket | None = None  # the laptop's link bucket, from the path's opening
        self._slice = UDP_SLICE  # data datagrams this wake may still send

    def open(self, link_id: bytes, laptop_salt: bytearray, carrier: str) -> tuple[str, int | None]:
        """Draw this link's one-time session key; `(its hex, the UDP port or None)`."""
        session_key = bytearray(secrets.token_bytes(wire.KEY_BYTES))
        key_hex = session_key.hex()
        self._link_id = link_id
        if self._aead is not None:
            self._cipher = wire.StreamCipher(
                self._aead, *wire.derive_robot_keys(session_key, link_id, laptop_salt)
            )
        session_key[:], laptop_salt[:] = bytes(len(session_key)), bytes(len(laptop_salt))
        port = self._bind() if self._cipher is not None and carrier == "udp" else None
        self.carrier = "udp" if port is not None else "ssh"
        return key_hex, port

    def _bind(self) -> int | None:
        if self._addresses is None:
            return None
        server = self._addresses[1]
        sock = udp_socket(socket.AF_INET6 if ":" in server else socket.AF_INET)
        try:
            sock.setblocking(False)
            sock.bind((server, 0))
        except OSError:
            sock.close()
            return None
        self._sock = sock
        return int(sock.getsockname()[1])

    def fileno(self) -> int | None:
        return None if self._sock is None else self._sock.fileno()

    def set_carrier(self, to: str) -> str:
        """`udp` only when this link has a socket; the answer is the carrier now in effect."""
        self.carrier = "udp" if to == "udp" and self._sock is not None else "ssh"
        return self.carrier

    def counters(self) -> dict[str, int]:
        udp, ssh = self.sent["udp"], self.sent["ssh"]
        return {"sent": udp + ssh, "sent_udp": udp, "sent_ssh": ssh}

    def on_readable(self) -> None:
        """Read what the UDP socket holds (bounded); refused datagrams change nothing."""
        for _ in range(READS_PER_WAKE):
            if self._sock is None:
                return
            try:
                data, source = self._sock.recvfrom(wire.RECV_BUFFER)
            except OSError:  # nothing left, or an ICMP error from the laptop's side
                return
            self._datagram(data, source)

    def _heard_from(self, source: Any) -> bool:
        if self._peer is not None:
            return bool(source[:2] == self._peer[:2])
        return self._addresses is not None and source[0] == self._addresses[0]

    def _datagram(self, data: bytes, source: Any) -> None:
        if not self._heard_from(source) or len(data) > wire.DATAGRAM_MAX or not self._opens.take():
            return
        assert self._cipher is not None and self._sock is not None
        try:
            got = wire.wire_open(self._cipher, wire.L2R, self._link_id, self._window, data, False)
            if got.dtype == wire.HELLO and wire.wire_unhello(got.payload)[1] != source[1]:
                self.port_drops += 1  # a hello replayed from a port it did not seal
                return
            if self._peer is None and got.dtype != wire.HELLO:
                return  # only a port-sealed hello opens the path; nothing is committed
            self._window.commit(got.counter)
        except wire.StreamRefusalError:
            return
        self._last_auth = self._clock()
        if self._peer is None:
            self._sock.connect(source)
            self._peer = source  # the laptop's bucket started before its hello: empty from now
            self._pace = AgreedBucket(LINK_DATAGRAMS_PER_S, LINK_BYTES_PER_S, self._clock, False)
        self._answer(got, "udp")

    def on_record(self, kind: int, body: bytes) -> None:
        """A `D` or `P` record from the laptop; the wrong kind for this link is refused."""
        sealed = kind == wire.KIND_DATAGRAM and self._cipher is not None
        if not sealed and not (kind == wire.KIND_PLAIN and self._cipher is None and self._link_id):
            raise wire.StreamRefusalError("kind")
        try:
            got = (
                wire.wire_open(self._cipher, wire.L2R, self._link_id, self._window, body)
                if self._cipher is not None
                else wire.wire_open_plain(wire.L2R, self._link_id, self._window, body)
            )
        except wire.StreamRefusalError:  # refused: nothing moved
            return
        if got.dtype != wire.HELLO:  # a hello means nothing on SSH
            self._answer(got, "ssh")

    def _answer(self, got: wire.StreamDatagram, route: str) -> None:
        if got.dtype == wire.HELLO:
            self._send(wire.ACK, _LN_CONTROL, b"", route)
        elif got.dtype == wire.ECHO:
            t2_ns = time.time_ns()
            reply = wire.wire_echo_reply(wire.wire_unecho(got.payload), t2_ns, time.time_ns())
            self._send(wire.ECHO_REPLY, _LN_CONTROL, reply, route)
        elif got.dtype == wire.BYE:
            self.ended = "bye"

    def _route(self) -> str:
        quiet = self._clock() - self._last_auth > ROBOT_UDP_QUIET_S
        return "udp" if self.carrier == "udp" and self._peer is not None and not quiet else "ssh"

    def send_unit(
        self, channel: int, seq: int, producer_us: int, unit: bytes, flags: int = 0
    ) -> bool:
        """One unit on the link, cut into fragments of one sequence; False when it was dropped."""
        if self.ended or not self._link_id:
            return False
        parts, route = wire.wire_fragments(unit), self._route()
        inners = [
            (wire.StreamInner(channel, seq, producer_us, i, len(parts), flags), part)
            for i, part in enumerate(parts)
        ]  # fmt: skip
        if route == "udp" and self._sock is not None and self._cipher is not None:
            return self._queue_unit(inners)
        if route == "ssh" and not self._writer.room(
            len(parts) * (wire.DATAGRAM_MAX + wire.RECORD_HEAD)
        ):
            self.drops["queue"] += 1
            return False
        return all(self._send(wire.DATA, inner, part, route) for inner, part in inners)

    def _queue_unit(self, inners: list[tuple[wire.StreamInner, bytes]]) -> bool:
        """A whole unit waits for the socket, or none of it (counted once)."""
        if self._waiting + len(inners) > UDP_QUEUE_DATAGRAMS:
            self.drops["queue"] += 1
            return False
        self._units.append(_LnUnit(inners, self._clock()))
        self._waiting += len(inners)
        self._flush()  # what this wake's slice and the link's bucket still allow
        return self.ended is None  # the counters ran out while it went: it did not go whole

    def wants_write(self) -> bool:
        """True while a unit waits and may go now (the streamer selects the socket for it)."""
        return self.udp_wait_s() == 0

    def udp_waiting(self) -> int:
        return self._waiting

    def udp_wait_s(self) -> float | None:
        """None when no unit waits; else how long until the head unit's next slice fits the
        laptop's link bucket (0: now), never past the moment its drop is due."""
        if not self._units:
            return None
        unit = self._units[0]
        due = max(0.0, unit.at + UDP_WAIT_S - self._clock())
        if self._pace is None or due == 0:
            return due
        count = min(UDP_SLICE, len(unit.parts) - unit.next)
        return min(due, self._pace.wait_s(count, count * wire.DATAGRAM_MAX))

    def flush_udp(self) -> None:
        """One wake's slice: at most `UDP_SLICE` waiting datagrams, each only while the laptop's
        link bucket has room; a full socket keeps the rest for its next writable wake; a unit
        at `UDP_WAIT_S`, or one the socket refused, drops its rest."""
        self._slice = UDP_SLICE
        self._flush()

    def _flush(self) -> None:
        while self._units and self._slice > 0:
            unit = self._units[0]
            if self._clock() - unit.at >= UDP_WAIT_S or self._sock is None:
                self._drop_head()
                continue
            inner, payload = unit.parts[unit.next]
            if self._pace is not None and self._pace.wait_s(1, wire.SEALED_MIN + len(payload)):
                return  # the laptop's bucket has no room yet: the loop wakes when it has
            done = self._udp(wire.DATA, inner, payload)
            if done is None:
                return
            if not done:
                self._drop_head()
                continue
            unit.next, self._waiting, self._slice = (
                unit.next + 1,
                self._waiting - 1,
                self._slice - 1,
            )
            if unit.next == len(unit.parts):
                self._units.popleft()

    def _drop_head(self) -> None:
        unit = self._units.popleft()
        self._waiting -= len(unit.parts) - unit.next
        self.drops["queue"] += 1

    def _take(self) -> int | None:
        if self._next >= wire.COUNTER_MAX:
            self.ended = "counter_exhausted"
            return None
        self._next += 1
        return self._next - 1

    def _send(self, dtype: int, inner: wire.StreamInner, payload: bytes, route: str) -> bool:
        if self._cipher is None:
            counter = self._take()
            if counter is None:
                return False
            body = wire.wire_plain(wire.R2L, dtype, self._link_id, counter, inner, payload)
            return self._ssh(wire.KIND_PLAIN, body)
        if route == "ssh" or self._sock is None:
            counter = self._take()
            if counter is None:
                return False
            data = wire.wire_seal(
                self._cipher, wire.R2L, dtype, self._link_id, counter, inner, payload
            )
            return self._ssh(wire.KIND_DATAGRAM, data)
        if self._udp(dtype, inner, payload):
            return True
        self.drops["queue"] += 1  # a control datagram the full socket could not take: lost
        return False

    def _udp(self, dtype: int, inner: wire.StreamInner, payload: bytes) -> bool | None:
        """One datagram sealed and sent on the socket: True, False (refused, or the counters
        ran out) or None (the socket's buffer is full: nothing sent, a counter spent)."""
        counter = self._take()
        if counter is None or self._cipher is None or self._sock is None:
            return False
        data = wire.wire_seal(self._cipher, wire.R2L, dtype, self._link_id, counter, inner, payload)
        try:
            self._sock.send(data)
        except BlockingIOError:
            return None
        except OSError:  # the laptop's port refused: UDP loses it
            return False
        self.sent["udp"] += 1
        self._spent(len(data))
        return True

    def _spent(self, size: int) -> None:
        """The laptop's link bucket counts every datagram, on either carrier, control too."""
        if self._pace is not None:
            self._pace.spend(size)

    def _ssh(self, kind: int, body: bytes) -> bool:
        if not self._writer.put(wire.wire_record(kind, body), droppable=True):
            self.drops["queue"] += 1
            return False
        self.sent["ssh"] += 1
        self._spent(len(body))
        return True

    def close(self) -> None:
        """Say bye on the carrier in use (best effort), close the socket, forget the keys."""
        if self._link_id and self.ended is None:
            self._send(wire.BYE, _LN_CONTROL, b"", self._route())
            self.ended = "closed"
        self._units.clear()  # what still waits for the socket goes with the link
        self._waiting = 0
        if self._sock is not None:
            self._sock.close()
            self._sock = None
        if self._cipher is not None:
            self._cipher.forget()
            self._cipher = None
