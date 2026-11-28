"""SOLUSDEV-330 P1 and P4: the readers of a stored run's signals (docs/api/bench-runs.md,
"Reading a run's signals").

`ManifestSignalReader` implements `RunSignalReader` on `manifest.packets` (the run's sample),
with `manifest.parts` mapping a device to its part. `RecordedRunReader` (P4) implements the same
protocol over the three places a run keeps its signals: the overview for a whole-run window at a
width the overview can draw, the full-rate segments for any other window of a run that has them,
and the sample for a run with none. The tools depend on the protocol only, and the baseline plan
lists a part's channels from the manifest (`manifest_part_channels`). The reading itself is
pure and synchronous; a large manifest, and every segment, is read off the event loop. Every
time counts from one origin (`_time_origin`; for a recorded run `recorded_origin`).

Who sees what (decision 17): a segment is decoded only for the devices a read is handed, and
those are always drawn from the manifest it is given (the visible manifest, for a viewer): the
asked parts' devices for a window, the asked keys' devices for samples. Never every device.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Final
from uuid import UUID

from pydantic import ValidationError

from solus_api.core.errors import APIError
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.read_scope import system_view
from solus_api.livebench.findings.envelopes import QUANTITIES, canonical_unit
from solus_api.livebench.runs import store
from solus_api.livebench.runs.models import RunManifest, manifest_devices
from solus_api.livebench.runs.recording_reader import (
    ReadTally,
    iter_segment,
    offset_at,
    overlapping_segments,
    placed_devices,
    recording_uncovered,
)
from solus_api.livebench.runs.recording_types import (
    SEGMENT_READ_MAX_BYTES,
    WINDOW_READ_MAX,
    OverviewRow,
    RecordingSegment,
    RunRecording,
)
from solus_api.livebench.runs.run_channel_samples import (
    SAMPLES_READ_MAX as SAMPLES_READ_MAX,  # the read's budget, patched here by its tests
)
from solus_api.livebench.runs.run_channel_samples import (
    Collectors,
    SampleBudget,
    channel_collectors,
    collect_packets,
    collected_samples,
    manifest_channel_samples,
    manifest_samples_of_channels,
)
from solus_api.livebench.runs.run_signal_types import (
    MAX_SERIES_POINTS,
    MAX_WINDOW_SERIES,
    ChannelSamples,
    RunSignalSeries,
    SignalWindow,
)
from solus_api.models import Artifact, GraphEntity
from solus_api.services.artifacts import RECORDING_TOOL, fetch_artifact_bytes

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from solus_api.storage import ArtifactStore

logger = logging.getLogger(__name__)

#: A manifest with more packets than this is read in a worker thread.
THREAD_PACKETS: Final = 2000

type _Channel = tuple[str, str]  # device id, signal name
type _Buckets = dict[int, tuple[float, float]]  # bucket index -> its low and high
#: (project id, artifact id) -> the segment's bytes; raises `APIError` when it is refused.
type SegmentFetch = Callable[[UUID, UUID], Awaitable[bytes]]


@dataclass(frozen=True)
class _WindowSpan:
    """The part of a run a window covers, in milliseconds from the run's time origin."""

    origin: datetime
    start: int
    end: int
    bucket_ms: int

    def bucket_of(self, at: datetime) -> int | None:
        """The bucket a sample stamped `at` falls in; None outside the window."""
        at_ms = _elapsed_ms(self.origin, at)
        if not self.start <= at_ms <= self.end:
            return None
        return (at_ms - self.start) // self.bucket_ms


def _time_origin(manifest: RunManifest) -> datetime:
    """What every `t_ms` counts from: the run's `started_at`, or its earliest sample when that
    came first (a replayed log keeps its own time, a simulator's clock lags the wall clock)."""
    return min([manifest.started_at, *(packet.timestamp for packet in manifest.packets)])


def recorded_origin(manifest: RunManifest) -> datetime:
    """The one origin of every window of a recorded run, whichever source a window reads: the
    earliest of `started_at`, every overview row's `first_at` and every sample packet's time."""
    firsts = (row.first_at for row in manifest.overview)
    return min([_time_origin(manifest), *firsts])


