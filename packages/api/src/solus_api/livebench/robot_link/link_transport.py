"""The laptop's datagram transport of a robot link: socket, carriers, hello, echo, clock (P10-09).

Spec 1.8. `LinkTransport` opens the link over a started `LinkControl` (hello, eight pings,
`open`), then runs one connected UDP socket (never bound by hand: the kernel picks its port and
drops every other peer; one a family of the stored name's answers until the robot answers on
one, K34 c) with the carrier state machine on one timer: hello every 250 ms until
an authenticated ack (none within `ACK_WAIT_S`: SSH, `udp_silent`); nothing verified for
`UDP_SILENT_S` while the robot's counters say it sent UDP: SSH, `udp_stopped`; on SSH a probe
every `UDP_PROBE_S` and back after an ack and `UDP_CLEAN_S` of clean echoes. "SSH only" and a
robot with no cipher never open UDP. The laptop sends only on its own timers, never in answer
to a datagram; every datagram goes through `LinkReceiver` (one replay window for both
carriers). `LinkClock` keeps the robot's offset, bounded to a day and slewed at 10 ms a second.
Every end (the control's) closes the socket first and forgets the keys last; an end while the
start awaits the stored name's lookup fails the start, nothing left running (K34 a).
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Final, Literal

from solus_api.livebench.bench_session_index import LINK_OFFSET_MAX_US
from solus_api.livebench.robot_link.link_control import (
    CarrierWord,
    ClockSample,
    LinkAsk,
    LinkControl,
    LinkEndedError,
    LinkEndWord,
    OpenedLink,
)
from solus_api.livebench.robot_link.link_errors import link_error_sentence
from solus_api.livebench.robot_link.link_keys import LinkDirection, LinkKeys
from solus_api.livebench.robot_link.link_receive import (
    LinkReceiver,
    ReceiveChannel,
    ReceiveCounters,
    ReleasedUnit,
)
from solus_api.livebench.robot_link.link_types import (
    ACK_WAIT_S,
    ECHO_EVERY_S,
    HELLO_EVERY_MS,
    UDP_CLEAN_S,
    UDP_PROBE_S,
    UDP_SILENT_S,
    LinkCarrierSwitch,
    LinkRefusalError,
    LinkRowFacts,
    StreamerCounters,
)
from solus_api.livebench.robot_link.link_wire import (
    CONTROL_CHANNEL,
    DatagramSender,
    DatagramType,
    InnerHeader,
    pack_echo,
    pack_hello,
    unpack_echo_reply,
)
from solus_api.livebench.session_clock_types import SLEW_DIVISOR

logger = logging.getLogger(__name__)

FallbackWord = Literal["udp_silent", "udp_stopped", "ssh_only", "no_cipher"]
UdpAnswer = tuple[str, int]
UdpTarget = Callable[[int], Awaitable[UdpAnswer | list[UdpAnswer]]]  # a list: in resolver order
UDP_ANSWERS_MAX: Final = 2  # one a family: each greeted until the robot answers on one (K34 c)
_LtPhase = Literal["off", "hello", "up", "wait", "probe", "clean"]
CLOCK_WINDOW_S: Final = 10.0  # echoes kept for the minimum round trip (1.8)
CLOCK_SAMPLES_MAX: Final = 64
ECHO_RTT_MAX_NS: Final = 5_000_000_000  # a longer round trip says nothing about the clock
ECHOES_PENDING_MAX: Final = 16
_LT_AHEAD_MAX_NS: Final = LINK_OFFSET_MAX_US * 1000
_LT_CONTROL: Final = InnerHeader(CONTROL_CHANNEL)


@dataclass(frozen=True, slots=True)
class LinkTimers:
    """1.8's timers (1.2's bounds); a test may shorten them."""

    hello_every_s: float = HELLO_EVERY_MS / 1000
    ack_wait_s: float = ACK_WAIT_S
    udp_silent_s: float = UDP_SILENT_S
    probe_s: float = UDP_PROBE_S
    clean_s: float = UDP_CLEAN_S
    echo_every_s: float = ECHO_EVERY_S
    tick_s: float = 0.025  # the receiver's flush; under REORDER_WAIT_MS


def _lt_sample(sample: ClockSample) -> tuple[int, int] | None:
    """(round trip, robot ahead) in ns, or None for a sample that cannot be true."""
    rtt = (sample.t4 - sample.t1) - (sample.t3 - sample.t2)
    if sample.t4 < sample.t1 or sample.t3 < sample.t2 or not 0 <= rtt <= ECHO_RTT_MAX_NS:
        return None
    return rtt, ((sample.t2 - sample.t1) + (sample.t3 - sample.t4)) // 2


def _lt_clamp(ahead_ns: int) -> int:
    return max(-_LT_AHEAD_MAX_NS, min(_LT_AHEAD_MAX_NS, ahead_ns))


class LinkClock:
    """The robot's clock against the laptop's (robot minus laptop, as `RemoteHost.clock`).

    Set from the minimum round trip of the pings (two samples at least), then moved toward the
    minimum round trip of the last 10 s of echoes by at most 10 ms a second (R11); within a day
    either way. Pure: it reads no clock, stores nothing outside itself.
    """

    def __init__(self) -> None:
        self._ahead: int | None = None
        self._moved_at = 0.0
        self._window: deque[tuple[float, int, int]] = deque(maxlen=CLOCK_SAMPLES_MAX)
        self.method: Literal["ssh-rtt8", "udp-echo"] | None = None

    @property
    def robot_ahead_ns(self) -> int | None:
        return self._ahead

    @property
    def link_offset_us(self) -> int | None:
        """The session clock's offset (host minus robot, µs): placed = robot stamp + this."""
        return None if self._ahead is None else round(-self._ahead / 1000)

    def start(self, samples: Sequence[ClockSample], now: float) -> None:
        kept = [k for k in map(_lt_sample, samples) if k is not None]
        if len(kept) < 2:
            return
        self._ahead, self._moved_at, self.method = _lt_clamp(min(kept)[1]), now, "ssh-rtt8"

    def refine(self, sample: ClockSample, now: float) -> None:
        kept = _lt_sample(sample)
        if kept is None or self._ahead is None:
            return
        self._window.append((now, *kept))
        while self._window[0][0] < now - CLOCK_WINDOW_S:
            self._window.popleft()
        if len(self._window) < 2:
            return
        target = _lt_clamp(min(self._window, key=lambda s: s[1])[2])
        step = int((now - self._moved_at) * 1e9) // SLEW_DIVISOR
        self._ahead += max(-step, min(step, target - self._ahead))
        self._moved_at, self.method = now, "udp-echo"


