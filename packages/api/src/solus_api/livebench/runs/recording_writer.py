"""SOLUSDEV-330 P4: the segment writer (P4 spec 1.4, rules W1 to W5). Every packet a recorded run
takes goes, at full rate, into MCAP segments (`<run_id>-<index:05d>.mcap`, 0600, zstd, one json
channel a device) in a private spool directory, written by one daemon thread a run so the event
loop never waits on a disk. Pure: no database, no asyncio. The caller counts a refused `put` as a
drop; the writer reports what it took and could not write through `on_dropped`.
"""

from __future__ import annotations

import contextlib
import logging
import os
import queue
import re
import stat
import tempfile
import threading
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Final, NamedTuple
from uuid import UUID

from mcap.writer import CompressionType, Writer

from solus_api.graph.codec import encode_json
from solus_api.graph.packet import MAX_SAFE_INT, TelemetryPacket
from solus_api.livebench.runs.recording_budget import RecordingBudget
from solus_api.livebench.runs.recording_types import (
    MAX_RECORDING_DEVICES,
    MAX_SEGMENTS,
    SEGMENT_CHUNK_BYTES,
    SEGMENT_MAX_BYTES,
    SEGMENT_MAX_SECONDS,
    SEGMENT_MAX_UNCOMPRESSED_BYTES,
    SESSION_RECORDING_CAP,
    WRITER_QUEUE_MAX,
    StopReason,
)
from solus_api.livebench.runs.run_overview import OVERVIEW_AHEAD_SLACK

logger = logging.getLogger(__name__)

_RW_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_RW_ONE_US: Final = timedelta(microseconds=1)
_RW_NS_PER_US: Final = 1_000
#: The latest time written: the wire carries at most `MAX_SAFE_INT` µs, and MCAP times are uint64.
_RW_MAX_NS: Final = MAX_SAFE_INT * _RW_NS_PER_US
#: How long the thread waits on an idle queue before it checks the open segment's age.
_RW_IDLE_SECONDS = 1.0
_RW_FILE_FLAGS: Final = os.O_WRONLY | os.O_CREAT | os.O_EXCL
_RW_FILE_MODE: Final = 0o600
_RW_DIR_MODE: Final = 0o700
#: a telemetry segment's name, or a video one's (`<run>-v<stream8>-<index>`, P5 spec 1.6 V1)
_RW_SPOOL_NAME: Final = re.compile(
    r"^(?P<run>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"-(?:v[0-9a-f]{8}-)?[0-9]{5}\.mcap$"
)
_RW_SCHEMA: Final = "solus.TelemetryPacket"
_RW_STOP: Final = object()
#: The spool's name under the bench data root, and its per-user name under the system temp one.
_RW_DATA_ROOT_SPOOL: Final = "recording-spool"
_RW_TEMP_SPOOL: Final = "solus-bench-spool-{uid}"
#: Group and other bits: a private spool has none.
_RW_SHARED_BITS: Final = 0o077
_RW_READ_FLAGS: Final = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
#: an MCAP message record past its data (opcode, length, channel, sequence, two times): a chunk
#: holds this much more than the data a message carries
_RW_MESSAGE_HEAD: Final = 31
#: at least a channel record past its topic, and the schema record: a segment's chunks hold them
_RW_CHANNEL_HEAD: Final = 64
_RW_SCHEMA_BYTES: Final = 128


class SpoolRefusedError(OSError):
    """The spool directory, or a closed segment in it, is not private to the API's user."""


def default_spool_dir(spool_dir: Path | None, data_root: str | Path | None) -> Path:
    """The setting when set; else `<data_root>/recording-spool`; else a per-user directory under
    the system temp directory (never a name every user shares; a restart's sweep finds it)."""
    if spool_dir is not None:
        return spool_dir
    if data_root:
        return Path(data_root) / _RW_DATA_ROOT_SPOOL
    return Path(tempfile.gettempdir()) / _RW_TEMP_SPOOL.format(uid=os.getuid())


