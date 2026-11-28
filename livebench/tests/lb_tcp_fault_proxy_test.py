"""SOLUSDEV-330 P12-03: the TCP fault proxy (test helper), on a loopback echo pair only.

Every socket here is bound to 127.0.0.1; every thread a test starts is ended by that test.
"""

from __future__ import annotations

import select
import socket
import threading
import time
from collections.abc import Callable, Iterator

import pytest
from tcp_fault_proxy import TcpFaultProxy

WAIT_S = 5.0
TOLERANCE_S = 0.02


class EchoServer:
    """One connection, echoed back; the monotonic time of every chunk it received."""

    def __init__(self) -> None:
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.listener.settimeout(WAIT_S)
        self.port: int = self.listener.getsockname()[1]
        self.received: list[tuple[float, bytes]] = []
        self.conn: socket.socket | None = None
        self.echo = True
        self.ready = threading.Event()
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._serve, name="echo-server", daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        deadline = time.monotonic() + WAIT_S
        while not readable(self.listener, 0.02):
            if self.stopping.is_set() or time.monotonic() > deadline:
                return
        try:
            conn, _ = self.listener.accept()
        except OSError:
            return
        conn.settimeout(WAIT_S)
        self.conn = conn
        self.ready.set()
        while True:
            try:
                chunk = conn.recv(65536)
            except OSError:
                return
            if not chunk:
                return
            self.received.append((time.monotonic(), chunk))
            if self.echo:
                conn.sendall(chunk)

    def data(self) -> bytes:
        return b"".join(chunk for _, chunk in self.received)

    def close(self) -> None:
        self.stopping.set()
        if self.conn is not None:
            try:
                self.conn.shutdown(socket.SHUT_RDWR)  # wakes the thread's recv; close() would not
            except OSError:
                pass
            self.conn.close()
        self.listener.close()
        self.thread.join(WAIT_S)
        assert not self.thread.is_alive()


def recv_exactly(sock: socket.socket, size: int) -> bytes:
    sock.settimeout(WAIT_S)
    out = bytearray()
    while len(out) < size:
        chunk = sock.recv(size - len(out))
        assert chunk, "the proxy closed the connection early"
        out += chunk
    return bytes(out)


def readable(sock: socket.socket, wait_s: float) -> bool:
    ready, _, _ = select.select([sock], [], [], wait_s)
    return bool(ready)


def wait_for(check: Callable[[], bool], wait_s: float = WAIT_S) -> None:
    deadline = time.monotonic() + wait_s
    while not check():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.005)


@pytest.fixture
def echo() -> Iterator[EchoServer]:
    server = EchoServer()
    yield server
    server.close()


@pytest.fixture
def made() -> Iterator[list[TcpFaultProxy]]:
    proxies: list[TcpFaultProxy] = []
    yield proxies
    for proxy in proxies:
        proxy.close()


def connect(made: list[TcpFaultProxy], echo: EchoServer, **lag: float) -> socket.socket:
    proxy = TcpFaultProxy(echo.port, **lag)
    made.append(proxy)
    client = socket.create_connection(("127.0.0.1", proxy.port), timeout=WAIT_S)
    assert echo.ready.wait(WAIT_S)
    return client


def test_the_proxy_listens_on_loopback_only(made: list[TcpFaultProxy], echo: EchoServer) -> None:
    proxy = TcpFaultProxy(echo.port)
    made.append(proxy)
    assert proxy.address == ("127.0.0.1", proxy.port)
    assert proxy.port != echo.port


def test_bytes_pass_in_order_both_ways(made: list[TcpFaultProxy], echo: EchoServer) -> None:
    with connect(made, echo) as client:
        sent = b"".join(bytes([n % 251]) * (n + 1) for n in range(200))
        for start in range(0, len(sent), 997):
            client.sendall(sent[start : start + 997])
        assert recv_exactly(client, len(sent)) == sent
    assert echo.data() == sent


def test_delay_holds_each_direction(made: list[TcpFaultProxy], echo: EchoServer) -> None:
    delay = 0.15
    with connect(made, echo, delay_s=delay) as client:
        start = time.monotonic()
        client.sendall(b"x")
        assert recv_exactly(client, 1) == b"x"
        back = time.monotonic()
    (arrived, _), *_ = echo.received
    assert abs((arrived - start) - delay) <= TOLERANCE_S
    assert abs((back - arrived) - delay) <= TOLERANCE_S


