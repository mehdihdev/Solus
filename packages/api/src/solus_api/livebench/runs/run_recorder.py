"""SOLUSDEV-330 P4-13: the recorder of a run (P4 spec 1.7, rules C1 to C4).

A recorded run hands every packet it takes to one `RunRecorder`, which feeds its segment writer
(`recording_writer.SegmentWriter`, its own thread) and keeps what the record says of the
recording (`RunRecording`): the segments uploaded, the messages no segment holds (`dropped`) and
the gaps they leave. `put` never raises and never blocks the event loop: a refused put is a drop.
The writer thread only schedules work on the loop (`call_soon_threadsafe`); uploads run there one
at a time, in index order, as tasks the recorder keeps until `finish`.

`recording_bytes_used` is what the project cap (decision 21) reads: the bytes the project's live
run records say their segments, video ones included (P5), hold. An artifact's `source_tool`
never counts, so no member's upload can move the cap. P5: a run's video is `self.video`
(`run_video_recorder._RvrVideo`), and one `RecordingBudget` is shared by every writer.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from sqlalchemy import Numeric, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.graph.telemetry import IngestedPacket
from solus_api.livebench import media_units as mu
from solus_api.livebench.runs import store, store_saving
from solus_api.livebench.runs.models import RunSummary, SensorReference
from solus_api.livebench.runs.recording_budget import RecordingBudget
from solus_api.livebench.runs.recording_types import (
    MAX_RUN_GAPS,
    SEGMENT_MAX_BYTES,
    SESSION_RECORDING_CAP,
    WRITER_QUEUE_MAX,
    OverviewOnlyReason,
    RecordingMode,
    RecordingSegment,
    RunRecording,
    SegmentGap,
)
from solus_api.livebench.runs.recording_writer import SegmentClosed, SegmentWriter, WriterTotals
from solus_api.models import GraphEntity, Project, User
from solus_api.services.artifacts import RECORDING_TOOL, add_artifact_row, store_artifact_bytes
from solus_api.services.events import emit_event
from solus_api.storage import ArtifactStore

if TYPE_CHECKING:
    from solus_api.livebench.media_units import VideoSink
    from solus_api.livebench.robot_link.link_connection import LinkStreamUnit
    from solus_api.livebench.runs.video_segment_writer import VideoSegmentClosed
    from solus_api.livebench.session_stream_types import SessionStreamOut

logger = logging.getLogger(__name__)

#: The data event of a recording that reached a cap (bench-sessions.md §11): ids and words only.
RECORDING_CAP_REACHED: Final = "bench.recording_cap_reached"
#: The media type a run's segment is filed under.
SEGMENT_MEDIA_TYPE: Final = "application/x-mcap"
#: Drops this close to the last gap's end extend it (C1).
_RREC_GAP_JOIN: Final = timedelta(seconds=1)
#: How long `finish` gives the writer thread to drain and close.
_RREC_CLOSE_SECONDS: Final = 30.0
#: P10-19: how long `finish` waits for each robot link to settle its skip (the robot's answer to
#: `record`, then `record_stop`'s); one not settled by then loses what it skipped (a drop)
_RREC_SETTLE_S: Final = 6.0

#: P10-19: a robot link's settling of its skip before the run's final state
Settle = Callable[[], Awaitable[None]]
#: P10-19: one link's skip: the devices its robot records, and from when (None: from now)
_RrecSkip = tuple[Callable[[str], bool], datetime | None]
Upload = Callable[[SegmentClosed], Awaitable[RecordingSegment | None]]
#: P5 (1.7 R1): the capture's video upload; None records no video
UploadVideo = Callable[["VideoSegmentClosed"], Awaitable[SensorReference | None]]


def _rrec_number(held: Any) -> Any:
    """A JSON number's value; 0 for a missing key or anything else (P5: one never hides another)."""
    return case((func.jsonb_typeof(held) == "number", cast(held.astext, Numeric)), else_=0)


