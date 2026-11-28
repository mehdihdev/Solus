"""A user-space UDP proxy for the robot link's tests (P10-10; spec 1.8, 1.17; 10.4, 10.8).

No root, no tc, no iptables. The laptop connects to the FRONT socket (127.0.0.1, port 0); the
first sender there is the laptop and every other sender is counted and dropped. The BACK
socket is connected to the robot. A connected laptop seals its own local port in its hello
(1.8), so to forward without rewriting that port the back socket binds the laptop's own
ephemeral port on another loopback address, `PROXY_BACK_HOST` (the robot's `laptop_host`, or
`SSH_CONNECTION`'s client address, names it); `rewrite_port=True` binds port 0 instead, the
NAT of 6.B24.

Faults (`ProxyFaults`, replaceable while running): drop a share of datagrams decided by a
seeded `random.Random` (a failure replays from its seed), swap pairs, delay, duplicate,
block 100 % (UDP blocked), each for the directions named. Every forwarded datagram is
captured, per direction and in order (`captured`), for the capture test of 10.4. Bounded:
held datagrams (`pending_max`), the capture (`capture_max_bytes`), a run limit; `aclose()`
cancels every timer and task and closes both sockets. A test helper: nothing under `src/`
imports it.
"""

from __future__ import annotations

import asyncio
import logging
import random
import socket
from collections.abc import Callable
from dataclasses import dataclass, field
from types import TracebackType
from typing import Final, Literal

from solus_api.livebench.robot_link.link_types import RECV_BUFFER

_LOG = logging.getLogger(__name__)
PROXY_BACK_HOST: Final = "127.0.0.2"
PROXY_RUN_LIMIT_S: Final = 60.0
PROXY_PENDING_MAX: Final = 1024
PROXY_CAPTURE_MAX_BYTES: Final = 64 * 1024 * 1024
SWAP_HOLD_S: Final = 0.1  # a held datagram with no follower goes on alone after this

Direction = Literal["l2r", "r2l"]
Addr = tuple[str, int]
_BOTH: Final[frozenset[Direction]] = frozenset({"l2r", "r2l"})


@dataclass(frozen=True, slots=True)
class ProxyFaults:
    drop_pct: float = 0.0  # 0 to 100, each datagram on its own, from the seeded generator
    swap: bool = False  # each pair goes on in the other order
    delay_ms: float = 0.0
    duplicate: bool = False
    block: bool = False  # 100 %: UDP blocked
    directions: frozenset[Direction] = _BOTH


@dataclass(frozen=True, slots=True)
class CapturedDatagram:
    direction: Direction
    data: bytes = field(repr=False)
    at: float  # the loop's clock when it was forwarded


@dataclass(slots=True)
class ProxyStats:
    seen: int = 0
    forwarded: int = 0
    dropped: int = 0
    blocked: int = 0
    overflow: int = 0  # past `pending_max`
    send_errors: int = 0


def _rx_socket(bind: Addr) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    sock.bind(bind)
    return sock


