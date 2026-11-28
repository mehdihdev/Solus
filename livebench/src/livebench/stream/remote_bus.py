"""Buses behind a robot computer, read from this laptop (SOLUSDEV-330 P10-07; ADR-044 item 5 as
clarified for 6.D4 (a); the orchestrator's K13 and K24).

Serial: `open_relayed` reads a device behind a robot computer with its driver running here,
through onboarding's relay, listen-only. It builds a fresh `TransportRegistry` whose one
USB-serial opener calls the host's own (`host.registries.transports`, which claims the device
in the host's own serial owner, never this machine's) and wraps the channel in a
`ListenOnlyChannel`. Only the driver's own listen frames (`DriverRegistry.listen_frames`) may
leave, decided in ONE place (`_rb_allows`); a driver that declares none sends nothing; a refused
frame raises `OSError(EPERM)` before a byte reaches the relay and sets `refused_send`. A servo bus
(a driver that declares listen frames: the bus speaks only to a request) goes through P12-10's gate,
`remote_bus_gate.GatedListen`, instead. The connection never reconnects on its own.

CAN: the streamer reads CAN on the robot and the link carries the frames into a `FrameFeed`;
`open_link_can` gives the driver a `LinkCanChannel` over it, which never sends. Every function
blocks: the API calls them through `asyncio.to_thread`. Nothing here opens a port itself.
"""

from __future__ import annotations

import collections
import errno
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final, Protocol
from uuid import UUID

from solus_api.hardware.config import HardwareConfig, TransportBinding, TransportKind

from livebench.hardware.channel import Channel, Frame, TransportRegistry, TransportUnavailableError
from livebench.hardware.connection import RobotConnection, open_robot_connection
from livebench.hardware.driver import DriverRegistry
from livebench.hardware.registries import Registries, default_registries
from livebench.remote.errors import RemoteHostError
from livebench.stream.remote_bus_gate import GATE_NOT_QUIET, GateHost, RelayedGate
from livebench.telemetry.observing_source import EventSink, Observer

#: R6's session form: a servo bus with a byte waiting at its open does not open (P12-10).
SERVO_BUS_REFUSAL: Final = GATE_NOT_QUIET
FEED_MAX: Final = 4096  # CAN frames a feed holds for its reader before it drops new ones
CAN_WAIT_S: Final = 0.1  # one read's wait on the feed: silence is data
_RB_CAUSES: Final = 8  # how far an error's causes are followed to onboarding's own outcome


class RemoteBusRefusedError(Exception):
    """A bus behind a robot computer Live Bench does not open; its text is the fixed sentence."""

    def __init__(self, words: str) -> None:
        super().__init__(words)
        self.words = words


class RelayHost(GateHost, Protocol):
    """The slice of onboarding's `RemoteHost` used here."""

    registries: Registries

    def listen_restarts(self, device_ref: str) -> bool: ...


def _rb_allows(listen: Callable[[bytes], bool] | None, frame: Frame) -> bool:
    """THE place a frame to a bus behind a robot computer is allowed: the driver's own listen
    frames and nothing else (K24 (b)); a check that raises allows nothing."""
    if listen is None:
        return False
    try:
        return listen(frame.payload) is True
    except Exception:  # noqa: BLE001 - a driver's faulty check sends nothing
        return False


class ListenOnlyChannel:
    """A relayed channel that sends only what `_rb_allows` passes; everything else is refused."""

    def __init__(
        self,
        inner: Channel,
        listen: Callable[[bytes], bool] | None,
        *,
        on_refused: Callable[[], None] | None = None,
    ) -> None:
        self._inner, self._listen, self._on_refused = inner, listen, on_refused
        self.kind, self.identity = inner.kind, inner.identity
        self.refused_send = False

    def send(self, frame: Frame) -> None:
        if not _rb_allows(self._listen, frame):
            self.refused_send = True
            if self._on_refused is not None:
                self._on_refused()
            raise OSError(errno.EPERM, "Live Bench only listens to a device behind a computer")
        self._inner.send(frame)

    def recv(self, max_bytes: int = 4096) -> Frame | None:
        return self._inner.recv(max_bytes)

    def flush_input(self) -> None:
        self._inner.flush_input()

    def close(self) -> None:
        self._inner.close()


def _rb_host_error(error: BaseException) -> RemoteHostError | None:
    """Onboarding's own outcome under a transport error (its registry wraps what it raised)."""
    seen: BaseException | None = error
    for _ in range(_RB_CAUSES):
        if seen is None or isinstance(seen, RemoteHostError):
            return seen
        seen = seen.__cause__ or seen.__context__
    return None