async def recording_bytes_used(db: AsyncSession, project_id: UUID) -> int:
    """The sum of `attrs.recording.bytes` and `attrs.recording.sensor_bytes` (P5: video) over
    the project's live bench run records, read in one statement whatever scope is bound (the cap
    is the project's, not one viewer's)."""
    stated = GraphEntity.attrs["recording"]
    held = _rrec_number(stated["bytes"]) + _rrec_number(stated["sensor_bytes"])
    total = await db.scalar(
        select(func.coalesce(func.sum(held), 0)).where(
            GraphEntity.project_id == project_id,
            GraphEntity.kind == store.RUN_KIND,
            GraphEntity.origin == "system",
            GraphEntity.deleted_at.is_(None),
        )
    )
    return int(total or 0)


async def project_runs_among(
    db: AsyncSession, project_id: UUID, run_ids: Iterable[UUID]
) -> frozenset[UUID]:
    """Which of `run_ids` are `project_id`'s bench run records, a deleted one's included (K34 c:
    the pull files the laptop holds for the project's runs count against its cap)."""
    ids = list(run_ids)
    if not ids:
        return frozenset()
    found = await db.scalars(
        select(GraphEntity.id).where(
            GraphEntity.id.in_(ids),
            GraphEntity.project_id == project_id,
            GraphEntity.kind == store.RUN_KIND,
        )
    )
    return frozenset(found)


def _rrec_robot_folders(spool: Path) -> list[UUID]:
    """The run ids of `<spool>/robot/`'s folders (worker-thread code; none when it is absent)."""
    try:
        with os.scandir(spool / "robot") as entries:
            names = [entry.name for entry in entries if entry.is_dir(follow_symlinks=False)]
    except OSError:
        return []
    ids: list[UUID] = []
    for name in names:
        with contextlib.suppress(ValueError):
            ids.append(UUID(name))
    return ids


class RobotSpoolQuota:
    """1.16's project cap for one robot pull, read again at each check (K34 c): the filed bytes,
    and every byte the laptop holds under `<spool>/robot/` for the project's runs (any member's
    pull, a cancelled or interrupted one's kept parts included; `held_bytes` sums a run set's).
    `filed`, which the pull reads first, refreshes the run set that the threaded `held` sums."""

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], spool: Path, project_id: UUID,
        run_id: UUID, held_bytes: Callable[[Path, Iterable[UUID]], int],
    ) -> None:  # fmt: skip
        self._sessions, self._spool, self._project = sessions, spool, project_id
        self._own, self._runs, self._held = run_id, frozenset({run_id}), held_bytes

    async def filed(self) -> int:
        folders = await asyncio.to_thread(_rrec_robot_folders, self._spool)
        async with self._sessions() as db:
            self._runs = await project_runs_among(db, self._project, folders) | {self._own}
            return await recording_bytes_used(db, self._project)

    def held(self) -> int:
        return self._held(self._spool, self._runs)


def put_link_video(sink: VideoSink, unit: LinkStreamUnit) -> None:
    """One H.264 unit of a robot link into the run's video sink (a bad one is left out)."""
    if unit.kind != "video":
        return
    flags = mu.MEDIA_FLAG_KEY if unit.key else 0
    head = bytes([mu.MEDIA_UNIT_VERSION, flags]) + unit.producer_us.to_bytes(8, "big", signed=True)
    with contextlib.suppress(mu.UnitError, OverflowError):
        sink.put(mu.parse_unit(head + unit.payload))


async def close_link_video(run_id: UUID, undo: Callable[[], None], sink: Any) -> None:
    """One video sink of the run let go and closed; a failure is logged, the hand-over goes on."""
    try:
        undo()
        await sink.close()
    except Exception as exc:
        logger.warning("robot link video not closed: run=%s error=%s", run_id, type(exc).__name__)


