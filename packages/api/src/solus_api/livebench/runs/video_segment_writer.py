"""SOLUSDEV-330 P5: the video segment writer (P5 spec 1.6, V1 to V5): one stream's access units in
MCAP segments (`<run_id>-v<stream8>-<index:05d>.mcap`, 0600, uncompressed, one video channel), on
one daemon thread a stream. Pure. A segment starts at a key unit and is cut only before one. The
caller counts a refused `put`; units taken and not written reach `on_dropped` once a run of them
(from the thread); an app's own `gap` reaches it from the caller's thread."""

from __future__ import annotations

import contextlib
import logging
import os
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Final, NamedTuple
from uuid import UUID

from mcap.writer import CompressionType, Writer

from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.livebench.media_units import MEDIA_FLAG_KEY, AccessUnit
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs.recording_budget import RecordingBudget
from solus_api.livebench.runs.recording_writer import claim_spool
from solus_api.livebench.runs.run_overview import OVERVIEW_AHEAD_SLACK
from solus_api.livebench.runs.video_frames import VIDEO_MESSAGE_ENCODING
from solus_api.livebench.session_stream_types import SessionStreamOut

logger = logging.getLogger(__name__)

_VW_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_VW_NS_PER_US: Final = 1_000
#: How long the thread waits on an idle queue before it checks the open segment's age.
_VW_IDLE_SECONDS = 1.0
_VW_FILE_FLAGS: Final = os.O_WRONLY | os.O_CREAT | os.O_EXCL
_VW_FILE_MODE: Final = 0o600
#: What one queued unit costs beside its payload, so a flood of tiny units is bounded too.
_VW_ITEM_COST: Final = 256
_VW_STOP: Final = object()
#: V3's hard cut: an open segment this large is sealed before any unit, key or not (entry 14).
#: It is checked before each unit, so a filed segment holds less than 24 MiB, plus the chunk not
#: yet flushed (at most `SEGMENT_CHUNK_BYTES`, 1 MiB) and its message index (under 1 MiB), plus
#: that unit (at most `MEDIA_UNIT_MAX_BYTES`, 1 MiB, with its record), plus the summary and footer
#: (under 1 MiB): under 28 MiB, within `SEGMENT_READ_MAX_BYTES` (32 MiB). The age's hard cut is
#: twice `max_seconds`.
VIDEO_HARD_CUT_BYTES: Final = rt.SEGMENT_MAX_BYTES + rt.SEGMENT_MAX_BYTES // 2


@dataclass(frozen=True)
class VideoSegmentClosed:
    """One finished video segment file, handed to `on_closed` from the writer thread."""

    path: Path
    index: int
    stream_id: UUID
    device_id: str
    from_at: datetime
    to_at: datetime
    frame_count: int
    bytes: int
    codec: str
    width: int | None
    height: int | None


@dataclass(frozen=True)
class VideoTotals:
    """What the writer took and did. `taken == written + dropped` once it has closed."""

    taken: int
    written: int
    dropped: int
    closed_bytes: int
    stopped_at: datetime | None
    stop_reason: rt.StopReason | None


class _VwItem(NamedTuple):
    unit: AccessUnit
    cost: int
    resync: bool  # a put before it was refused: the writer drops to the next key unit (V2)


@dataclass
class _VwSegment:
    """The open segment: owned by the writer thread alone."""

    path: Path
    index: int
    stream: IO[bytes]
    writer: Writer
    opened: float
    from_at: datetime
    to_at: datetime
    channel: int = 0
    count: int = 0


def _vw_time(capture_us: int) -> datetime:
    return _VW_EPOCH + timedelta(microseconds=max(0, min(capture_us, MAX_SAFE_INT)))


def _vw_metadata(stream: SessionStreamOut) -> dict[str, str]:
    """The channel's metadata: the codec and the size the stream states ("" when none)."""
    sides = {"width": stream.width, "height": stream.height}
    return {"codec": stream.codec} | {k: "" if v is None else str(v) for k, v in sides.items()}


