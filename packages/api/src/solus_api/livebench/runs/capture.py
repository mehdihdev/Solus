"""Bounded capture of a run's sessions (up to four); artifact I/O runs in owned checkpoint tasks.

From SOLUSDEV-330 P4 a recorded run keeps every packet at full rate (its `RunRecorder`) and its
manifest holds the run's sample, overview and device list, each within a share of `MAX_BYTES`
(P4 spec 1.7). Nothing ends a run early: a loss is counted and decides `truncated` (1.3).
"""

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from itertools import product
from pathlib import Path
from typing import Final, get_args
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import Select, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.graph.findings import MAX_LIMIT, FindingStatus, list_findings
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.read_scope import system_view
from solus_api.graph.telemetry import IngestedPacket
from solus_api.livebench.bench_subjects import raw_devices_of_others
from solus_api.livebench.media_units import VideoSink
from solus_api.livebench.runs import recording_writer, store
from solus_api.livebench.runs.models import (
    MAX_BYTES,
    MAX_RUN_FINDINGS,
    RecordedPacket,
    RunFinding,
    RunManifest,
    RunSummary,
    SensorReference,
)
from solus_api.livebench.runs.recording_types import (
    MAX_OCCURRENCES,
    MAX_RECORDING_DEVICES,
    MAX_VIDEO_SEGMENTS,
    OVERVIEW_BYTES,
    SENSOR_ROW_MAX_BYTES,
    FindingOccurrence,
    OverviewOnlyReason,
    RecordingMode,
    RecordingSegment,
    RunRecording,
    RunWriteUp,
)
from solus_api.livebench.runs.recording_writer import SegmentClosed
from solus_api.livebench.runs.run_clock_types import MAX_RUN_CLOCKS, RunClock
from solus_api.livebench.runs.run_occurrences import (
    finding_causes,
    finding_occurrences,
    merge_occurrences,
)
from solus_api.livebench.runs.run_overview import OverviewBuilder, SampleGrid
from solus_api.livebench.runs.run_recorder import (
    RECORDING_CAP_REACHED,
    RunRecorder,
    emit_run_event,
    settle_status,
)
from solus_api.livebench.runs.snapshot import _session_root
from solus_api.livebench.runs.video_segment_writer import VideoSegmentClosed
from solus_api.livebench.runs.write_up import writing_stamp
from solus_api.livebench.session_stream_types import SessionStreamOut
from solus_api.livebench.sessions import SessionManager, SessionNotFoundError
from solus_api.models import GraphEntity, Project, User, utcnow
from solus_api.services.solus_graph import lock_project
from solus_api.storage import ArtifactStore

logger = logging.getLogger(__name__)

#: The data event of a recording that stopped (bench-sessions.md §11): the one name for it. The
#: stop call (`run_recording_service`) emits it for the run it stops and imports it from here.
RUN_STOPPED: Final = "bench.run_stopped"
#: Bytes of `MAX_BYTES` kept back for the findings (64 with occurrences and causes; more keep the
#: most recently seen that fit), the clocks (64 rows), the segment rows (1,024) and the devices.
FINDINGS_RESERVE = 128 * 1024
CLOCKS_RESERVE: Final = 48 * 1024
SEGMENTS_RESERVE: Final = 256 * 1024
DEVICES_RESERVE: Final = 64 * 1024
#: P5 (1.7): the video segment rows, each at most `SENSOR_ROW_MAX_BYTES` (`open_video` checks)
SENSORS_RESERVE: Final = MAX_VIDEO_SEGMENTS * SENSOR_ROW_MAX_BYTES
#: What the sample may take, less the start manifest's own bytes: 5,258,240 bytes.
_SAMPLE_BUDGET = MAX_BYTES - 1024 - FINDINGS_RESERVE - CLOCKS_RESERVE - SEGMENTS_RESERVE
_SAMPLE_BUDGET -= DEVICES_RESERVE + OVERVIEW_BYTES + SENSORS_RESERVE
#: Bytes the cost estimate adds for a packet's `producer_at` (SOLUSDEV-330 P3).
PRODUCER_AT_COST: Final = 48
#: The (device, signal) pairs one run takes at most; a packet that would pass it is a drop.
_MAX_RUN_SIGNALS: Final = 4096
_HEADLINE_CHARS: Final = 512
_RUN_FINDING_SUBJECTS: Final = 64  # `RunFinding.subjects`' bound
#: A run with no root reads its findings under at most this many of its parts.
MAX_FINDING_ROOTS = 16
#: A capture saves its record this often (a checkpoint); a record that reads `running` with no
#: capture of this process holding it is lost once its last save is `LOST_AFTER_SECONDS` old
#: (review round 2, T1.2): until then another process may hold it.
CHECKPOINT_SECONDS: Final = 2
LOST_AFTER_SECONDS: Final = 30


