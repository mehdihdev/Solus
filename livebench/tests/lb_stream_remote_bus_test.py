"""P10-07: buses behind a robot computer (ADR-044 item 5 as clarified, 6.D4 (a); K13, K24).

A serial device behind a robot computer is read by its driver on this laptop through onboarding's
relay (`open_relayed`), over a `ListenOnlyChannel`: only the driver's own listen frames
(`DriverRegistry.listen_frames`) may leave; a driver that declares none sends nothing, and a
refused frame raises `OSError(EPERM)` and sets `refused_send` before a byte reaches the relay.
A servo bus (a driver that declares listen frames) streams through P12-10's gate. CAN
behind a computer arrives on the link (`FrameFeed`) and is read through `LinkCanChannel`, which
never sends. Every relay here is a fake host built the way `RemoteHost` builds its registries.
"""

from __future__ import annotations

import asyncio
import errno
import threading
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any, ClassVar

import pytest
from livebench.hardware import motion as motion_seam
from livebench.hardware.bus_ops import BusRefused
from livebench.hardware.channel import Channel, Frame, TransportRegistry
from livebench.hardware.driver import DriverRegistry, DriverStamps
from livebench.hardware.interrogator import InterrogatorRegistry
from livebench.hardware.registries import Registries
from livebench.hardware.serial_owner import SERIAL_OWNER, SerialOwner
from livebench.hardware.usb_serial import register_usb_serial
from livebench.plugins.odrive.odrive_codec import odrive_arbitration_id, odrive_pack_pair
from livebench.plugins.odrive.odrive_definitions import ODRIVE_CMD_GET_ENCODER_ESTIMATES
from livebench.remote.errors import RemoteHostError
from livebench.stream import remote_bus, remote_bus_gate
from pydantic import BaseModel, ConfigDict
from solus_api.agent.interfaces import TelemetryWindow
from solus_api.connectors.live import LiveStatus
from solus_api.graph.packet import TelemetryPacket
from solus_api.hardware.config import HardwareConfig, TransportBinding, TransportKind

from livebench import local, stream

PROJECT, USER = uuid.UUID(int=1), uuid.UUID(int=2)
REF = "usb:RELAYED0001"
POLL = b"\xff\xff\x01\x02\x01\xfb"  # a read request the fake servo driver sends
WRITE = b"\xff\xff\x01\x04\x03\x2a\x01\xcc"  # a write it must never get out
WAIT_S = 5.0
NOT_QUIET = "Another program is talking on this bus on the robot computer: stop it there first."


class _RbtPort:
    """A relay's serial port: the lines the device talks, and every byte written to it."""

    def __init__(self, lines: list[bytes]) -> None:
        self.baudrate = 115200
        self.lines = deque(lines)
        self.written = bytearray()
        self.closed = False
        self._tick = threading.Event()

    def read(self, size: int = 1, /) -> bytes:
        if not self.lines:
            self._tick.wait(0.01)  # the port's own read timeout: silence
            return b""
        return self.lines.popleft()[:size]

    def readline(self, size: int | None = -1, /) -> bytes:
        return self.read(4096)

    def write(self, data: bytes, /) -> int:
        self.written += data
        return len(data)

    def reset_input_buffer(self) -> None: ...

    def close(self) -> None:
        self.closed = True


class _RbtTarget:
    brain_id = str(uuid.UUID(int=4))


class _RbtHost:
    """`RemoteHost`'s registries over a fake relay: its own serial owner, the shared drivers."""

    def __init__(self, drivers: DriverRegistry, *, lines: list[bytes] | None = None) -> None:
        self.owner = SerialOwner(names_local_programs=False)
        self.lines = lines or []
        self.ports: list[_RbtPort] = []
        self.agent_missing = False
        self.asked: list[str] = []
        self.target = _RbtTarget()  # P12-10's gate: the brain, the clock, the discards
        self.mono_clock = lambda: {"slowest_ms": 1.0, "best_ms": 1.0}
        self.discarded = lambda path: 0
        transports = TransportRegistry()
        register_usb_serial(transports, opener=self._open, resolver=self._resolve, owner=self.owner)
        self.registries = Registries(transports, drivers, InterrogatorRegistry())

    def _open(self, path: str, baud: int, **_: Any) -> _RbtPort:
        port = _RbtPort(list(self.lines))
        self.ports.append(port)
        return port

    def _resolve(self, serial_number: str | None, **_: Any) -> str:
        if self.agent_missing:
            raise RemoteHostError("agent_missing")
        return "/dev/ttyUSB0"

    def listen_restarts(self, device_ref: str) -> bool:
        self.asked.append(device_ref)
        return True


class _RbtParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    baud: int = 115200


