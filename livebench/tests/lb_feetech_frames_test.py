"""The Feetech frame checks (SOLUSDEV-330 P12-05, spec 1.4): what a listen-only session behind a
robot computer may send, and what a routine may add while it holds its permit. Pure functions on
one frame; the simulator supplies the driver's real sweep frames. Never a real port."""

from __future__ import annotations

import random
import uuid

import pytest
from livebench.hardware.driver import DriverRegistry
from livebench.plugins.feetech.feetech_codec import (
    FeetechCodec,
    is_listen_request,
    is_motion_write,
)
from livebench.plugins.feetech.feetech_definitions import STS_CONTROL_TABLE
from livebench.plugins.feetech.feetech_driver import FeetechParams, FeetechStsDriver
from servo_bus_sim import ServoBusSim, SimServo
from solus_api.hardware.config import (
    FieldProvenance,
    HardwareConfig,
    ProtocolBinding,
    ProvenanceRecord,
    TransportBinding,
    TransportKind,
)

_CODEC = FeetechCodec(0)
_T = STS_CONTROL_TABLE
_PING, _READ, _WRITE, _ACTION, _RESET = 0x01, 0x02, 0x03, 0x05, 0x06
_SYNC_READ, _SYNC_WRITE = 0x82, 0x83
_IDS = frozenset({1, 2, 3})
_SWEEPS_IN_10_S = 300  # the default 30 Hz poll
_HEALTH_EVERY = 10
_FUZZ_SEED = 1205
_FUZZ_FRAMES = 10_000
_USER = ProvenanceRecord(by=FieldProvenance.USER)


def _frame(servo_id: int, instruction: int, params: bytes = b"") -> bytes:
    return FeetechCodec.frame(servo_id, instruction, params)


def _discovery_config() -> HardwareConfig:
    return HardwareConfig(
        robot_entity_id=uuid.uuid4(),
        identity=TransportBinding(kind=TransportKind.USB_SERIAL, binding="SIM0000001"),
        protocol=ProtocolBinding(driver_id="feetech-sts", params={}),
        bus_map=[],
        parts={},
        provenance={"identity": _USER, "protocol": _USER, "bus_map": _USER, "parts": _USER},
    )


# ── listen_frames ─────────────────────────────────────────────────────────────────


def test_every_frame_of_a_10_s_sweep_with_discovery_passes_the_listen_check() -> None:
    sim = ServoBusSim([SimServo(1), SimServo(2), SimServo(3)])
    source = FeetechStsDriver().open(sim, FeetechParams(), _discovery_config())
    for sweep in range(_SWEEPS_IN_10_S):
        source._sweep(sweep % _HEALTH_EVERY == 0)
    sent = [request for request, _ in sim.transcript]
    assert {frame[4] for frame in sent} == {_PING, _READ}  # discovery pings were sent too
    assert len(sent) > _SWEEPS_IN_10_S * 3
    assert [frame.hex() for frame in sent if not is_listen_request(frame)] == []


@pytest.mark.parametrize(
    "frame",
    [
        pytest.param(_CODEC.write(1, _T["Torque_Enable"], 0), id="one-byte-write"),
        pytest.param(_CODEC.write(1, _T["Goal_Position"], 2047), id="two-byte-write"),
        pytest.param(_frame(1, _ACTION), id="action"),
        pytest.param(_frame(1, _RESET), id="reset"),
        pytest.param(_frame(254, _PING), id="broadcast-ping"),
        pytest.param(_frame(254, _READ, bytes([56, 2])), id="broadcast-read"),
        pytest.param(_frame(255, _PING), id="id-255"),
        pytest.param(_frame(254, _SYNC_READ, bytes([56, 2, 1, 2])), id="sync-read"),
        pytest.param(_frame(254, _SYNC_WRITE, bytes([42, 2, 1, 0, 8])), id="sync-write"),
        pytest.param(_frame(1, _READ, bytes([56, 0])), id="read-size-0"),
        pytest.param(_frame(1, _READ, bytes([56, 65])), id="read-size-65"),
        pytest.param(_frame(1, _READ, bytes([56])), id="read-without-size"),
        pytest.param(_frame(1, _PING, b"\x00"), id="ping-with-a-param"),
        pytest.param(_CODEC.read_position(1)[:-1], id="truncated"),
        pytest.param(_CODEC.read_position(1) + _CODEC.ping(2), id="two-frames"),
        pytest.param(_CODEC.read_position(1)[:-1] + b"\x00", id="bad-checksum"),
        pytest.param(b"\xfe\xff" + _CODEC.ping(1)[2:], id="bad-header"),
        pytest.param(b"", id="empty"),
        pytest.param(b"\xff\xff\x01", id="three-bytes"),
    ],
)
def test_the_listen_check_refuses(frame: bytes) -> None:
    assert is_listen_request(frame) is False


def test_the_listen_check_passes_a_ping_and_reads_of_1_to_64_bytes() -> None:
    assert is_listen_request(_CODEC.ping(0)) and is_listen_request(_CODEC.ping(253))
    assert is_listen_request(_frame(7, _READ, bytes([0, 1])))
    assert is_listen_request(_frame(7, _READ, bytes([200, 64])))


# ── motion_frames ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("Torque_Enable", 1),
        ("Acceleration", 20),
        ("Goal_Position", 2047),
        ("Goal_Speed", 400),
        ("Torque_Limit", 800),
    ],
)
def test_the_motion_check_passes_each_motion_write_for_a_listed_id(name: str, value: int) -> None:
    for servo_id in _IDS:
        assert is_motion_write(_CODEC.write(servo_id, _T[name], value), _IDS) is True