def _cost(packet: TelemetryPacket) -> int:
    """An upper bound of the packet's JSON (escaped names included), with no I/O on ingest."""
    return (
        256
        + len(packet.device_id) * 6
        + sum(64 + len(name) * 12 + len(packet.units.get(name, "")) * 6 for name in packet.values)
    )


def _recorded(item: IngestedPacket) -> RecordedPacket:
    """The packet as the run keeps it, unvalidated again, with its own dicts and producer time."""
    packet = item.packet
    values, units = dict(packet.values), dict(packet.units)
    fields = {**dict(packet), "values": values, "units": units, "producer_at": item.producer_at}
    return RecordedPacket.model_construct(**fields)


def _finding_roots(info: RunSummary) -> list[UUID]:
    """What a run's findings are read under (P1): its subject's root, else each of its first
    `MAX_FINDING_ROOTS` parts. A run that names neither reads none (never the whole project)."""
    subject = info.subject
    if subject is None:
        return [info.robot_id] if info.robot_id is not None else []
    if subject.root_id is not None:
        return [subject.root_id]
    return list(subject.part_ids[:MAX_FINDING_ROOTS])


async def findings_during(
    session: AsyncSession, project_id: UUID, info: RunSummary
) -> list[RunFinding]:
    """The graph findings the run's sessions raised while it ran (SOLUSDEV-321 P2-T7), read under
    each of its roots for every status, newest first, each once; a status stops at the page whose
    last row was touched before the run began. An imported run has no session: none."""
    if not info.session_ids:
        return []
    end = info.ended_at or utcnow()
    found: dict[UUID, RunFinding] = {}
    for root, status in product(_finding_roots(info), get_args(FindingStatus)):
        cursor: str | None = None
        while True:
            rows, meta = await list_findings(
                session, project_id, status=status, robot=root, cursor=cursor, limit=MAX_LIMIT
            )
            for item in filter(None, (_run_finding(row, info, end) for row in rows)):
                found.setdefault(item.finding_id, item)
            cursor = meta["next_cursor"]
            if cursor is None or rows[-1].updated_at < info.started_at:
                break
    return list(found.values())


def _run_finding(row: GraphEntity, info: RunSummary, end: datetime) -> RunFinding | None:
    """One finding as the run keeps it: from P4 with its headline, its windows on the session axis
    and its causes. Headline (512) and windows (16) are cut, never a skip. Subjects are never cut
    (review round 2, T1.1): visibility reads the stored ones, so a finding with more than 64 is
    left out of the run, logged, rather than risk dropping a hidden part's id."""
    attrs = row.attrs or {}
    evidence = attrs.get("evidence")
    sessions = {str(session_id) for session_id in info.session_ids}
    if not isinstance(evidence, dict) or evidence.get("session_id") not in sessions:
        return None
    keys = ("rule_id", "severity", "count", "first_seen", "last_seen")
    headline, subjects = attrs.get("headline"), attrs.get("subjects")
    named = sorted(map(str, subjects)) if isinstance(subjects, list) else None
    if named is not None and len(named) > _RUN_FINDING_SUBJECTS:  # fail closed
        logger.warning(
            "run finding skipped: run=%s finding=%s subjects=%d", info.id, row.id, len(named)
        )
        return None
    rule = str(attrs.get("rule_id"))
    windows = finding_occurrences(rule, evidence, started_at=info.started_at, ended_at=end)
    held = (len(windows), len(named or ()))  # windows cut before validation (S1.1)
    if held[0] > MAX_OCCURRENCES:
        logger.info("run finding capped: run=%s finding=%s held=%s", info.id, row.id, held)
    stated = {
        "subjects": named if named is not None else subjects,
        "headline": headline[:_HEADLINE_CHARS] if isinstance(headline, str) and headline else None,
        "occurrences": merge_occurrences([], windows),
        "causes": finding_causes(evidence),
    }
    payload = {"finding_id": row.id, **{k: attrs.get(k) for k in keys}, **stated}
    try:
        item = RunFinding.model_validate(payload)
    except ValidationError:
        logger.warning("run finding skipped: run=%s finding=%s malformed", info.id, row.id)
        return None
    return item if item.last_seen >= info.started_at and item.first_seen <= end else None