def test_a_direction_of_its_own_lag(made: list[TcpFaultProxy], echo: EchoServer) -> None:
    with connect(made, echo) as client:
        made[0].set_lag("down", 0.1)
        start = time.monotonic()
        client.sendall(b"y")
        assert recv_exactly(client, 1) == b"y"
        back = time.monotonic()
    (arrived, _), *_ = echo.received
    assert arrived - start < TOLERANCE_S
    assert abs((back - arrived) - 0.1) <= TOLERANCE_S


def test_lag_refuses_a_negative_or_unknown_direction(
    made: list[TcpFaultProxy], echo: EchoServer
) -> None:
    with pytest.raises(ValueError):
        TcpFaultProxy(echo.port, delay_s=-1.0)
    proxy = TcpFaultProxy(echo.port)
    made.append(proxy)
    with pytest.raises(ValueError):
        proxy.set_lag("sideways", 0.1)
    with pytest.raises(ValueError):
        proxy.stall(-0.5)


def test_stall_holds_then_releases_every_byte_in_order(
    made: list[TcpFaultProxy], echo: EchoServer
) -> None:
    with connect(made, echo) as client:
        client.sendall(b"0")
        assert recv_exactly(client, 1) == b"0"
        echo.received.clear()
        stalled = time.monotonic()
        made[0].stall(1.0)
        for part in (b"ab", b"cd", b"ef"):
            client.sendall(part)
        assert not readable(client, 0.8)
        assert echo.received == []
        assert recv_exactly(client, 6) == b"abcdef"
    (first, _), *_ = echo.received
    assert abs((first - stalled) - 1.0) <= TOLERANCE_S
    assert echo.data() == b"abcdef"


def test_blackhole_keeps_both_sockets_open_and_forwards_nothing(
    made: list[TcpFaultProxy], echo: EchoServer
) -> None:
    with connect(made, echo) as client:
        client.sendall(b"hello")
        assert recv_exactly(client, 5) == b"hello"
        made[0].blackhole()
        client.sendall(b"lost")
        assert echo.conn is not None
        echo.conn.sendall(b"also lost")
        assert not readable(client, 0.4)  # nothing arrives, and no EOF either
        assert echo.data() == b"hello"
        client.sendall(b"still open")  # the proxy still holds the client's socket
        assert echo.thread.is_alive()


def test_cut_closes_both_sockets(made: list[TcpFaultProxy], echo: EchoServer) -> None:
    with connect(made, echo) as client:
        client.sendall(b"hi")
        assert recv_exactly(client, 2) == b"hi"
        made[0].cut()
        assert readable(client, WAIT_S)
        try:
            assert client.recv(16) == b""
        except ConnectionResetError:
            pass
        echo.thread.join(WAIT_S)
        assert not echo.thread.is_alive()  # the server side saw its socket close


def test_the_log_counts_bytes_with_times(made: list[TcpFaultProxy], echo: EchoServer) -> None:
    with connect(made, echo) as client:
        client.sendall(b"z" * 1000)
        assert recv_exactly(client, 1000) == b"z" * 1000
    proxy = made[0]
    wait_for(lambda: proxy.forwarded("down") == 1000)
    assert proxy.forwarded("up") == 1000
    events = proxy.log
    assert sum(e.count for e in events if e.direction == "up") == 1000
    assert sum(e.count for e in events if e.direction == "down") == 1000
    times = [e.at_s for e in events]
    assert times == sorted(times)


def test_every_thread_ends_on_close(echo: EchoServer) -> None:
    proxy = TcpFaultProxy(echo.port, delay_s=0.01)
    with socket.create_connection(("127.0.0.1", proxy.port), timeout=WAIT_S) as client:
        client.sendall(b"abc")
        assert recv_exactly(client, 3) == b"abc"
        threads = proxy.threads()
        assert len(threads) >= 5  # the listener, then a reader and a writer per direction
        proxy.close()
        assert not readable(client, 0.0) or client.recv(16) == b""
    assert all(not thread.is_alive() for thread in threads)
    assert not [t for t in threading.enumerate() if t.name.startswith("tcp-fault-proxy")]


def test_close_with_no_connection_ends_the_listener(echo: EchoServer) -> None:
    proxy = TcpFaultProxy(echo.port)
    (listener,) = proxy.threads()
    proxy.close()
    proxy.close()  # twice is harmless
    assert not listener.is_alive()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", proxy.port), timeout=1.0).close()
