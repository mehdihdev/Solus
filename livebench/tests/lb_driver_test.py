"""R3 ProtocolDriver seam: drivers are plugins behind a registry; a driver reads its parameters
from the robot's config (validated by the driver's own params model), never from code."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import ClassVar

import pytest
from livebench.hardware.channel import Channel, Frame
from livebench.hardware.driver import DriverRegistry, DriverStamps, ProtocolDriver
from pydantic import BaseModel, ConfigDict, Field
from solus_api.graph.packet import TelemetryPacket
from solus_api.hardware.config import (
    HardwareConfig,
    ProtocolBinding,
    TransportBinding,
    TransportKind,
)


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid")
    baud: int = Field(default=115200, ge=300, le=3_000_000)
    timeout_s: float = Field(default=0.05, gt=0, le=5)


class _Source:
    def __init__(self, device_id: str) -> None:
        self.device_id = device_id
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[TelemetryPacket]:
        yield TelemetryPacket(
            device_id=self.device_id, timestamp=datetime.now(UTC), values={"a.b": 1.0}
        )

    async def aclose(self) -> None:
        self.closed = True


class _Driver:
    driver_id: ClassVar[str] = "demo-bus"
    transports: ClassVar[frozenset[TransportKind]] = frozenset({TransportKind.USB_SERIAL})
    params_model: ClassVar[type[BaseModel]] = _Params
    display_name: ClassVar[str] = "Demo request-response bus"
    requires_packages: ClassVar[tuple[str, ...]] = ()
    stamps: ClassVar[DriverStamps] = "device"

    def open(self, channel: Channel, params: BaseModel, config: HardwareConfig) -> _Source:
        assert isinstance(params, _Params)
        return _Source(channel.identity.device_ref)


class _Chan:
    kind = TransportKind.USB_SERIAL

    def __init__(self) -> None:
        self.identity = TransportBinding(kind=TransportKind.USB_SERIAL, binding="ABC")

    def send(self, frame: Frame) -> None: ...

    def recv(self, max_bytes: int = 4096) -> Frame | None:
        return None

    def flush_input(self) -> None: ...

    def close(self) -> None: ...


def _config(driver_id: str = "demo-bus", **params: object) -> HardwareConfig:
    import uuid

    return HardwareConfig(
        robot_entity_id=uuid.uuid4(),
        identity=TransportBinding(kind=TransportKind.USB_SERIAL, binding="ABC"),
        protocol=ProtocolBinding(driver_id=driver_id, params=params),  # type: ignore[arg-type]
        provenance={"identity": {"by": "detected"}, "protocol": {"by": "user"}},  # type: ignore[dict-item]
    )


def test_register_get_and_catalog() -> None:
    registry = DriverRegistry()
    registry.register(_Driver)
    driver: ProtocolDriver = registry.get("demo-bus")
    assert driver.driver_id == "demo-bus"
    assert registry.catalog() == [
        {
            "driver_id": "demo-bus",
            "display_name": "Demo request-response bus",
            "transports": ["usb_serial"],
            "params_schema": _Params.model_json_schema(),
            "requires_packages": [],
        }
    ]
    with pytest.raises(KeyError):
        registry.get("nope")
    with pytest.raises(ValueError):
        registry.register(_Driver)


def test_params_come_from_config_and_are_validated_by_the_driver() -> None:
    registry = DriverRegistry()
    registry.register(_Driver)
    params = registry.validate_params(_config(baud=1_000_000, timeout_s=0.02).protocol)
    assert isinstance(params, _Params) and params.baud == 1_000_000
    with pytest.raises(ValueError):
        registry.validate_params(_config(bogus=1).protocol)
    with pytest.raises(ValueError):
        registry.validate_params(_config(baud=10).protocol)


def test_transport_only_keys_never_reach_a_strict_driver_model() -> None:
    registry = DriverRegistry()
    registry.register(_Driver)
    params = registry.validate_params(
        _config(baud=9600, confirmed_device_path="/dev/ttyUSB0", listen_port=14550).protocol
    )
    assert isinstance(params, _Params) and params.baud == 9600


def test_a_driver_must_support_the_channels_transport() -> None:
    registry = DriverRegistry()
    registry.register(_Driver)
    channel = _Chan()
    channel.kind = TransportKind.USB_CAN
    with pytest.raises(ValueError):
        registry.open_source(_config(), channel)


async def test_open_source_yields_packets_keyed_by_the_channel_identity() -> None:
    registry = DriverRegistry()
    registry.register(_Driver)
    source = registry.open_source(_config(baud=1_000_000), _Chan())
    packets = [packet async for packet in source]
    assert packets[0].device_id == "usb:ABC"
    await source.aclose()


def test_driver_module_names_no_vendor() -> None:
    import re
    from pathlib import Path

    import livebench.hardware.driver as module

    source = Path(module.__file__).read_text().lower()
    assert re.search(r"\b(feetech|dynamixel|lerobot|sts3215|px4|odrive|mavlink)\b", source) is None


def test_plugins_declare_the_packages_their_driver_needs() -> None:
    """SOLUSDEV-320: `requires_packages` is optional plugin metadata read duck-typed by the
    registry (like `channel_roles`); `graph/inference/config_requires` turns it into edges."""
    from livebench.plugins.dynamixel.dynamixel_driver import DynamixelDriver
    from livebench.plugins.feetech.feetech_driver import FeetechStsDriver
    from livebench.plugins.jsonlines.jsonlines_driver import JsonLinesDriver
    from livebench.plugins.lb06.lb06_driver import Lb06Driver
    from livebench.plugins.mavlink.mavlink_driver import MavlinkDriver
    from livebench.plugins.odrive.odrive_driver import OdriveCanDriver
    from livebench.plugins.raw.raw_driver import RawLinesDriver

    assert FeetechStsDriver.requires_packages == ("pyserial",)
    assert DynamixelDriver.requires_packages == ("dynamixel-sdk",)
    assert OdriveCanDriver.requires_packages == ("python-can",)
    assert MavlinkDriver.requires_packages == ("pymavlink",)
    assert Lb06Driver.requires_packages == JsonLinesDriver.requires_packages == ()
    assert RawLinesDriver.requires_packages == ()

    class _Undeclared:
        driver_id: ClassVar[str] = "bare"
        display_name: ClassVar[str] = "Bare"
        transports: ClassVar[frozenset[TransportKind]] = frozenset({TransportKind.USB_SERIAL})
        params_model: ClassVar[type[BaseModel]] = _Params

        def open(self, channel: Channel, params: BaseModel, config: HardwareConfig) -> _Source:
            return _Source("bare")

    registry = DriverRegistry()
    registry.register(_Undeclared)  # type: ignore[arg-type]  # deliberately undeclared
    registry.register(FeetechStsDriver)
    assert {row["driver_id"]: row["requires_packages"] for row in registry.catalog()} == {
        "bare": [],
        "feetech-sts": ["pyserial"],
    }


def test_the_registered_drivers_declare_who_stamps_their_data() -> None:
    """SOLUSDEV-330 P3 (decision 17): a driver states whose clock its packets carry: the host's
    (it stamps on read), the device's, or per packet (a line with `ts_us` is the device's)."""
    from livebench.hardware.registries import default_registries

    drivers = default_registries().drivers
    ids = [row["driver_id"] for row in drivers.catalog()]
    assert {driver_id: drivers.stamps(driver_id) for driver_id in ids} == {
        "raw-lines": "host",
        "feetech-sts": "host",
        "dynamixel-2": "host",
        "odrive-can": "host",
        "mavlink": "host",
        "lb06": "per_packet",
        "json-lines": "per_packet",
    }


def test_an_undeclared_or_unknown_stamps_value_reads_unknown() -> None:
    class _Bare:
        driver_id: ClassVar[str] = "bare-bus"
        display_name: ClassVar[str] = "Bare"
        transports: ClassVar[frozenset[TransportKind]] = frozenset({TransportKind.USB_SERIAL})
        params_model: ClassVar[type[BaseModel]] = _Params

        def open(self, channel: Channel, params: BaseModel, config: HardwareConfig) -> _Source:
            return _Source("bare")

    class _Sometimes(_Bare):
        driver_id: ClassVar[str] = "sometimes-bus"
        stamps: ClassVar[str] = "sometimes"

    registry = DriverRegistry()
    registry.register(_Bare)  # type: ignore[arg-type]  # deliberately undeclared
    registry.register(_Sometimes)  # type: ignore[arg-type]  # deliberately off the Literal
    registry.register(_Driver)
    assert registry.stamps("bare-bus") == "unknown"
    assert registry.stamps("sometimes-bus") == "unknown"
    assert registry.stamps("demo-bus") == "device"
    with pytest.raises(KeyError):
        registry.stamps("nope")
    assert [sorted(row) for row in registry.catalog()] == [
        ["display_name", "driver_id", "params_schema", "requires_packages", "transports"]
    ] * 3


class _FramesDriver(_Driver):
    """A driver that declares both frame checks of SOLUSDEV-330 P12."""

    driver_id: ClassVar[str] = "frames-bus"

    @staticmethod
    def listen_frames(frame: bytes) -> bool:
        return frame == b"\x01"

    @staticmethod
    def motion_frames(frame: bytes, motor_ids: frozenset[int]) -> bool:
        return frame[:1] == b"\x03" and 7 in motor_ids


def test_a_driver_that_declares_no_frame_check_answers_none_for_both() -> None:
    """SOLUSDEV-330 P12 (the driver seam; approved 2026-11-23): the two frame checks are optional
    plugin metadata read with `getattr`; an undeclared driver may send nothing behind a robot
    computer, so its checks read None."""
    registry = DriverRegistry()
    registry.register(_Driver)
    assert registry.listen_frames("demo-bus") is None
    assert registry.motion_frames("demo-bus") is None
    # not members of the protocol: a member would be required of every plugin by the type checker
    assert not hasattr(ProtocolDriver, "listen_frames")
    assert not hasattr(ProtocolDriver, "motion_frames")


def test_a_declared_frame_check_is_answered_as_the_driver_declared_it() -> None:
    registry = DriverRegistry()
    registry.register(_FramesDriver)
    listen = registry.listen_frames("frames-bus")
    motion = registry.motion_frames("frames-bus")
    assert listen is not None and motion is not None
    assert (listen(b"\x01"), listen(b"\x02")) == (True, False)
    assert motion(b"\x03\x00", frozenset({7})) is True
    assert motion(b"\x03\x00", frozenset({8})) is False
    assert motion(b"\x02\x00", frozenset({7})) is False


def test_a_frame_check_that_is_not_callable_reads_none() -> None:
    class _Wrong(_Driver):
        driver_id: ClassVar[str] = "wrong-bus"
        listen_frames: ClassVar[object] = "every frame"
        motion_frames: ClassVar[object] = 1

    registry = DriverRegistry()
    registry.register(_Wrong)  # deliberately not callables
    assert registry.listen_frames("wrong-bus") is None
    assert registry.motion_frames("wrong-bus") is None


def test_the_frame_checks_of_an_unknown_driver_raise_as_every_getter_does() -> None:
    registry = DriverRegistry()
    with pytest.raises(KeyError):
        registry.listen_frames("nope")
    with pytest.raises(KeyError):
        registry.motion_frames("nope")


def test_the_frame_checks_add_nothing_to_the_catalog() -> None:
    registry = DriverRegistry()
    registry.register(_FramesDriver)
    assert [sorted(row) for row in registry.catalog()] == [
        ["display_name", "driver_id", "params_schema", "requires_packages", "transports"]
    ]