def run_finding_of(row: GraphEntity, info: RunSummary, end: datetime) -> RunFinding | None:
    """`_run_finding` for a recording's findings (P6 1.14): the caller passes a summary and an
    `end` that together span the recorded span AND its own wall clock (`recording_judge._rj_cut`),
    since `raise_finding` stamps `first_seen` and `last_seen` with the wall clock while a
    recording's own times may lie before or after it."""
    return _run_finding(row, info, end)


def _encoded(rows: list[RunClock]) -> int:
    """The bytes clock rows take in an encoded manifest's list, a comma each."""
    return sum(len(row.model_dump_json().encode()) + 1 for row in rows)


def _fitting(found: list[RunFinding], room: int) -> list[RunFinding]:
    """The most recently seen findings whose JSON fits in `room` bytes, `MAX_RUN_FINDINGS` most."""
    kept: list[RunFinding] = []
    for item in sorted(found, key=lambda f: f.last_seen, reverse=True)[:MAX_RUN_FINDINGS]:
        room -= len(item.model_dump_json()) + 1
        if room < 0:
            break
        kept.append(item)
    return kept


@dataclass
class Capture:
    project_id: UUID
    user_id: UUID
    info: RunSummary
    manifest: RunManifest
    #: the start manifest's encoded size, what a checkpoint's room leaves for it (P4)
    start_bytes: int
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    stopping: asyncio.Lock = field(default_factory=asyncio.Lock)  # held by the stop in flight
    task: asyncio.Task[None] | None = None
    #: the record's heartbeat (U1.1), and the event that ends it: the capture left `active`
    heartbeat: asyncio.Task[None] | None = None
    left: asyncio.Event = field(default_factory=asyncio.Event)
    #: set while the checkpoint loop makes its own final save: a Stop waits for it (T1.3)
    finalizing: bool = False
    signals: set[tuple[str, str]] = field(default_factory=set)
    #: each session's model calls per kind at the start (P1), which the final save subtracts
    calls_at_start: dict[UUID, dict[str, int]] = field(default_factory=dict)
    #: per session, whether it is a real session another member owns (P3), asked once
    foreign: dict[UUID, bool] = field(default_factory=dict)
    #: P4: how the run records; None (a capture built directly) has no recorder
    recording_mode: RecordingMode | None = None
    overview_only_reason: OverviewOnlyReason | None = None
    recorder: RunRecorder | None = None
    #: every device the run took a packet of, first seen first, within `DEVICES_RESERVE`
    devices: dict[str, None] = field(default_factory=dict)
    devices_bytes: int = 0
    recorded: int = 0
    #: each finding's windows across checkpoints (the graph keeps only the latest)
    occurrences: dict[UUID, list[FindingOccurrence]] = field(default_factory=dict)
    overview: OverviewBuilder = field(init=False)
    sample: SampleGrid = field(init=False)

    def __post_init__(self) -> None:
        self.overview = OverviewBuilder(self.info.started_at)
        self.sample = SampleGrid(self.info.started_at, max(0, _SAMPLE_BUDGET - self.start_bytes))

    @property
    def session_ids(self) -> frozenset[UUID]:
        """The sessions the run records: its summary's, so they follow it."""
        return frozenset(self.info.session_ids)