class RobotLinkProxy:
    """Forwards datagrams between a laptop and the robot at `target`, with faults on request."""

    def __init__(
        self, target: Addr, *, seed: int, faults: ProxyFaults | None = None,
        rewrite_port: bool = False, back_host: str = PROXY_BACK_HOST,
        run_limit_s: float = PROXY_RUN_LIMIT_S, pending_max: int = PROXY_PENDING_MAX,
        capture_max_bytes: int = PROXY_CAPTURE_MAX_BYTES,
    ) -> None:  # fmt: skip
        self.target = target
        self.faults = faults or ProxyFaults()
        self.rewrite_port = rewrite_port
        self.back_host = back_host
        self.run_limit_s = run_limit_s
        self.pending_max = pending_max
        self.capture_max_bytes = capture_max_bytes
        self.strangers = 0
        self.capture_dropped = 0
        self.expired = False
        self._rng = random.Random(seed)
        self._stats: dict[Direction, ProxyStats] = {"l2r": ProxyStats(), "r2l": ProxyStats()}
        self._capture: list[CapturedDatagram] = []
        self._capture_bytes = 0
        self._client: Addr | None = None
        self._front: socket.socket | None = None
        self._back: socket.socket | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._timers: dict[int, asyncio.TimerHandle] = {}
        self._next_timer = 0
        self._held: dict[Direction, tuple[bytes, int] | None] = {"l2r": None, "r2l": None}
        self._limit: asyncio.TimerHandle | None = None
        self._tick = asyncio.Event()

    async def __aenter__(self) -> RobotLinkProxy:
        await self.start()
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.aclose()

    async def start(self) -> None:
        self._front = _rx_socket(("127.0.0.1", 0))
        self._pump(self._front, "l2r")
        loop = asyncio.get_running_loop()
        self._limit = loop.call_later(self.run_limit_s, self._expire)

    async def aclose(self) -> None:
        """Cancel every timer and task, await the tasks, close both sockets."""
        self._expire()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for sock in (self._front, self._back):
            if sock is not None:
                sock.close()
        _LOG.info(
            "robot_link_proxy.closed l2r=%s r2l=%s strangers=%d",
            self._stats["l2r"], self._stats["r2l"], self.strangers,
        )  # fmt: skip

    def _expire(self) -> None:
        if self.expired:
            return
        self.expired = True
        for handle in [*self._timers.values(), self._limit]:
            if handle is not None:
                handle.cancel()
        self._timers.clear()
        for task in self._tasks:
            task.cancel()
        self._tick.set()

    # --- reading -----------------------------------------------------------------------------
    @property
    def front_port(self) -> int:
        assert self._front is not None, "start() first"
        return int(self._front.getsockname()[1])

    @property
    def closed(self) -> bool:
        return all(s is None or s.fileno() == -1 for s in (self._front, self._back))

    @property
    def capture(self) -> tuple[CapturedDatagram, ...]:
        return tuple(self._capture)

    def captured(self, direction: Direction) -> list[bytes]:
        """Every datagram forwarded in `direction`, in order, as bytes."""
        return [c.data for c in self._capture if c.direction == direction]

    def stats(self, direction: Direction) -> ProxyStats:
        return self._stats[direction]

    def set_faults(self, faults: ProxyFaults) -> None:
        self.faults = faults

    async def _wait(self, ready: Callable[[], bool], timeout: float) -> None:
        async with asyncio.timeout(timeout):
            while not ready():
                self._tick.clear()
                await self._tick.wait()

    async def wait_seen(self, direction: Direction, count: int, timeout: float) -> None:
        await self._wait(lambda: self._stats[direction].seen >= count, timeout)

    async def wait_stat(self, name: str, value: int, timeout: float) -> None:
        await self._wait(lambda: int(getattr(self, name)) >= value, timeout)

    async def wait_expired(self, timeout: float) -> None:
        await self._wait(lambda: self.expired, timeout)

    # --- forwarding ------------------------------------------------------------------------------
    def _pump(self, sock: socket.socket, direction: Direction) -> None:
        task = asyncio.create_task(self._read(sock, direction))
        task.add_done_callback(lambda _task: sock.close())  # after the reader left the fd
        self._tasks.append(task)

    async def _read(self, sock: socket.socket, direction: Direction) -> None:
        loop = asyncio.get_running_loop()
        while not self.expired:
            try:
                data, addr = await loop.sock_recvfrom(sock, RECV_BUFFER)
            except ConnectionRefusedError:  # an ICMP answer to an earlier send
                continue
            if direction == "r2l" or self._from_client(addr):
                self._route(direction, data)
            self._tick.set()

    def _from_client(self, addr: Addr) -> bool:
        if self._client is None:
            self._client = addr
            port = 0 if self.rewrite_port else addr[1]
            self._back = _rx_socket((self.back_host, port))
            self._back.connect(self.target)
            self._pump(self._back, "r2l")
        if addr != self._client:
            self.strangers += 1
            return False
        return True

    def _route(self, direction: Direction, data: bytes) -> None:
        st = self._stats[direction]
        st.seen += 1
        faults = self.faults if direction in self.faults.directions else ProxyFaults()
        if faults.block:
            st.blocked += 1
            return
        if self._rng.random() * 100.0 < faults.drop_pct:
            st.dropped += 1
            return
        for unit in self._swapped(direction, data) if faults.swap else [data]:
            for _ in range(2 if faults.duplicate else 1):
                self._later(direction, unit, faults.delay_ms / 1000.0)

    def _swapped(self, direction: Direction, data: bytes) -> list[bytes]:
        held = self._held[direction]
        if held is None:
            key = self._timer(SWAP_HOLD_S, self._release, direction)
            self._held[direction] = (data, key)
            return []
        self._held[direction] = None
        timer = self._timers.pop(held[1], None)
        if timer is not None:
            timer.cancel()
        return [data, held[0]]

    def _release(self, direction: Direction) -> None:
        held, self._held[direction] = self._held[direction], None
        if held is not None:
            self._send(direction, held[0])

    def _later(self, direction: Direction, data: bytes, delay_s: float) -> None:
        if delay_s <= 0:
            self._send(direction, data)
        elif len(self._timers) >= self.pending_max:
            self._stats[direction].overflow += 1
        else:
            self._timer(delay_s, self._send, direction, data)

    def _timer(self, delay_s: float, action: Callable[..., None], *args: object) -> int:
        key, self._next_timer = self._next_timer, self._next_timer + 1

        def fire() -> None:
            self._timers.pop(key, None)
            action(*args)

        self._timers[key] = asyncio.get_running_loop().call_later(delay_s, fire)
        return key

    def _send(self, direction: Direction, data: bytes) -> None:
        st = self._stats[direction]
        try:
            if direction == "l2r" and self._back is not None:
                self._back.send(data)
            elif direction == "r2l" and self._front is not None and self._client is not None:
                self._front.sendto(data, self._client)
            else:
                return
        except OSError:  # a full buffer, a closed socket, an ICMP answer
            st.send_errors += 1
            return
        st.forwarded += 1
        self._record(direction, data)

    def _record(self, direction: Direction, data: bytes) -> None:
        if self._capture_bytes + len(data) > self.capture_max_bytes:
            self.capture_dropped += 1
            return
        self._capture_bytes += len(data)
        at = asyncio.get_running_loop().time()
        self._capture.append(CapturedDatagram(direction, data, at))