def _rrec_claims(skip: _RrecSkip, item: IngestedPacket) -> bool:
    """A robot link's skip claims the packet: its device, and (once the robot's start is known)
    placed at or after it; a packet never placed cannot be compared and is written (fails
    closed). A predicate's fault writes the packet."""
    predicate, from_at = skip
    if from_at is not None and (item.producer_at is None or item.packet.timestamp < from_at):
        return False
    try:
        return bool(predicate(item.packet.device_id))
    except Exception as exc:  # noqa: BLE001 - never a loss: the laptop writes it
        logger.debug("run skip predicate failed: error=%s", type(exc).__name__)
        return False


async def _rrec_settled(run_id: UUID, settle: Settle) -> bool:
    """One link's settle; one that raised is not settled (its skip is lost, never kept)."""
    try:
        await settle()
    except Exception as exc:
        logger.warning("run skip not settled: run=%s error=%s", run_id, type(exc).__name__)
        return False
    return True


def settle_status(info: RunSummary, recording: RunRecording | None, *, final: bool) -> None:
    """The run's loss (`drop_count`: what no segment holds) and, at the final save, its status
    (1.3): `interrupted` stands; else `truncated` when anything was lost; else `completed`. A
    run with no recorder keeps the drops its capture counted."""
    if recording is not None:
        info.drop_count = recording.dropped
    if final and info.status == "completed" and info.drop_count > 0:
        info.status = "truncated"


async def emit_run_event(
    session: AsyncSession,
    *,
    user_id: UUID,
    project_id: UUID,
    event_type: str,
    payload: dict[str, Any],
) -> None:
    """One data event of a run in the caller's transaction, named for the member who started
    it: ids and words only (the stop the manager made itself, a cap reached)."""
    user = await session.get(User, user_id)
    project = await session.get(Project, project_id)
    if user is None or project is None:
        logger.warning("run event not emitted: event=%s (its user or project is gone)", event_type)
        return
    emit_event(
        session,
        user=user,
        event_type=event_type,
        team_id=project.team_id,
        project_id=project_id,
        payload=payload,
    )


def _rrec_joined(gap: SegmentGap, from_at: datetime, to_at: datetime, count: int) -> SegmentGap:
    return SegmentGap(
        from_at=min(gap.from_at, from_at), to_at=max(gap.to_at, to_at), count=gap.count + count
    )


def _rrec_near(gap: SegmentGap, from_at: datetime, to_at: datetime) -> bool:
    return from_at - gap.to_at <= _RREC_GAP_JOIN and gap.from_at - to_at <= _RREC_GAP_JOIN


def _rrec_extended(
    gaps: tuple[SegmentGap, ...], from_at: datetime, to_at: datetime, count: int, *,
    absorb: bool, limit: int = MAX_RUN_GAPS,
) -> tuple[SegmentGap, ...]:  # fmt: skip
    """`gaps` with a drop added (C1): joined into the last gap when `absorb`, past `limit`
    (`MAX_RUN_GAPS`; a camera's share, `MAX_DEVICE_GAPS`) or within 1 s of it; else a new gap."""
    if gaps and (absorb or len(gaps) >= limit or _rrec_near(gaps[-1], from_at, to_at)):
        return (*gaps[:-1], _rrec_joined(gaps[-1], from_at, to_at, count))
    return (*gaps, SegmentGap(from_at=from_at, to_at=to_at, count=count))


