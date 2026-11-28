"""The Feetech packet source's motion port (SOLUSDEV-326 P8-T2): one lock shared with motion,
registration by device_ref while the live source runs, the unit<->tick pair. Simulator only."""

import asyncio
import threading
import time
import uuid
from typing import Any

import pytest
from livebench.hardware.bus_ops import BusRefused
from livebench.hardware.driver import DriverRegistry
from livebench.hardware.motion import MotionPorts
from livebench.hardware.serial_owner import SerialOwner
from livebench.plugins.feetech import feetech_driver
from livebench.plugins.feetech.feetech_driver import FeetechStsDriver
from servo_bus_sim import ServoBusSim, SimServo
from solus_api.hardware.config import (
    BusMapEntry,
    CalibrationMode,
    FieldProvenance,
    HardwareConfig,
    PartCalibration,
    PartConfig,
    ProtocolBinding,
    ProvenanceRecord,
    TransportBinding,
    TransportKind,
)

DRIVER = "feetech-sts"
A, B, RAW = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
_USER = ProvenanceRecord(by=FieldProvenance.USER)
REF = "usb:SIM0000001"
_READ = 0x02
GOAL, PRESENT = 42, 56


def _arm_config(**params: Any) -> HardwareConfig:
    return HardwareConfig(
        robot_entity_id=uuid.uuid4(),
        identity=TransportBinding(kind=TransportKind.USB_SERIAL, binding="SIM0000001"),
        protocol=ProtocolBinding(driver_id=DRIVER, params={"poll_hz": 200, **params}),
        bus_map=[
            BusMapEntry(protocol=DRIVER, address="1", part_entity_id=A, model="STS3215"),
            BusMapEntry(protocol=DRIVER, address="2", part_entity_id=B, model="STS3215"),
            BusMapEntry(protocol=DRIVER, address="3", part_entity_id=RAW, model="STS3215"),
        ],
        parts={
            str(A): PartConfig(calibration=PartCalibration(mode=CalibrationMode.DEGREES)),
            str(B): PartConfig(
                calibration=PartCalibration(
                    mode=CalibrationMode.RANGE_0_100, values={"range_min": 2036, "range_max": 3486}
                )
            ),
            str(RAW): PartConfig(),
        },
        provenance={"identity": _USER, "protocol": _USER, "bus_map": _USER, "parts": _USER},
    )


@pytest.fixture
def ports(monkeypatch: pytest.MonkeyPatch) -> MotionPorts:
    fresh = MotionPorts(owner=SerialOwner())
    monkeypatch.setattr(feetech_driver, "MOTION_PORTS", fresh)
    return fresh


def _open_source(
    sim: ServoBusSim, config: HardwareConfig | None = None
) -> feetech_driver.FeetechPacketSource:
    registry = DriverRegistry()
    registry.register(FeetechStsDriver)
    source = registry.open_source(config or _arm_config(), sim)
    assert isinstance(source, feetech_driver.FeetechPacketSource)
    return source


def _three_servos() -> ServoBusSim:
    return ServoBusSim([SimServo(1), SimServo(2), SimServo(3)])


def registered_refs(ports: MotionPorts) -> list[str]:
    return [ref for _, ref in ports._ops]


async def test_registers_by_device_ref_when_the_source_opens_and_unregisters_on_aclose(
    ports: MotionPorts,
) -> None:
    source = _open_source(_three_servos())
    stream = source.__aiter__()
    await asyncio.wait_for(anext(stream), 2)
    assert registered_refs(ports) == [REF]
    ops = next(ops for (_, ref), (_, ops) in ports._ops.items() if ref == REF)
    assert ops is source.motion_ops
    await source.aclose()
    assert registered_refs(ports) == [] and source.motion_ops.closed
    await stream.aclose()


async def test_the_ops_see_the_latest_sweep(ports: MotionPorts) -> None:
    sim = _three_servos()
    sim.servos[0].set_position(1234)
    source = _open_source(sim)
    stream = source.__aiter__()
    before = time.monotonic()
    await asyncio.wait_for(anext(stream), 2)
    stamp, ticks = source.motion_ops.present()
    assert before <= stamp <= time.monotonic() and ticks[1] == 1234 and set(ticks) == {1, 2, 3}
    await source.aclose()
    await stream.aclose()


async def test_a_lost_link_unregisters_and_closes_the_ops(ports: MotionPorts) -> None:
    sim = _three_servos()
    source = _open_source(sim)
    stream = source.__aiter__()
    await asyncio.wait_for(anext(stream), 2)

    def broken(frame: object) -> None:
        raise OSError("link lost")

    sim.send = broken  # type: ignore[method-assign]
    with pytest.raises(StopAsyncIteration):
        for _ in range(5):
            await asyncio.wait_for(anext(stream), 2)
    assert registered_refs(ports) == [] and source.motion_ops.closed


