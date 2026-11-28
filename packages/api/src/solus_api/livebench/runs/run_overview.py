"""SOLUSDEV-330 P4: a run's overview and its sample (P4 spec 1.6), built packet by packet in
the capture's ingest. Pure but for the arrival clock it reads: no database, no asyncio, nothing
a packet's content can make raise.

The overview keeps one row per (device, signal) on one grid of buckets that doubles as the run
grows, within `OVERVIEW_BYTES` (rules O1 to O5); a packet stamped past the run's span is only
counted, so one far-future time cannot collapse the grid. The sample keeps whole packets, one a
device a cell, the cell widening until the kept packets fit the byte budget and `MAX_PACKETS`
(rules S1 to S3): each width is a multiple of the last, so the sample equals thinning at the
final width.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final

from solus_api.graph.packet import (
    MAX_DEVICE_ID_LEN,
    MAX_SIGNAL_NAME_LEN,
    MAX_UNIT_LEN,
    TelemetryPacket,
)
from solus_api.livebench.runs.models import MAX_PACKETS, RecordedPacket
from solus_api.livebench.runs.recording_types import (
    MAX_OVERVIEW_ROWS,
    MAX_SAMPLE_CELL_MS,
    OVERVIEW_BUCKET_COST,
    OVERVIEW_BUCKETS_MAX,
    OVERVIEW_BUCKETS_MIN,
    OVERVIEW_BYTES,
    OVERVIEW_FIRST_BUCKET_MS,
    SAMPLE_FIRST_CELL_MS,
    OverviewRow,
)

_RO_MICROSECOND: Final = timedelta(microseconds=1)
#: How far past the newest arrival a packet's own time may lie and still be drawn (O5): a
#: board whose clock runs a little ahead; anything further is outside the run's span.
OVERVIEW_AHEAD_SLACK: Final = timedelta(seconds=60)
#: a row's encoded keys, times, count and extremes; each character of a name may escape to six
_RO_HEADER_COST: Final = 160
_RO_CHAR_COST: Final = 6

_RoKey = tuple[str, str]
_RoBucket = float | None


def _ro_offset_us(at: datetime, started_at: datetime) -> int:
    """Whole microseconds from the run's start (negative before it)."""
    return (at - started_at) // _RO_MICROSECOND


def _ro_header(device_id: str, signal: str, unit: str | None) -> int:
    """What a row takes on the wire besides its buckets (O2)."""
    return _RO_HEADER_COST + _RO_CHAR_COST * (len(device_id) + len(signal) + len(unit or ""))


def _ro_cap(headers: int, rows: int) -> int:
    """The buckets every row may hold (O2)."""
    if rows == 0:
        return OVERVIEW_BUCKETS_MAX
    room = (OVERVIEW_BYTES - headers) // (rows * OVERVIEW_BUCKET_COST)
    return max(OVERVIEW_BUCKETS_MIN, min(OVERVIEW_BUCKETS_MAX, room))


def _ro_six(value: float | None) -> float | None:
    """A bucket value at 6 significant digits (O3)."""
    return None if value is None else float(f"{value:.6g}")


def _ro_pairs(values: list[_RoBucket], pick: Callable[[list[float]], float]) -> list[_RoBucket]:
    """Adjacent buckets merged in pairs; a pair of None stays None (O3)."""
    merged: list[_RoBucket] = []
    for start in range(0, len(values), 2):
        pair = [value for value in values[start : start + 2] if value is not None]
        merged.append(pick(pair) if pair else None)
    return merged


def _ro_admissible(device_id: str, signal: str) -> bool:
    """A name the row's wire bounds hold (the packet contract already holds them)."""
    return 0 < len(device_id) <= MAX_DEVICE_ID_LEN and 0 < len(signal) <= MAX_SIGNAL_NAME_LEN


