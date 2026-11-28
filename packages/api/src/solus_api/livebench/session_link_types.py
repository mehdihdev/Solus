"""SOLUSDEV-330 P2: a session's link row, frozen (docs/api/bench-sessions.md section 7,
`links`). One row per source, at most `MAX_SESSION_LINKS` a session; `BenchSessionOut.links`
holds dumped rows. P2 fills the counters (`session_link_stats.py`), P3 fills `clock`,
`delay_ms`, `resets`, `wraps` (from the session's clock) and `brain_id`, `label` (where a
session is presented); `error` stays null but on a robot computer's row (P10,
`RobotLinkRowOut`, whose five keys every other row leaves out).
"""

from __future__ import annotations

from typing import Final, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, FiniteFloat

from solus_api.connectors.contracts import FrozenModel
from solus_api.livebench.robot_link.link_types import MAX_CAMERAS, EncoderWord

MAX_SESSION_LINKS: Final = 16
MAX_LINK_SOURCES: Final = 64
MAX_LINK_DEVICE_IDS: Final = 256
#: `local`: this computer's own inputs, a camera's measures (P5, the `local_media` provider)
LinkCarrier = Literal["serial", "bus", "sim", "udp", "ssh", "local"]
LinkStatus = Literal["connected", "unreachable", "stale"]
ClockState = Literal["host", "estimating", "aligned", "as_sent"]
ClockBasis = Literal["wall", "since_boot", "recorded"]
StampedBy = Literal["host", "device", "unknown"]
#: SOLUSDEV-330 P10: why a robot computer's link left UDP (`LinkRowFacts.fallback_reason`)
LinkFallbackReason = Literal["udp_silent", "udp_stopped", "ssh_only", "no_cipher"]


class SessionLinkClock(FrozenModel):
    """A source's clock as the session reads it (P3 spec section 1.1, rule R14). `offset_ms`:
    a placed device's settled offset, 0.0 for a wall basis, else null; `jitter_ms`: the spread of
    the per-second minimum delays over the last 10 s; `method` and `measured_at`: how and when a
    placed device's offset was set or last moved."""

    state: ClockState
    basis: ClockBasis
    stamped_by: StampedBy
    offset_ms: FiniteFloat | None = None
    jitter_ms: FiniteFloat | None = Field(default=None, ge=0)
    method: str | None = Field(default=None, min_length=1, max_length=32)
    measured_at: AwareDatetime | None = None


class SessionLinkOut(FrozenModel):
    """One source of a session: how its packets arrive. `resolved`: a packet of this source
    resolved to a part (a non-owner of a real session reads only such rows)."""

    source: str = Field(min_length=1, max_length=256)
    device_ref: str | None = None
    brain_id: UUID | None = None
    label: str | None = Field(default=None, max_length=160)
    carrier: LinkCarrier | None = None
    status: LinkStatus
    error: str | None = Field(default=None, max_length=300)
    rate_hz: float | None = None
    packets: int = Field(ge=0)
    dropped: int | None = None  # None when the source sends no seq
    lost_pct: float | None = None
    out_of_order: int = 0
    resets: int = 0
    wraps: int = 0
    delay_ms: float | None = None
    last_at: AwareDatetime | None = None
    clock: SessionLinkClock | None = None
    resolved: bool = False


class RobotLinkRowOut(SessionLinkOut):
    """SOLUSDEV-330 P10 (§7, "A robot computer's row"): a robot computer's row, the five keys
    after `resolved`. A row of any other source is a `SessionLinkOut` and carries none of them
    (P3's frozen row), except `via_brain_id` where a brain is reached through a computer
    (`LinkBrain.fields`). `carrier`, `late`, `rejected`, `fallback_reason`, `error` and `encoders`
    are the link's `LinkRowFacts`, applied where the session is presented."""

    late: int = Field(default=0, ge=0)
    rejected: int = Field(default=0, ge=0)
    fallback_reason: LinkFallbackReason | None = None
    encoders: list[EncoderWord] = Field(default_factory=list, max_length=MAX_CAMERAS)
    via_brain_id: UUID | None = None
