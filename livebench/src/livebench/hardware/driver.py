"""The ProtocolDriver seam (R3): drivers are plugins behind a registry.

A driver declares which transports it can ride and a Pydantic model for its parameters; the
parameters themselves come from the robot's config (`protocol.params`), never from code, and the
register map from the part definition. Adding a driver is a new module plus a registration.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, ClassVar, Final, Literal, Protocol, get_args

from pydantic import BaseModel
from solus_api.hardware.config import HardwareConfig, ProtocolBinding, TransportKind

from livebench.hardware.channel import TRANSPORT_ONLY_PARAM_KEYS, Channel
from livebench.telemetry.stream_live import PacketSource

#: Whose clock a driver's packets carry (SOLUSDEV-330 P3, decision 17): `host` stamps each packet
#: when it is read, `device` carries the device's own time, `per_packet` decides line by line (a
#: line with `ts_us` is the device's, one without is stamped on the host when it is read).
DriverStamps = Literal["host", "device", "per_packet"]
_DECLARED_STAMPS: Final[dict[str, DriverStamps]] = {name: name for name in get_args(DriverStamps)}


class ProtocolDriver(Protocol):
    driver_id: ClassVar[str]
    display_name: ClassVar[str]
    transports: ClassVar[frozenset[TransportKind]]
    params_model: ClassVar[type[BaseModel]]
    #: Python packages the driver needs on the host (SOLUSDEV-320); optional plugin
    #: metadata, read with `getattr` like `channel_roles`, never required of a plugin.
    requires_packages: ClassVar[tuple[str, ...]] = ()
    #: Who stamps the driver's data; optional plugin metadata read with `getattr` like
    #: `requires_packages` (undeclared reads `unknown`). It never decides whether a packet is
    #: placed on a session's time axis; it says only who stamped it.
    stamps: ClassVar[DriverStamps]
    # SOLUSDEV-330 P12: two optional frame checks, read by the registry with
    # `getattr` and never required of a plugin (an undeclared driver sends
    # nothing behind a robot computer):
    #   listen_frames(frame: bytes) -> bool
    #       the frames a listen-only session behind a robot computer may send
    #       (the driver's own read requests);
    #   motion_frames(frame: bytes, motor_ids: frozenset[int]) -> bool
    #       the frames a routine may add on such a session while it holds its
    #       permit: one write to a motion register of one of the given motor
    #       ids, never broadcast.

    def open(self, channel: Channel, params: BaseModel, config: HardwareConfig) -> PacketSource:
        """A packet source over an open channel. Called off-loop; may block briefly."""
        ...


class DriverRegistry:
    def __init__(self) -> None:
        self._drivers: dict[str, ProtocolDriver] = {}

    def register(self, driver_cls: type[ProtocolDriver]) -> None:
        driver = driver_cls()
        if driver.driver_id in self._drivers:
            raise ValueError(f"driver {driver.driver_id} is already registered")
        self._drivers[driver.driver_id] = driver

    def get(self, driver_id: str) -> ProtocolDriver:
        return self._drivers[driver_id]  # KeyError: unknown driver

    def catalog(self) -> list[dict[str, Any]]:
        return [
            {
                "driver_id": driver.driver_id,
                "display_name": driver.display_name,
                "transports": sorted(kind.value for kind in driver.transports),
                "params_schema": driver.params_model.model_json_schema(),
                "requires_packages": list(self.requires_packages(driver.driver_id)),
            }
            for driver in sorted(self._drivers.values(), key=lambda d: d.driver_id)
        ]

    def requires_packages(self, driver_id: str) -> tuple[str, ...]:
        """The packages a driver declares (KeyError: unknown driver); undeclared → ()."""
        declared = getattr(self.get(driver_id), "requires_packages", ())
        if not isinstance(declared, tuple) or any(not isinstance(p, str) for p in declared):
            return ()
        return declared

    def listen_frames(self, driver_id: str) -> Callable[[bytes], bool] | None:
        """A driver's listen-only frame check (KeyError: unknown driver);
        undeclared -> None."""
        check = getattr(self.get(driver_id), "listen_frames", None)
        return check if callable(check) else None

    def motion_frames(self, driver_id: str) -> Callable[[bytes, frozenset[int]], bool] | None:
        """A driver's routine frame check (KeyError: unknown driver);
        undeclared -> None."""
        check = getattr(self.get(driver_id), "motion_frames", None)
        return check if callable(check) else None

    def stamps(self, driver_id: str) -> DriverStamps | Literal["unknown"]:
        """Who stamps a driver's data (KeyError: unknown driver); undeclared or any other
        value → `unknown`."""
        declared = getattr(self.get(driver_id), "stamps", None)
        return _DECLARED_STAMPS.get(declared, "unknown") if isinstance(declared, str) else "unknown"

    def validate_params(self, protocol: ProtocolBinding | None) -> BaseModel:
        """The driver's own model validates the config's parameters (unknown keys refused)."""
        if protocol is None:
            raise ValueError("the robot's config names no protocol driver")
        try:
            driver = self.get(protocol.driver_id)
        except KeyError:
            raise ValueError(f"unknown driver {protocol.driver_id!r}") from None
        params = {k: v for k, v in protocol.params.items() if k not in TRANSPORT_ONLY_PARAM_KEYS}
        return driver.params_model.model_validate(params)

    def channel_roles(self, config: HardwareConfig) -> dict[str, str]:
        """Optional plugin presentation evidence; undeclared channels stay unclassified."""
        if config.protocol is None:
            return {}
        declaration = getattr(self.get(config.protocol.driver_id), "channel_roles", None)
        if not callable(declaration):
            return {}
        roles = declaration(config)
        if not isinstance(roles, dict) or len(roles) > 4096:
            return {}
        return {
            name: role
            for name, role in roles.items()
            if isinstance(name, str) and 0 < len(name) <= 128 and role in ("primary", "diagnostic")
        }

    def open_source(self, config: HardwareConfig, channel: Channel) -> PacketSource:
        params = self.validate_params(config.protocol)
        assert config.protocol is not None  # validate_params refused None
        driver = self.get(config.protocol.driver_id)
        if channel.kind not in driver.transports:
            raise ValueError(
                f"driver {driver.driver_id} does not ride {channel.kind.value} transports"
            )
        return driver.open(channel, params, config)