class _LtDatagrams(asyncio.DatagramProtocol):
    def __init__(self, sink: Callable[[bytes], None]) -> None:
        self._sink = sink

    def datagram_received(self, data: bytes, addr: tuple[str | object, ...]) -> None:
        self._sink(data)

    def error_received(self, exc: Exception) -> None:
        return None  # an ICMP answer: silence decides, never an error


class LinkTransport:
    """One robot link's datagrams over UDP or SSH, its carrier and its clock."""

    def __init__(
        self, control: LinkControl, *, udp_target: UdpTarget, ssh_only: bool = False,
        timers: LinkTimers | None = None,
        on_units: Callable[[list[ReleasedUnit]], None] | None = None,
        clock: Callable[[], float] = time.monotonic, wall_ns: Callable[[], int] = time.time_ns,
    ) -> None:  # fmt: skip
        self.control, self._udp_target, self._ssh_only = control, udp_target, ssh_only
        self._timers, self._on_units = timers or LinkTimers(), on_units
        self._clock, self._wall_ns = clock, wall_ns
        self.clock = LinkClock()
        self.carrier: CarrierWord = "udp"
        self.fallback_reason: FallbackWord | None = None
        self._phase: _LtPhase = "off"
        self._opened: OpenedLink | None = None
        self._keys: LinkKeys | None = None
        self._receiver: LinkReceiver | None = None
        self._sender: DatagramSender | None = None
        self._udps: list[tuple[socket.socket, asyncio.DatagramTransport]] = []
        self._tasks: set[asyncio.Task[None]] = set()
        self._echoes: dict[int, None] = {}
        self._next_hello = self._hello_until = self._acked_at = self._next_probe = 0.0
        self._next_echo = 0.0
        self._robot_sent_udp: int | None = None
        self._robot_sent_at: float | None = None
        self._lost_pct: float | None = None  # the row's loss at the last counters line
        control.on_datagram = lambda body, plain: self._feed(body, "ssh", plain)
        control.on_counters = self._on_counters
        control.on_end = self._close_udp
        control.on_closed = self._forget

    # --- what the session reads ----------------------------------------------------------------
    @property
    def ended(self) -> LinkEndWord | None:
        return self.control.ended

    @property
    def tasks(self) -> tuple[asyncio.Task[None], ...]:
        return (*self._tasks, *self.control.tasks)

    @property
    def udp_up(self) -> bool:
        return self._phase == "up"

    @property
    def udp_addresses(self) -> tuple[tuple[str, int], tuple[str, int]] | None:
        """The first open socket's (local, remote) addresses (after the robot answered, the one
        it answered on), None when no UDP is open."""
        sock = next((s for s, _ in self._udps if s.fileno() != -1), None)
        if sock is None:
            return None
        local, remote = sock.getsockname(), sock.getpeername()
        return (str(local[0]), int(local[1])), (str(remote[0]), int(remote[1]))

    @property
    def udp_closed(self) -> bool:
        return all(sock.fileno() == -1 for sock, _ in self._udps)

    @property
    def link_offset_us(self) -> int | None:
        """Live: read again at each call, so the session clock follows the refinement."""
        return self.clock.link_offset_us

    @property
    def receive_counters(self) -> ReceiveCounters | None:
        return None if self._receiver is None else self._receiver.counters

    def row_facts(self) -> LinkRowFacts:
        counts = self.receive_counters
        video = self._opened.video if self._opened else ()
        return LinkRowFacts(
            carrier=self.carrier, late=counts.late if counts else 0,
            rejected=counts.rejected if counts else 0, fallback_reason=self.fallback_reason,
            error=link_error_sentence(self.ended),
            encoders=[v.encoder for v in video], lost_pct=self._lost_pct,
        )  # fmt: skip

    # --- the start ------------------------------------------------------------------------------
    async def start(self, ask: LinkAsk, channels: Mapping[int, ReceiveChannel]) -> OpenedLink:
        """Hello, pings, `open`, then UDP when the carrier is UDP; any failure ends the link."""
        try:
            return await self._start(ask, channels)
        except BaseException:
            await self.aclose()
            raise

    async def _start(self, ask: LinkAsk, channels: Mapping[int, ReceiveChannel]) -> OpenedLink:
        hello = await self.control.start()
        self.clock.start(await self.control.pings(), self._clock())
        if self._ssh_only or hello.cipher == "none":
            self.carrier, self.fallback_reason = (
                "ssh",
                "ssh_only" if self._ssh_only else "no_cipher",
            )
        opened = await self.control.open_link(ask, self.carrier)
        self._opened, self._keys = opened, opened.keys
        now = self._clock()
        self._receiver = LinkReceiver(opened.link_id, opened.keys, channels, now)
        self._sender = DatagramSender(LinkDirection.L2R, opened.link_id, opened.keys)
        self._next_echo = now + self._timers.echo_every_s
        port = opened.udp_port if self.carrier == "udp" else None
        udp = port is not None and await self._open_udp(port)
        if self.ended is not None:  # K34 a: it ended while the lookup was awaited: nothing starts
            await self._close_udp()
            raise LinkEndedError(self.ended)
        if udp:
            self._greet("hello", self._clock())
        elif self.carrier == "udp":
            self._to_ssh("udp_silent", self._clock())
        self._spawn(self._ticks())
        return opened

    async def _open_udp(self, port: int) -> bool:
        """A connected socket for each of the target's answers, in order; False (nothing left
        open) when none is numeric, resolved or reachable: the link then takes SSH, never fails
        its start."""
        try:
            got = await self._udp_target(port)
        except (OSError, ValueError) as exc:
            logger.info("robot_link.udp_unopened: error=%s", type(exc).__name__)
            return False
        for host, target in (got if isinstance(got, list) else [got])[:UDP_ANSWERS_MAX]:
            if self.ended is None:
                await self._connect_udp(host, target)
        return bool(self._udps)

    async def _connect_udp(self, host: str, target: int) -> None:
        try:
            address = ipaddress.ip_address(host)  # numeric only: resolved once, before the link
            sock = socket.socket(
                socket.AF_INET6 if address.version == 6 else socket.AF_INET, socket.SOCK_DGRAM
            )
        except (OSError, ValueError) as exc:
            logger.info("robot_link.udp_unopened: error=%s", type(exc).__name__)
            return
        try:
            sock.setblocking(False)
            sock.connect((str(address), target))  # the kernel picks the port: never bound by hand
            udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                lambda: _LtDatagrams(partial(self._feed_udp, sock)), sock=sock
            )
        except OSError as exc:
            sock.close()
            logger.info("robot_link.udp_unopened: error=%s", type(exc).__name__)
            return
        except BaseException:
            sock.close()
            raise
        self._udps.append((sock, udp))

    # --- datagrams in ---------------------------------------------------------------------------
    def _feed_udp(self, sock: socket.socket, data: bytes) -> None:
        """A UDP datagram; while more than one answer is open, the first verified one names the
        answer the robot answers on: it is kept, every other socket closed."""
        receiver = self._receiver
        if len(self._udps) < 2 or receiver is None:
            self._feed(data, "udp", False)
            return
        verified = receiver.counters.verified
        self._feed(data, "udp", False)
        if receiver.counters.verified > verified:
            for other, udp in self._udps:
                if other is not sock:
                    udp.close()  # its socket closes on the loop's next turn
            self._udps = [(s, udp) for s, udp in self._udps if s is sock]

    def _feed(self, data: bytes, carrier: CarrierWord, plain: bool) -> None:
        receiver = self._receiver
        if receiver is None or self.ended is not None:
            return
        self._take(receiver.feed(data, carrier, self._clock(), plain=plain))
        if receiver.ended is not None:
            self.control.end("over_budget")

    def _take(self, units: list[ReleasedUnit]) -> None:
        data = [u for u in units if u.dtype is DatagramType.DATA]
        for unit in units:
            if unit.dtype is DatagramType.ACK and unit.carrier == "udp":
                self._acked(self._clock())
            elif unit.dtype is DatagramType.ECHO_REPLY:
                self._echoed(unit.payload)
            elif unit.dtype is DatagramType.BYE:
                self.control.end("bye")
        if data and self._on_units is not None:
            try:
                self._on_units(data)
            except Exception as exc:  # the session's tap must never stop the link's reader
                logger.error("robot_link.units_sink_failed: error=%s", type(exc).__name__)

    def _acked(self, now: float) -> None:
        if self._phase in ("hello", "probe"):
            self._phase = "up" if self._phase == "hello" else "clean"
            self._acked_at = now

    def _echoed(self, payload: bytes) -> None:
        try:
            t1, t2, t3 = unpack_echo_reply(payload)
        except LinkRefusalError:
            return
        if self._echoes.pop(t1, False) is None:  # only an echo this laptop sent and still waits
            self.clock.refine(ClockSample(t1, t2, t3, self._wall_ns()), self._clock())

    def _on_counters(self, line: StreamerCounters) -> None:
        if self._robot_sent_udp is not None and line.sent_udp > self._robot_sent_udp:
            self._robot_sent_at = self._clock()
        self._robot_sent_udp = line.sent_udp
        counts = self.receive_counters
        if counts is not None and line.sent > 0:  # what it sent and what verified, taken at once
            lost = max(0, line.sent - counts.verified)
            self._lost_pct = round(100 * lost / line.sent, 2)

    # --- the timers: the only senders -------------------------------------------------------------
    async def _ticks(self) -> None:
        try:
            while True:
                await asyncio.sleep(self._timers.tick_s)
                self._tick(self._clock())
        except LinkRefusalError as exc:  # the only refusal a sender meets: its counter's end
            self.control.end("counter_exhausted" if exc.reason == "exhausted" else "protocol")
        except Exception as exc:  # a defect: the link ends rather than run without its timers
            logger.error("robot_link.timer_defect: error=%s", type(exc).__name__)
            self.control.end("protocol")

    def _tick(self, now: float) -> None:
        if self._receiver is not None:
            self._take(self._receiver.flush(now))
        if self._phase in ("hello", "probe"):
            self._hello(now)
        elif self._phase == "up":
            self._watch_udp(now)
        elif self._phase == "clean":
            self._clean(now)
        elif self._phase == "wait" and now >= self._next_probe:
            self._greet("probe", now)
        if now >= self._next_echo and self.ended is None:
            self._next_echo = now + self._timers.echo_every_s
            self._echo()

    def _greet(self, phase: Literal["hello", "probe"], now: float) -> None:
        """Hello from now on, every `hello_every_s`, until an ack or `ack_wait_s` passes."""
        self._phase, self._next_hello, self._hello_until = phase, now, now + self._timers.ack_wait_s

    def _hello(self, now: float) -> None:
        if now >= self._hello_until:
            if self._phase == "hello":
                self._to_ssh("udp_silent", now)
            else:
                self._phase, self._next_probe = "wait", now + self._timers.probe_s
        elif now >= self._next_hello and self._sender is not None:
            self._next_hello = now + self._timers.hello_every_s
            for sock, udp in self._udps:  # each answer in order, each hello sealing its own port
                if not udp.is_closing():
                    payload = pack_hello(time.monotonic_ns(), int(sock.getsockname()[1]))
                    udp.sendto(self._sender.datagram(DatagramType.HELLO, _LT_CONTROL, payload))

    def _watch_udp(self, now: float) -> None:
        last = self._receiver.last_verified("udp") if self._receiver else None
        quiet_since = max(last or self._acked_at, self._acked_at)
        claimed = self._robot_sent_at is not None and self._robot_sent_at > quiet_since
        if claimed and now - quiet_since >= self._timers.udp_silent_s:
            self._to_ssh("udp_stopped", now)

    def _clean(self, now: float) -> None:
        if now - self._acked_at < self._timers.clean_s:
            return
        last = self._receiver.last_verified("udp") if self._receiver else None
        if last is not None and last > self._acked_at and now - last < self._timers.clean_s:
            self._to_udp(now)
        else:
            self._phase, self._next_probe = "wait", now + self._timers.probe_s

    def _echo(self) -> None:
        if self._sender is None:
            return
        t1 = self._wall_ns()
        self._echoes[t1] = None
        while len(self._echoes) > ECHOES_PENDING_MAX:
            self._echoes.pop(next(iter(self._echoes)))
        data = self._sender.datagram(DatagramType.ECHO, _LT_CONTROL, pack_echo(t1))
        if self._phase in ("up", "clean"):
            self._send_udp(data)
        else:
            self._spawn(self._send_ssh(data))

    def _send_udp(self, data: bytes) -> None:
        for _, udp in self._udps:  # one, once the robot answered
            if not udp.is_closing():
                udp.sendto(data)

    async def _send_ssh(self, data: bytes) -> None:
        try:
            await self.control.send_datagram(data, plain=self._keys is None)
        except LinkEndedError:
            return

    # --- the carriers ---------------------------------------------------------------------------
    def _to_ssh(self, reason: FallbackWord, now: float) -> None:
        self.carrier, self.fallback_reason = "ssh", reason
        self._phase, self._next_probe = "wait", now + self._timers.probe_s
        logger.info("robot_link.carrier_ssh: reason=%s", reason)
        self._spawn(self._switch("ssh"))

    def _to_udp(self, now: float) -> None:
        self.carrier, self.fallback_reason = "udp", None
        self._phase, self._acked_at, self._robot_sent_at = "up", now, None
        logger.info("robot_link.carrier_udp")
        self._spawn(self._switch("udp"))

    async def _switch(self, to: CarrierWord) -> None:
        try:
            answer = await self.control.ask(LinkCarrierSwitch(to=to), LinkCarrierSwitch)
        except LinkEndedError:
            return
        except TimeoutError:
            self.control.end("timeout")
            return
        if answer.to != to:
            self.control.end("protocol")

    def _spawn(self, work: Awaitable[None]) -> None:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # --- the end ----------------------------------------------------------------------------------
    async def aclose(self) -> None:
        await self.control.aclose()

    async def wait_ended(self) -> LinkEndWord:
        return await self.control.wait_ended()

    async def _close_udp(self) -> None:
        """The end's first step: stop the timers, close the socket (its port is gone after)."""
        current = asyncio.current_task()
        tasks = [t for t in self._tasks if t is not current]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._phase = "off"
        for _, udp in self._udps:
            udp.close()
        if self._udps:
            await asyncio.sleep(0)  # the transport closes its socket on the next turn
        for sock, _ in self._udps:
            sock.close()

    def _forget(self) -> None:
        """The end's last step: the keys are zeroed and every reference to them dropped."""
        if self._keys is not None:
            self._keys.forget()
        self._receiver = self._sender = None
        self._echoes.clear()