def _elapsed_ms(origin: datetime, at: datetime) -> int:
    return round((at - origin).total_seconds() * 1000)


def _bucket_count(points: int) -> int:
    return min(max(points, 1), MAX_SERIES_POINTS)


def _width(start: int, end: int, points: int) -> int:
    """The bucket width that cuts `start` to `end` into at most `points` buckets."""
    return max(1, math.ceil((end - start + 1) / _bucket_count(points)))


def _window_span(
    manifest: RunManifest,
    from_ms: int | None,
    to_ms: int | None,
    points: int,
    origin: datetime | None = None,
    ended_at: datetime | None = None,
) -> _WindowSpan:
    """From `from_ms` (the origin when not given) to `to_ms` (when not given the run's last
    sample, never past `ended_at`: a far-future sample packet cannot widen the buckets), cut
    into at most `points` buckets, never more than a series may hold."""
    origin = _time_origin(manifest) if origin is None else origin
    start = max(0, from_ms or 0)
    last = max((_elapsed_ms(origin, packet.timestamp) for packet in manifest.packets), default=0)
    if ended_at is not None:
        last = min(last, max(0, _elapsed_ms(origin, ended_at)))
    end = max(start, last if to_ms is None else to_ms)
    return _WindowSpan(origin, start, end, _width(start, end, points))


class _WindowFold:
    """A window's buckets, folded packet by packet as a read meets them (the sample, or a
    segment as it is decoded): each value of a wanted signal into its bucket of every span (the
    spans share their start and end), with the first unit each channel states. The first
    `MAX_WINDOW_SERIES` channels by device and signal are kept, as the series are, so a read
    holds buckets, never packets. `read` counts the packets; `more`: a channel was left out."""

    def __init__(self, spans: Sequence[_WindowSpan], signals: Collection[str] | None) -> None:
        self.spans, self.signals = spans, signals
        self.folded: list[dict[_Channel, _Buckets]] = [{} for _ in spans]
        self.units: dict[_Channel, str | None] = {}
        self.read = 0
        self.more = False

    def add(self, packet: TelemetryPacket) -> None:
        self.read += 1
        indexes = [span.bucket_of(packet.timestamp) for span in self.spans]
        for name, value in packet.values.items() if indexes[0] is not None else ():
            channel = (packet.device_id, name)
            if (self.signals is not None and name not in self.signals) or not self._kept(channel):
                continue
            for folded, index in zip(self.folded, indexes, strict=True):
                _fold(folded.setdefault(channel, {}), index or 0, value, value)
            if self.units[channel] is None:
                self.units[channel] = canonical_unit(packet.units.get(name))

    def segment(
        self,
        data: bytes,
        *,
        devices: frozenset[str],
        placed: frozenset[str],
        start: datetime,
        end: datetime | None,
    ) -> bool:
        """One segment's packets of `devices` between `start` and `end` folded in until the
        read has taken `WINDOW_READ_MAX` messages; True when there were more."""
        read = iter_segment(
            data, devices=devices, placed=placed, start=start, end=end, tally=ReadTally()
        )
        for packet in read:
            if self.read >= WINDOW_READ_MAX:
                return True
            self.add(packet)
        return False

    def _kept(self, channel: _Channel) -> bool:
        """Whether `channel` is among the first `MAX_WINDOW_SERIES`; one before the last kept
        one in order takes its place."""
        if channel not in self.units and len(self.units) >= MAX_WINDOW_SERIES:
            self.more, last = True, max(self.units)
            if channel > last:
                return False
            del self.units[last]
            for folded in self.folded:
                folded.pop(last, None)
        self.units.setdefault(channel, None)
        return True


def _fold(buckets: _Buckets, index: int, low: float, high: float) -> None:
    held = buckets.get(index, (low, high))
    buckets[index] = (min(held[0], low), max(held[1], high))