class RunRecorder:
    """One run's full-rate recording: its writer (none for an overview-only run), its uploads,
    its drops and gaps (P4 spec 1.7)."""

    def __init__(
        self,
        *,
        run_id: UUID,
        project_id: UUID,
        mode: RecordingMode,
        spool_dir: Path,
        upload: Upload,
        loop: asyncio.AbstractEventLoop,
        overview_only_reason: OverviewOnlyReason | None = None,
        upload_video: UploadVideo | None = None,
    ) -> None:
        self.run_id = run_id
        self.project_id = project_id
        self.mode: RecordingMode = mode
        self._spool_dir = spool_dir
        self._upload = upload
        self._loop = loop
        self._reason: OverviewOnlyReason | None = overview_only_reason
        self._segments: tuple[RecordingSegment, ...] = ()
        self._gaps: tuple[SegmentGap, ...] = ()
        self._dropped = 0
        self._uploads: list[asyncio.Task[None]] = []
        self._finished: RunRecording | None = None
        #: whether the session cap's data event is out (C4): set by the save that emitted it
        self.cap_reported = False
        #: P5: the session cap every writer of the run shares (1.7 R2)
        self.budget = RecordingBudget(SESSION_RECORDING_CAP)
        self._writer = None if mode == "overview_only" else self._rrec_writer()
        #: P10-19: the devices each robot link's computer records itself now (K34 c: one skip a
        #: link), their packets not written, and what each skipped since its robot last said so
        self._skips: dict[object, _RrecSkip] = {}
        self._settles: dict[object, Settle] = {}  # what `finish` waits for (ruling d)
        self._unkept: dict[object, tuple[int, datetime, datetime]] = {}
        self.robot_recorded = 0
        #: P5 (1.7): the run's video: its streams' sinks, the rows filed, what no row holds
        from solus_api.livebench.runs.run_video_recorder import _RvrVideo

        self.video = _RvrVideo(self, upload_video)

    def _rrec_writer(self) -> SegmentWriter | None:
        """The run's writer; a spool that cannot be made records the overview only (logged)."""
        try:
            return SegmentWriter(
                self._spool_dir,
                self.run_id,
                on_closed=self._rrec_closed_from_thread,
                on_dropped=self._rrec_dropped_from_thread,
                max_bytes=SEGMENT_MAX_BYTES,
                queue_max=WRITER_QUEUE_MAX,
                budget=self.budget,
            )
        except OSError as exc:
            logger.error("run spool unavailable: run=%s error=%s", self.run_id, type(exc).__name__)
            self.mode, self._reason = "overview_only", "spool_unavailable"
            return None

    def cap_news(self, recording: RunRecording) -> dict[str, Any] | None:
        """The payload of `RECORDING_CAP_REACHED` when a save first sees the session cap (C4),
        whichever writer stopped at it (R2): its bytes are the shared budget's."""
        capped = "session_cap" in (recording.stop_reason, recording.sensor_stop_reason)
        if not capped or self.cap_reported:
            return None
        return {"run_id": str(self.run_id), "cap": "session", "bytes": self.budget.used}

    # ── P5: the run's video (1.7); ledger: run_video_recorder; filing: run_video_filing ─

    def open_video(self, stream: SessionStreamOut) -> VideoSink | None:
        """The stream's sink (the same one again for the same stream), or None: overview-only,
        no `upload_video`, `finish` begun, the session cap or `MAX_VIDEO_SEGMENTS` reached, a row
        past `SENSOR_ROW_MAX_BYTES` (logged once a stream), or a refused spool (once a run)."""
        return self.video.open(stream)

    def sensors(self) -> list[SensorReference]:
        """One row per filed video segment (a copy, for a checkpoint's manifest)."""
        return list(self.video.sensors)

    def with_sensor(self, size: int, device_id: str) -> RunRecording:
        """The state with a filed video segment's `size` bytes added, to the run and to its
        device's share: what R1's commit writes (a `SensorReference` states no size, so the
        filing passes it)."""
        return self._rrec_state(self._segments, sensor_extra=(device_id, size))

    async def file_video(
        self,
        session: AsyncSession,
        artifacts: ArtifactStore,
        user_id: UUID,
        closed: VideoSegmentClosed,
        data: bytes,
        *,
        lock: asyncio.Lock | None = None,
    ) -> SensorReference | None:
        """File one closed video segment (R1): `file_segment`'s twin."""
        from solus_api.livebench.runs.run_video_filing import _rvr_file

        return await _rvr_file(self, session, artifacts, user_id, closed, data, lock)

    @property
    def totals(self) -> WriterTotals | None:
        """The writer's totals; None for an overview-only run."""
        return self._writer.totals if self._writer is not None else None

    def put(self, item: IngestedPacket) -> None:
        """Hand one packet to the writer; a refused one is a drop (C1). Never raises or blocks."""
        packet = item.packet
        if (key := self._rrec_skipper(item)) is not None:
            self.robot_recorded += 1  # P10-19: the robot's own copy holds it (K34: until it fails)
            count, first, _ = self._unkept.get(key, (0, packet.timestamp, packet.timestamp))
            self._unkept[key] = (count + 1, min(first, packet.timestamp), packet.timestamp)
            return
        try:
            taken = self._writer is not None and self._writer.put(packet, item.producer_at)
        except Exception as exc:  # the recorder never raises into ingest
            logger.error(
                "run recording put failed: run=%s error=%s", self.run_id, type(exc).__name__
            )
            taken = False
        if not taken:
            self.note_drop(packet.timestamp)

    def skip_devices(
        self,
        key: object,
        predicate: Callable[[str], bool] | None,
        from_at: datetime | None = None,
        settle: Settle | None = None,
    ) -> None:
        """P10-19: while the robot computer of link `key` records `predicate`'s devices itself,
        their packets are counted in `robot_recorded` and not written (the overview and the
        sample still take them); None ends that link's skip only (K34 c: one a link). A
        predicate that raises writes the packet, whatever another link's says. `from_at` (the
        robot's start, on the session's axis): a packet placed before it, or never placed, is
        written. `settle` (kept until the skip ends): what `finish` awaits first."""
        if predicate is None:
            self._skips.pop(key, None)
            self._settles.pop(key, None)
            self._unkept.pop(key, None)
            return
        self._skips[key] = (predicate, from_at)
        if settle is not None:
            self._settles[key] = settle

    def kept_skipped(self, key: object) -> None:
        """Link `key`'s robot said it records: what it skipped so far is the robot's."""
        self._unkept.pop(key, None)

    def lose_skipped(self, key: object) -> int:
        """Link `key`'s robot did not keep what it skipped since it last said it records (a
        refused `record`, a cap): those packets are a drop and a gap, never `robot_recorded`."""
        count, first, last = self._unkept.pop(key, (0, None, None))
        if first is not None and last is not None and count:
            self.robot_recorded -= count
            self._rrec_gap(first, last, count)
        return count

    def _rrec_skipper(self, item: IngestedPacket) -> object | None:
        """The link whose robot records the packet, else None (a raising predicate: not it)."""
        return next(
            (key for key, skip in tuple(self._skips.items()) if _rrec_claims(skip, item)), None
        )

    async def _rrec_settle(self) -> None:
        """Before the final state (P10-19, ruling d): each robot link still skipping settles (its
        robot's answer to `record`, then to `record_stop`, a refusal or a cap a drop); one not
        settled within `_RREC_SETTLE_S` loses what it skipped since its robot last said it
        records. Never silently: a drop with its gap. The settles go on past the wait."""
        settles = dict(self._settles)
        if not settles:
            return
        tasks = {
            k: asyncio.ensure_future(_rrec_settled(self.run_id, s)) for k, s in settles.items()
        }
        await asyncio.wait(tasks.values(), timeout=_RREC_SETTLE_S)
        for key, task in tasks.items():
            if not (task.done() and task.result()):
                lost = self.lose_skipped(key)
                logger.warning("run skip unsettled: run=%s lost=%d", self.run_id, lost)

    def note_drop(self, at: datetime, count: int = 1) -> None:
        """`count` messages the run took at `at` that no segment will hold (C1)."""
        self._rrec_gap(at, at, count)

    def _rrec_gap(self, from_at: datetime, to_at: datetime, count: int) -> None:
        self._dropped += count
        absorb = self.mode == "overview_only"
        self._gaps = _rrec_extended(self._gaps, from_at, to_at, count, absorb=absorb)

    def state(self) -> RunRecording:
        """What the record says of the recording now (a copy, for a checkpoint)."""
        return self._rrec_state(self._segments)

    def with_segment(self, segment: RecordingSegment) -> RunRecording:
        """The state with `segment` uploaded too: what an upload's commit writes (C3)."""
        return self._rrec_state((*self._segments, segment))

    def _rrec_state(
        self, segments: tuple[RecordingSegment, ...], *, sensor_extra: tuple[str, int] | None = None
    ) -> RunRecording:
        totals, video = self.totals, self.video
        sensor_stopped_at, sensor_stop_reason = video.first_stop()
        extra = sensor_extra[1] if sensor_extra is not None else 0
        return RunRecording(
            mode=self.mode,
            segments=list(segments),
            gaps=list(self._gaps),
            bytes=sum(segment.bytes for segment in segments),
            written=sum(segment.message_count for segment in segments),
            dropped=self._dropped,
            stopped_at=totals.stopped_at if totals is not None else None,
            stop_reason=totals.stop_reason if totals is not None else None,
            overview_only_reason=self._reason,
            sensor_bytes=video.bytes + extra,
            sensor_dropped=video.dropped,
            sensor_gaps=list(video.gaps),
            sensor_stopped_at=sensor_stopped_at,
            sensor_stop_reason=sensor_stop_reason,
            sensor_devices=video.device_totals(sensor_extra),
        )

    # ── the writer thread's hooks: they only schedule work on the loop (C2) ──────────────

    def _rrec_closed_from_thread(self, closed: SegmentClosed) -> None:
        self._loop.call_soon_threadsafe(self._rrec_schedule, closed)

    def _rrec_dropped_from_thread(self, at: datetime, count: int) -> None:
        self._loop.call_soon_threadsafe(self.note_drop, at, count)

    def _rrec_schedule(self, closed: SegmentClosed) -> None:
        before = self._uploads[-1] if self._uploads else None
        task = self._loop.create_task(self._rrec_upload_after(before, closed))
        self._uploads = [*self._uploads, task]

    async def _rrec_upload_after(
        self, before: asyncio.Task[None] | None, closed: SegmentClosed
    ) -> None:
        """Upload `closed` once the upload before it is done: one at a time, in index order. An
        upload cancelled anyway (the loop closing) counts its messages with a gap (T1.3), unless
        its commit had listed the segment already (U1.4): its messages are stored."""
        try:
            if before is not None:
                await asyncio.gather(before, return_exceptions=True)
            segment = await self._upload(closed)
        except asyncio.CancelledError:
            logger.error("run segment upload cancelled: run=%s index=%s", self.run_id, closed.index)
            if not self._rrec_listed(closed.index):
                self._rrec_gap(closed.from_at, closed.to_at, closed.message_count)
            raise
        except Exception as exc:
            logger.error(
                "run segment upload failed: run=%s index=%s error=%s",
                self.run_id,
                closed.index,
                type(exc).__name__,
            )
            segment = None
        if segment is None:
            self._rrec_gap(closed.from_at, closed.to_at, closed.message_count)
        elif not self._rrec_listed(segment.index):  # `file_segment` lists its own at its commit
            self._segments = (*self._segments, segment)
        await asyncio.to_thread(_rrec_unlink, closed.path)

    def _rrec_listed(self, index: int) -> bool:
        return any(segment.index == index for segment in self._segments)

    async def file_segment(
        self,
        session: AsyncSession,
        artifacts: ArtifactStore,
        user_id: UUID,
        closed: SegmentClosed,
        data: bytes,
        *,
        lock: asyncio.Lock | None = None,
    ) -> RecordingSegment | None:
        """File one closed segment (C3): a retained `bench.recording` artifact, listed in the
        record's `recording` attr under the record's row lock, in one commit. The bytes are
        stored outside `lock` (the capture's) and the row lock; the artifact row, the record's
        update and its commit take them (U1.1, V1.3). The caller binds the system view. When
        anything fails once the bytes began to be stored and before the COMMIT (the flushes too,
        or a record another process closed meanwhile, V1.2), they are deleted, shielded and
        bounded, and None is answered (the recorder counts the drop); a failure while the COMMIT
        is in flight answers None too but keeps them, logged (it may have applied). A cancel
        follows the same split and re-raises (U1.4)."""
        tap = _RrecStoreTap(artifacts)
        try:
            segment = await self._rrec_file(session, tap, user_id, closed, data, lock)
        except asyncio.CancelledError:
            await self._rrec_cancelled(tap, artifacts, closed.index)
            raise
        except Exception as exc:
            logger.error(
                "run segment not filed: run=%s index=%s error=%s",
                self.run_id,
                closed.index,
                type(exc).__name__,
            )
            await self._rrec_failed(tap, artifacts, closed.index)
            return None
        logger.info(
            "run segment filed: run=%s index=%s bytes=%d", self.run_id, closed.index, len(data)
        )
        return segment

    async def _rrec_cancelled(
        self, tap: _RrecStoreTap, artifacts: ArtifactStore, index: int
    ) -> None:
        """A filing cancelled (U1.4): before its COMMIT (its flush included), the bytes it stored
        are deleted, shielded; a cancel inside the COMMIT leaves them (it may have applied),
        logged with their key (`_rrec_failed` says why)."""
        if tap.key is None or self._rrec_listed(index):
            return
        if tap.committing:
            logger.warning(
                "run segment commit cancelled: run=%s index=%s artifact=%s",
                self.run_id,
                index,
                tap.key,
            )
            return
        logger.warning("run segment filing cancelled: run=%s index=%s", self.run_id, index)
        await asyncio.shield(_rrec_drop_bytes(artifacts, self.run_id, tap.key))

    async def _rrec_failed(self, tap: _RrecStoreTap, artifacts: ArtifactStore, index: int) -> None:
        """A filing that raised: before its COMMIT (its flush included) nothing applied, so the
        bytes it stored are deleted, shielded; while the COMMIT was in flight it may have applied
        and the record would list them: they are kept, logged. The segment is not listed in
        memory, so an applied COMMIT's listing is undone by the recorder's next write of the
        record: the line's `artifact=` is then the only name of the blob and its row (by hand)."""
        if tap.key is None:
            return
        if tap.committing:
            logger.warning(
                "run segment commit in doubt, bytes kept: run=%s index=%s artifact=%s",
                self.run_id,
                index,
                tap.key,
            )
            return
        await asyncio.shield(_rrec_drop_bytes(artifacts, self.run_id, tap.key))

    async def _rrec_file(
        self,
        session: AsyncSession,
        tap: _RrecStoreTap,
        user_id: UUID,
        closed: SegmentClosed,
        data: bytes,
        lock: asyncio.Lock | None,
    ) -> RecordingSegment:
        """The bytes stored outside every lock; then, under `lock`, the artifact row added and
        flushed (its foreign key locks the project row: never while waiting for `lock`, V1.3),
        the record's row lock, its `recording` attr and one commit, after which the segment is
        the recorder's (listed before a waiting checkpoint reads its state). A record no longer
        `running` (closed elsewhere) is never rewritten: `_RrecNotRunningError` (V1.2)."""
        artifact_id = await store_artifact_bytes(tap, data)
        segment = RecordingSegment(
            artifact_id=artifact_id,
            index=closed.index,
            from_at=closed.from_at,
            to_at=closed.to_at,
            message_count=closed.message_count,
            bytes=len(data),
        )
        async with lock or asyncio.Lock():
            artifact = await add_artifact_row(
                session,
                tap,
                artifact_id,
                project_id=self.project_id,
                created_by=user_id,
                size_bytes=len(data),
                media_type=SEGMENT_MEDIA_TYPE,
                source_tool=RECORDING_TOOL,
                tool_call_id=None,
            )
            artifact.retained = True
            entity = await store.record(session, self.project_id, self.run_id, lock=True)
            status = store.summary(entity).status
            if status != "running":
                logger.warning(
                    "run segment not filed: run=%s index=%s status=%s",
                    self.run_id,
                    closed.index,
                    status,
                )
                await session.rollback()  # no row, and no lock held while the bytes go
                raise _RrecNotRunningError(status)
            stated = self.with_segment(segment).model_dump(mode="json")
            entity.attrs = {**entity.attrs, store.RECORDING: stated}
            await session.flush()  # all but the COMMIT: `committing` is exactly its flight
            tap.committing = True
            await session.commit()
            self._segments = (*self._segments, segment)
        return segment

    # ── the end ─────────────────────────────────────────────────────────────────────────────

    async def finish(self) -> RunRecording:
        """Close the writer in a thread, wait for every upload, answer the final state. The wait
        is shielded (T1.3): cancelling the awaiter (a Stop during the checkpoint loop's final
        save) never cancels an upload in flight, and the next `finish` waits for it again."""
        if self._finished is not None:
            return self._finished
        await self._rrec_settle()  # P10-19: what a robot did not keep is in the final state
        await self.video.seal()  # no stream opens from here on (P5); every writer closes
        if self._writer is not None:
            await asyncio.to_thread(self._writer.close, _RREC_CLOSE_SECONDS)
        # the writers' last hooks were scheduled before their closes returned: they have run
        while not all(task.done() for task in self._rrec_all_uploads()):
            await asyncio.shield(asyncio.gather(*self._rrec_all_uploads(), return_exceptions=True))
        self._finished = self.state()
        for reason in (self._finished.stop_reason, self._finished.sensor_stop_reason):
            if reason is not None:
                logger.warning("run recording stopped: run=%s reason=%s", self.run_id, reason)
        return self._finished

    def _rrec_all_uploads(self) -> list[asyncio.Task[None]]:
        """Every upload: the telemetry's chain and each video stream's (kept apart, P5)."""
        return [*self._uploads, *self.video.uploads]

    async def abort(self) -> RunRecording:
        """As `finish`; then every spool file of the run is deleted (a failed checkpoint)."""
        recording = await self.finish()
        removed = await asyncio.to_thread(_rrec_sweep, self._spool_dir, self.run_id)
        logger.info("run recording spool cleared: run=%s files=%d", self.run_id, removed)
        return recording


