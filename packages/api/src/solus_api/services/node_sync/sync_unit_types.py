"""Sync per node: the words, bounds and wire shapes (SOLUSDEV-330 P8, spec 1.18 and 1.22).

A unit is the smallest part of a source a node syncs as: a document id, or `""` for the whole
source (written `-` in a route path). Names reaching these models are already single-lined by
their builder; the bounds here are the last check. Tables: docs/schemas/sync-units.md.
"""

from typing import Annotated, Final, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from solus_api.connectors.contracts import FrozenModel
from solus_api.livebench.twin.twin_types import CadLinkState

# -------------------------------------------------------------------------- words (1.18)
SyncPolicy = Literal["tell_me", "automatic", "nothing"]
NoticeVia = Literal["webhook", "push", "companion", "sweep"]
UnitScope = Literal["document", "source"]
ReviewState = Literal["queued", "running", "ready", "failed", "expired", "applied"]
ApplyJobState = Literal["queued", "running", "succeeded", "failed"]
ReviewChange = Literal["added", "renamed", "moved", "geometry", "removed", "unchanged"]
QuotaBand = Literal["ok", "degraded", "exhausted"]
SyncScope = Literal["unit", "source"]

# ------------------------------------------------------------------------- bounds (1.18)
WHOLE_SOURCE_KEY: Final = ""  # the unit of a source with no smaller unit
WHOLE_SOURCE_PATH: Final = "-"  # how the whole-source unit is written in a route path
UNIT_KEY_MAX_CHARS: Final = 64  # a document id (TWIN_ID_PATTERN) or ""
CHANGED_TOKEN_MAX_CHARS: Final = 128  # a notice's opaque hint, control characters removed, then cut
MARKS_MAX_UNITS: Final = 256  # units one marks read answers
MARKS_MAX_ENTITIES: Final = 4096  # entity ids one marks read answers (the canvas badges)
USED_BY_MAX: Final = 64
REVIEW_TTL_SECONDS: Final = 900  # a staged copy is dropped 15 minutes after it is ready
REVIEW_MAX_BYTES: Final = (
    16 * 1024 * 1024
)  # one staged SyncResult as JSON; past it review_too_large
REVIEW_SUMMARY_MAX_BYTES: Final = 64 * 1024
REVIEW_APPLY_SECONDS: Final = 300  # an Apply's commit; past it the Sync fails `timeout` (A22 c)
REVIEW_IN_FLIGHT_PER_USER: Final = 1
REVIEWS_AT_ONCE: Final = 2  # staged syncs running in one API process
CARD_USED_BY_ROWS: Final = 24  # preview rows of the sync card past Node, Syncs, Calls

NAME_MAX_CHARS: Final = 160
PROVIDER_LABEL_MAX_CHARS: Final = 64
OWNER_NAME_MAX_CHARS: Final = 80
COMMIT_MAX_CHARS: Final = 12
REVIEW_REASON_MAX_CHARS: Final = 64
# A document id (twin_types.TWIN_ID_PATTERN's characters and length), or "" for the whole source.
UNIT_KEY_PATTERN: Final = rf"^[A-Za-z0-9]{{0,{UNIT_KEY_MAX_CHARS}}}$"

UnitKey = Annotated[str, Field(max_length=UNIT_KEY_MAX_CHARS, pattern=UNIT_KEY_PATTERN)]
_NAME = Field(max_length=NAME_MAX_CHARS)
_COUNT = Field(ge=0)


def unit_key_from_path(unit: str) -> str:
    """The unit key a route path names: `-` is the whole source, else one document id.

    Raises ValueError (a fixed message, never the input) for anything else."""
    if unit == WHOLE_SOURCE_PATH:
        return WHOLE_SOURCE_KEY
    if not unit or len(unit) > UNIT_KEY_MAX_CHARS or not unit.isascii() or not unit.isalnum():
        raise ValueError("the unit is not a document id or the whole source")
    return unit


# ------------------------------------------------------------- the Sync section (1.22)
class SyncUnitOut(FrozenModel):
    key: UnitKey
    scope: UnitScope
    label: str = _NAME

    @model_validator(mode="after")
    def _whole_source_exactly_when_empty(self) -> Self:
        if (self.scope == "source") != (self.key == WHOLE_SOURCE_KEY):
            raise ValueError("the whole-source unit, and only it, has the empty key")
        return self


class SourceChangedOut(FrozenModel):
    at: AwareDatetime
    via: NoticeVia
    verified: bool
    parts: int = _COUNT  # the Used-by parts in the unit