def _series(
    channel: _Channel, part_id: UUID | None, unit: str | None, buckets: _Buckets, span: _WindowSpan
) -> RunSignalSeries:
    order = sorted(buckets)
    return RunSignalSeries(
        part_id=part_id,
        device_id=channel[0],
        signal=channel[1],
        unit=unit,
        t_ms=[span.start + index * span.bucket_ms for index in order],
        lo=[buckets[index][0] for index in order],
        hi=[buckets[index][1] for index in order],
    )


def _signal_window(
    manifest: RunManifest,
    span: _WindowSpan,
    series: Sequence[RunSignalSeries],
    found: int,
    source: str,
) -> SignalWindow:
    """The window of `series` (the first `MAX_WINDOW_SERIES` of the `found` channels)."""
    return SignalWindow.model_validate(
        {
            "from_ms": span.start,
            "to_ms": span.end,
            "bucket_ms": span.bucket_ms,
            "source": source,
            "truncated": found > MAX_WINDOW_SERIES,
            "series": series[:MAX_WINDOW_SERIES],
            "t0": None if span.origin == manifest.started_at else span.origin,
        }
    )


def manifest_window(
    manifest: RunManifest,
    part_ids: Sequence[UUID],
    signals: Sequence[str] | None,
    from_ms: int | None,
    to_ms: int | None,
    points: int,
    *,
    origin: datetime | None = None,
    ended_at: datetime | None = None,
) -> SignalWindow:
    """The window `ManifestSignalReader.window` answers. No `part_ids` means every device, a
    device of no part included; no `signals` means every signal. The series are in device and
    signal order, at most 64 of them (`truncated` when more were found). `origin`, when given,
    is what the times count from instead of the manifest's own (`recorded_origin`); `ended_at`,
    the run's end, bounds a window with no `to_ms` (`_window_span`)."""
    span = _window_span(manifest, from_ms, to_ms, points, origin, ended_at)
    part_of = {part.device_id: part.entity_id for part in manifest.parts}
    wanted = set(part_ids)
    devices = {device for device, part in part_of.items() if part in wanted} if wanted else None
    fold = _WindowFold([span], None if signals is None else set(signals))
    for packet in manifest.packets:
        if devices is None or packet.device_id in devices:
            fold.add(packet)
    return _folded_window(manifest, fold, 0, "manifest", fold.more)


def _folded_window(
    manifest: RunManifest, fold: _WindowFold, index: int, source: str, truncated: bool
) -> SignalWindow:
    """The window of `fold`'s span `index`, its series in device and signal order."""
    span, folded = fold.spans[index], fold.folded[index]
    part_of = {part.device_id: part.entity_id for part in manifest.parts}
    series = [
        _series(channel, part_of.get(channel[0]), fold.units.get(channel), folded[channel], span)
        for channel in sorted(folded)
    ]
    window = _signal_window(manifest, span, series, len(series), source)
    return window.model_copy(update={"truncated": truncated})


# --------------------------------------------------------------------------- samples
# A read's channel samples are collected in `run_channel_samples`.


def _channel_pairs(manifest: RunManifest) -> Iterable[_Channel]:
    """Every (device, signal) the run holds: its overview rows when it has any (every channel
    the run took, whatever its sample kept), else its sample's packets."""
    if manifest.overview:
        return ((row.device_id, row.signal) for row in manifest.overview)
    return ((packet.device_id, name) for packet in manifest.packets for name in packet.values)


def _part_channel_names(manifest: RunManifest, part_id: UUID) -> list[tuple[str, str]]:
    """(channel name, device) of every channel the run holds for the part, by name, whatever
    the time of its samples; a name two devices of one part share is read from the first
    device by id."""
    devices = {part.device_id for part in manifest.parts if part.entity_id == part_id}
    found: dict[str, str] = {}
    for device, name in _channel_pairs(manifest):
        if device not in devices:
            continue
        held = found.get(name)
        if held is None or device < held:
            found[name] = device
    return sorted(found.items())