def _rb_listen(drivers: DriverRegistry, driver_id: str) -> Callable[[bytes], bool] | None:
    try:
        return drivers.listen_frames(driver_id)
    except KeyError:  # an unknown driver: the connection's own check refuses it
        return None


def open_relayed(
    host: RelayHost,
    config: HardwareConfig,
    *,
    project_id: UUID,
    user_id: UUID,
    observers: Sequence[Observer] = (),
    on_event: EventSink | None = None,
    on_refused: Callable[[], None] | None = None,
) -> RobotConnection:
    """A serial device behind `host`, read listen-only through its relay. `on_refused` is called
    when the driver tried to send a frame that was refused (the session then ends)."""
    if config.identity is None or config.protocol is None:
        raise ValueError("the device's config needs an identity and a protocol before it opens")
    shared = host.registries
    listen = _rb_listen(shared.drivers, config.protocol.driver_id)
    gate = (
        None if listen is None else RelayedGate(host, shared.drivers, config, on_refused=on_refused)
    )
    config = config if gate is None else gate.config  # a servo bus: at most 10 sweeps a second

    def opener(binding: TransportBinding, params: Mapping[str, Any]) -> Channel:
        channel = shared.transports.open(binding, params)
        if gate is not None:
            return gate.wrap(channel)
        return ListenOnlyChannel(channel, listen, on_refused=on_refused)

    transports = TransportRegistry()
    transports.register(TransportKind.USB_SERIAL, opener)
    try:
        return open_robot_connection(
            config, project_id=project_id, user_id=user_id, transports=transports,
            drivers=shared.drivers, observers=observers, on_event=on_event, reconnect=False,
        )  # fmt: skip
    except TransportUnavailableError as error:
        if gate is not None and gate.not_quiet:
            raise RemoteBusRefusedError(SERVO_BUS_REFUSAL) from None
        cause = _rb_host_error(error)
        if cause is None:
            raise
        raise cause from None


def listen_restarts_remote(host: RelayHost, device_ref: str) -> bool:
    """Would listening to `device_ref` behind `host` restart its board? The robot computer says."""
    return bool(host.listen_restarts(device_ref))


class FrameFeed:
    """The CAN frames a robot link received for one interface, for one reader. Bounded: past
    `limit` a new frame is dropped and counted, so the link never waits on a slow driver."""

    def __init__(self, limit: int = FEED_MAX) -> None:
        self._frames: collections.deque[Frame] = collections.deque()
        self._limit, self._closed, self.dropped = limit, False, 0
        self._ready = threading.Condition()

    def put(self, frame: Frame) -> bool:
        with self._ready:
            if self._closed:
                return False
            if len(self._frames) >= self._limit:
                self.dropped += 1
                return False
            self._frames.append(frame)
            self._ready.notify()
            return True

    def get(self, timeout: float) -> Frame | None:
        with self._ready:
            if not self._frames and not self._closed:
                self._ready.wait(timeout)
            return self._frames.popleft() if self._frames else None

    def clear(self) -> None:
        with self._ready:
            self._frames.clear()

    def close(self) -> None:
        """The link ended: nothing more is fed, and a waiting read returns at once."""
        with self._ready:
            self._closed = True
            self._frames.clear()
            self._ready.notify_all()


class LinkCanChannel:
    """A CAN interface behind a robot computer as its driver sees it: the link's frames; it never
    sends (the streamer only reads CAN). Closing it leaves the feed, which the link owns."""

    def __init__(self, binding: TransportBinding, feed: FrameFeed) -> None:
        self.kind, self.identity, self._feed = binding.kind, binding, feed
        self._closed = False

    def send(self, frame: Frame) -> None:
        raise OSError(errno.EPERM, "CAN behind a robot computer is read-only")

    def recv(self, max_bytes: int = 4096) -> Frame | None:
        return None if self._closed else self._feed.get(CAN_WAIT_S)

    def flush_input(self) -> None:
        self._feed.clear()

    def close(self) -> None:
        self._closed = True


def open_link_can(
    config: HardwareConfig,
    feed: FrameFeed,
    *,
    project_id: UUID,
    user_id: UUID | None = None,
    drivers: DriverRegistry | None = None,
    observers: Sequence[Observer] = (),
    on_event: EventSink | None = None,
) -> RobotConnection:
    """A CAN device behind a robot computer, its driver reading the frames the link feeds."""
    if config.identity is None:
        raise ValueError("the device's config needs an identity before it opens")
    transports = TransportRegistry()
    transports.register(config.identity.kind, lambda binding, _: LinkCanChannel(binding, feed))
    return open_robot_connection(
        config, project_id=project_id, user_id=user_id, transports=transports,
        drivers=drivers or default_registries().drivers, observers=observers, on_event=on_event,
        reconnect=False,
    )  # fmt: skip