class SyncCostOut(FrozenModel):
    estimate: int = _COUNT  # an upper bound ("up to")
    used: int | None = Field(default=None, ge=0)
    allowance: int | None = Field(default=None, ge=0)
    band: QuotaBand
    notices_free: bool
    counted: bool  # false: the server keeps no counter (the quota hook answered None)

    @model_validator(mode="after")
    def _used_exactly_when_counted(self) -> Self:
        if self.counted != (self.used is not None):
            raise ValueError("a cost carries its used figure exactly when it is counted")
        return self


class UsedByPartOut(FrozenModel):
    id: UUID
    name: str = _NAME
    link: CadLinkState  # a broken link is listed, never dropped


class UsedByOut(FrozenModel):
    twin: bool
    parts: list[UsedByPartOut] = Field(default_factory=list, max_length=USED_BY_MAX)
    more: int = _COUNT


class SyncSectionOut(FrozenModel):
    entity_id: UUID
    source_id: UUID
    source_name: str = _NAME
    provider_label: str | None = Field(default=None, max_length=PROVIDER_LABEL_MAX_CHARS)
    unit: SyncUnitOut
    synced_at: AwareDatetime | None = None
    checked: bool  # the unit's last succeeded sync was skipped as unchanged
    commit: str | None = Field(default=None, max_length=COMMIT_MAX_CHARS)  # git sources only
    source_changed: SourceChangedOut | None = None
    sync_policy: SyncPolicy
    policy_default: bool
    cost: SyncCostOut | None = None  # None: a source with no call cost
    can_spend: bool
    owner_name: str | None = Field(default=None, max_length=OWNER_NAME_MAX_CHARS)
    used_by: UsedByOut
    review_id: UUID | None = None  # the caller's own open review of this unit

    @model_validator(mode="after")
    def _owner_only_when_not_yours(self) -> Self:
        if self.owner_name is not None and (self.can_spend or self.cost is None):
            raise ValueError("an owner is named only for a metered source not yours to spend")
        return self


# ----------------------------------------------------------- the marks and the policy
class SyncMarkOut(FrozenModel):
    source_id: UUID
    unit_key: UnitKey
    at: AwareDatetime
    via: NoticeVia
    policy: SyncPolicy

    @model_validator(mode="after")
    def _never_a_do_nothing_unit(self) -> Self:
        if self.policy == "nothing":
            raise ValueError("a marks read answers only units whose policy is not nothing")
        return self


class SyncMarksOut(FrozenModel):
    units: list[SyncMarkOut] = Field(default_factory=list, max_length=MARKS_MAX_UNITS)
    entity_ids: list[UUID] = Field(default_factory=list, max_length=MARKS_MAX_ENTITIES)
    more: bool = False


class SyncPolicyIn(FrozenModel):
    policy: SyncPolicy


class SyncPolicyOut(FrozenModel):
    policy: SyncPolicy
    policy_default: Literal[False] = False


# -------------------------------------------------------------- a node sync, a review
class NodeSyncIn(FrozenModel):
    scope: SyncScope


class NodeSyncOut(FrozenModel):
    job_id: UUID
    unit_key: UnitKey
    status: Literal["queued"] = "queued"


class ReviewStartOut(FrozenModel):
    review_id: UUID
    state: Literal["queued"] = "queued"


class ReviewUsedByOut(FrozenModel):
    id: UUID
    name: str = _NAME
    change: ReviewChange


class ReviewChangesOut(FrozenModel):
    used_by: list[ReviewUsedByOut] = Field(default_factory=list, max_length=USED_BY_MAX)
    created: int = _COUNT
    updated: int = _COUNT
    deleted: int = _COUNT
    relations_changed: int = _COUNT


class ReviewApplyJobOut(FrozenModel):
    """The newest Apply of a review: its job, how it stands (a cancelled job reads `failed`) and,
    once failed, the job's code (`review_stale`, `sync_error`, `timeout`, `sync_cancelled`,
    `interrupted`)."""

    job_id: UUID
    state: ApplyJobState
    reason: str | None = Field(default=None, max_length=REVIEW_REASON_MAX_CHARS)


class ReviewOut(FrozenModel):
    review_id: UUID
    state: ReviewState
    entity_id: UUID
    unit_key: UnitKey
    expires_at: AwareDatetime | None = None
    calls: int | None = Field(default=None, ge=0)
    reason: str | None = Field(default=None, max_length=REVIEW_REASON_MAX_CHARS)
    changes: ReviewChangesOut | None = None
    apply: ReviewApplyJobOut | None = None  # None: never applied


class ReviewApplyOut(FrozenModel):
    job_id: UUID
