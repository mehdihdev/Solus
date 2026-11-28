"""SOLUSDEV-330 P12-03 (test helper): a TCP fault proxy, 127.0.0.1:0 to 127.0.0.1:<target>.
Per direction ("up" = to the target) a delay and a jitter; `stall`, `blackhole` (forward nothing,
keep both sockets open) and `cut` (close both); a byte-count log with monotonic times. Threads
only: no root, no `tc`, no other address."""

from __future__ import annotations

import collections
import logging
import random
import select
import socket
import threading
import time
from dataclasses import dataclass
from typing import Final

log = logging.getLogger(__name__)

LOOPBACK: Final = "127.0.0.1"
DIRECTIONS: Final = ("up", "down")
_CHUNK: Final = 65536
_POLL_S: Final = 0.05
_CONNECT_S: Final = 5.0
_JOIN_S: Final = 5.0
_THREAD: Final = "tcp-fault-proxy"
_Ends = tuple[socket.socket, socket.socket]  # (read from, write to)


@dataclass(frozen=True)
class ProxyEvent:
    at_s: float
    direction: str
    count: int


def _checked(direction: str, *seconds: float) -> str:
    if direction not in DIRECTIONS or any(s < 0 for s in seconds):
        raise ValueError("a direction is 'up' or 'down'; a delay is never negative")
    return direction


def _shut(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)  # wakes a recv in another thread; close() alone would not
    except OSError:
        pass  # already closed
    sock.close()


class _Pump:
    """One direction: the reader stamps each chunk due, the writer sends it then, in order."""

    def __init__(self, proxy: TcpFaultProxy, direction: str, ends: _Ends) -> None:
        self._proxy, self.direction, (self._src, self._dst) = proxy, direction, ends
        self._queue: collections.deque[tuple[float, bytes]] = collections.deque()
        self._cond = threading.Condition()
        self._last_due = 0.0
        self._stopped = False
        self.threads = tuple(
            threading.Thread(target=run, name=f"{_THREAD}-{direction}", daemon=True)
            for run in (self._read, self._write)
        )

    def stop(self) -> None:
        with self._cond:
            self._stopped = True
            self._cond.notify_all()

    def _read(self) -> None:
        chunk = b"-"
        while chunk:
            try:
                chunk = self._src.recv(_CHUNK)
            except OSError:
                chunk = b""
            if self._proxy.blackholed:
                continue  # dropped; a blackholed link passes no EOF either
            with self._cond:
                self._last_due = max(self._proxy.due(self.direction), self._last_due)
                self._queue.append((self._last_due, chunk))  # b"" is the EOF, passed on in order
                self._cond.notify_all()

    def _next(self) -> bytes | None:
        """The head chunk once it is due and no stall holds it; None once stopped."""
        with self._cond:
            while not self._stopped:
                head = self._queue[0][0] if self._queue else time.monotonic() + _POLL_S
                left = max(head, self._proxy.held_until) - time.monotonic()
                if left <= 0:
                    return self._queue.popleft()[1]
                self._cond.wait(min(left, _POLL_S))
            return None

    def _write(self) -> None:
        try:
            while (chunk := self._next()) is not None:
                if not chunk:
                    self._dst.shutdown(socket.SHUT_WR)
                    return
                if not self._proxy.blackholed:
                    self._dst.sendall(chunk)
                    self._proxy.record(self.direction, len(chunk))
        except OSError:
            log.debug("tcp fault proxy: a send failed direction=%s", self.direction)


class _Link:
    """One accepted connection, its upstream socket and its two pumps."""

    def __init__(self, proxy: TcpFaultProxy, client: socket.socket, upstream: socket.socket):
        self._socks = (client, upstream)
        self._pumps = (_Pump(proxy, "up", self._socks), _Pump(proxy, "down", self._socks[::-1]))
        self.threads = [thread for pump in self._pumps for thread in pump.threads]
        for thread in self.threads:
            thread.start()

    def close(self) -> None:
        for pump in self._pumps:
            pump.stop()
        for sock in self._socks:
            _shut(sock)


class TcpFaultProxy:
    def __init__(self, target_port: int, *, delay_s: float = 0.0, jitter_s: float = 0.0) -> None:
        self._lags = {d: (delay_s, jitter_s) for d in DIRECTIONS if _checked(d, delay_s, jitter_s)}
        self._target_port = target_port
        self._lock = threading.Lock()
        self._random = random.Random()  # noqa: S311 - jitter, not a secret
        self.held_until = 0.0  # read by the pumps without the lock: one float, written whole
        self.blackholed = False
        self._log: list[ProxyEvent] = []
        self._links: list[_Link] = []
        self._stopped = threading.Event()
        self._listener = socket.create_server((LOOPBACK, 0))
        self.address: tuple[str, int] = self._listener.getsockname()[:2]
        self.port = self.address[1]
        self._accepter = threading.Thread(target=self._accept, name=_THREAD, daemon=True)
        self._accepter.start()

    def __enter__(self) -> TcpFaultProxy:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def due(self, direction: str) -> float:
        with self._lock:
            delay, jitter = self._lags[direction]
            delay += self._random.uniform(0.0, jitter) if jitter else 0.0
        return time.monotonic() + delay

    def record(self, direction: str, count: int) -> None:
        with self._lock:
            self._log.append(ProxyEvent(time.monotonic(), direction, count))

    # ---- the faults

    def set_lag(self, direction: str, delay_s: float, jitter_s: float = 0.0) -> None:
        with self._lock:
            self._lags[_checked(direction, delay_s, jitter_s)] = (delay_s, jitter_s)

    def stall(self, seconds: float) -> None:
        _checked("up", seconds)
        with self._lock:
            self.held_until = max(self.held_until, time.monotonic() + seconds)

    def blackhole(self) -> None:
        self.blackholed = True

    def cut(self) -> None:
        with self._lock:
            links = list(self._links)
        for link in links:
            link.close()

    # ---- the log and the threads

    @property
    def log(self) -> tuple[ProxyEvent, ...]:
        with self._lock:
            return tuple(self._log)

    def forwarded(self, direction: str) -> int:
        wanted = _checked(direction)
        return sum(event.count for event in self.log if event.direction == wanted)

    def threads(self) -> list[threading.Thread]:
        with self._lock:
            return [self._accepter, *(t for link in self._links for t in link.threads)]

    def _accept(self) -> None:
        while not self._stopped.is_set():
            if select.select([self._listener], [], [], _POLL_S)[0] and not self._stopped.is_set():
                try:
                    client, _ = self._listener.accept()
                except OSError:
                    continue
                self._join(client)

    def _join(self, client: socket.socket) -> None:
        try:
            upstream = socket.create_connection((LOOPBACK, self._target_port), timeout=_CONNECT_S)
        except OSError:
            log.debug("tcp fault proxy: the target refused a connection")
            client.close()
            return
        upstream.settimeout(None)
        with self._lock:
            self._links.append(_Link(self, client, upstream))

    def close(self) -> None:
        """Stop accepting, close every connection and join every thread this proxy started."""
        self._stopped.set()
        self._accepter.join(_JOIN_S)
        self._listener.close()
        self.cut()
        for thread in self.threads():
            thread.join(_JOIN_S)