class VideoSegmentWriter:
    """Writes one stream's access units into MCAP segments on its own daemon thread."""

    def __init__(
        self,
        spool_dir: Path,
        run_id: UUID,
        stream: SessionStreamOut,
        *,
        on_closed: Callable[[VideoSegmentClosed], None],
        on_dropped: Callable[[datetime, int], None],
        budget: RecordingBudget,
        next_index: Callable[[], int | None],
        max_bytes: int = rt.SEGMENT_MAX_BYTES,
        max_seconds: float = rt.SEGMENT_MAX_SECONDS,
        hard_bytes: int = VIDEO_HARD_CUT_BYTES,
        queue_max_bytes: int = rt.VIDEO_QUEUE_MAX_BYTES,
        monotonic: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        claim_spool(spool_dir)  # its SpoolRefusedError raises before any thread starts
        self._now = now or (lambda: datetime.now(UTC))
        self._spool_dir, self._run_id, self._stream = spool_dir, run_id, stream
        self._on_closed, self._on_dropped = on_closed, on_dropped
        self._budget, self._next_index = budget, next_index
        self._max_bytes, self._max_seconds, self._hard_bytes = max_bytes, max_seconds, hard_bytes
        self._queue_max_bytes, self._monotonic = queue_max_bytes, monotonic
        self._queue: queue.Queue[object] = queue.Queue()  # bounded by bytes, in `put`
        #: `_putting` is held by `put` across its refusing check and enqueue, and by `close`
        self._lock, self._putting = threading.Lock(), threading.Lock()
        self._totals = VideoTotals(0, 0, 0, 0, None, None)
        self._queued_bytes, self._resync, self._refusing = 0, False, threading.Event()
        self._need_key, self._failed = True, False  # the thread's side
        self._open: _VwSegment | None = None
        self._group: tuple[datetime, int] | None = None
        name = f"bench-video-{str(run_id)[:8]}-{str(stream.stream_id)[:8]}"
        self._thread = threading.Thread(target=self._vw_loop, name=name, daemon=True)
        self._thread.start()

    @property
    def totals(self) -> VideoTotals:
        with self._lock:
            return self._totals

    def put(self, unit: AccessUnit) -> bool:
        """Queue one unit; False when refused (never raises or blocks; a full queue: V2, V4)."""
        cost = len(unit.payload) + _VW_ITEM_COST
        with self._putting:
            if self._refusing.is_set() or not 0 <= unit.capture_us <= MAX_SAFE_INT:
                return False
            with self._lock:
                taken = self._queued_bytes + cost <= self._queue_max_bytes
                self._queued_bytes += cost if taken else 0
            item, self._resync = _VwItem(unit, cost, self._resync), not taken
            if taken:
                self._vw_bump(taken=1)
                self._queue.put_nowait(item)
        return taken

    def gap(self, from_us: int, to_us: int, count: int) -> None:
        """The app's own drop of `count` units, passed to `on_dropped` at the span's start (its
        ends ordered first), bounded as a segment's times are (V1). Nothing once closed."""
        if not self._thread.is_alive() or count < 1:
            return
        at = self._vw_bounded(_vw_time(min(from_us, to_us)))
        self._vw_safely(lambda: self._on_dropped(at, count))

    def close(self, timeout: float = 30.0) -> VideoTotals:
        """Refuse further puts, write what is queued, close the open segment, join the thread."""
        with self._putting:  # a put in flight finishes its enqueue first
            self._refusing.set()
        if self._thread.is_alive():
            self._queue.put(_VW_STOP)  # unbounded: never waits
            self._thread.join(timeout)
        if self._thread.is_alive():
            self._vw_log(logging.WARNING, "did not finish")
        return self.totals

    def _vw_loop(self) -> None:
        while True:
            try:
                item = self._queue.get(timeout=_VW_IDLE_SECONDS)
            except queue.Empty:
                self._vw_safely(self._vw_idle, fail=True)
                continue
            if not isinstance(item, _VwItem):
                break
            with self._lock:
                self._queued_bytes -= item.cost
            self._vw_take(item.unit, item.resync)
        self._vw_safely(self._vw_seal_open, fail=True)
        self._vw_flush()

    def _vw_bounded(self, at: datetime) -> datetime:  # P4's O5 clamp; `log_time` keeps its own
        return min(at, self._now() + OVERVIEW_AHEAD_SLACK)

    def _vw_take(self, unit: AccessUnit, resync: bool) -> None:
        at = self._vw_bounded(_vw_time(unit.capture_us))
        self._need_key = self._need_key or resync
        if self.totals.stop_reason is not None or (self._need_key and not unit.key):
            self._vw_drop(at)
            return
        self._vw_flush()
        try:
            if self._vw_write(unit, at):  # the cap check never raises: `_vw_safely`
                self._vw_safely(lambda: self._vw_check_cap(at), fail=True, at=at)
        except Exception as exc:  # V5: any failure stops the video, never the thread
            self._vw_drop(at)
            self._vw_fail(exc, at)

    def _vw_write(self, unit: AccessUnit, at: datetime) -> bool:
        segment = self._open
        if segment is not None and segment.count and self._vw_cut(segment, unit.key):
            self._vw_seal_open()
            segment = None
        if segment is None and unit.key:
            segment = self._vw_start(at)
        if segment is None:  # a halt, a hard cut or an idle close before a delta: wait for a key
            self._need_key = True
            self._vw_drop(at)
            return False
        ns, flags = unit.capture_us * _VW_NS_PER_US, MEDIA_FLAG_KEY if unit.key else 0
        segment.writer.add_message(segment.channel, ns, bytes([flags]) + unit.payload, ns)
        segment.count += 1
        segment.from_at, segment.to_at = min(segment.from_at, at), max(segment.to_at, at)
        self._need_key = False
        self._vw_bump(written=1)
        return True

    def _vw_cut(self, segment: _VwSegment, key: bool) -> bool:
        """Whether the open segment closes before this unit: before a key unit at its limits,
        before any unit at the hard ones (`VIDEO_HARD_CUT_BYTES`, twice the age limit)."""
        if key:
            return self._vw_due(segment)
        aged = self._monotonic() - segment.opened >= 2 * self._max_seconds
        return aged or segment.stream.tell() >= self._hard_bytes

    def _vw_due(self, segment: _VwSegment, *, by_size: bool = True) -> bool:
        full = by_size and segment.stream.tell() >= self._max_bytes
        return full or self._monotonic() - segment.opened >= self._max_seconds

    def _vw_start(self, at: datetime) -> _VwSegment | None:
        capped = self._budget.reached()
        index = None if capped else self._next_index()
        if index is None:
            self._vw_halt("session_cap" if capped else "segment_limit", at)
            return None
        stream8 = self._stream.stream_id.hex[:8]
        path = self._spool_dir / f"{self._run_id}-v{stream8}-{index:05d}.mcap"
        out = os.fdopen(os.open(path, _VW_FILE_FLAGS, _VW_FILE_MODE), "wb")
        writer = Writer(out, chunk_size=rt.SEGMENT_CHUNK_BYTES, compression=CompressionType.NONE)
        segment = _VwSegment(path, index, out, writer, self._monotonic(), at, at)
        self._open = segment
        writer.start()
        topic, metadata = self._stream.device_id, _vw_metadata(self._stream)
        segment.channel = writer.register_channel(topic, VIDEO_MESSAGE_ENCODING, 0, metadata)
        return segment

    def _vw_check_cap(self, at: datetime) -> None:
        segment = self._open
        if segment is not None and self._budget.reached(segment.stream.tell()):
            self._vw_halt("session_cap", at)
            self._vw_seal_open()

    def _vw_idle(self) -> None:
        segment = self._open
        if segment is not None and self._vw_due(segment, by_size=False):
            self._vw_seal_open()

    def _vw_seal_open(self) -> None:
        """Footer the open segment and hand it on; one not footered is deleted and dropped."""
        segment, self._open = self._open, None
        if segment is None:
            return
        try:
            segment.writer.finish()
            size = segment.stream.tell()
            segment.stream.close()
        except Exception:
            self._vw_lose(segment)
            raise
        if segment.count == 0:
            self._vw_unlink(segment.path)
            return
        self._budget.add(size)
        self._vw_bump(closed_bytes=size)
        s = self._stream
        closed = VideoSegmentClosed(
            segment.path, segment.index, s.stream_id, s.device_id, segment.from_at, segment.to_at,
            segment.count, size, s.codec, s.width, s.height,
        )  # fmt: skip
        self._vw_safely(lambda: self._on_closed(closed))

    def _vw_lose(self, segment: _VwSegment) -> None:
        with contextlib.suppress(OSError):
            segment.stream.close()
        self._vw_unlink(segment.path)
        if segment.count:
            self._vw_bump(written=-segment.count, dropped=segment.count)
            self._vw_safely(lambda: self._on_dropped(segment.from_at, segment.count))

    def _vw_unlink(self, path: Path) -> None:
        try:
            path.unlink()
        except OSError as exc:
            self._vw_log(logging.WARNING, "spool file not deleted", exc)

    def _vw_drop(self, at: datetime) -> None:  # joins the open run of drops
        self._vw_bump(dropped=1)
        self._group = (at, 1) if self._group is None else (self._group[0], self._group[1] + 1)

    def _vw_flush(self) -> None:  # the open run of drops, passed on in one call
        group, self._group = self._group, None
        if group is not None:
            self._vw_safely(lambda: self._on_dropped(*group))

    def _vw_safely(
        self, step: Callable[[], None], *, fail: bool = False, at: datetime | None = None
    ) -> None:
        """Run `step`: the writer's own raise (`fail`) stops the video (V5), a hook's is logged."""
        try:
            step()
        except Exception as exc:
            if fail:
                self._vw_fail(exc, at)
            else:
                self._vw_log(logging.ERROR, "callback failed", exc)

    def _vw_fail(self, exc: Exception, at: datetime | None) -> None:
        if not self._failed:  # logged once (V5)
            self._failed = True
            self._vw_log(logging.ERROR, "failed", exc)
        self._vw_halt("writer_failed", at or self._now())
        with contextlib.suppress(Exception):
            self._vw_seal_open()

    def _vw_log(self, level: int, what: str, exc: Exception | None = None) -> None:
        """One line with the run and stream ids and the error's type, never a payload."""
        error = "" if exc is None else type(exc).__name__
        message = "bench video writer %s: run=%s stream=%s error=%s"
        logger.log(level, message, what, self._run_id, self._stream.stream_id, error)

    def _vw_halt(self, reason: rt.StopReason, at: datetime) -> None:
        with self._lock:
            if self._totals.stop_reason is not None:
                return
            self._totals = replace(self._totals, stop_reason=reason, stopped_at=at)
        self._refusing.set()

    def _vw_bump(self, **deltas: int) -> None:
        with self._lock:
            now = self._totals
            self._totals = replace(now, **{k: getattr(now, k) + n for k, n in deltas.items()})