class _RbtLines:
    """A listen driver's source: one packet per line the device sends."""

    def __init__(self, channel: Channel) -> None:
        self.channel = channel
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[TelemetryPacket]:
        while not self.closed:
            frame = await asyncio.to_thread(self.channel.recv)
            if frame is not None:
                value = float(frame.payload.strip())
                yield TelemetryPacket(
                    device_id=REF, timestamp=datetime.now(UTC), values={"t.value": value}
                )

    async def aclose(self) -> None:
        self.closed = True
        self.channel.close()


class _RbtPolling(_RbtLines):
    """A polling driver's source: it asks first, then reads the answer."""

    async def __aiter__(self) -> AsyncIterator[TelemetryPacket]:
        while not self.closed:
            await asyncio.to_thread(self.channel.send, Frame(payload=POLL))
            frame = await asyncio.to_thread(self.channel.recv)
            if frame is not None:
                yield TelemetryPacket(device_id=REF, timestamp=datetime.now(UTC), values={})


class _RbtDriver:
    driver_id: ClassVar[str] = "fake-lines"
    requires_packages: ClassVar[tuple[str, ...]] = ()
    stamps: ClassVar[DriverStamps] = "host"
    display_name: ClassVar[str] = "Fake lines"
    transports: ClassVar[frozenset[TransportKind]] = frozenset({TransportKind.USB_SERIAL})
    params_model: ClassVar[type[BaseModel]] = _RbtParams
    source: ClassVar[type[_RbtLines]] = _RbtLines
    channels: ClassVar[list[Channel]] = []

    def open(self, channel: Channel, params: BaseModel, config: HardwareConfig) -> _RbtLines:
        self.channels.append(channel)
        return self.source(channel)


class _RbtPollingDriver(_RbtDriver):
    driver_id: ClassVar[str] = "fake-polling"
    source: ClassVar[type[_RbtLines]] = _RbtPolling


class _RbtServoDriver(_RbtPollingDriver):
    """A polling driver that declares its listen frames: a servo bus, refused with K13's words."""

    driver_id: ClassVar[str] = "fake-servo"
    listen_frames = staticmethod(lambda frame: frame == POLL)


def _rbt_drivers() -> DriverRegistry:
    drivers = DriverRegistry()
    for driver in (_RbtDriver, _RbtPollingDriver, _RbtServoDriver):
        drivers.register(driver)
    _RbtDriver.channels.clear()
    return drivers


def _rbt_config(driver_id: str, kind: str = "usb_serial", binding: str = "RELAYED0001") -> Any:
    params = {"bitrate": 250_000, "timeout_s": 0.01} if kind == "usb_can" else {"baud": 115200}
    return HardwareConfig.model_validate(
        {
            "robot_entity_id": str(uuid.UUID(int=3)),
            "identity": {"kind": kind, "binding": binding},
            "protocol": {"driver_id": driver_id, "params": params},
            "provenance": {"identity": {"by": "detected"}, "protocol": {"by": "user"}},
        }
    )


class _RbtInner:
    """A channel under a `ListenOnlyChannel`: what reached it."""

    kind = TransportKind.USB_SERIAL
    identity = TransportBinding(kind=TransportKind.USB_SERIAL, binding="RELAYED0001")

    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self.closed = False

    def send(self, frame: Frame) -> None:
        self.sent.append(frame.payload)

    def recv(self, max_bytes: int = 4096) -> Frame | None:
        return Frame(payload=b"1.0\n")

    def flush_input(self) -> None: ...

    def close(self) -> None:
        self.closed = True


async def _rbt_until(check: Callable[[], bool]) -> bool:
    for _ in range(int(WAIT_S / 0.01)):
        if check():
            return True
        await asyncio.sleep(0.01)
    return check()


async def _rbt_run(connection: Any) -> list[TelemetryPacket]:
    """Subscribe; the packets the tap saw until the caller's checks are done."""
    seen: list[TelemetryPacket] = []

    async def tap(packet: TelemetryPacket) -> None:
        seen.append(packet)

    connection.tap = tap
    await connection.subscribe(TelemetryWindow(duration_seconds=1.0))
    return seen


# --- the listen-only channel ---------------------------------------------------------------------


def test_a_channel_with_no_listen_frames_sends_nothing() -> None:
    inner, refused = _RbtInner(), threading.Event()
    channel = remote_bus.ListenOnlyChannel(inner, None, on_refused=refused.set)
    with pytest.raises(OSError) as raised:
        channel.send(Frame(payload=POLL))
    assert raised.value.errno == errno.EPERM
    assert channel.refused_send and refused.is_set() and inner.sent == []
    assert channel.recv() == Frame(payload=b"1.0\n")
    channel.close()
    assert inner.closed