async def manifest_part_channels(manifest: RunManifest, part_id: UUID) -> list[tuple[str, str]]:
    """The part's channels in the manifest (`_part_channel_names`), read off the event loop
    when the manifest is large: what the baseline plan reads a band from."""
    return await _read(manifest, partial(_part_channel_names, manifest, part_id))


def _bindable(signal: str) -> bool:
    """Whether a part's config can bind the channel to an envelope quantity: its name, or the
    last dotted segment of it, is one (`part_bindings.channel_for_quantity`)."""
    return signal.rsplit(".", 1)[-1] in QUANTITIES


def part_overview_keys(manifest: RunManifest) -> list[_Channel]:
    """(device, signal) of every overview row of a device one of the run's parts is, of a
    channel a part's config can bind to an envelope quantity (`_bindable`): what a baseline
    run's learned bands are read for. A device no part is, and a channel no envelope reads,
    never appear."""
    devices = {part.device_id for part in manifest.parts}
    return [
        (row.device_id, row.signal)
        for row in manifest.overview
        if row.device_id in devices and _bindable(row.signal)
    ]


def _run_truncated(entity: GraphEntity) -> bool:
    """Whether the run's capture was cut short: the status its record's summary states."""
    stored = (entity.attrs or {}).get("summary")
    return isinstance(stored, dict) and stored.get("status") == "truncated"


def _sample_window(
    entity: GraphEntity, manifest: RunManifest, asked: _Asked, points: int
) -> Callable[[], SignalWindow]:
    """The read of `asked`'s window from the run's sample (`manifest_window`): with no `to_ms`
    it ends by the run's `ended_at` (as a recorded window does), at its last sample while it
    runs."""
    ended = store.summary(entity).ended_at
    return partial(manifest_window, manifest, *asked, points, ended_at=ended)


async def _read[T](manifest: RunManifest, read: Callable[[], T]) -> T:
    """Run a pure read of `manifest`, in a worker thread when the manifest is large. A small
    read runs inline after handing the event loop back once, so a caller that makes many reads
    in a row (a baseline plan over many channels) never holds the loop for all of them."""
    if len(manifest.packets) > THREAD_PACKETS:
        return await asyncio.to_thread(read)
    await asyncio.sleep(0)
    return read()


class ManifestSignalReader:
    """`RunSignalReader` over a run's manifest. `entity` is the run's record, read for the
    summary's status only; the caller has already checked it may read the run."""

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
    ) -> SignalWindow:
        read = partial(manifest_window, manifest, part_ids, signals, from_ms, to_ms, points)
        return await _read(manifest, read)

    async def channel_samples(
        self,
        entity: GraphEntity,
        manifest: RunManifest,
        device_id: str,
        signal: str,
        *,
        limit: int = 200_000,
    ) -> ChannelSamples:
        truncated = _run_truncated(entity)
        read = partial(manifest_channel_samples, manifest, device_id, signal, limit, truncated)
        return await _read(manifest, read)

    async def samples_of_channels(
        self,
        entity: GraphEntity,
        manifest: RunManifest,
        keys: Sequence[tuple[str, str]],
        *,
        limit: int = 200_000,
    ) -> dict[tuple[str, str], ChannelSamples]:
        truncated = _run_truncated(entity)
        read = partial(manifest_samples_of_channels, manifest, list(keys), limit, truncated)
        return await _read(manifest, read)


# --------------------------------------------------------------------------- the recording


def _recording(record: GraphEntity) -> RunRecording | None:
    """The run record's own `recording`: written by the server's recorder, never by an import
    (whose manifest's `segments` are only hints). None when it states none or one that does
    not read."""
    held = (record.attrs or {}).get(store.RECORDING)
    if held is None:
        return None
    try:
        return RunRecording.model_validate(held)
    except ValidationError:
        logger.warning("run recording attr does not read run=%s", record.id)
        return None


def recorded_manifest(record: GraphEntity, manifest: RunManifest) -> RunManifest:
    """`manifest` read with, while its record reads `running`, the record's own segments: the
    fuller list (a failed checkpoint or a crash files a segment no checkpoint names). Nothing
    is closed; devices, sensors and clocks stay the visible manifest's."""
    recording = _recording(record) if store.summary(record).status == "running" else None
    if recording is None:
        return manifest
    return manifest.model_copy(update={"segments": list(recording.segments)})