def _listed(capture: Capture, device_id: str) -> bool:
    """Whether the device is in the run's list, added when it fits (K1); else a drop."""
    if device_id in capture.devices:
        return True
    cost = len(json.dumps(device_id)) + 1
    full = capture.devices_bytes + cost > DEVICES_RESERVE
    if full or len(capture.devices) >= MAX_RECORDING_DEVICES:
        return False
    capture.devices = {**capture.devices, device_id: None}
    capture.devices_bytes += cost
    return True


def _room(capture: Capture) -> int:
    """The bytes a checkpoint leaves for the clocks and findings (K2), each term an upper bound."""
    held = capture.start_bytes + capture.sample.byte_count + capture.devices_bytes
    return MAX_BYTES - 1024 - held - OVERVIEW_BYTES - SEGMENTS_RESERVE - SENSORS_RESERVE


def checkpoint_project_lock(project_id: UUID) -> Select[tuple[UUID]]:
    """The project row's lock a checkpoint takes before its record's (X1.1): FOR KEY SHARE, what
    its manifest's artifact row takes anyway. `key_share` without `read` renders FOR NO KEY
    UPDATE, which conflicts with itself: checkpoints of different runs would queue (round 6)."""
    locked = select(Project.id).where(Project.id == project_id)
    return locked.with_for_update(read=True, key_share=True)


def _checkpoint_manifest(capture: Capture, recording: RunRecording | None) -> RunManifest:
    """The start manifest with the run's sample, devices, overview, segments and (P5) the
    video rows its recorder filed (K2)."""
    recorder = capture.recorder
    return capture.manifest.model_copy(deep=True).model_copy(
        update={
            "packets": capture.sample.packets(),
            "sample_cell_ms": capture.sample.cell_ms,
            "devices": list(capture.devices),
            "overview_bucket_ms": capture.overview.bucket_ms,
            "overview": capture.overview.rows(),
            "segments": list(recording.segments) if recording is not None else [],
            "sensors": recorder.sensors() if recorder is not None else capture.manifest.sensors,
        }
    )


