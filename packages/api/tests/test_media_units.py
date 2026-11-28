"""SOLUSDEV-330 P5-06: one access unit as the media socket receives it (P5 spec section 1.5).

Pure: bytes in, an `AccessUnit` or a `UnitError` out. The fuzz set below is shared with the
socket's bounds test (P5-15), which sends each frame on its own socket.
"""

from __future__ import annotations

import random
import re

import pytest
from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.livebench.media_units import (
    MEDIA_FLAG_KEY,
    MEDIA_UNIT_HEADER_BYTES,
    MEDIA_UNIT_VERSION,
    AccessUnit,
    UnitError,
    pack_unit,
    parse_unit,
)

_TMU_START3 = b"\x00\x00\x01"
_TMU_START4 = b"\x00\x00\x00\x01"
_TMU_SPS = _TMU_START4 + b"\x67\x42\xe0\x1f\x8d\x68"
_TMU_PPS = _TMU_START4 + b"\x68\xce\x3c\x80"
_TMU_IDR = _TMU_START3 + b"\x65\x88\x84\x00\x33\xff"
_TMU_SLICE = _TMU_START4 + b"\x41\x9a\x24\x6c\x42"
_TMU_TIME = 1_763_715_600_000_000
_TMU_WORDS = re.compile(r"^[a-z ]+$")


def _tmu_frame(
    payload: bytes,
    *,
    flags: int = 0,
    capture_us: int = _TMU_TIME,
    version: int = MEDIA_UNIT_VERSION,
) -> bytes:
    return bytes([version, flags]) + capture_us.to_bytes(8, "big", signed=True) + payload


def _tmu_key_frame() -> bytes:
    return _tmu_frame(_TMU_SPS + _TMU_PPS + _TMU_IDR, flags=MEDIA_FLAG_KEY)


def _tmu_fuzz_set() -> list[tuple[str, bytes]]:
    """Every malformed frame the card names, each with what it breaks."""
    return [
        ("empty", b""),
        ("truncated header", _tmu_key_frame()[: MEDIA_UNIT_HEADER_BYTES - 1]),
        ("version 2", _tmu_frame(_TMU_SLICE, version=2)),
        ("flag other than key", _tmu_frame(_TMU_SLICE, flags=0x02)),
        ("time below 0", _tmu_frame(_TMU_SLICE, capture_us=-1)),
        ("time above max", _tmu_frame(_TMU_SLICE, capture_us=MAX_SAFE_INT + 1)),
        ("zero-length payload", _tmu_frame(b"")),
        ("4-byte payload", _tmu_frame(b"\x00\x00\x01\x41")),
        ("no start code", _tmu_frame(b"\x41\x9a\x24\x6c\x42\x11")),
        ("start code late", _tmu_frame(b"\x07\x00\x00\x01\x41\x9a")),
        ("forbidden bit", _tmu_frame(_TMU_START4 + b"\xc1\x9a\x24")),
        ("nal type 0", _tmu_frame(_TMU_START4 + b"\x00\x9a\x24")),
        ("nal type 24", _tmu_frame(_TMU_START4 + b"\x18\x9a\x24")),
        ("empty nal at end", _tmu_frame(_TMU_SLICE + _TMU_START3)),
        ("key with no idr", _tmu_frame(_TMU_SPS + _TMU_PPS + _TMU_SLICE, flags=MEDIA_FLAG_KEY)),
        ("delta with idr", _tmu_frame(_TMU_IDR)),
        ("65 nals", _tmu_frame(_TMU_SLICE * 65)),
    ]


def _tmu_assert_words(error: UnitError) -> None:
    assert _TMU_WORDS.match(error.reason)
    assert str(error) == error.reason


def test_a_key_unit_of_sps_pps_and_idr_parses() -> None:
    unit = parse_unit(_tmu_key_frame())
    assert unit == AccessUnit(
        key=True,
        capture_us=_TMU_TIME,
        payload=_TMU_SPS + _TMU_PPS + _TMU_IDR,
        nal_types=(7, 8, 5),
    )


def test_a_delta_unit_parses() -> None:
    unit = parse_unit(_tmu_frame(_TMU_SLICE))
    assert (unit.key, unit.capture_us, unit.nal_types) == (False, _TMU_TIME, (1,))
    assert unit.payload == _TMU_SLICE


def test_the_header_layout_is_version_flags_and_big_endian_time() -> None:
    frame = pack_unit(parse_unit(_tmu_key_frame()))
    assert MEDIA_UNIT_HEADER_BYTES == 10
    assert frame[0] == MEDIA_UNIT_VERSION == 1
    assert frame[1] == MEDIA_FLAG_KEY == 0x01
    assert frame[2:10] == _TMU_TIME.to_bytes(8, "big")


@pytest.mark.parametrize("frame", [_tmu_key_frame(), _tmu_frame(_TMU_SLICE * 64)])
def test_pack_unit_round_trips(frame: bytes) -> None:
    unit = parse_unit(frame)
    assert pack_unit(unit) == frame
    assert parse_unit(pack_unit(unit)) == unit


def test_the_time_bounds_are_inclusive() -> None:
    assert parse_unit(_tmu_frame(_TMU_SLICE, capture_us=0)).capture_us == 0
    top = parse_unit(_tmu_frame(_TMU_SLICE, capture_us=MAX_SAFE_INT))
    assert top.capture_us == MAX_SAFE_INT


def test_a_nal_ref_idc_and_a_trailing_zero_are_accepted() -> None:
    unit = parse_unit(_tmu_frame(_TMU_START3 + b"\x21\x9a\x00" + _TMU_START4 + b"\x61\x9b"))
    assert unit.nal_types == (1, 1)


@pytest.mark.parametrize(("name", "frame"), _tmu_fuzz_set(), ids=[n for n, _ in _tmu_fuzz_set()])
def test_each_malformed_frame_raises_unit_error_only(name: str, frame: bytes) -> None:
    with pytest.raises(UnitError) as caught:
        parse_unit(frame)
    _tmu_assert_words(caught.value)
    assert isinstance(caught.value, ValueError)


def test_random_bytes_parse_or_raise_unit_error_only() -> None:
    rng = random.Random(5306)
    refused = 0
    for index in range(10_000):
        body = rng.randbytes(rng.randrange(0, 48))
        if index % 2:
            flags = rng.choice((0, MEDIA_FLAG_KEY))
            body = _tmu_frame(rng.choice((_TMU_START3, _TMU_START4)) + body, flags=flags)
        try:
            parse_unit(body)
        except UnitError as error:
            _tmu_assert_words(error)
            refused += 1
    assert refused > 9_000


def test_no_unit_error_text_holds_a_byte_of_the_frame() -> None:
    for _name, frame in _tmu_fuzz_set():
        with pytest.raises(UnitError) as caught:
            parse_unit(frame)
        text = str(caught.value)
        assert frame.hex() not in text or not frame
        assert repr(frame) not in text
        assert "\\x" not in text