class _RrecNotRunningError(Exception):
    """A segment's filing found its record no longer `running` (another process closed it,
    V1.2): nothing is filed and the stored bytes are deleted, as for a failed filing."""


class _RrecStoreTap:
    """The artifact store as the filing's store step sees it, keeping the key it stores under, so a
    filing that fails after the bytes began to be stored deletes them (C3), and whether the
    filing's commit began (U1.4)."""

    def __init__(self, inner: ArtifactStore) -> None:
        self._inner = inner
        self.backend = inner.backend
        self.key: str | None = None
        self.committing = False

    async def put(self, key: str, data: bytes) -> None:
        self.key = key
        await self._inner.put(key, data)

    async def get(self, key: str) -> bytes:
        return await self._inner.get(key)

    async def delete(self, key: str) -> None:
        await self._inner.delete(key)


async def _rrec_drop_bytes(artifacts: ArtifactStore, run_id: UUID, key: str) -> None:
    """A segment's stored bytes once its filing failed: no blob is left without a row. Bounded
    as a run's save bounds its own (`store_saving._SAVE_DROP_SECONDS`): past it the bytes stay,
    logged."""
    try:
        async with asyncio.timeout(store_saving._SAVE_DROP_SECONDS):
            await artifacts.delete(key)
    except TimeoutError:
        logger.warning("run segment cleanup timed out, bytes kept: run=%s artifact=%s", run_id, key)
    except Exception as exc:
        logger.warning(
            "run segment cleanup failed: run=%s artifact=%s error=%s",
            run_id,
            key,
            type(exc).__name__,
        )
    else:
        logger.info("run segment bytes deleted: run=%s artifact=%s", run_id, key)


def _rrec_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("run segment spool file not deleted: error=%s", type(exc).__name__)


def _rrec_sweep(spool_dir: Path, run_id: UUID) -> int:
    if not spool_dir.is_dir():
        return 0
    files = list(spool_dir.glob(f"{run_id}-*.mcap"))
    for path in files:
        _rrec_unlink(path)
    return len(files)