class RunCaptureManager:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        artifacts: ArtifactStore,
        bench_sessions: SessionManager,
        *,
        checkpoint_seconds: float = CHECKPOINT_SECONDS,
        spool_dir: Path | None = None,
        data_root: str | None = None,
    ) -> None:
        self.sessions = sessions
        self.artifacts = artifacts
        self.bench_sessions = bench_sessions
        self.interval = checkpoint_seconds
        self.spool_dir = recording_writer.default_spool_dir(spool_dir, data_root)
        self.active: dict[UUID, Capture] = {}
        #: told (project_id, run_id) once a recorded session's run has stopped (P4-17)
        self.on_stopped: Callable[[UUID, UUID], None] | None = None
        self.swept = False  # whether a Record swept a crash's spool leftovers (6.B15)

    def contains(self, run_id: UUID) -> bool:
        return run_id in self.active

    def lost(self, run_id: UUID, status: str, checkpointed_at: datetime) -> bool:
        """Whether a run record is lost (review round 2, T1.2): it reads `running`, no capture
        of this process holds it, and its last checkpoint (`checkpointed_at`, the record's last
        save) is `LOST_AFTER_SECONDS` old. Until then another process may be recording it."""
        if status != "running" or run_id in self.active:
            return False
        return utcnow() - checkpointed_at > timedelta(seconds=LOST_AFTER_SECONDS)

    def add(self, capture: Capture) -> None:
        if capture.recording_mode is not None:  # K0
            capture.recorder = RunRecorder(
                run_id=capture.info.id,
                project_id=capture.project_id,
                mode=capture.recording_mode,
                spool_dir=self.spool_dir,
                upload=partial(self._upload, capture),
                loop=asyncio.get_running_loop(),
                overview_only_reason=capture.overview_only_reason,
                upload_video=partial(self._upload_video, capture),
            )
        self.active[capture.info.id] = capture
        capture.task = asyncio.create_task(self._checkpoint_loop(capture))
        capture.heartbeat = asyncio.create_task(self._heartbeat_loop(capture))

    async def _upload(self, capture: Capture, closed: SegmentClosed) -> RecordingSegment | None:
        """File one closed segment (C3): its bytes stored outside the capture's lock, the record
        updated and committed under it, as `persist` saves (U1.1)."""
        recorder = capture.recorder
        if recorder is None:
            return None
        data = await asyncio.to_thread(recording_writer.read_segment, closed.path)
        with system_view():
            async with self.sessions() as session:
                return await recorder.file_segment(
                    session, self.artifacts, capture.user_id, closed, data, lock=capture.lock
                )

    async def _upload_video(
        self, capture: Capture, closed: VideoSegmentClosed
    ) -> SensorReference | None:
        """File one closed video segment (P5 R1), `_upload`'s twin: the same locks and order."""
        recorder = capture.recorder
        if recorder is None:
            return None
        data = await asyncio.to_thread(recording_writer.read_segment, closed.path)
        with system_view():
            async with self.sessions() as session:
                return await recorder.file_video(
                    session, self.artifacts, capture.user_id, closed, data, lock=capture.lock
                )

    def video_sink(self, session_id: UUID, stream: SessionStreamOut) -> VideoSink | None:
        """The sink of the run recording `session_id` in full now (P5 1.7): its capture in
        `active`, not left, `running` and not in its final save. None for every other case (a
        capture released, closed elsewhere, finalizing): the socket then stops sending. The
        stream's device is one of the run's devices from this ask on, also when the open is
        refused, so a reader it is withheld from reads no video total (entry 13); a device the
        list cannot take opens no video (fails closed)."""
        found = self.recording_of(session_id)
        if found is None or not _listed(self.active[found[0]], stream.device_id):
            return None
        return found[1].open_video(stream)

    def recording_of(self, session_id: UUID) -> tuple[UUID, RunRecorder] | None:
        """The run recording `session_id` in full now and its recorder (P10-19's poller asks):
        in `active`, not left, `running`, not in its final save; else None."""
        for capture in tuple(self.active.values()):
            recorder = capture.recorder
            if session_id not in capture.session_ids or recorder is None:
                continue
            live = capture.info.status == "running" and not capture.finalizing
            if live and not capture.left.is_set() and recorder.mode == "full":
                return capture.info.id, recorder
        return None

    async def _heartbeat_loop(self, capture: Capture) -> None:
        """Stamp the record every interval while this process holds the capture, a pending
        final save and its retries included (U1.1); ends once the capture leaves `active`."""
        while not capture.left.is_set() and self.active.get(capture.info.id) is capture:
            try:
                await asyncio.wait_for(capture.left.wait(), self.interval)
            except TimeoutError:
                if self.active.get(capture.info.id) is capture:
                    await self._stamp(capture)

    async def _stamp(self, capture: Capture) -> None:
        """One short committed write that takes no capture lock: the record's `updated_at` at
        this process's clock (the one its saves use), only while it reads `running`. Logged on a
        failure; the next interval tries again."""
        try:
            stamp = (
                update(GraphEntity)
                .where(
                    GraphEntity.id == capture.info.id,
                    GraphEntity.project_id == capture.project_id,
                    GraphEntity.attrs["summary"]["status"].astext == "running",
                )
                .values(updated_at=utcnow())
                .execution_options(synchronize_session=False)
            )
            with system_view():
                async with self.sessions() as session:
                    await session.execute(stamp)
                    await session.commit()
        except Exception as exc:
            cause = getattr(exc, "orig", None) or exc  # the driver's error under SQLAlchemy's
            logger.warning(
                "run heartbeat failed: run=%s error=%s cause=%s",
                capture.info.id,
                type(exc).__name__,
                type(cause).__name__,
            )

    def _release(self, capture: Capture) -> None:
        """The capture leaves this process: its heartbeat stops (U1.1)."""
        self.active.pop(capture.info.id, None)
        capture.left.set()

    def ingest(self, item: IngestedPacket) -> None:
        """The plumbing's capture sink (P3): a session's packet, kept by each run naming it."""
        if item.session_id is None:
            return
        for capture in tuple(self.active.values()):
            if (
                capture.project_id != item.project_id
                or item.session_id not in capture.session_ids
                or capture.info.status != "running"
                or self._skips(capture, item)
            ):
                continue
            self._keep(capture, item)

    def _skips(self, capture: Capture, item: IngestedPacket) -> bool:
        """Whether the run does not record the packet: another member's unresolved device; none
        resolved in a real session another member owns (`_foreign`); or placed before the start
        (one stored as sent keeps its own time, even before the start: a simulator's clock lags)."""
        others = raw_devices_of_others(self.bench_sessions, capture.project_id, capture.user_id)
        if item.packet.device_id in others:
            return True
        if item.entity_id is None and self._foreign(capture, item.session_id):
            return True
        return item.producer_at is not None and item.packet.timestamp < capture.info.started_at

    def _foreign(self, capture: Capture, session_id: UUID | None) -> bool:
        """Whether the session is a real session another member owns, asked once and kept. One
        nobody owns is not; one the manager does not know is (fails closed)."""
        if session_id is None:
            return True
        if session_id not in capture.foreign:
            try:
                mode = self.bench_sessions.get(capture.project_id, session_id).mode
                owner = self.bench_sessions.owner_of(capture.project_id, session_id)
                known = mode == "real" and owner is not None and owner != capture.user_id
            except SessionNotFoundError:
                known = True
            capture.foreign = {**capture.foreign, session_id: known}
        return capture.foreign[session_id]

    def _keep(self, capture: Capture, item: IngestedPacket) -> None:
        """Take the packet (K1) into the overview, the sample and the recorder. One past the
        signal bound, or of a device that cannot be listed, is a drop; the run goes on."""
        packet = item.packet
        new = {(packet.device_id, name) for name in packet.values} - capture.signals
        over = len(capture.signals) + len(new) > _MAX_RUN_SIGNALS
        if over or not _listed(capture, packet.device_id):
            if capture.recorder is not None:
                capture.recorder.note_drop(packet.timestamp)
            else:
                capture.info.drop_count += 1
            return
        capture.signals.update(new)
        cost = _cost(packet) + (PRODUCER_AT_COST if item.producer_at is not None else 0)
        capture.overview.add(packet)
        capture.sample.add(_recorded(item), cost)
        if capture.recorder is not None:
            capture.recorder.put(item)
        capture.recorded += 1

    def _sessions_over(self, capture: Capture) -> bool:
        """Whether every session of the run has ended or is unknown (none named: over at once)."""
        for session_id in capture.info.session_ids:
            try:
                if self.bench_sessions.get(capture.project_id, session_id).status != "ended":
                    return False
            except SessionNotFoundError:
                continue
        return True

    def _calls_during(self, capture: Capture) -> dict[str, int]:
        """The model calls per kind the run's sessions made while it recorded (P1), never < 0."""
        made: dict[str, int] = {}
        for session_id, then in capture.calls_at_start.items():
            try:
                now = self.bench_sessions.model_calls(capture.project_id, session_id)
            except SessionNotFoundError:
                continue
            for kind, count in now.items():
                made[kind] = made.get(kind, 0) + max(0, count - then.get(kind, 0))
        return {kind: count for kind, count in made.items() if count > 0}

    def _roots_now(self, capture: Capture) -> list[UUID]:
        """Every root the run's sessions state or have rooted a part under by now, each once
        (P1): what each save adds to `subject_roots`, so visibility follows a later part."""
        roots: dict[UUID, None] = {}
        for session_id in capture.calls_at_start:
            try:
                bench = self.bench_sessions.get(capture.project_id, session_id)
                rooted = self.bench_sessions.roots_of(capture.project_id, session_id)
            except SessionNotFoundError:
                continue
            stated = _session_root(bench)
            roots.update(dict.fromkeys([stated] if stated is not None else []))
            roots.update(dict.fromkeys(rooted.values()))
        return list(roots)

    def _run_clocks(self, capture: Capture, room: int) -> list[RunClock]:
        """The clock table (P3): for each device the run took (`devices`, whatever left the
        sample) the first remembered session's row, by device id, `MAX_RUN_CLOCKS` at most,
        within `room` bytes. An unknown session adds none; an ended one still answers."""
        rows: dict[str, RunClock] = {}
        for session_id in capture.calls_at_start:
            try:
                found = self.bench_sessions.clocks_of(capture.project_id, session_id)
            except SessionNotFoundError:
                continue
            held = {row.device_id: row for row in found if row.device_id in capture.devices}
            rows = {**held, **rows}
        kept = [rows[device_id] for device_id in sorted(rows)[:MAX_RUN_CLOCKS]]
        while kept and _encoded(kept) > room:
            kept = kept[:-1]
        if len(kept) < len(rows):
            logger.warning("run clocks trimmed: run=%s kept=%d", capture.info.id, len(kept))
        return kept

    async def _checkpoint_loop(self, capture: Capture) -> None:
        try:
            while capture.info.id in self.active:
                await asyncio.sleep(self.interval)
                if capture.info.status == "running" and self._sessions_over(capture):
                    capture.info.status = "interrupted"
                capture.finalizing = capture.info.status != "running"
                await self.persist(capture, final=capture.finalizing, announce=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # K4: the record stays running and `_lost` closes it
            if capture.recorder is not None:
                await capture.recorder.abort()
            logger.warning(
                "run checkpoint failed: run=%s error=%s", capture.info.id, type(exc).__name__
            )
            self._release(capture)

    async def persist(self, capture: Capture, *, final: bool, announce: bool = False) -> RunSummary:
        """Save the run: a checkpoint, or (`final`) its last state, the recorder finished first
        and the capture held until the save committed (K3). With `announce`, a final save of a
        run still `running` in its record emits `bench.run_stopped`: no stop call will. A record
        another process closed saves nothing and ends this process's recording (V1.2)."""
        recorder = capture.recorder
        finished = await recorder.finish() if final and recorder is not None else None
        async with capture.lock:
            if final:
                capture.info.ended_at = utcnow()
            recording = finished or (recorder.state() if recorder is not None else None)
            info = capture.info.model_copy(deep=True)
            settle_status(info, recording, final=final)
            with system_view():
                async with self.sessions() as session:
                    persisted = await self._save(
                        session, capture, info, recording, final=final, announce=announce
                    )
            if persisted is not None:  # the record is no longer running: nothing was saved
                capture.info = persisted
            elif final:  # only once committed: a raise keeps it (K3)
                self._release(capture)
                capture.info = info
            else:  # packets arrive while artifact I/O awaits: keep the live counts
                capture.info.packet_count = info.packet_count
        if persisted is not None:
            await self._closed_elsewhere(capture)
            return persisted
        if final:
            self.notify_stopped(capture.project_id, info)
        return info

    async def _closed_elsewhere(self, capture: Capture) -> None:
        """Another process closed the run (V1.2): this one stops recording it, as a failed
        checkpoint does (the writer ends, its spool files go), outside the capture's lock (its
        uploads take it), and only then lets the capture go."""
        try:
            if capture.recorder is not None:
                await capture.recorder.abort()
        finally:
            self._release(capture)

    async def _save(
        self,
        session: AsyncSession,
        capture: Capture,
        info: RunSummary,
        recording: RunRecording | None,
        *,
        final: bool,
        announce: bool,
    ) -> RunSummary | None:
        """One save (K2); the record's own summary, and no save, when it is no longer running."""
        # The project lock before the record's: Add/Remove's order (X1.1). A checkpoint takes it
        # KEY SHARE, as its manifest's artifact row would: checkpoints of runs do not serialise.
        if final:
            await lock_project(session, capture.project_id)
        else:
            await session.scalar(checkpoint_project_lock(capture.project_id))
        entity = await store.record(session, capture.project_id, info.id, lock=True)
        persisted = store.summary(entity)
        if persisted.status != "running":  # closed elsewhere: this state is not saved (logged)
            logger.warning(
                "run save skipped: run=%s status=%s final=%s", info.id, persisted.status, final
            )
            return persisted
        manifest, room = _checkpoint_manifest(capture, recording), _room(capture)
        manifest.clocks = self._run_clocks(capture, room)
        found = await self._findings(session, capture, info)
        manifest.findings = _fitting(found, room - _encoded(manifest.clocks))
        if len(manifest.findings) < len(found):
            kept = len(manifest.findings)
            logger.warning("run findings trimmed: run=%s kept=%s of=%s", info.id, kept, len(found))
        emit = partial(
            emit_run_event, session, user_id=capture.user_id, project_id=capture.project_id
        )
        if final and announce:
            stopped = {"run_id": str(info.id), "status": info.status}
            await emit(event_type=RUN_STOPPED, payload=stopped)
        news = capture.recorder.cap_news(recording) if capture.recorder and recording else None
        if news is not None:
            await emit(event_type=RECORDING_CAP_REACHED, payload=news)
        await store.save(
            session,
            self.artifacts,
            entity,
            info,
            manifest,
            capture.user_id,
            final=final,
            extra_attrs={"model_calls": self._calls_during(capture)} if final else None,
            roots=self._roots_now(capture),
            recording=recording,
            recorded_count=capture.recorded,
            write_up=await self.writing(session, capture.user_id, info) if final else None,
        )
        if news is not None and capture.recorder is not None:
            capture.recorder.cap_reported = True
        return None

    async def _findings(
        self, session: AsyncSession, capture: Capture, info: RunSummary
    ) -> list[RunFinding]:
        """The run's findings, each with the windows every checkpoint saw (K2)."""
        found = await findings_during(session, capture.project_id, info)
        kept = dict(capture.occurrences)
        for f in found:
            kept[f.finding_id] = merge_occurrences(kept.get(f.finding_id, []), f.occurrences)
        capture.occurrences = kept
        return [f.model_copy(update={"occurrences": kept[f.finding_id]}) for f in found]

    async def writing(
        self, session: AsyncSession, recorder_id: UUID | None, info: RunSummary
    ) -> RunWriteUp | None:
        """P4-17 step 1: a recorded session's write-up is coming (`on_stopped` will write it),
        stamped in its recorder's SOL mode: a capture's final save, and `_lost`'s (T1.4)."""
        if self.on_stopped is None or info.origin != "live":
            return None
        user = await session.get(User, recorder_id) if recorder_id is not None else None
        return writing_stamp(user.sol_mode if user is not None else "expert", utcnow())

    def notify_stopped(self, project_id: UUID, info: RunSummary) -> None:
        """`on_stopped` for a recorded session's run (K3, K6): never awaited, a raise logged."""
        if self.on_stopped is None or info.origin != "live":
            return
        try:
            self.on_stopped(project_id, info.id)
        except Exception as exc:
            logger.warning("run on_stopped failed: run=%s error=%s", info.id, type(exc).__name__)

    async def stop(self, run_id: UUID, *, announce: bool = False) -> RunSummary | None:
        """File the run as stopped, one stop at a time (one that waited answers None, P1);
        `announce` emits `bench.run_stopped` when no stop call will. A Stop during the
        checkpoint loop's own final save waits for it, never cancels it (T1.3): that save files
        the run and says so, and the Stop answers None as one that waited."""
        capture = self.active.get(run_id)
        if capture is None:
            return None
        async with capture.stopping:
            if run_id not in self.active:
                return None
            if capture.info.status == "running":
                capture.info.status = "completed"
            if capture.task:
                if not capture.finalizing:
                    capture.task.cancel()
                await asyncio.gather(capture.task, return_exceptions=True)
            if run_id not in self.active:  # the loop's own final save filed it
                return None
            return await self.persist(capture, final=True, announce=announce)

    async def aclose(self) -> None:
        held = tuple(self.active.values())
        try:
            for capture in held:
                if capture.info.status == "running":
                    capture.info.status = "interrupted"
                await self.stop(capture.info.id, announce=True)
        finally:  # the API is closing: no capture stamps its record any more
            for capture in held:
                capture.left.set()
            beats = [capture.heartbeat for capture in held if capture.heartbeat is not None]
            await asyncio.gather(*beats, return_exceptions=True)
