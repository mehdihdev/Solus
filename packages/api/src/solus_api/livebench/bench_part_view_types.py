"""SOLUSDEV-330 P2: the part-view row, frozen. What the bench draws for each hardware part the
caller can see (`GET /bench/part-views`, docs/api/bench-sessions.md section 13). The add menu,
the picker and the windows read this one shape; `bench_part_views.py` builds it.

Every model is frozen and refuses an unknown key. Field order is declaration order (the wire
fixture `tests/fixtures/bench_wire/part_views.json` pins it).
"""

from __future__ import annotations

from typing import Final, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, FiniteFloat, field_validator, model_validator

from solus_api.connectors.contracts import FrozenModel
from solus_api.hardware.config import ChannelDisplay, ChannelRange
from solus_api.livebench.twin.twin_types import CadLinkOut

MAX_VIEW_ROOTS: Final = 16
MAX_VIEW_PARTS: Final = 256
MAX_VIEW_CHANNELS: Final = 64
MAX_VIEW_BOUNDS: Final = 64
MAX_DEVICE_KEYS: Final = 8
MAX_DEVICE_KEY_CHARS: Final = 256
PartStatusKind = Literal["connected", "not_connected", "identifying", "last_seen", "streaming"]
BoundSlot = Literal["nominal", "warn", "limit", "rate"]


class PartViewChannel(FrozenModel):
    """One channel of a part: declared in its config, or seen live on a session."""

    name: str = Field(min_length=1, max_length=128)
    unit: str | None = Field(default=None, max_length=32)
    display: ChannelDisplay = "plot"  # hardware/config.py; always on this wire
    range: ChannelRange | None = None  # {min, max}, a display range, never a bound
    role: Literal["primary", "diagnostic"] | None = None  # the live driver's word, else None
    declared: bool = True  # False: seen live, not in the part's config
    live: bool = False  # on an active session the caller sees


class PartViewBound(FrozenModel):
    """One bound of a part: a limit or warn (`limits`), a nominal band or a rate (`bands`)."""

    slot: BoundSlot
    quantity: str | None = Field(default=None, max_length=32)  # QUANTITIES or MEASURES (P5)
    channel: str | None = Field(default=None, max_length=128)  # a per-channel measured band
    lo: FiniteFloat | None = None
    hi: FiniteFloat | None = None
    hz: FiniteFloat | None = None  # slot "rate" only
    unit: str | None = Field(default=None, max_length=32)
    source: str = Field(min_length=1, max_length=32)  # config|definition|scene|sim|measured|...

    @model_validator(mode="after")
    def _lo_not_above_hi(self) -> Self:
        if self.lo is not None and self.hi is not None and self.lo > self.hi:
            raise ValueError(f"lo ({self.lo}) is above hi ({self.hi})")
        return self


class PartViewStatus(FrozenModel):
    """The part's one status, by the Hardware page's rule, as this caller may read it."""

    kind: PartStatusKind
    at: AwareDatetime | None = None  # kind "last_seen": when the caller's machine last saw it
    session_id: UUID | None = None  # the active session, visible to the caller, carrying the part


class PartViewGroup(FrozenModel):
    """The sub-assembly a part sits in (the nearest assembly below the top one)."""

    id: UUID
    name: str = Field(min_length=1, max_length=160)


class PartViewRow(FrozenModel):
    """One hardware part the caller can see, or (`plain`) a Physical Robot holding no part."""

    entity_id: UUID
    name: str = Field(min_length=1, max_length=160)
    model: str | None = Field(default=None, max_length=128)
    root_id: UUID  # its robot, else the part itself
    robot_id: UUID | None = None
    robot_name: str | None = Field(default=None, max_length=160)
    robot_in_graph: bool | None = None  # the robot's own flag; None with no visible robot
    in_graph: bool = True
    plain: bool = False  # True: a Physical Robot that holds no part (a plain connection)
    device_keys: list[str] = Field(default_factory=list, max_length=MAX_DEVICE_KEYS)
    channels: list[PartViewChannel] = Field(default_factory=list, max_length=MAX_VIEW_CHANNELS)
    limits: list[PartViewBound] = Field(default_factory=list, max_length=MAX_VIEW_BOUNDS)
    bands: list[PartViewBound] = Field(default_factory=list, max_length=MAX_VIEW_BOUNDS)
    status: PartViewStatus
    subassembly: PartViewGroup | None = None
    cad_node_id: UUID | None = None
    truncated: bool = False  # a list above was cut to its cap
    cad_link: CadLinkOut | None = None  # P8: the part's one CAD link, live or broken

    @field_validator("device_keys")
    @classmethod
    def _device_keys_in_bounds(cls, value: list[str]) -> list[str]:
        for key in value:
            if not 1 <= len(key) <= MAX_DEVICE_KEY_CHARS:
                raise ValueError(f"a device key must be 1 to {MAX_DEVICE_KEY_CHARS} characters")
        return value

    @model_validator(mode="after")
    def _plain_has_no_robot(self) -> Self:
        if self.plain and self.robot_id is not None:
            raise ValueError("a plain row is a robot itself and names no robot_id")
        return self


class PartViewsOut(FrozenModel):
    """What `GET /bench/part-views` answers in `data`."""

    parts: list[PartViewRow] = Field(default_factory=list, max_length=MAX_VIEW_PARTS)
    complete: bool = True  # False: more than 256 rows matched