def _recorded_ids(record: GraphEntity) -> frozenset[UUID]:
    """The artifact ids of the segments the record's own `recording` lists; none without one."""
    recording = _recording(record)
    return frozenset(() if recording is None else (s.artifact_id for s in recording.segments))


def _refused(record: GraphEntity, artifact_id: UUID, why: str) -> APIError:
    logger.warning("run segment refused, %s run=%s artifact=%s", why, record.id, artifact_id)
    return APIError(404, "segment_refused", "Recording segment not found")


def segment_fetcher(
    db: AsyncSession,
    artifacts: ArtifactStore,
    record: GraphEntity,
    *,
    user_id: UUID,
    ttl_seconds: int,
) -> SegmentFetch:
    """A `SegmentFetch` of `record`'s run over the caller's session (the record the caller read
    through `store.record`). It reads a segment only when the record's own `recording` lists its
    artifact, in the record's project, and the artifact is a recording (`RECORDING_TOOL`); any
    other id is refused before a byte is read, logged by run and artifact id. The bytes are read
    in the system view (the generic artifact rule refuses a segment to everyone; the run's own
    readers read only what the visible manifest lists), the row's project, deletion and size
    checked as for the manifest. A refusal raises `APIError`, which a reader takes as a missing
    segment (a gap)."""
    listed = _recorded_ids(record)

    async def fetch(project_id: UUID, artifact_id: UUID) -> bytes:
        if project_id != record.project_id or artifact_id not in listed:
            raise _refused(record, artifact_id, "not the record's own")
        row = await db.get(Artifact, artifact_id)  # the row first: no byte of a non-recording
        if row is None or row.source_tool != RECORDING_TOOL or row.project_id != record.project_id:
            raise _refused(record, artifact_id, "not a recording")
        with system_view():
            _, data = await fetch_artifact_bytes(
                db,
                artifacts,
                project_id=project_id,
                artifact_id=artifact_id,
                requester_id=user_id,
                ttl_seconds=ttl_seconds,
                max_bytes=SEGMENT_READ_MAX_BYTES,
            )
        return data

    return fetch


def _window_devices(manifest: RunManifest, part_ids: Sequence[UUID]) -> frozenset[str]:
    """The devices a window decodes: the asked parts' (every device the manifest lists when no
    part is asked), only ever among the manifest's own devices."""
    listed = set(manifest_devices(manifest))
    if not part_ids:
        return frozenset(listed)
    wanted = set(part_ids)
    asked = (part.device_id for part in manifest.parts if part.entity_id in wanted)
    return frozenset(device for device in asked if device in listed)


def _collect_segment(
    data: bytes, *, devices: frozenset[str], placed: frozenset[str], collectors: Collectors
) -> bool:
    """Every wanted key's values in one segment, added to `collectors`; True once read."""
    collect_packets(
        iter_segment(data, devices=devices, placed=placed, tally=ReadTally()), collectors
    )
    return True


def _overview_series(
    row: OverviewRow, part_id: UUID | None, manifest: RunManifest, span: _WindowSpan
) -> RunSignalSeries:
    """One overview row folded onto the window's buckets: overview bucket i (at `started_at` +
    i x `overview_bucket_ms`) into the bucket it falls in, by min of lo and max of hi."""
    buckets: _Buckets = {}
    step = timedelta(milliseconds=manifest.overview_bucket_ms)
    for i, (low, high) in enumerate(zip(row.lo, row.hi, strict=True)):
        index = span.bucket_of(manifest.started_at + i * step)
        if low is not None and high is not None and index is not None:
            _fold(buckets, index, low, high)
    unit = canonical_unit(row.unit)
    return _series((row.device_id, row.signal), part_id, unit, buckets, span)