@dataclass(slots=True)
class _RoRow:
    """One row as it grows: exact counts and extremes, raw bucket extremes."""

    unit: str | None
    first_at: datetime
    last_at: datetime
    low: float = math.inf
    high: float = -math.inf
    count: int = 0
    lo: list[_RoBucket] = field(default_factory=list)
    hi: list[_RoBucket] = field(default_factory=list)

    def note(self, index: int | None, at: datetime, value: float) -> None:
        """One value counted; drawn in bucket `index`, timed at `at` and taken into `low` and
        `high` unless `index` is None (a packet beyond the run's span, O5). A row nothing was
        drawn in yet takes its extremes from its beyond-span values, its times at the span's
        edge; its first drawn value replaces them."""
        self.count += 1
        if index is None:
            if not self.lo:
                self.low, self.high = min(self.low, value), max(self.high, value)
            return
        if not self.lo:
            self.first_at = self.last_at = at
            self.low = self.high = value
        self.low, self.high = min(self.low, value), max(self.high, value)
        if index >= len(self.lo):
            pad = [None] * (index + 1 - len(self.lo))
            self.lo.extend(pad)
            self.hi.extend(pad)
        bucket_lo, bucket_hi = self.lo[index], self.hi[index]
        self.lo[index] = value if bucket_lo is None else min(bucket_lo, value)
        self.hi[index] = value if bucket_hi is None else max(bucket_hi, value)
        self.first_at, self.last_at = min(self.first_at, at), max(self.last_at, at)

    def halve(self) -> None:
        self.lo = _ro_pairs(self.lo, min)
        self.hi = _ro_pairs(self.hi, max)

    def frozen(self, key: _RoKey, span: int) -> OverviewRow:
        pad: list[_RoBucket] = [None] * (span - len(self.lo))
        return OverviewRow(
            device_id=key[0],
            signal=key[1],
            unit=self.unit,
            count=self.count,
            first_at=self.first_at,
            last_at=self.last_at,
            min=self.low,
            max=self.high,
            lo=[_ro_six(value) for value in self.lo] + pad,
            hi=[_ro_six(value) for value in self.hi] + pad,
        )


def _ro_wall_now() -> datetime:
    return datetime.now(UTC)