def claim_spool(spool_dir: Path, *, create: bool = True) -> None:
    """Make the spool 0700 when missing (`create`), then require it private: a directory, not a
    symlink, owned by this user. Wider bits of ours are narrowed; anything else is refused."""
    if create:
        spool_dir.mkdir(mode=_RW_DIR_MODE, parents=True, exist_ok=True)
    info = os.lstat(spool_dir)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise SpoolRefusedError("the recording spool is not a private directory")
    if stat.S_IMODE(info.st_mode) & _RW_SHARED_BITS:
        os.chmod(spool_dir, _RW_DIR_MODE)


def read_segment(path: Path) -> bytes:
    """A closed segment's bytes, read without following a link and only from a regular file this
    user owns; anything else raises (the caller drops the segment, never uploads it)."""
    fd = os.open(path, _RW_READ_FLAGS)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise SpoolRefusedError("a closed segment is not a private regular file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            return stream.read()
    finally:
        os.close(fd)


@dataclass(frozen=True)
class SegmentClosed:
    """One finished segment file, handed to `on_closed` from the writer thread."""

    path: Path
    index: int
    from_at: datetime
    to_at: datetime
    message_count: int
    bytes: int


@dataclass(frozen=True)
class WriterTotals:
    """What the writer took and did. `queued == written + dropped` once it has closed."""

    queued: int
    written: int
    dropped: int
    closed_bytes: int
    stopped_at: datetime | None
    stop_reason: StopReason | None


class _RwItem(NamedTuple):
    packet: TelemetryPacket
    log_time: int
    producer_at: datetime | None


@dataclass
class _RwSegment:
    """The open segment: owned by the writer thread alone."""

    path: Path
    index: int
    stream: IO[bytes]
    writer: Writer
    opened: float
    from_at: datetime
    to_at: datetime
    schema_id: int = 0
    count: int = 0
    #: the records handed the MCAP writer, in bytes before compression (an upper bound)
    uncompressed: int = _RW_SCHEMA_BYTES
    channels: dict[str, int] = field(default_factory=dict)


def _rw_ns(moment: datetime) -> int:
    return (moment - _RW_EPOCH) // _RW_ONE_US * _RW_NS_PER_US


def _rw_log_ns(packet: TelemetryPacket) -> int | None:
    """The packet's placed time in ns, or None when it cannot be packed (W2): before 1970, past
    the wire's safe range, or not an aware datetime (a constructed packet may carry anything)."""
    try:
        log_time = _rw_ns(packet.timestamp)
    except (TypeError, AttributeError, OverflowError):
        return None
    return log_time if 0 <= log_time <= _RW_MAX_NS else None


def _rw_publish_ns(producer_at: datetime | None, log_time: int) -> int:
    """`producer_at` in ns when given, aware and within `0 ..= _RW_MAX_NS`, else `log_time` (the
    rule of the telemetry MCAP export, re-stated: the API does not import that package)."""
    if producer_at is None or producer_at.utcoffset() is None:
        return log_time
    published = _rw_ns(producer_at)
    return published if 0 <= published <= _RW_MAX_NS else log_time


def _rw_unlink(path: Path) -> int:
    try:
        path.unlink()
    except OSError as exc:
        logger.warning("bench recording spool file not deleted: error=%s", type(exc).__name__)
        return 0
    return 1


class SegmentWriter:
    """Writes one run's packets into MCAP segments on its own daemon thread (P4 spec 1.4)."""

    def __init__(
        self,
        spool_dir: Path,
        run_id: UUID,
        *,
        on_closed: Callable[[SegmentClosed], None],
        on_dropped: Callable[[datetime, int], None],
        stop_bytes: int = SESSION_RECORDING_CAP,
        max_bytes: int = SEGMENT_MAX_BYTES,
        max_seconds: float = SEGMENT_MAX_SECONDS,
        max_uncompressed: int = SEGMENT_MAX_UNCOMPRESSED_BYTES,
        queue_max: int = WRITER_QUEUE_MAX,
        monotonic: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] | None = None,
        budget: RecordingBudget | None = None,
    ) -> None:
        claim_spool(spool_dir)
        #: the arrival clock a segment's span is bounded by (O5's: the overview's span)
        self._now = now or (lambda: datetime.now(UTC))
        self._spool_dir = spool_dir
        self._run_id = run_id
        self._on_closed = on_closed
        self._on_dropped = on_dropped
        self._stop_bytes = stop_bytes
        #: the run's shared session cap (P5 spec 1.6): with one, `stop_bytes` is not read
        self._budget = budget
        self._max_bytes = max_bytes
        self._max_seconds = max_seconds
        #: a segment is also cut at this many bytes before compression (C4: a bounded read)
        self._max_uncompressed = max_uncompressed
        self._queue_max = queue_max
        self._monotonic = monotonic
        # one slot over `queue_max`: `put` refuses at `queue_max`, so `close`'s stop always fits
        self._queue: queue.Queue[object] = queue.Queue(maxsize=queue_max + 1)
        self._lock = threading.Lock()
        #: held by `put` across its refusing check and enqueue, and by `close` to start refusing
        self._putting = threading.Lock()
        self._totals = WriterTotals(0, 0, 0, 0, None, None)
        self._refusing = threading.Event()
        self._open: _RwSegment | None = None
        self._next_index = 0
        self._thread = threading.Thread(
            target=self._rw_loop, name=f"bench-recorder-{str(run_id)[:8]}", daemon=True
        )
        self._thread.start()

    @property
    def totals(self) -> WriterTotals:
        with self._lock:
            return self._totals

    def put(self, packet: TelemetryPacket, producer_at: datetime | None) -> bool:
        """Queue one packet; False when it is refused (never raises, never blocks). The check
        and the enqueue hold `_putting`, so no put lands behind `close`'s stop."""
        log_time = _rw_log_ns(packet)
        with self._putting:
            if self._refusing.is_set():
                return False
            if log_time is None or self._queue.qsize() >= self._queue_max:
                return False
            self._rw_bump(queued=1)
            try:
                self._queue.put_nowait(_RwItem(packet, log_time, producer_at))
            except queue.Full:
                self._rw_bump(queued=-1)
                return False
        return True

    def close(self, timeout: float = 30.0) -> WriterTotals:
        """Refuse further puts, write what is queued, close the open segment, join the thread."""
        with self._putting:  # a put in flight finishes its enqueue first
            self._refusing.set()
        if self._thread.is_alive():
            deadline = time.monotonic() + timeout
            try:
                self._queue.put(_RW_STOP, timeout=timeout)
            except queue.Full:
                logger.warning("bench recording writer queue stuck: run=%s", self._run_id)
            self._thread.join(max(0.0, deadline - time.monotonic()))
        if self._thread.is_alive():
            logger.warning("bench recording writer did not finish: run=%s", self._run_id)
        return self.totals

    def _rw_loop(self) -> None:
        while True:
            try:
                item = self._queue.get(timeout=_RW_IDLE_SECONDS)
            except queue.Empty:
                self._rw_guarded(self._rw_idle)
                continue
            if not isinstance(item, _RwItem):
                break
            self._rw_take(item)
        self._rw_guarded(self._rw_seal_open)

    def _rw_take(self, item: _RwItem) -> None:
        at = item.packet.timestamp
        if self.totals.stop_reason is not None:
            self._rw_drop(at)
            return
        # the time within the run's span (O5): a far-future stamp is written, but moves a
        # segment's `from_at`/`to_at` and the recording's `stopped_at` no later than the newest
        # arrival plus the slack
        bounded = min(at, self._now() + OVERVIEW_AHEAD_SLACK)
        try:
            written = self._rw_write(item, bounded)
        except Exception as exc:  # W5: any failure stops the recording, never the thread
            self._rw_drop(at)
            self._rw_fail(exc, bounded)
            return
        if written:
            self._rw_guarded(lambda: self._rw_check_cap(bounded), bounded)

    def _rw_write(self, item: _RwItem, at: datetime) -> bool:
        segment = self._rw_segment_for(at)
        channel = None if segment is None else self._rw_channel(segment, item.packet.device_id)
        if segment is None or channel is None:
            self._rw_drop(at)
            return False
        data = encode_json(item.packet).encode()
        segment.writer.add_message(
            channel_id=channel,
            log_time=item.log_time,
            publish_time=_rw_publish_ns(item.producer_at, item.log_time),
            data=data,
        )
        segment.count += 1
        segment.uncompressed += _RW_MESSAGE_HEAD + len(data)
        # the span is the earliest and the latest message: placed times may come out of order
        segment.from_at, segment.to_at = min(segment.from_at, at), max(segment.to_at, at)
        self._rw_bump(written=1)
        return True

    def _rw_segment_for(self, at: datetime) -> _RwSegment | None:
        segment = self._open
        if segment is not None and self._rw_due(segment):
            self._rw_seal_open()
            segment = None
        return segment if segment is not None else self._rw_start_segment(at)

    def _rw_due(self, segment: _RwSegment) -> bool:
        full = segment.stream.tell() >= self._max_bytes
        full = full or segment.uncompressed >= self._max_uncompressed
        return segment.count > 0 and (full or self._rw_aged(segment))

    def _rw_aged(self, segment: _RwSegment) -> bool:
        return self._monotonic() - segment.opened >= self._max_seconds

    def _rw_start_segment(self, at: datetime) -> _RwSegment | None:
        index = self._next_index
        if index >= MAX_SEGMENTS:
            self._rw_halt("segment_limit", at)
            return None
        path = self._spool_dir / f"{self._run_id}-{index:05d}.mcap"
        stream = os.fdopen(os.open(path, _RW_FILE_FLAGS, _RW_FILE_MODE), "wb")
        self._next_index = index + 1
        writer = Writer(stream, chunk_size=SEGMENT_CHUNK_BYTES, compression=CompressionType.ZSTD)
        segment = _RwSegment(path, index, stream, writer, self._monotonic(), at, at)
        self._open = segment
        writer.start()
        segment.schema_id = writer.register_schema(
            name=_RW_SCHEMA, encoding="jsonschema", data=b"{}"
        )
        return segment

    def _rw_channel(self, segment: _RwSegment, device_id: str) -> int | None:
        channel = segment.channels.get(device_id)
        if channel is not None or len(segment.channels) >= MAX_RECORDING_DEVICES:
            return channel
        registered: int = segment.writer.register_channel(
            topic=device_id, message_encoding="json", schema_id=segment.schema_id
        )
        segment.channels[device_id] = registered
        segment.uncompressed += _RW_CHANNEL_HEAD + len(device_id.encode())
        return registered

    def _rw_check_cap(self, at: datetime) -> None:
        segment = self._open
        size = 0 if segment is None else segment.stream.tell()
        budget = self._budget
        held = self.totals.closed_bytes + size
        reached = budget.reached(size) if budget is not None else held >= self._stop_bytes
        if segment is not None and reached:
            self._rw_halt("session_cap", at)
            self._rw_seal_open()

    def _rw_idle(self) -> None:
        segment = self._open
        if segment is not None and self._rw_aged(segment):
            self._rw_seal_open()

    def _rw_seal_open(self) -> None:
        """Footer the open segment and hand it on; one not footered is deleted and dropped (W5).
        Its size is the stream's, not the path's: a file deleted under the writer is still
        handed on, and its read-back failing counts its messages with a gap."""
        segment = self._open
        if segment is None:
            return
        self._open = None
        try:
            segment.writer.finish()
            size = segment.stream.tell()
            segment.stream.close()
        except Exception:
            self._rw_lose(segment)
            raise
        self._rw_hand_on(segment, size)

    def _rw_hand_on(self, segment: _RwSegment, size: int) -> None:
        if segment.count == 0:
            _rw_unlink(segment.path)
            return
        self._rw_bump(closed_bytes=size)
        if self._budget is not None:
            self._budget.add(size)
        closed = SegmentClosed(
            segment.path, segment.index, segment.from_at, segment.to_at, segment.count, size
        )
        self._rw_callback(lambda: self._on_closed(closed))

    def _rw_lose(self, segment: _RwSegment) -> None:
        with contextlib.suppress(OSError):
            segment.stream.close()
        _rw_unlink(segment.path)
        if segment.count:
            self._rw_bump(written=-segment.count, dropped=segment.count)
            self._rw_callback(lambda: self._on_dropped(segment.from_at, segment.count))

    def _rw_drop(self, at: datetime) -> None:
        self._rw_bump(dropped=1)
        self._rw_callback(lambda: self._on_dropped(at, 1))

    def _rw_guarded(self, step: Callable[[], None], at: datetime | None = None) -> None:
        try:
            step()
        except Exception as exc:  # W5: any failure stops the recording, never the thread
            self._rw_fail(exc, at)

    def _rw_fail(self, exc: Exception, at: datetime | None) -> None:
        logger.error(
            "bench recording writer failed: run=%s error=%s", self._run_id, type(exc).__name__
        )
        self._rw_halt("writer_failed", at or datetime.now(UTC))
        with contextlib.suppress(Exception):
            self._rw_seal_open()

    def _rw_callback(self, call: Callable[[], None]) -> None:
        try:
            call()
        except Exception as exc:  # the caller's hook failing never stops the recording
            logger.error(
                "bench recording callback failed: run=%s error=%s", self._run_id, type(exc).__name__
            )

    def _rw_halt(self, reason: StopReason, at: datetime) -> None:
        with self._lock:
            if self._totals.stop_reason is not None:
                return
            self._totals = replace(self._totals, stop_reason=reason, stopped_at=at)
        self._refusing.set()

    def _rw_bump(
        self, *, queued: int = 0, written: int = 0, dropped: int = 0, closed_bytes: int = 0
    ) -> None:
        with self._lock:
            now = self._totals
            self._totals = replace(
                now,
                queued=now.queued + queued,
                written=now.written + written,
                dropped=now.dropped + dropped,
                closed_bytes=now.closed_bytes + closed_bytes,
            )


def _rw_young(path: Path, cutoff: float) -> bool:
    """Whether the file was written at or after `cutoff` (or cannot be read): never swept."""
    try:
        return path.stat().st_mtime >= cutoff
    except OSError:
        return True


def sweep_spool(spool_dir: Path, keep: Collection[UUID]) -> int:
    """Delete the spool's segment files of every run not in `keep` (a crash's leftovers);
    returns how many were deleted. Files not named like a segment are never touched, nor one
    written within `SEGMENT_MAX_SECONDS` (another process may be writing it), and a spool that
    is missing or not private is never swept."""
    try:
        claim_spool(spool_dir, create=False)
    except FileNotFoundError:
        return 0
    except OSError as exc:
        logger.error("bench recording spool refused: error=%s", type(exc).__name__)
        return 0
    kept = {str(run_id) for run_id in keep}
    cutoff = time.time() - SEGMENT_MAX_SECONDS
    deleted = 0
    for path in spool_dir.iterdir():
        match = _RW_SPOOL_NAME.match(path.name)
        if match is None or match["run"] in kept or not path.is_file():
            continue
        if not _rw_young(path, cutoff):
            deleted += _rw_unlink(path)
    logger.info("bench recording spool swept: deleted=%d", deleted)
    return deleted
