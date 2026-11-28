"""SOLUSDEV-330 P3: a run's clock table, frozen (P3 spec section 1.3). A version-2 manifest's
`clocks` holds one `RunClock` a tracked device (rule R15): how its producer stamped its packets
and the offset each segment of its run was placed with. Pure types: no import of the session
manager (`sessions.py`).
"""

from __future__ import annotations

from typing import Final

from pydantic import Field, field_validator

from solus_api.connectors.contracts import FrozenModel
from solus_api.graph.packet import MAX_SAFE_INT, MAX_SEQ
from solus_api.livebench.session_clock_types import WRAP_MAX_BITS, WRAP_MIN_BITS
from solus_api.livebench.session_link_types import ClockBasis, StampedBy

MAX_RUN_CLOCKS: Final = 64
MAX_CLOCK_SEGMENTS: Final = 8
_MODULI: Final = frozenset(2**bits for bits in range(WRAP_MIN_BITS, WRAP_MAX_BITS + 1))


class RunClockSegment(FrozenModel):
    """One placement of a device's run: from its first held packet's seq, at one offset."""

    from_seq: int | None = Field(default=None, ge=0, le=MAX_SEQ)
    offset_us: int = Field(ge=-MAX_SAFE_INT, le=MAX_SAFE_INT)


class RunClock(FrozenModel):
    """A device's clock over a run. `source` is its link row's source; `modulus_us` the wrap
    its producer counter showed, a power of two from 2^20 to 2^40 µs."""

    source: str = Field(min_length=1, max_length=256)
    device_id: str = Field(min_length=1, max_length=512)
    basis: ClockBasis
    stamped_by: StampedBy
    method: str | None = Field(default=None, min_length=1, max_length=32)
    offset_us: int | None = Field(default=None, ge=-MAX_SAFE_INT, le=MAX_SAFE_INT)
    jitter_us: int | None = Field(default=None, ge=0, le=MAX_SAFE_INT)
    modulus_us: int | None = None
    wraps: int = Field(default=0, ge=0, le=MAX_SAFE_INT)
    resets: int = Field(default=0, ge=0, le=MAX_SAFE_INT)
    segments: list[RunClockSegment] = Field(default_factory=list, max_length=MAX_CLOCK_SEGMENTS)

    @field_validator("modulus_us")
    @classmethod
    def _modulus_is_a_wrap(cls, value: int | None) -> int | None:
        if value is not None and value not in _MODULI:
            raise ValueError("modulus_us must be a power of two from 2^20 to 2^40")
        return value
