"""SOLUSDEV-330 P5b (decision 34): each camera's share of a run's video totals.

`VideoDeviceLedger` is what `_RvrVideo` keeps beside its run totals: one share a camera device,
in the order the run first met it, each count added to the device of the stream it came from.
It is immutable (every change answers a new ledger) and pure: no I/O, no clock, no lock. A 33rd
device drops it for the rest of the run (`overflowed`; `entries` answers None) and nothing is
refused. `lost_device_stops` is a lost run's close of the same share (bench-runs.md R5), and
`seen_video_totals` the totals a viewer reads of the cameras they see (P5b-04, "Who reads them").
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from types import MappingProxyType
from typing import Any

from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs.models import SensorReference
from solus_api.livebench.runs.run_recorder import _rrec_extended

#: one writer's stop as the recorder reads it: its device, when, why
type DeviceStop = tuple[str, datetime | None, rt.StopReason | None]


@dataclass(frozen=True, slots=True)
class _VdlShare:
    """One camera's counts so far."""

    bytes: int = 0
    dropped: int = 0
    gaps: tuple[rt.SegmentGap, ...] = ()


def _vdl_shares() -> Mapping[str, _VdlShare]:
    return MappingProxyType({})


@dataclass(frozen=True, slots=True)
class VideoDeviceLedger:
    """A run's video totals by camera device; `overflowed` once a 33rd device was met."""

    shares: Mapping[str, _VdlShare] = field(default_factory=_vdl_shares)
    overflowed: bool = False

    def met(self, device_id: str) -> VideoDeviceLedger:
        """The ledger with `device_id` in it (an empty share when new)."""
        return self._vdl_with(device_id, lambda share: share)

    def with_bytes(self, device_id: str, size: int) -> VideoDeviceLedger:
        """Filed bytes of `device_id`."""
        return self._vdl_with(device_id, lambda share: replace(share, bytes=share.bytes + size))

    def with_gap(
        self, device_id: str, from_at: datetime, to_at: datetime, count: int
    ) -> VideoDeviceLedger:
        """`count` units of `device_id` no segment holds, between two ordered times, by the run
        totals' rule with at most `MAX_DEVICE_GAPS` gaps."""

        def grown(share: _VdlShare) -> _VdlShare:
            gaps = _rrec_extended(
                share.gaps, from_at, to_at, count, absorb=False, limit=rt.MAX_DEVICE_GAPS
            )
            return replace(share, dropped=share.dropped + count, gaps=gaps)

        return self._vdl_with(device_id, grown)

    def entries(self, stops: Iterable[DeviceStop] = ()) -> list[rt.SensorDeviceTotals] | None:
        """The share as the record states it, each device's stop the earliest of `stops` for it
        (a stop of a device never met adds nothing); None once overflowed."""
        if self.overflowed:
            return None
        earliest = _vdl_earliest(stops)
        return [
            _vdl_entry(device_id, share, earliest.get(device_id, (None, None)))
            for device_id, share in self.shares.items()
        ]

    def _vdl_with(self, device_id: str, change: _VdlChange) -> VideoDeviceLedger:
        if self.overflowed:
            return self
        held = self.shares.get(device_id)
        if held is None and len(self.shares) >= rt.MAX_VIDEO_DEVICES:
            return VideoDeviceLedger(overflowed=True)
        shares = {**self.shares, device_id: change(held or _VdlShare())}
        return VideoDeviceLedger(MappingProxyType(shares))


type _VdlChange = Callable[[_VdlShare], _VdlShare]
type _VdlStop = tuple[datetime | None, rt.StopReason | None]


def _vdl_earliest(stops: Iterable[DeviceStop]) -> dict[str, _VdlStop]:
    earliest: dict[str, _VdlStop] = {}
    for device_id, at, reason in stops:
        held = earliest.get(device_id)
        if at is not None and (held is None or held[0] is None or at < held[0]):
            earliest = {**earliest, device_id: (at, reason)}
    return earliest


def _vdl_entry(device_id: str, share: _VdlShare, stop: _VdlStop) -> rt.SensorDeviceTotals:
    return rt.SensorDeviceTotals(
        device_id=device_id, bytes=share.bytes, dropped=share.dropped, gaps=list(share.gaps),
        stopped_at=stop[0], stop_reason=stop[1],
    )  # fmt: skip


def seen_video_totals(
    devices: Sequence[rt.SensorDeviceTotals], cameras: Collection[str]
) -> dict[str, Any]:
    """The five `sensor_*` totals of only the entries of `devices` whose device is in `cameras`
    (the devices of the camera rows a viewer's manifest lists; "Who reads them"): bytes and drops
    summed, gaps merged in time order by the run totals' rule (`MAX_RUN_GAPS`), the stop the
    earliest of theirs. While any entry is not counted, a counted `segment_limit` stop is left
    out first: the segment indexes are every camera's, so it would show another exists. No entry
    counted: the defaults."""
    counted = [entry for entry in devices if entry.device_id in cameras]
    withheld = len(counted) < len(devices)
    gaps: tuple[rt.SegmentGap, ...] = ()
    for gap in sorted((gap for entry in counted for gap in entry.gaps), key=_vdl_from):
        gaps = _rrec_extended(gaps, gap.from_at, gap.to_at, gap.count, absorb=False)
    stops = [
        (entry.stopped_at, entry.stop_reason)
        for entry in counted
        if entry.stopped_at is not None and not (withheld and entry.stop_reason == "segment_limit")
    ]
    at, reason = min(stops, key=lambda stop: stop[0], default=(None, None))
    return {
        "sensor_bytes": sum(entry.bytes for entry in counted),
        "sensor_dropped": sum(entry.dropped for entry in counted),
        "sensor_gaps": list(gaps),
        "sensor_stopped_at": at,
        "sensor_stop_reason": reason,
    }


def _vdl_from(gap: rt.SegmentGap) -> datetime:
    return gap.from_at


def lost_device_stops(
    devices: Sequence[rt.SensorDeviceTotals] | None,
    sensors: Sequence[SensorReference],
    started_at: datetime,
) -> list[rt.SensorDeviceTotals] | None:
    """A lost run's share at its close (R5): each camera with bytes and no stop stops
    `interrupted` at the newest `to_at` of its own camera rows (`started_at` when none); one
    already stopped keeps its stop; a null share stays null."""
    if devices is None:
        return None
    return [_vdl_lost(entry, sensors, started_at) for entry in devices]


def _vdl_lost(
    entry: rt.SensorDeviceTotals, sensors: Sequence[SensorReference], started_at: datetime
) -> rt.SensorDeviceTotals:
    if entry.bytes == 0 or entry.stopped_at is not None:
        return entry
    ends = [
        row.segment.to_at
        for row in sensors
        if row.kind == "camera" and row.segment and row.device_id == entry.device_id
    ]
    at = max(ends, default=started_at)
    return entry.model_copy(update={"stopped_at": at, "stop_reason": "interrupted"})
