"""SOLUSDEV-330 P1: how a tool reads the signals of a recorded run, behind one protocol
(docs/api/bench-runs.md, "Reading a run's signals"). P1 reads the manifest; P4 adds the run's
full-rate recording and its overview behind the same protocol (`RecordedRunReader`).

The protocol reads samples: a window of some parts, every sample of one named channel, and every
sample of many channels in one pass (`samples_of_channels`, so a baseline over many channels
decodes a recording once). It does not list a part's channels. The tools depend on the protocol
only. The baseline plan also reads the manifest itself: it lists each part's channels there
(`run_signal_reader.manifest_part_channels`, from the overview when the run has one), then reads
their samples through the protocol."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal, Protocol, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

if TYPE_CHECKING:
    from solus_api.livebench.runs.models import RunManifest
    from solus_api.models import GraphEntity

MAX_SERIES_POINTS = 2000
MAX_WINDOW_SERIES = 64
#: a window's `from_ms` and `to_ms` at most (about 317 years): an instant a datetime still holds
MAX_WINDOW_MS = 10**13


class RunSignalSeries(BaseModel):
    """One signal of one device over a window, bucketed: `t_ms` from the run's start, or from
    its window's `t0` when that states one, with the low and high of each bucket. The three
    lists have the same length."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    part_id: UUID | None
    device_id: str = Field(min_length=1, max_length=512)
    signal: str = Field(min_length=1, max_length=128)
    unit: str | None = Field(default=None, max_length=32)
    t_ms: list[int] = Field(max_length=MAX_SERIES_POINTS)
    lo: list[float] = Field(max_length=MAX_SERIES_POINTS)
    hi: list[float] = Field(max_length=MAX_SERIES_POINTS)

    @model_validator(mode="after")
    def _same_lengths(self) -> Self:
        if not len(self.t_ms) == len(self.lo) == len(self.hi):
            raise ValueError("t_ms, lo and hi must have the same length")
        return self


class SignalWindow(BaseModel):
    """A window of a run's signals. `source` says where it was read: `manifest` (the run's
    sample), `recording` (its full-rate segments) or `overview` (its overview rows). `t0` is what
    `from_ms`, `to_ms` and every `t_ms` count from when that is not the run's start: its earliest
    sample, where that came before `started_at`. None: they count from `started_at`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    from_ms: int = Field(ge=0)
    to_ms: int = Field(ge=0)
    bucket_ms: int = Field(ge=1)
    source: Literal["manifest", "recording", "overview"]
    truncated: bool
    series: list[RunSignalSeries] = Field(max_length=MAX_WINDOW_SERIES)
    t0: AwareDatetime | None = None


@dataclass(frozen=True)
class ChannelSamples:
    """Every sample of one channel of a run. `unit` is canonical, None when the samples state
    none; `mixed_units` when they state more than one."""

    values: tuple[float, ...]
    first_at: datetime | None
    last_at: datetime | None
    unit: str | None
    mixed_units: bool
    truncated: bool


class RunSignalReader(Protocol):
    """Reads a stored run's signals. The tools depend on this only. The baseline bands read
    their channels' samples through `samples_of_channels`, and which channels a part has from the
    manifest (`run_signal_reader.manifest_part_channels`): the protocol lists none. A key is
    (device id, signal name)."""

    async def window(
        self,
        entity: GraphEntity,
        manifest: RunManifest,
        *,
        part_ids: Sequence[UUID],
        signals: Sequence[str] | None,
        from_ms: int | None,
        to_ms: int | None,
        points: int,
    ) -> SignalWindow: ...

    async def channel_samples(
        self,
        entity: GraphEntity,
        manifest: RunManifest,
        device_id: str,
        signal: str,
        *,
        limit: int = 200_000,
    ) -> ChannelSamples: ...

    async def samples_of_channels(
        self,
        entity: GraphEntity,
        manifest: RunManifest,
        keys: Sequence[tuple[str, str]],
        *,
        limit: int = 200_000,
    ) -> dict[tuple[str, str], ChannelSamples]: ...