def _overview_window(
    manifest: RunManifest,
    span: _WindowSpan,
    part_ids: Sequence[UUID],
    signals: Sequence[str] | None,
) -> SignalWindow:
    """The whole-run window read from the overview: the asked parts' rows (every listed
    device's with no part asked), the asked signals only, in device and signal order."""
    devices = _window_devices(manifest, part_ids)
    named = None if signals is None else set(signals)
    rows = sorted(
        (
            row
            for row in manifest.overview
            if row.device_id in devices and (named is None or row.signal in named)
        ),
        key=lambda row: (row.device_id, row.signal),
    )
    part_of = {part.device_id: part.entity_id for part in manifest.parts}
    drawn = [_overview_series(row, part_of.get(row.device_id), manifest, span) for row in rows]
    series = [one for one in drawn if one.t_ms]
    return _signal_window(manifest, span, series, len(series), "overview")


def _run_end_ms(entity: GraphEntity, manifest: RunManifest, origin: datetime) -> int:
    """The run's end in ms from `origin`: its summary's `ended_at`, else its overview's latest
    `last_at`."""
    ended = store.summary(entity).ended_at
    if ended is None:
        ended = max((row.last_at for row in manifest.overview), default=origin)
    return max(0, _elapsed_ms(origin, ended))


def _overview_span(
    entity: GraphEntity,
    manifest: RunManifest,
    origin: datetime,
    window: tuple[int | None, int | None, int],
) -> _WindowSpan | None:
    """The span of a window the overview answers: the whole run (`from_ms` none or 0, `to_ms`
    none or at least the run's end) at a bucket width at least the overview's. None else."""
    from_ms, to_ms, points = window
    if not manifest.overview or manifest.overview_bucket_ms <= 0 or from_ms not in (None, 0):
        return None
    end = _run_end_ms(entity, manifest, origin)
    if to_ms is not None and to_ms < end:
        return None
    end = end if to_ms is None else to_ms
    width = _width(0, end, points)
    if width < manifest.overview_bucket_ms:
        return None
    return _WindowSpan(origin, 0, end, width)


#: a window's asked parts, signals, `from_ms` and `to_ms`
type _Asked = tuple[Sequence[UUID], Sequence[str] | None, int | None, int | None]


