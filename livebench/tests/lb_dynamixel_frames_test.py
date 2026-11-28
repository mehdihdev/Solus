"""The Dynamixel listen check (SOLUSDEV-330 P12-05, spec 1.4): only its driver's own reads (and a
single-id ping) pass; the bus stays unwritable, so there is no motion check. Pure, no port."""

from __future__ import annotations

import pytest
from livebench.hardware.driver import DriverRegistry
from livebench.plugins.dynamixel.dynamixel_codec import (
    DXL_BROADCAST_PING,
    dxl_crc,
    dxl_frame,
    dxl_read_request,
    is_dxl_listen_request,
)
from livebench.plugins.dynamixel.dynamixel_definitions import DXL_REGISTERS, DxlRegister
from livebench.plugins.dynamixel.dynamixel_driver import DynamixelDriver

_PING, _READ, _WRITE, _FACTORY_RESET, _REBOOT = 0x01, 0x02, 0x03, 0x06, 0x08
_POSITION = DxlRegister(132, 4)
_READ_PARAMS = bytes([132, 0, 4, 0])


def _with_crc(body: bytes) -> bytes:
    crc = dxl_crc(body)
    return body + bytes([crc & 0xFF, crc >> 8])


def test_the_drivers_reads_and_a_single_id_ping_pass() -> None:
    for register in DXL_REGISTERS.values():  # the sweep reads present_position through these
        assert is_dxl_listen_request(dxl_read_request(1, register)) is True
    assert is_dxl_listen_request(dxl_read_request(252, DxlRegister(64, 1))) is True
    assert is_dxl_listen_request(dxl_frame(3, _PING)) is True


@pytest.mark.parametrize(
    "frame",
    [
        pytest.param(DXL_BROADCAST_PING, id="broadcast-ping"),
        pytest.param(dxl_frame(0xFE, _READ, _READ_PARAMS), id="broadcast-read"),
        pytest.param(dxl_frame(253, _PING), id="id-253"),
        pytest.param(dxl_frame(1, _WRITE, bytes([64, 0, 1])), id="write"),
        pytest.param(dxl_frame(1, _REBOOT), id="reboot"),
        pytest.param(dxl_frame(1, _FACTORY_RESET, b"\xff"), id="factory-reset"),
        pytest.param(dxl_frame(1, _WRITE, _READ_PARAMS), id="write-with-a-read-sized-length"),
        pytest.param(dxl_frame(1, _PING, b"\x00"), id="ping-with-a-param"),
        pytest.param(dxl_frame(1, _READ, _READ_PARAMS[:3]), id="short-read"),
        pytest.param(dxl_read_request(1, _POSITION)[:-1], id="truncated"),
        pytest.param(dxl_read_request(1, _POSITION) * 2, id="two-frames"),
        pytest.param(dxl_read_request(1, _POSITION)[:-1] + b"\x00", id="bad-crc"),
        pytest.param(
            _with_crc(b"\xff\xff\xfd\x01" + dxl_read_request(1, _POSITION)[4:-2]), id="bad-header"
        ),
        pytest.param(
            _with_crc(b"\xff\xff\xfd\x00\x01\x08\x00\x02" + _READ_PARAMS), id="length-mismatch"
        ),
        pytest.param(b"", id="empty"),
    ],
)
def test_the_listen_check_refuses(frame: bytes) -> None:
    assert is_dxl_listen_request(frame) is False


def test_the_registry_returns_the_listen_check_and_no_motion_check() -> None:
    registry = DriverRegistry()
    registry.register(DynamixelDriver)
    assert registry.listen_frames("dynamixel-2") is is_dxl_listen_request
    assert registry.motion_frames("dynamixel-2") is None
