"""Feetech STS/SCS servo bus as a `ProtocolDriver`: a POLLING `PacketSource`.

The bus is request-response half-duplex — servos transmit nothing unsolicited — so the driver
polls Present_Position per configured address at `poll_hz`, off-loop, one request outstanding
(a sweep never starves the bus). Every 10th sweep also reads load and temperature. Addresses,
part names and calibration come from the robot's HardwareConfig; register maps and resolutions
from `feetech_definitions`; baud/timeouts from the driver params (the transport consumes them).

A servo that stops answering costs that sample only; a lost link ends the iteration so the
reconnect loop heals it. Packets are keyed by the channel identity (`usb:<serial>`), never a tty.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import threading
import time
from collections.abc import AsyncGenerator, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import ClassVar, Final, Literal

from pydantic import BaseModel, ConfigDict, Field
from solus_api.graph.packet import TelemetryPacket
from solus_api.hardware.config import (
    BusMapEntry,
    CalibrationMode,
    HardwareConfig,
    PartConfig,
    TransportKind,
    unit_for_mode,
)

from livebench.hardware.channel import Channel, as_bus_port
from livebench.hardware.driver import DriverStamps
from livebench.hardware.motion import MOTION_PORTS
from livebench.hardware.serial_owner import SerialOwner
from livebench.plugins.feetech import feetech_codec
from livebench.plugins.feetech.feetech_bus_ops import FEETECH_BUS_RULES, open_feetech_bus_ops
from livebench.plugins.feetech.feetech_codec import FeetechBus, FeetechCodec
from livebench.plugins.feetech.feetech_definitions import (
    BUS_TIMEOUT_S,
    DEFAULT_BAUD,
    DEFAULT_CANDIDATE_IDS,
    DEFAULT_RESOLUTION,
    DEFAULT_TIMEOUT_S,
    FEETECH_RESOLUTION,
    LOAD_DIRECTION_BIT,
    LOAD_MAGNITUDE_MASK,
    LOAD_PERCENT_PER_UNIT,
    MAX_SERVO_ID,
)
from livebench.plugins.feetech.feetech_motion import FeetechMotionOps

logger = logging.getLogger(__name__)

_DEFAULT_POLL_HZ: Final = 30.0
_MAX_POLL_HZ: Final = 200.0
#: Load and temperature ride every N-th sweep — health, not motion, needs no 30 Hz.
_HEALTH_EVERY_N_SWEEPS: Final = 10
_TICK_UNIT: Final = "tick"


class FeetechParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    baud: int = Field(default=DEFAULT_BAUD, ge=9600, le=1_000_000)
    timeout_s: float = Field(default=DEFAULT_TIMEOUT_S, gt=0, le=1)
    protocol_version: Literal[0, 1] = 0
    poll_hz: float = Field(default=_DEFAULT_POLL_HZ, gt=0, le=_MAX_POLL_HZ)
    #: Calibration knobs — real servos carry gearing and offsets a nominal model can't see.
    ticks_per_rev: int | None = Field(default=None, ge=2, le=0xFFFF)
    center: int | None = Field(default=None, ge=0, le=0xFFFF)


@dataclass(frozen=True)
class _FeetechJoint:
    """One polled address with its signal prefix and calibration."""

    servo_id: int
    prefix: str
    resolution: int
    center: int
    mode: CalibrationMode | None
    span: tuple[float, float] | None  # range_min..range_max for percent modes

    def position(self, ticks: int) -> tuple[float, str]:
        """The part's calibration owns the conversion (the repo's convention, not ours):
        with a calibrated range, degrees are measured from the range midpoint over
        `resolution - 1` and percent modes clamp into the range; without one, degrees fall
        back to the configured centre."""
        unit = unit_for_mode(self.mode) or _TICK_UNIT
        if self.mode is CalibrationMode.DEGREES:
            if self.span is not None:
                low, high = self.span
                return (ticks - (low + high) / 2) * 360.0 / (self.resolution - 1), unit
            return (
                FeetechCodec.ticks_to_degrees(
                    ticks, ticks_per_rev=self.resolution, center=self.center
                ),
                unit,
            )
        if self.mode in (CalibrationMode.RANGE_0_100, CalibrationMode.RANGE_M100_100) and (
            self.span is not None
        ):
            low, high = self.span
            fraction = (min(high, max(low, ticks)) - low) / (high - low)
            if self.mode is CalibrationMode.RANGE_M100_100:
                return fraction * 200.0 - 100.0, unit
            return fraction * 100.0, unit
        return float(ticks), _TICK_UNIT

    def tick_pair(self) -> tuple[float, float] | None:
        """(zero_tick, ticks_per_unit) with ticks = zero_tick + value * ticks_per_unit, the exact
        inverse of `position` (it is affine in every calibrated mode); None for a raw joint,
        which a routine refuses."""
        if self.mode is CalibrationMode.DEGREES:
            if self.span is not None:
                return (self.span[0] + self.span[1]) / 2, (self.resolution - 1) / 360.0
            return float(self.center), self.resolution / 360.0
        if self.span is None:
            return None
        low, high = self.span
        if self.mode is CalibrationMode.RANGE_0_100:
            return low, (high - low) / 100.0
        if self.mode is CalibrationMode.RANGE_M100_100:
            return (low + high) / 2, (high - low) / 200.0
        return None


def _span(part: PartConfig | None) -> tuple[float, float] | None:
    values = part.calibration.values if part is not None and part.calibration else {}
    low, high = values.get("range_min"), values.get("range_max")
    if low is None or high is None or high <= low:
        return None
    return float(low), float(high)


def _joint(
    servo_id: int, entry: BusMapEntry | None, part: PartConfig | None, params: FeetechParams
) -> _FeetechJoint:
    model = entry.model if entry is not None else None
    resolution = params.ticks_per_rev or FEETECH_RESOLUTION.get(model or "", DEFAULT_RESOLUTION)
    named = part is not None and bool(part.telemetry)
    prefix = part.telemetry[0].name.split(".")[0] if named and part else f"addr_{servo_id}"
    return _FeetechJoint(
        servo_id=servo_id,
        prefix=prefix,
        resolution=resolution,
        # lerobot's homing burn puts the calibration pose at int((res - 1) / 2) == 2047.
        center=params.center if params.center is not None else resolution // 2 - 1,
        mode=part.calibration.mode if part is not None and part.calibration else None,
        span=_span(part),
    )


def _servo_id(entry: BusMapEntry) -> int:
    if not entry.address.isdigit() or int(entry.address) > MAX_SERVO_ID:
        raise ValueError(f"bus_map address {entry.address!r} is not a servo id (0..{MAX_SERVO_ID})")
    return int(entry.address)


class FeetechPacketSource:
    """Polls present position per configured address and yields LB-06 packets."""

    def __init__(
        self,
        bus: FeetechBus,
        *,
        device_id: str,
        joints: Sequence[_FeetechJoint],
        poll_hz: float,
        seq: Iterator[int],
        owner: SerialOwner | None = None,
    ) -> None:
        self._bus = bus
        self._owner = owner  # a relayed channel's robot computer (P12): its registration key
        self._device_id = device_id
        self._joints = list(joints)
        self._period = 1.0 / poll_hz
        self._seq = seq
        self._closed = False
        #: One lock around each sweep and each motion call: writes land between sweeps.
        self._lock = threading.Lock()
        self._last: tuple[float, dict[int, int]] = (0.0, {})
        self._token: int | None = None
        self.motion_ops = FeetechMotionOps(bus, self._lock, self._joints, lambda: self._last)

    def _health(self, joint: _FeetechJoint) -> dict[str, tuple[float, str]]:
        out: dict[str, tuple[float, str]] = {}
        load = self._bus.read_register(joint.servo_id, "Present_Load")
        if load is not None:
            sign = -1.0 if load & LOAD_DIRECTION_BIT else 1.0
            out[f"{joint.prefix}.load"] = (
                sign * (load & LOAD_MAGNITUDE_MASK) * LOAD_PERCENT_PER_UNIT,
                "%",
            )
        temperature = self._bus.read_register(joint.servo_id, "Present_Temperature")
        if temperature is not None:
            out[f"{joint.prefix}.temperature"] = (float(temperature), "degC")
        return out

    def _sweep(self, with_health: bool) -> dict[str, tuple[float, str]]:
        """One sequential pass over the bus (worker thread — every read blocks)."""
        readings: dict[str, tuple[float, str]] = {}
        seen: dict[int, int] = {}
        with self._lock:
            for joint in self._joints:
                ticks = self._bus.read_register(joint.servo_id, "Present_Position")
                if ticks is None:
                    continue  # one silent/garbled servo costs one sample, not the sweep
                seen[joint.servo_id] = ticks
                readings[f"{joint.prefix}.position"] = joint.position(ticks)
                if with_health:
                    readings.update(self._health(joint))
            self._last = (time.monotonic(), seen)
        return readings

    async def __aiter__(self) -> AsyncGenerator[TelemetryPacket, None]:
        self._token = MOTION_PORTS.register(self._device_id, self.motion_ops, self._owner)
        try:
            async for packet in self._poll():
                yield packet
        finally:  # the link ended, the source closed or the consumer went away
            self._unregister()

    async def _poll(self) -> AsyncGenerator[TelemetryPacket, None]:
        for sweep in itertools.count():
            if self._closed:
                return
            started = time.monotonic()
            try:
                readings = await asyncio.to_thread(self._sweep, sweep % _HEALTH_EVERY_N_SWEEPS == 0)
            except OSError:
                return  # link lost (or closed mid-sweep) — end; ReconnectingSource heals
            if readings:
                yield TelemetryPacket(
                    device_id=self._device_id,
                    timestamp=datetime.now(tz=UTC),
                    values={name: value for name, (value, _) in readings.items()},
                    seq=next(self._seq),
                    units={name: unit for name, (_, unit) in readings.items()},
                )
            await asyncio.sleep(max(0.0, self._period - (time.monotonic() - started)))

    def _unregister(self) -> None:
        if self._token is not None:
            MOTION_PORTS.unregister(self._token)
        self.motion_ops.close()

    async def aclose(self) -> None:
        self._closed = True  # bookkeeping before the close unblocks the sweep
        self._unregister()
        try:
            await asyncio.to_thread(self._bus.close)  # a relayed close can wait on the link
        except OSError:  # pragma: no cover - best-effort
            logger.debug("feetech close failed for %s", self._device_id)


class FeetechStsDriver:
    driver_id: ClassVar[str] = "feetech-sts"
    requires_packages: ClassVar[tuple[str, ...]] = ("pyserial",)
    stamps: ClassVar[DriverStamps] = "host"
    display_name: ClassVar[str] = "Feetech STS/SCS servo bus"
    transports: ClassVar[frozenset[TransportKind]] = frozenset({TransportKind.USB_SERIAL})
    params_model: ClassVar[type[BaseModel]] = FeetechParams
    bus_ops = staticmethod(open_feetech_bus_ops)
    bus_rules = FEETECH_BUS_RULES
    bus_timeout_s = BUS_TIMEOUT_S
    #: Marker read with getattr (like `bus_ops`): a live session of this driver can be moved.
    motion = True
    listen_frames = staticmethod(feetech_codec.is_listen_request)
    motion_frames = staticmethod(feetech_codec.is_motion_write)

    def __init__(self) -> None:
        #: Per-device monotonic `seq` (packet.py contract): survives reconnect incarnations.
        self._seqs: dict[str, Iterator[int]] = {}

    def open(
        self, channel: Channel, params: BaseModel, config: HardwareConfig
    ) -> FeetechPacketSource:
        if not isinstance(params, FeetechParams):
            raise TypeError(f"{self.driver_id} expects FeetechParams, got {type(params).__name__}")
        device_id = channel.identity.device_ref
        bus = FeetechBus(as_bus_port(channel), FeetechCodec(params.protocol_version))
        entries: dict[int, BusMapEntry | None] = {
            _servo_id(e): e for e in config.bus_map if e.protocol == self.driver_id
        }
        if not entries:
            ids = bus.discover_ids(DEFAULT_CANDIDATE_IDS)
            logger.info(
                "%s: no bus_map for %s; discovered servo ids %s", self.driver_id, device_id, ids
            )
            if not ids:
                raise LookupError(
                    f"no Feetech servos answered on {device_id} (ids {DEFAULT_CANDIDATE_IDS.start}"
                    f"–{DEFAULT_CANDIDATE_IDS.stop - 1}); check servo power, baud and protocol"
                )
            entries = dict.fromkeys(ids)
        joints = [
            _joint(servo_id, entry, self._part(config, entry), params)
            for servo_id, entry in entries.items()
        ]
        return FeetechPacketSource(
            bus,
            device_id=device_id,
            joints=joints,
            poll_hz=params.poll_hz,
            seq=self._seqs.setdefault(device_id, itertools.count()),
            owner=getattr(channel, "serial_owner", None),
        )

    def channel_roles(self, config: HardwareConfig) -> dict[str, str]:
        params = FeetechParams.model_validate(
            {
                key: value
                for key, value in (config.protocol.params if config.protocol else {}).items()
                if key in FeetechParams.model_fields
            }
        )
        roles: dict[str, str] = {}
        for entry in config.bus_map:
            if entry.protocol != self.driver_id:
                continue
            joint = _joint(_servo_id(entry), entry, self._part(config, entry), params)
            roles[f"{joint.prefix}.position"] = "primary"
            roles[f"{joint.prefix}.load"] = "diagnostic"
            roles[f"{joint.prefix}.temperature"] = "diagnostic"
        return roles

    def tick_pairs(self, config: HardwareConfig) -> dict[str, tuple[int, float, float]]:
        """part entity id -> (servo_id, zero_tick, ticks_per_unit) for each calibrated joint on
        the bus map; raw (uncalibrated) joints are left out, which a routine refuses."""
        params = FeetechParams.model_validate(
            {
                key: value
                for key, value in (config.protocol.params if config.protocol else {}).items()
                if key in FeetechParams.model_fields
            }
        )
        pairs: dict[str, tuple[int, float, float]] = {}
        for entry in config.bus_map:
            if entry.protocol != self.driver_id or entry.part_entity_id is None:
                continue
            joint = _joint(_servo_id(entry), entry, self._part(config, entry), params)
            pair = joint.tick_pair()
            if pair is not None:
                pairs[str(entry.part_entity_id)] = (joint.servo_id, *pair)
        return pairs

    @staticmethod
    def _part(config: HardwareConfig, entry: BusMapEntry | None) -> PartConfig | None:
        if entry is None or entry.part_entity_id is None:
            return None
        return config.parts.get(str(entry.part_entity_id))