@pytest.mark.parametrize(
    "frame",
    [
        pytest.param(_CODEC.write(1, _T["Torque_Enable"], 0), id="torque-off"),
        pytest.param(_CODEC.write(1, _T["Torque_Enable"], 2), id="torque-2"),
        pytest.param(_CODEC.write(9, _T["Goal_Position"], 2047), id="another-id"),
        pytest.param(_frame(254, _WRITE, bytes([42, 0xFF, 0x07])), id="broadcast"),
        pytest.param(_CODEC.write(1, _T["ID"], 2), id="id"),
        pytest.param(_CODEC.write(1, _T["Lock"], 0), id="lock"),
        pytest.param(_CODEC.write(1, _T["Min_Position_Limit"], 0), id="min-limit"),
        pytest.param(_CODEC.write(1, _T["Max_Position_Limit"], 4095), id="max-limit"),
        pytest.param(_CODEC.write(1, _T["Homing_Offset"], 10), id="offset"),
        pytest.param(_CODEC.write(1, _T["Baud_Rate"], 0), id="baud"),
        pytest.param(_frame(1, _WRITE, bytes([48, 1])), id="one-byte-write-at-48"),
        pytest.param(_frame(1, _WRITE, bytes([41, 20, 0])), id="two-bytes-at-41"),
        pytest.param(_CODEC.write(1, _T["Goal_Position"], 2047)[:-1] + b"\x00", id="bad-checksum"),
        pytest.param(_CODEC.write(1, _T["Goal_Position"], 2047)[:-1], id="truncated"),
        pytest.param(_CODEC.write(1, _T["Goal_Position"], 9) * 2, id="two-frames"),
        pytest.param(_frame(254, _SYNC_WRITE, bytes([42, 2, 1, 0, 8])), id="sync-write"),
        pytest.param(_frame(1, _READ, bytes([42, 2])), id="a-read"),
        pytest.param(_frame(1, _ACTION), id="action"),
        pytest.param(_frame(1, _WRITE), id="write-without-params"),
        pytest.param(b"", id="empty"),
    ],
)
def test_the_motion_check_refuses(frame: bytes) -> None:
    assert is_motion_write(frame, _IDS) is False


def test_the_motion_check_never_passes_broadcast_even_when_listed() -> None:
    assert is_motion_write(_frame(254, _WRITE, bytes([42, 0xFF, 0x07])), frozenset({254})) is False


# ── the fuzz: nothing but the documented shapes ────────────────────────────────────


def _listen_shape(servo_id: int, instruction: int, params: bytes) -> bool:
    if servo_id > 253:
        return False
    if instruction == _PING:
        return params == b""
    return instruction == _READ and len(params) == 2 and 1 <= params[1] <= 64


_MOTION_SHAPES = {(40, 1), (41, 1), (42, 2), (46, 2), (48, 2)}


def _motion_shape(servo_id: int, instruction: int, params: bytes) -> bool:
    if instruction != _WRITE or servo_id not in _IDS or not params:
        return False
    if (params[0], len(params) - 1) not in _MOTION_SHAPES:
        return False
    return params[0] != 40 or params[1] == 1


def test_a_seeded_fuzz_passes_nothing_but_the_documented_shapes() -> None:
    rng = random.Random(_FUZZ_SEED)
    instructions = (_PING, _READ, _WRITE, _ACTION, _RESET, _SYNC_WRITE, 0x00, 0x04, 0xFF)
    passed = 0
    for _ in range(_FUZZ_FRAMES):
        servo_id = rng.choice((1, 2, 3, 9, 253, 254, 255, rng.randrange(256)))
        instruction = rng.choice((*instructions, rng.randrange(256)))
        address = rng.choice((40, 41, 42, 46, 48, 55, 5, 56, rng.randrange(256)))
        params = bytes([address, *rng.randbytes(rng.randrange(4))])[: rng.randrange(5)]
        frame = _frame(servo_id, instruction, params)
        if rng.random() < 0.2:  # a corrupted byte, a cut or a trailing byte
            frame = rng.choice((frame[:-1], frame + b"\x00", _flip(frame, rng)))
        decoded = _whole_frame_fields(frame)
        listen, motion = is_listen_request(frame), is_motion_write(frame, _IDS)
        assert listen == (decoded is not None and _listen_shape(*decoded)), frame.hex()
        assert motion == (decoded is not None and _motion_shape(*decoded)), frame.hex()
        passed += listen or motion
    assert passed > 100  # the fuzz reached the passing shapes too


def _flip(frame: bytes, rng: random.Random) -> bytes:
    at = rng.randrange(len(frame))
    return frame[:at] + bytes([frame[at] ^ (1 << rng.randrange(8))]) + frame[at + 1 :]


def _whole_frame_fields(frame: bytes) -> tuple[int, int, bytes] | None:
    """(id, instruction, params) of exactly one whole, checksummed frame; else None."""
    if len(frame) < 6 or frame[:2] != b"\xff\xff" or len(frame) != frame[3] + 4:
        return None
    if (~sum(frame[2:-1]) & 0xFF) != frame[-1]:
        return None
    return frame[2], frame[4], frame[5:-1]


# ── the registry's getters ─────────────────────────────────────────────────────────


def test_the_registry_returns_both_checks() -> None:
    registry = DriverRegistry()
    registry.register(FeetechStsDriver)
    assert registry.listen_frames("feetech-sts") is is_listen_request
    assert registry.motion_frames("feetech-sts") is is_motion_write