class RecordedRunReader:
    """`RunSignalReader` over a run's three sources (the module docstring). `fetch` reads one
    segment's bytes; it is built where the session is in hand (`segment_fetcher`), per call. A
    run with no segments reads its sample as `ManifestSignalReader` reads it, but for an open
    window of an ended run, which ends by the run's `ended_at` (`_sample_window`)."""

    def __init__(self, fetch: SegmentFetch) -> None:
        self._fetch = fetch
        self._sample = ManifestSignalReader()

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
    ) -> SignalWindow:
        asked = (part_ids, signals, from_ms, to_ms)
        return (await self.windows(entity, manifest, asked, (points,)))[0]

    async def windows(
        self, entity: GraphEntity, manifest: RunManifest, asked: _Asked, points: Sequence[int]
    ) -> list[SignalWindow]:
        """`window` of `asked` at each width of `points`, in order: the recording is read once
        for every width the overview does not answer, so a caller that coarsens re-buckets,
        never re-reads. A running run reads its record's segments (`recorded_manifest`)."""
        manifest = recorded_manifest(entity, manifest)
        if not manifest.segments:
            reads = (_sample_window(entity, manifest, asked, each) for each in points)
            return [await _read(manifest, read) for read in reads]
        origin, (part_ids, signals, from_ms, to_ms) = recorded_origin(manifest), asked
        spans = [_overview_span(entity, manifest, origin, (from_ms, to_ms, p)) for p in points]
        finer = [each for each, span in zip(points, spans, strict=True) if span is None]
        read = iter(await self._recorded(entity, manifest, asked, finer) if finer else ())
        return [
            next(read) if span is None else _overview_window(manifest, span, part_ids, signals)
            for span in spans
        ]

    async def channel_samples(
        self,
        entity: GraphEntity,
        manifest: RunManifest,
        device_id: str,
        signal: str,
        *,
        limit: int = 200_000,
    ) -> ChannelSamples:
        key = (device_id, signal)
        return (await self.samples_of_channels(entity, manifest, [key], limit=limit))[key]

    async def samples_of_channels(
        self,
        entity: GraphEntity,
        manifest: RunManifest,
        keys: Sequence[tuple[str, str]],
        *,
        limit: int = 200_000,
    ) -> dict[tuple[str, str], ChannelSamples]:
        """One pass over every segment, decoding only the devices of the keys asked. Once the
        read's `SAMPLES_READ_MAX` is spent no further segment is read and every key's samples
        are marked truncated."""
        if not manifest.segments:
            return await self._sample.samples_of_channels(entity, manifest, keys, limit=limit)
        budget = SampleBudget(SAMPLES_READ_MAX)
        collectors = channel_collectors(keys, limit, budget)
        devices = frozenset(collectors) & frozenset(manifest_devices(manifest))
        decode = partial(
            _collect_segment,
            devices=devices,
            placed=placed_devices(manifest),
            collectors=collectors,
        )
        missing = False
        for segment in sorted(manifest.segments, key=lambda one: one.index) if devices else []:
            if budget.spent:
                logger.info("run samples past the read budget run=%s", entity.id)
                missing = True
                break
            missing = await self._segment(entity, segment, decode) is None or missing
        return collected_samples(keys, collectors, _run_truncated(entity) or missing)

    async def _segment[T](
        self, entity: GraphEntity, segment: RecordingSegment, decode: Callable[[bytes], T]
    ) -> T | None:
        """`decode` of the segment's bytes, in a worker thread. None (logged, by code or type
        only) when the fetch refuses the segment or its bytes are no readable recording."""
        try:
            data = await self._fetch(entity.project_id, segment.artifact_id)
        except APIError as exc:
            logger.warning(
                "run segment unreadable run=%s segment=%s reason=%s",
                entity.id,
                segment.index,
                exc.code,
            )
            return None
        try:
            return await asyncio.to_thread(decode, data)
        except ValueError as exc:
            logger.warning(
                "run segment undecodable run=%s segment=%s error=%s",
                entity.id,
                segment.index,
                type(exc).__name__,
            )
            return None

    async def _recorded(
        self, entity: GraphEntity, manifest: RunManifest, asked: _Asked, points: Sequence[int]
    ) -> list[SignalWindow]:
        """The window of the full-rate segments at each width of `points`, from one read of
        the segments overlapping it, folded as decoded (`_WindowFold`; no device: nothing is
        fetched). With no `to_ms` it ends at the last of those segments, never past the run's
        `ended_at`. Truncated when a segment was missing, `WINDOW_READ_MAX` messages were read
        with more there, a channel was left out, or the record's recording does not cover it."""
        part_ids, signals, from_ms, to_ms = asked
        origin, devices = recorded_origin(manifest), _window_devices(manifest, part_ids)
        first = max(0, from_ms or 0)
        start, end = offset_at(origin, first), None if to_ms is None else offset_at(origin, to_ms)
        segments = overlapping_segments(manifest.segments, start, end) if devices else []
        tail = max((segment.to_at for segment in segments), default=start)
        ended = store.summary(entity).ended_at
        tail_ms = _elapsed_ms(origin, tail if ended is None else min(tail, ended))
        last = max(first, tail_ms if to_ms is None else to_ms)
        spans = [_WindowSpan(origin, first, last, _width(first, last, each)) for each in points]
        fold = _WindowFold(spans, None if signals is None else frozenset(signals))
        placed = placed_devices(manifest)
        decode = partial(fold.segment, devices=devices, placed=placed, start=start, end=end)
        cut = False
        for segment in segments:
            more = await self._segment(entity, segment, decode)
            cut = cut or more is not False
            if more:
                break
        recording = _recording(entity)
        cut = cut or fold.more or bool(recording and recording_uncovered(recording, start, end))
        return [_folded_window(manifest, fold, i, "recording", cut) for i in range(len(spans))]