def test_a_channel_passes_exactly_the_drivers_listen_frames() -> None:
    inner = _RbtInner()
    channel = remote_bus.ListenOnlyChannel(inner, lambda frame: frame == POLL)
    channel.send(Frame(payload=POLL))
    refused_after_poll = channel.refused_send
    with pytest.raises(OSError) as raised:
        channel.send(Frame(payload=WRITE))
    assert raised.value.errno == errno.EPERM
    assert (refused_after_poll, channel.refused_send) == (False, True)
    assert inner.sent == [POLL]


def test_a_listen_check_that_raises_refuses_the_frame() -> None:
    def broken(frame: bytes) -> bool:
        raise ValueError("a driver's own bug")

    inner = _RbtInner()
    channel = remote_bus.ListenOnlyChannel(inner, broken)
    with pytest.raises(OSError):
        channel.send(Frame(payload=POLL))
    assert inner.sent == [] and channel.refused_send


# --- serial behind a computer, through the relay --------------------------------------------------


async def test_a_listen_driver_streams_through_the_relay_and_claims_in_the_hosts_owner() -> None:
    host = _RbtHost(_rbt_drivers(), lines=[b"1.5\n", b"2.5\n"])
    connection = remote_bus.open_relayed(
        host, _rbt_config("fake-lines"), project_id=PROJECT, user_id=USER
    )
    try:
        seen = await _rbt_run(connection)
        assert await _rbt_until(lambda: len(seen) >= 2)
        assert [p.values["t.value"] for p in seen[:2]] == [1.5, 2.5]
        assert isinstance(_RbtDriver.channels[-1], remote_bus.ListenOnlyChannel)
        held = host.owner.holder(REF)
        assert held is not None and held[0].purpose == "session"
        assert SERIAL_OWNER.holder(REF) is None
        with pytest.raises(BusRefused):
            motion_seam.MOTION_PORTS.port_for(REF, PROJECT, USER)
        with pytest.raises(BusRefused):
            local.live_ticks(REF, project_id=PROJECT, user_id=USER)
        plan = _rbt_plan()
        with pytest.raises(BusRefused):
            local.start_routine(REF, plan, project_id=PROJECT, user_id=USER)
        assert all(port.written == b"" for port in host.ports)
    finally:
        await connection.aclose()
    assert host.owner.holder(REF) is None


def _rbt_plan() -> dict[str, Any]:
    joint = {
        "part_id": "p1", "label": "shoulder", "servo_id": 1, "unit": "deg", "span_lo": -100.0,
        "span_hi": 100.0, "start": 0.0, "zero_tick": 2048.0, "ticks_per_unit": 10.0,
    }  # fmt: skip
    planned = local.plan_routine(
        {"routine": "jog", "joint": "p1", "by": 2.0, "speed": 10.0}, [joint]
    )
    plan: dict[str, Any] = planned["plan"]
    return plan


async def test_a_polling_driver_ends_after_its_first_send_and_no_byte_reaches_the_relay() -> None:
    host = _RbtHost(_rbt_drivers(), lines=[b"ignored\n"])
    refused = threading.Event()
    connection = remote_bus.open_relayed(
        host,
        _rbt_config("fake-polling"),
        project_id=PROJECT,
        user_id=USER,
        on_refused=refused.set,
    )
    try:
        await _rbt_run(connection)
        assert await _rbt_until(refused.is_set)
        assert await _rbt_until(lambda: connection.status() is LiveStatus.DISCONNECTED)
        channel = _RbtDriver.channels[-1]
        assert isinstance(channel, remote_bus.ListenOnlyChannel) and channel.refused_send
        assert [bytes(port.written) for port in host.ports] == [b"", b""]
        assert len(host.ports) == 2  # the eager check and the one source: no reconnect
    finally:
        await connection.aclose()


