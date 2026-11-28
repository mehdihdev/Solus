"""SOLUSDEV-330 P5-13: the recorder's video half (P5 spec 1.7, R1 and R3).

`_RvrVideo` is a run's video (`RunRecorder.video`): one `VideoStreamSink` a stream over one
`VideoSegmentWriter` (its own thread), the run's counter of video segments, the rows filed and the
units no row holds. A refused put is one dropped unit with a gap (R3). Closed segments come back
to the loop (`call_soon_threadsafe`, P4's C2) and upload one at a time a stream, in index order;
`run_video_filing._rvr_file` files one as P4 files a telemetry segment (R1), as
`bench.run_sensor`. This module imports the recorder's pieces at its top; `run_recorder.py`
imports it inside functions.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.livebench.media_units import AccessUnit
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs.models import SensorReference
from solus_api.livebench.runs.run_overview import OVERVIEW_AHEAD_SLACK
from solus_api.livebench.runs.run_recorder import UploadVideo, _rrec_extended, _rrec_unlink
from solus_api.livebench.runs.run_video_filing import _RVR_LATEST, _rvr_fits, _rvr_logged
from solus_api.livebench.runs.video_device_totals import VideoDeviceLedger
from solus_api.livebench.runs.video_segment_writer import (
    VideoSegmentClosed,
    VideoSegmentWriter,
    VideoTotals,
)
from solus_api.livebench.session_stream_types import SessionStreamOut

if TYPE_CHECKING:
    from solus_api.livebench.runs.run_recorder import RunRecorder

logger = logging.getLogger(__name__)

_RVR_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_RVR_CLOSE_SECONDS: Final = 30.0  # how long a sink's close gives its writer thread
SEGMENT_MAX_BYTES = rt.SEGMENT_MAX_BYTES  # a module name, so a test can cut small segments


def _rvr_at(capture_us: int) -> datetime:
    """A unit's capture time, bounded as a segment's times are (1.6 V1, P4's O5 clamp)."""
    at = _RVR_EPOCH + timedelta(microseconds=max(0, min(capture_us, MAX_SAFE_INT)))
    return min(at, datetime.now(UTC) + OVERVIEW_AHEAD_SLACK)


class _RvrVideo:
    """One run's video (1.7), on the loop; `next_index` is the writer threads'."""

    def __init__(self, recorder: RunRecorder, upload: UploadVideo | None) -> None:
        self.recorder, self._upload = recorder, upload
        self.closing = False  # set first thing in `seal`: no stream opens after it
        self.sinks: dict[uuid.UUID, VideoStreamSink] = {}
        self._refused: frozenset[uuid.UUID] = frozenset()
        self.spool_refused = False  # a writer refused the spool: no stream of the run opens
        self._index, self._lock = 0, threading.Lock()
        self.sensors: tuple[SensorReference, ...] = ()
        self._listed: frozenset[int] = frozenset()
        self.bytes = self.dropped = 0
        self.gaps: tuple[rt.SegmentGap, ...] = ()
        self.ledger = VideoDeviceLedger()  # each camera's share of the three above (P5b)
        self.uploads: list[asyncio.Task[None]] = []  # apart from the telemetry's chain

    def open(self, stream: SessionStreamOut) -> VideoStreamSink | None:
        held = self.sinks.get(stream.stream_id)
        if held is not None and not self.closing:
            return held
        if self.spool_refused:  # the run's: never tried again, logged once (`_rvr_open`)
            return None
        refusal = self._rvr_refusal(stream)
        if refusal is not None:
            self._rvr_refused(stream.stream_id, refusal)
            return None
        sink = _rvr_open(self, stream)
        if sink is not None:
            self.sinks = {**self.sinks, stream.stream_id: sink}
            self._rvr_kept(self.ledger.met(stream.device_id))
        return sink

    def _rvr_refusal(self, stream: SessionStreamOut) -> str | None:
        recorder = self.recorder
        refusals = (
            (self.closing, "closing"),
            (recorder.mode != "full" or self._upload is None, "not_recorded"),
            (recorder.budget.reached(), "session_cap"),
            (self._index >= rt.MAX_VIDEO_SEGMENTS, "segment_limit"),
        )
        held = next((why for refused, why in refusals if refused), None)
        return held if held is not None or _rvr_fits(stream) else "row_too_large"

    def _rvr_refused(self, stream_id: uuid.UUID, why: str) -> None:
        if stream_id not in self._refused:
            self._refused = self._refused | {stream_id}
            run_id = self.recorder.run_id
            logger.warning("run video refused: run=%s stream=%s why=%s", run_id, stream_id, why)

    def next_index(self) -> int | None:
        """The run's next video segment index; None at `MAX_VIDEO_SEGMENTS`."""
        with self._lock:
            index = self._index
            if index >= rt.MAX_VIDEO_SEGMENTS:
                return None
            self._index = index + 1
            return index

    async def upload(self, closed: VideoSegmentClosed) -> SensorReference | None:
        return None if self._upload is None else await self._upload(closed)

    def note_drop(self, at: datetime, count: int, device_id: str) -> None:
        """`count` units of `device_id` the run took at `at` that no video segment will hold."""
        self.note_gap(at, at, count, device_id)

    def note_gap(self, from_at: datetime, to_at: datetime, count: int, device_id: str) -> None:
        """R3, for the run and for `device_id`'s share."""
        self.dropped += count
        lo, hi = min(from_at, to_at), max(from_at, to_at)
        self.gaps = _rrec_extended(self.gaps, lo, hi, count, absorb=False)
        self._rvr_kept(self.ledger.with_gap(device_id, lo, hi, count))

    def listed(self, index: int) -> bool:
        return index in self._listed

    def list_row(self, row: SensorReference, index: int, size: int) -> None:
        """A filed segment's row joins the run's sensors, its bytes `sensor_bytes` and its
        device's share."""
        self.sensors, self._listed = (*self.sensors, row), self._listed | {index}
        self.bytes += size
        self._rvr_kept(self.ledger.with_bytes(row.device_id, size))

    def _rvr_kept(self, ledger: VideoDeviceLedger) -> None:
        """The share as counted; its drop at a 33rd camera is logged once (the video goes on)."""
        if ledger.overflowed and not self.ledger.overflowed:
            devices = len(self.ledger.shares) + 1
            logger.warning(
                "run video share dropped: run=%s devices=%s", self.recorder.run_id, devices
            )
        self.ledger = ledger

    def device_totals(self, extra: tuple[str, int] | None) -> list[rt.SensorDeviceTotals] | None:
        """The share as the record states it, with a filing's `extra` (device, bytes) not yet
        listed; each camera's stop the earliest of its writers'."""
        ledger = self.ledger if extra is None else self.ledger.with_bytes(*extra)
        stops = [
            (s.stream.device_id, s.totals.stopped_at, s.totals.stop_reason)
            for s in self.sinks.values()
        ]
        return ledger.entries(stops)

    def first_stop(self) -> tuple[datetime | None, rt.StopReason | None]:
        """The earliest stop of the run's video writers, or none."""
        totals = [sink.totals for sink in self.sinks.values()]
        stops = [(t.stopped_at, t.stop_reason) for t in totals if t.stopped_at is not None]
        return min(stops, key=lambda stop: stop[0] or _RVR_LATEST, default=(None, None))

    async def seal(self) -> None:
        """No stream opens from here on (set before any await); every writer closes."""
        self.closing = True
        await asyncio.gather(*(sink.seal() for sink in tuple(self.sinks.values())))


class VideoStreamSink:
    """The recorder's `VideoSink` for one stream: its writer, and its chain of uploads."""

    def __init__(
        self, recorder: RunRecorder, stream: SessionStreamOut, writer: VideoSegmentWriter
    ) -> None:
        self.recorder, self.stream, self._writer = recorder, stream, writer
        self._sealing: asyncio.Future[VideoTotals] | None = None
        self._closed = False
        self._last: asyncio.Task[None] | None = None
        self._tasks: tuple[asyncio.Task[None], ...] = ()

    @property
    def totals(self) -> VideoTotals:
        return self._writer.totals

    def put(self, unit: AccessUnit) -> bool:
        """A refused unit is one dropped unit (R3); once sealing (the run is being filed) it is
        refused and counted nowhere. Never raises or blocks."""
        if self._sealing is not None:
            return False
        try:
            taken = self._writer.put(unit)
        except Exception as exc:  # the sink never raises into the socket
            self._rvr_log("put failed", exc)
            taken = False
        if not taken:
            self.recorder.video.note_drop(_rvr_at(unit.capture_us), 1, self.stream.device_id)
        return taken

    def gap(self, from_us: int, to_us: int, count: int) -> None:
        """The app's own drop: the writer orders and bounds its times (R3)."""
        try:
            if self._sealing is None:
                self._writer.gap(from_us, to_us, count)
        except Exception as exc:
            self._rvr_log("gap failed", exc)

    async def seal(self) -> None:
        """The writer's close in a thread (it joins one: never on the loop), once; every
        caller waits for that close, shielded."""
        if self._sealing is None:
            close = asyncio.to_thread(self._writer.close, _RVR_CLOSE_SECONDS)
            self._sealing = asyncio.ensure_future(close)
        await asyncio.shield(self._sealing)

    async def close(self) -> None:
        """Seal, then wait for the uploads it scheduled; a second call returns at once. The wait
        is shielded: a cancelled waiter (a media socket's end) stops waiting and never cancels an
        upload; the recorder owns them (`finish` waits for them, `abort` and a shutdown cancel)."""
        if not self._closed:
            self._closed = True
            await self.seal()
            await asyncio.shield(asyncio.gather(*self._tasks, return_exceptions=True))

    def schedule(self, closed: VideoSegmentClosed) -> None:
        """On the loop: upload `closed` once this stream's upload before it is done."""
        video = self.recorder.video
        task = asyncio.get_running_loop().create_task(_rvr_upload_after(video, self._last, closed))
        self._last, self._tasks = task, (*self._tasks, task)
        video.uploads = [*video.uploads, task]

    def _rvr_log(self, what: str, exc: Exception) -> None:
        run_id, stream_id, error = self.recorder.run_id, self.stream.stream_id, type(exc).__name__
        logger.error("run video %s: run=%s stream=%s error=%s", what, run_id, stream_id, error)


def _rvr_open(video: _RvrVideo, stream: SessionStreamOut) -> VideoStreamSink | None:
    """One sink over a new writer. A spool the writer refuses gives None and is remembered for
    the run (`spool_refused`), logged here once at error with the run and stream ids, the reason
    and the error's type; the telemetry is untouched."""
    recorder, loop = video.recorder, video.recorder._loop

    def closed_from_thread(closed: VideoSegmentClosed) -> None:
        loop.call_soon_threadsafe(_rvr_route, video, closed)

    def dropped_from_thread(at: datetime, count: int) -> None:
        loop.call_soon_threadsafe(video.note_drop, at, count, stream.device_id)

    try:
        writer = VideoSegmentWriter(
            recorder._spool_dir, recorder.run_id, stream, on_closed=closed_from_thread,
            on_dropped=dropped_from_thread, budget=recorder.budget, next_index=video.next_index,
            max_bytes=SEGMENT_MAX_BYTES,
        )  # fmt: skip
    except OSError as exc:
        video.spool_refused = True
        message = "run video refused: run=%s stream=%s why=spool_refused error=%s"
        logger.error(message, recorder.run_id, stream.stream_id, type(exc).__name__)
        return None
    return VideoStreamSink(recorder, stream, writer)


def _rvr_route(video: _RvrVideo, closed: VideoSegmentClosed) -> None:
    """A closed segment back on the loop, to its stream's chain (one with no sink, never so,
    is dropped: its units counted with a gap, its file deleted)."""
    sink = video.sinks.get(closed.stream_id)
    if sink is not None:
        sink.schedule(closed)
        return
    _rvr_unfiled(video, closed)
    _rrec_unlink(closed.path)


def _rvr_unfiled(video: _RvrVideo, closed: VideoSegmentClosed) -> None:
    """A closed segment no row holds: its units dropped, with a gap, on its device (R3)."""
    video.note_gap(closed.from_at, closed.to_at, closed.frame_count, closed.device_id)


async def _rvr_upload_after(
    video: _RvrVideo, before: asyncio.Task[None] | None, closed: VideoSegmentClosed
) -> None:
    """Upload `closed` after the stream's upload before it. One that fails or files nothing
    counts its units with a gap; one cancelled too, unless its commit listed it (P4's rule).
    The spool file is deleted whatever happened."""
    try:
        if before is not None:
            await asyncio.gather(before, return_exceptions=True)
        row = await video.upload(closed)
    except asyncio.CancelledError:
        _rvr_logged(logging.ERROR, "upload cancelled", video.recorder, closed)
        if not video.listed(closed.index):
            _rvr_unfiled(video, closed)
        _rrec_unlink(closed.path)
        raise
    except Exception as exc:
        _rvr_logged(logging.ERROR, "upload failed", video.recorder, closed, exc)
        row = None
    if row is None:
        _rvr_unfiled(video, closed)
    elif not video.listed(closed.index):  # `_rvr_file` lists its own at its commit
        video.list_row(row, closed.index, closed.bytes)
    await asyncio.to_thread(_rrec_unlink, closed.path)
