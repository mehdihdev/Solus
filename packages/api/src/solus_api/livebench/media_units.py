"""SOLUSDEV-330 P5: one H.264 access unit as this computer's media socket carries it (P5 spec 1.5).

Pure: bytes in, an `AccessUnit` or a `UnitError` out; no database, no asyncio. A binary frame is
a 10-byte header (version, flags, capture time as a big-endian signed int64 of µs since the
epoch) and then one Annex-B access unit. The frame is untrusted device input: every check below
answers a `UnitError` whose reason is fixed words, never a byte of the frame.

`VideoSink` is what takes one stream's units (the run's video writer behind it): the socket and
the session's connection hold one; it never raises into them and never blocks the event loop.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Protocol

from solus_api.graph.packet import MAX_SAFE_INT

MEDIA_UNIT_VERSION: Final = 1
MEDIA_UNIT_HEADER_BYTES: Final = 10  # version (1), flags (1), capture time (8)
MEDIA_FLAG_KEY: Final = 0x01

_MU_MIN_PAYLOAD: Final = 5
_MU_MAX_NALS: Final = 64
_MU_START: Final = b"\x00\x00\x01"
_MU_LONG_START: Final = b"\x00\x00\x00\x01"
_MU_FORBIDDEN: Final = 0x80
_MU_TYPE_MASK: Final = 0x1F
_MU_TYPE_MAX: Final = 23
_MU_IDR: Final = 5


@dataclass(frozen=True, slots=True)
class AccessUnit:
    """One coded picture: whether it is a key unit, its capture time in µs since the epoch, its
    Annex-B bytes and the NAL unit types found in them, in order."""

    key: bool
    capture_us: int
    payload: bytes
    nal_types: tuple[int, ...]


class UnitError(ValueError):
    """A frame that is no access unit. `reason` is words only, never bytes of the frame."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class VideoSink(Protocol):
    """What takes a stream's units: the socket holds one."""

    def put(self, unit: AccessUnit) -> bool:
        """Never raises or blocks; False: refused."""
        ...

    def gap(self, from_us: int, to_us: int, count: int) -> None:
        """The app's own drop of `count` units between `from_us` and `to_us`."""
        ...

    async def close(self) -> None:
        """Idempotent; seals and hands the last segment to the run's upload, never raises. Once
        the run was aborted or closed elsewhere that filing files nothing and deletes its bytes
        (P4 V1.2). A caller that is cancelled while it waits here only stops waiting: the uploads
        belong to the run's recorder, which waits for them or cancels them itself (P4 U1.4)."""
        ...


def _mu_header(frame: bytes) -> tuple[bool, int]:
    """The key flag and the capture time of a frame's header."""
    if len(frame) < MEDIA_UNIT_HEADER_BYTES:
        raise UnitError("truncated header")
    if frame[0] != MEDIA_UNIT_VERSION:
        raise UnitError("unknown version")
    if frame[1] & ~MEDIA_FLAG_KEY:
        raise UnitError("unknown flag")
    capture_us = int.from_bytes(frame[2:MEDIA_UNIT_HEADER_BYTES], "big", signed=True)
    if not 0 <= capture_us <= MAX_SAFE_INT:
        raise UnitError("capture time out of range")
    return bool(frame[1] & MEDIA_FLAG_KEY), capture_us


def _mu_nal_type(header: int) -> int:
    """The type of one NAL unit from its header byte."""
    if header & _MU_FORBIDDEN:
        raise UnitError("forbidden bit set")
    nal_type = header & _MU_TYPE_MASK
    if not 1 <= nal_type <= _MU_TYPE_MAX:
        raise UnitError("unsupported nal type")
    return nal_type


def _mu_nal_types(payload: bytes) -> tuple[int, ...]:
    """The NAL unit types of an Annex-B payload, found by its start codes."""
    if not payload.startswith((_MU_START, _MU_LONG_START)):
        raise UnitError("no start code")
    types: list[int] = []
    at = payload.find(_MU_START)
    while at >= 0:
        header_at = at + len(_MU_START)
        if header_at >= len(payload):
            raise UnitError("empty nal unit")
        if len(types) == _MU_MAX_NALS:
            raise UnitError("too many nal units")
        types.append(_mu_nal_type(payload[header_at]))
        at = payload.find(_MU_START, header_at)
    return tuple(types)


def parse_unit(frame: bytes) -> AccessUnit:
    """One binary frame as an access unit. Raises `UnitError` on anything else: a short or
    unknown header, a time outside 0..MAX_SAFE_INT, a payload under 5 bytes or with no leading
    start code, a NAL with its forbidden bit or a type outside 1..23, over 64 NALs, a key unit
    with no IDR (type 5) or a unit not flagged key holding one."""
    key, capture_us = _mu_header(frame)
    payload = frame[MEDIA_UNIT_HEADER_BYTES:]
    if len(payload) < _MU_MIN_PAYLOAD:
        raise UnitError("payload too short")
    nal_types = _mu_nal_types(payload)
    if key != (_MU_IDR in nal_types):
        raise UnitError("key flag does not match the picture")
    return AccessUnit(key=key, capture_us=capture_us, payload=payload, nal_types=nal_types)


def pack_unit(unit: AccessUnit) -> bytes:
    """The binary frame of `unit`: the inverse of `parse_unit`."""
    flags = MEDIA_FLAG_KEY if unit.key else 0
    return (
        bytes([MEDIA_UNIT_VERSION, flags])
        + unit.capture_us.to_bytes(8, "big", signed=True)
        + unit.payload
    )
