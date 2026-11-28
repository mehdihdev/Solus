"""SOLUSDEV-330 P1: what the evaluator could and could not check for each part of a session,
answered by `GET /bench/sessions/{id}/checks` (docs/api/bench-sessions.md section 8).

The caps are a wire bound, never a reason to stop judging: the ledger that fills these shapes
sorts and cuts every list to its cap and sets `truncated`."""

from __future__ import annotations

from typing import Final, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

_FROZEN = ConfigDict(frozen=True, extra="forbid")
#: `PartCheck.set_aside` counts at most this many rules (the ledger counts to it, never past)
MAX_SET_ASIDE: Final = 256


class UnmetNeed(BaseModel):
    """One need of one rule the part could not meet; `text` is what `rule_base.unmet` returns."""

    model_config = _FROZEN

    rule_id: str = Field(min_length=1, max_length=128)
    kind: Literal["channel", "relation", "fact"]
    name: str = Field(min_length=1, max_length=160)
    set_in: str | None = Field(default=None, max_length=300)
    text: str = Field(min_length=1, max_length=400)


class CheckChannel(BaseModel):
    """A channel the part streams, with its canonical unit when it states one."""

    model_config = _FROZEN

    name: str = Field(min_length=1, max_length=128)
    unit: str | None = Field(default=None, max_length=32)


class CheckReference(BaseModel):
    """A reference value the part is held against, and where it came from. `judged`: a rule
    compares the present reading of the quantity's channel with this bound and lacks nothing for
    the part, so no finding means the reading is inside it. False on a bound no rule compares
    the reading with, however it is listed."""

    model_config = _FROZEN

    channel: str | None = Field(default=None, max_length=128)
    quantity: str | None = Field(default=None, max_length=32)
    slot: Literal["nominal", "warn", "limit", "rate"]
    source: str = Field(min_length=1, max_length=32)
    judged: bool = False


class CheckDropped(BaseModel):
    """Channels left out of judging: in an unknown unit, or stamped in the future."""

    model_config = _FROZEN

    off_unit: list[str] = Field(default_factory=list, max_length=32)
    future: list[str] = Field(default_factory=list, max_length=32)


class PartCheck(BaseModel):
    """What was checked for one part. `truncated`: a list here was cut to its cap."""

    model_config = _FROZEN

    part_id: UUID
    root_id: UUID
    channels: list[CheckChannel] = Field(default_factory=list, max_length=64)
    references: list[CheckReference] = Field(default_factory=list, max_length=128)
    unmet: list[UnmetNeed] = Field(default_factory=list, max_length=128)
    dropped: CheckDropped = CheckDropped()
    rules_skipped: int = Field(default=0, ge=0)
    #: rules that cannot apply to this part (it has no channel of any quantity they read);
    #: their needs are in no list here (decision 33)
    set_aside: int = Field(default=0, ge=0, le=MAX_SET_ASIDE)
    truncated: bool = False


class SessionChecks(BaseModel):
    """Every part check of one session. `truncated`: the session had more than 64 parts."""

    model_config = _FROZEN

    session_id: UUID
    parts: list[PartCheck] = Field(default_factory=list, max_length=64)
    assessed_at: AwareDatetime | None = None
    truncated: bool = False