async def test_a_consumer_that_goes_away_unregisters(ports: MotionPorts) -> None:
    source = _open_source(_three_servos())
    stream = source.__aiter__()
    await asyncio.wait_for(anext(stream), 2)
    await stream.aclose()
    assert registered_refs(ports) == []


async def test_a_newer_source_on_the_same_device_replaces_the_older(ports: MotionPorts) -> None:
    sim = _three_servos()
    first, second = _open_source(sim), _open_source(sim)
    s1, s2 = first.__aiter__(), second.__aiter__()
    await asyncio.wait_for(anext(s1), 2)
    await asyncio.wait_for(anext(s2), 2)
    assert first.motion_ops.closed and not second.motion_ops.closed
    await first.aclose()  # the older one's cleanup must not drop the newer registration
    assert registered_refs(ports) == [REF]
    await second.aclose()
    assert registered_refs(ports) == []
    await s1.aclose()
    await s2.aclose()


async def test_sweeps_and_motion_calls_never_interleave(ports: MotionPorts) -> None:
    sim = _three_servos()
    real_send, log_lock = sim.send, threading.Lock()
    log: list[tuple[int, int, int]] = []  # (servo id, instruction, address)

    def slow_send(frame: object) -> None:
        payload = frame.payload  # type: ignore[attr-defined]
        with log_lock:
            log.append((payload[2], payload[4], payload[5]))
        time.sleep(0.0005)  # widen any race
        real_send(frame)  # type: ignore[arg-type]

    sim.send = slow_send  # type: ignore[method-assign]
    source = _open_source(sim)
    stream = source.__aiter__()
    await asyncio.wait_for(anext(stream), 2)
    ops = source.motion_ops

    async def consume() -> None:
        async for _ in stream:
            pass

    task = asyncio.create_task(consume())
    await asyncio.to_thread(lambda: [ops.goal(1, 2000 + i) for i in range(40)])
    await source.aclose()
    await asyncio.wait_for(task, 2)
    assert sum(1 for _, _, address in log if address == GOAL) >= 80  # the writes did happen
    for here, after in zip(log, log[1:], strict=False):
        if here[1] == _READ and here[2] == PRESENT and here[0] == 1:
            # a sweep reads joint 1, then its health or the next joint: never a goal frame
            assert after[2] != GOAL, "a motion frame landed inside a sweep"


def test_the_tick_pair_matches_the_unit_conversion_for_every_mode() -> None:
    config = _arm_config()
    pairs = FeetechStsDriver().tick_pairs(config)
    assert set(pairs) == {str(A), str(B)}  # the uncalibrated part is left out: refused
    assert pairs[str(B)] == (2, 2036.0, 14.5)
    servo_id, zero, per = pairs[str(A)]
    assert (servo_id, zero) == (1, 2047.0)
    joint = feetech_driver._joint(
        1, config.bus_map[0], config.parts[str(A)], feetech_driver.FeetechParams()
    )
    for deg in (-45.0, 0.0, 30.0):
        assert joint.position(round(zero + deg * per))[0] == pytest.approx(deg, abs=0.1)


def test_the_driver_advertises_motion() -> None:
    assert getattr(FeetechStsDriver, "motion", False) is True


async def test_a_scs_bus_registers_but_refuses_every_write(ports: MotionPorts) -> None:
    source = _open_source(_three_servos(), _arm_config(protocol_version=1))
    stream = source.__aiter__()
    await asyncio.wait_for(anext(stream), 2)
    with pytest.raises(BusRefused) as caught:
        source.motion_ops.goal(1, 2000)
    assert caught.value.reason == "unsupported"
    await source.aclose()
    await stream.aclose()


async def test_a_channel_that_names_its_owner_registers_under_it(ports: MotionPorts) -> None:
    """A relayed channel names its robot computer's serial owner: the source registers under it,
    so this computer's lookup of the same USB serial never reaches that session's ops."""
    sim = _three_servos()
    there = SerialOwner()
    sim.serial_owner = there  # type: ignore[attr-defined]  # a relayed channel's own owner
    source = _open_source(sim)
    stream = source.__aiter__()
    await asyncio.wait_for(anext(stream), 2)
    assert list(ports._ops) == [(there, REF)]
    await source.aclose()
    assert registered_refs(ports) == []
    await stream.aclose()