async def test_a_polling_servo_driver_streams_sending_only_listen_frames() -> None:
    host, refused = _RbtHost(_rbt_drivers()), threading.Event()
    connection = remote_bus.open_relayed(
        host, _rbt_config("fake-servo"), project_id=PROJECT, user_id=USER, on_refused=refused.set
    )
    try:
        await _rbt_run(connection)
        assert await _rbt_until(lambda: len(host.ports) == 2 and len(host.ports[1].written) > 60)
        assert not refused.is_set() and connection.status() is not LiveStatus.DISCONNECTED
        channel = _RbtDriver.channels[-1]
        assert isinstance(channel, remote_bus_gate.GatedListen) and not channel.refused_send
    finally:
        await connection.aclose()
    written = bytes(host.ports[1].written)
    assert host.ports[0].written == b"" and written == POLL * (len(written) // len(POLL))
    assert host.owner.holder(REF) is None


class _RbtWrites(_RbtLines):
    """A servo driver's source that sends a frame its listen check refuses."""

    async def __aiter__(self) -> AsyncIterator[TelemetryPacket]:
        while not self.closed:
            await asyncio.to_thread(self.channel.send, Frame(payload=WRITE))
            yield TelemetryPacket(device_id=REF, timestamp=datetime.now(UTC), values={})


class _RbtWritingServo(_RbtServoDriver):
    driver_id: ClassVar[str] = "fake-servo-writes"
    source: ClassVar[type[_RbtLines]] = _RbtWrites


async def test_the_gates_sentence_is_read_through_the_facade_inside_on_refused() -> None:
    """P12-15 (K8): `on_refused` is called after the gate set `ended_with` and before the end
    closes it, so the API reads the sentence from `stream.gated` there."""
    drivers = _rbt_drivers()
    drivers.register(_RbtWritingServo)
    host, seen = _RbtHost(drivers), list[object]()

    def on_refused() -> None:
        channel = stream.gated(host.target.brain_id, REF)
        seen.append(None if channel is None else channel.ended_with)

    connection = remote_bus.open_relayed(host, _rbt_config("fake-servo-writes"), project_id=PROJECT,
                                         user_id=USER, on_refused=on_refused)  # fmt: skip
    try:
        await _rbt_run(connection)
        assert await _rbt_until(lambda: bool(seen))
    finally:
        await connection.aclose()
    assert seen == [remote_bus_gate.GATE_LISTEN_ONLY]
    assert all(port.written == b"" for port in host.ports)


def test_a_servo_bus_with_a_byte_waiting_is_refused_with_the_session_sentence() -> None:
    host = _RbtHost(_rbt_drivers(), lines=[b"\x01"])
    with pytest.raises(remote_bus.RemoteBusRefusedError) as refused:
        remote_bus.open_relayed(host, _rbt_config("fake-servo"), project_id=PROJECT, user_id=USER)
    assert str(refused.value) == remote_bus.SERVO_BUS_REFUSAL == NOT_QUIET
    assert all(port.written == b"" for port in host.ports) and host.owner.holder(REF) is None


def test_a_computer_with_no_relay_agent_answers_onboardings_agent_missing() -> None:
    host = _RbtHost(_rbt_drivers())
    host.agent_missing = True
    with pytest.raises(RemoteHostError) as refused:
        remote_bus.open_relayed(host, _rbt_config("fake-lines"), project_id=PROJECT, user_id=USER)
    assert refused.value.outcome == "agent_missing"
    assert str(refused.value) == "The Solus helper is not installed on the robot computer yet."


def test_listen_restarts_asks_the_robot_computer() -> None:
    host = _RbtHost(_rbt_drivers())
    assert remote_bus.listen_restarts_remote(host, REF) is True
    assert host.asked == [REF]


# --- CAN behind a computer, from the link -----------------------------------------------------


def _rbt_odrive_frames() -> list[Frame]:
    frames = []
    for k in range(5):
        arbitration = odrive_arbitration_id(0x10, ODRIVE_CMD_GET_ENCODER_ESTIMATES)
        payload = odrive_pack_pair(1.5 * k / 50, 1.5)
        frames.append(Frame(payload=payload, address=f"0x{arbitration:03x}"))
    return frames


async def test_the_odrive_driver_reads_can_frames_the_link_fed() -> None:
    feed = remote_bus.FrameFeed()
    config = _rbt_config("odrive-can", kind="usb_can", binding="ODRV-3F2A-CAN0")
    connection = remote_bus.open_link_can(config, feed, project_id=PROJECT, user_id=USER)
    try:
        for frame in _rbt_odrive_frames():
            assert feed.put(frame)
        seen = await _rbt_run(connection)
        assert await _rbt_until(lambda: len(seen) >= 5)
        assert seen[0].values["addr_0x10.velocity"] == pytest.approx(1.5)
    finally:
        await connection.aclose()


def test_a_link_can_channel_never_sends() -> None:
    binding = TransportBinding(kind=TransportKind.USB_CAN, binding="ODRV-3F2A-CAN0")
    feed = remote_bus.FrameFeed()
    channel = remote_bus.LinkCanChannel(binding, feed)
    with pytest.raises(OSError) as raised:
        channel.send(Frame(payload=b"\x01", address="0x010"))
    assert raised.value.errno == errno.EPERM
    frame = Frame(payload=b"\x02", address="0x011")
    feed.put(frame)
    assert channel.recv() == frame
    assert channel.recv() is None  # silence, after the feed's short wait
    channel.close()
    assert feed.put(frame) and channel.recv() is None  # a closed channel reads nothing


def test_the_feed_is_bounded_and_counts_what_it_drops() -> None:
    feed = remote_bus.FrameFeed(limit=2)
    frames = [Frame(payload=bytes([i]), address="0x001") for i in range(3)]
    assert [feed.put(f) for f in frames] == [True, True, False]
    assert feed.dropped == 1
    feed.close()
    assert not feed.put(frames[0]) and feed.get(0.01) is None