class OverviewBuilder:
    """One row per (device, signal) on one bucket grid from `started_at` (O1 to O5). `now` is
    the arrival clock (the wall clock unless given): a packet stamped more than
    `OVERVIEW_AHEAD_SLACK` past it lies outside the run's span (O5)."""

    def __init__(self, started_at: datetime, *, now: Callable[[], datetime] | None = None) -> None:
        self._started_at = started_at
        self._now = now or _ro_wall_now
        self._bucket_ms = OVERVIEW_FIRST_BUCKET_MS
        self._rows: dict[_RoKey, _RoRow] = {}
        self._headers = 0
        self._span = 0
        #: bounded like the rows: the capture's 4,096-signal bound keeps it under
        self._left: set[_RoKey] = set()
        self._beyond = 0

    @property
    def bucket_ms(self) -> int:
        return self._bucket_ms if self._rows else 0

    @property
    def left_out(self) -> int:
        return len(self._left)

    @property
    def beyond_span(self) -> int:
        """The packets left out for lying past the run's span (O5); the segments hold them."""
        return self._beyond

    def add(self, packet: TelemetryPacket) -> None:
        """A packet beyond the run's span (O5) counts in its rows' `count` only: it is drawn in
        no bucket, moves no time and no extreme (`_RoRow.note`; a row only such packets made
        holds their extremes and the span's edge until its first in-span packet)."""
        at, edge = packet.timestamp, self._now() + OVERVIEW_AHEAD_SLACK
        beyond = at > edge
        if beyond:
            self._beyond += 1
        rows = [
            (row, value)
            for name, value in packet.values.items()
            if math.isfinite(value) and (row := self._row(packet, name, min(at, edge))) is not None
        ]
        if not rows:
            return
        index = None if beyond else self._index(_ro_offset_us(at, self._started_at))
        for row, value in rows:
            row.note(index, at, value)
        if index is not None:
            self._span = max(self._span, index + 1)

    def rows(self) -> list[OverviewRow]:
        return [self._rows[key].frozen(key, self._span) for key in sorted(self._rows)]

    def _cap(self) -> int:
        return _ro_cap(self._headers, len(self._rows))

    def _row(self, packet: TelemetryPacket, signal: str, at: datetime) -> _RoRow | None:
        """The row of (device, signal), made when there is room for it, its times at `at`."""
        key = (packet.device_id, signal)
        row = self._rows.get(key)
        if row is not None or key in self._left:
            return row
        unit = packet.units.get(signal)
        unit = unit if unit and len(unit) <= MAX_UNIT_LEN else None
        if not _ro_admissible(*key):
            return None
        header = _ro_header(packet.device_id, signal, unit)
        floor = (len(self._rows) + 1) * OVERVIEW_BUCKETS_MIN * OVERVIEW_BUCKET_COST
        if len(self._rows) >= MAX_OVERVIEW_ROWS or self._headers + header + floor > OVERVIEW_BYTES:
            if len(self._left) < MAX_OVERVIEW_ROWS:
                self._left.add(key)
            return None
        row = _RoRow(unit=unit, first_at=at, last_at=at)
        self._rows[key] = row
        self._headers += header
        while self._span > self._cap():
            self._double()
        return row

    def _index(self, offset_us: int) -> int:
        """The bucket of an offset, the grid doubled until it fits (O1, O3)."""
        index = max(0, offset_us // (self._bucket_ms * 1000))
        while index >= self._cap():
            self._double()
            index = max(0, offset_us // (self._bucket_ms * 1000))
        return index

    def _double(self) -> None:
        self._bucket_ms *= 2
        for row in self._rows.values():
            row.halve()
        self._span = (self._span + 1) // 2


@dataclass(frozen=True, slots=True)
class _RoKept:
    packet: RecordedPacket
    cost: int
    offset_us: int


class SampleGrid:
    """The run's sample: whole packets, one a device a cell, within `budget` bytes and
    `MAX_PACKETS` packets (S1 to S3)."""

    def __init__(self, started_at: datetime, budget: int) -> None:
        self._started_at = started_at
        self._budget = budget
        self._cell_ms = 0
        self._kept: list[_RoKept] = []
        self._last: dict[str, int] = {}
        self._bytes = 0

    @property
    def cell_ms(self) -> int:
        return self._cell_ms

    @property
    def byte_count(self) -> int:
        return self._bytes

    def packets(self) -> list[RecordedPacket]:
        return [kept.packet for kept in self._kept]

    def add(self, packet: RecordedPacket, cost: int) -> None:
        offset = _ro_offset_us(packet.timestamp, self._started_at)
        while self._is_new(packet.device_id, offset):
            if len(self._kept) < MAX_PACKETS and self._bytes + cost <= self._budget:
                self._keep(_RoKept(packet, cost, offset))
                return
            if self._cell_ms >= MAX_SAMPLE_CELL_MS:
                return
            self._widen()

    def _cell(self, offset_us: int) -> int:
        return offset_us // (self._cell_ms * 1000)

    def _is_new(self, device_id: str, offset_us: int) -> bool:
        """S2: every packet at width 0, else one whose cell is not its device's last kept."""
        return self._cell_ms == 0 or self._last.get(device_id) != self._cell(offset_us)

    def _keep(self, kept: _RoKept) -> None:
        self._kept.append(kept)
        self._bytes += kept.cost
        if self._cell_ms:
            self._last[kept.packet.device_id] = self._cell(kept.offset_us)

    def _widen(self) -> None:
        """S3: the next width, the kept packets thinned again at it."""
        self._cell_ms = (
            min(self._cell_ms * 2, MAX_SAMPLE_CELL_MS) if self._cell_ms else SAMPLE_FIRST_CELL_MS
        )
        previous = self._kept
        self._kept, self._last, self._bytes = [], {}, 0
        for kept in previous:
            if self._is_new(kept.packet.device_id, kept.offset_us):
                self._keep(kept)
