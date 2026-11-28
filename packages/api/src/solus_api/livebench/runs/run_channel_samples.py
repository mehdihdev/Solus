"""SOLUSDEV-330 P1 and P4: a read's channel samples (docs/api/bench-runs.md, "Reading a run's
signals"), as `run_signal_reader`'s readers collect them from a run's sample or its segments.

One pass over the packets collects each wanted (device, signal) in the order the packets come:
at most `limit` values a channel, and every collector of one read shares one budget
(`SAMPLES_READ_MAX`), so a read never holds more samples than that. Pure: no database, no
asyncio.
"""

from __future__ import annotations

from array import array
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Final

from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.findings.envelopes import canonical_unit
from solus_api.livebench.runs.models import RunManifest
from solus_api.livebench.runs.run_signal_types import ChannelSamples

#: The samples one `samples_of_channels` keeps across every channel it collects, as
#: `WINDOW_READ_MAX` bounds a window's read: 32 channels of a 10-minute session at 100 Hz.
SAMPLES_READ_MAX: Final = 32 * 10 * 60 * 100

type SampleKey = tuple[str, str]  # device id, signal name


class SampleBudget:
    """What every collector of one read may still keep, together (`SAMPLES_READ_MAX`)."""

    def __init__(self, left: int) -> None:
        self.left = max(left, 0)

    @property
    def spent(self) -> bool:
        return self.left <= 0


class ChannelCollector:
    """One channel's samples as a read meets them: at most `limit` values, and none once the
    read's shared `budget` is spent; their first and last time, and the units they state
    (canonical)."""

    def __init__(self, limit: int, budget: SampleBudget) -> None:
        self.limit = max(limit, 0)
        self.budget = budget
        self.values: array[float] = array("d")
        self.first_at: datetime | None = None
        self.last_at: datetime | None = None
        self.units: dict[str, None] = {}
        self.cut = False

    def add(self, value: float, at: datetime, unit: str | None) -> None:
        if len(self.values) >= self.limit or self.budget.spent:
            self.cut = True
            return
        self.budget.left -= 1
        self.values.append(value)
        self.first_at = at if self.first_at is None else min(self.first_at, at)
        self.last_at = at if self.last_at is None else max(self.last_at, at)
        spelled = canonical_unit(unit)
        if spelled is not None:
            self.units.setdefault(spelled)

    def samples(self, truncated: bool) -> ChannelSamples:
        return ChannelSamples(
            values=tuple(self.values),
            first_at=self.first_at,
            last_at=self.last_at,
            unit=next(iter(self.units), None),
            mixed_units=len(self.units) > 1,
            truncated=truncated or self.cut,
        )


type Collectors = dict[str, dict[str, ChannelCollector]]  # device -> signal -> its samples


def channel_collectors(
    keys: Sequence[SampleKey], limit: int, budget: SampleBudget | None = None
) -> Collectors:
    """A collector a key, all of them sharing one budget (a fresh `SAMPLES_READ_MAX` when none
    is given)."""
    shared = SampleBudget(SAMPLES_READ_MAX) if budget is None else budget
    held: Collectors = {}
    for device, signal in keys:
        held.setdefault(device, {}).setdefault(signal, ChannelCollector(limit, shared))
    return held


def collect_packets(packets: Iterable[TelemetryPacket], collectors: Collectors) -> None:
    """Every packet's values of the wanted keys, in the order the packets come."""
    for packet in packets:
        for name, held in collectors.get(packet.device_id, {}).items():
            value = packet.values.get(name)
            if value is not None:
                held.add(value, packet.timestamp, packet.units.get(name))


def collected_samples(
    keys: Sequence[SampleKey], collectors: Collectors, truncated: bool
) -> dict[SampleKey, ChannelSamples]:
    """Each key's samples as collected; `truncated` (the run's capture was) marks every one."""
    return {key: collectors[key[0]][key[1]].samples(truncated) for key in keys}


def manifest_samples_of_channels(
    manifest: RunManifest, keys: Sequence[SampleKey], limit: int, truncated: bool
) -> dict[SampleKey, ChannelSamples]:
    """Each key's samples (device id, signal name) in the order the run recorded them, at most
    `limit` each, from one pass over the manifest. `unit` is the first unit the samples state, in
    its canonical spelling; `mixed_units` when they state more than one. `truncated`: the run's
    capture was, or the limit cut the samples."""
    collectors = channel_collectors(keys, limit)
    collect_packets(manifest.packets, collectors)
    return collected_samples(keys, collectors, truncated)


def manifest_channel_samples(
    manifest: RunManifest, device_id: str, signal: str, limit: int, truncated: bool
) -> ChannelSamples:
    """One channel's samples (`manifest_samples_of_channels` of one key)."""
    key = (device_id, signal)
    return manifest_samples_of_channels(manifest, [key], limit, truncated)[key]
