"""SOLUSDEV-330 P6-14: the offline judging of a filed recording (P6 spec 1.14, 1.14a).

Read as the importer (`store.record`, `load_visible`: a part hidden from them was never mapped),
the mapped devices' packets are fed segment by segment, second by RECORDED second, into a private
buffer, and ONE `WindowEvaluator` with `SIGNAL_RULES` ticks on a recorded clock (no rule or
detector here). The view is recorded (evidence `recorded`, `session_id` and bucket the run's id),
has no owner (no learned bands) and roots each part to itself (no `missing_signals` write); its
ring is private, no `on_raised`: no narrator, notice or model call; it reads as the system. The
rows raised are read back by id every `_RJ_FOLD_TICKS` ticks and their windows folded; at the end
the run's findings are read BY THE RUN (`list_findings(run=)`, outside the project lock) into the
manifest (`run_finding_of`, cut on the recorded span and the judging's wall clock together) and
the record saved, locked, with `source.judged` and each part's unmet checks; a failure or a
cancellation saves `judged: "failed"`. Bounded by `MAX_RECORDING_SECONDS` ticks (a longer stored
span is refused before the first), `MAX_RECORDING_CHANNELS` parts and `JUDGE_WALL_SECONDS` (the
plan and the drive; never the final save)."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import math
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final, get_args
from uuid import UUID

from sqlalchemy import event as sa_event
from sqlalchemy import select

from solus_api.core.errors import APIError
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.findings import MAX_LIMIT, FindingStatus, list_findings, load_finding
from solus_api.graph.read_scope import bind_scope, resolve_scope, system_view
from solus_api.livebench.bench_router import BenchEventRing
from solus_api.livebench.findings.rules import SIGNAL_RULES
from solus_api.livebench.findings.rules.rule_base import TREND_HORIZON_SECONDS
from solus_api.livebench.findings.rules.sensor_rules import STREAM_GAP_PERIODS
from solus_api.livebench.findings.session_checks import CheckLedger
from solus_api.livebench.findings.window_evaluator import WindowEvaluator
from solus_api.livebench.looks.look_types import LOOK_RULE_ID
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store
from solus_api.livebench.runs.capture import run_finding_of
from solus_api.livebench.runs.models import MAX_RUN_FINDINGS, RecordedPacket, RunFinding
from solus_api.livebench.runs.recording_reader import ReadTally, iter_segment
from solus_api.livebench.runs.recording_types import FindingOccurrence
from solus_api.livebench.runs.run_occurrences import merge_occurrences
from solus_api.livebench.runs.run_signal_reader import segment_fetcher
from solus_api.livebench.runs.run_visibility import load_visible
from solus_api.livebench.session_view_types import SessionView
from solus_api.models import Artifact, GraphEntity, utcnow
from solus_api.services.solus_graph import lock_project

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from solus_api.core.config import Settings
    from solus_api.livebench.findings.envelopes import EnvelopeCache
    from solus_api.livebench.findings.session_check_types import SessionChecks
    from solus_api.livebench.runs.models import RunManifest
    from solus_api.storage import ArtifactStore

    type Sessions = async_sessionmaker[AsyncSession]

logger = logging.getLogger(__name__)

_RJ_BUFFER: Final = 8192  # samples a part's channel keeps in the private buffer
_RJ_PAGES: Final = 8  # pages of one status the read-back takes; past them it stops, logged
_RJ_COUNT_MAX: Final = 256  # `RecordingJudged.unmet` / `set_aside`, and its list
_RJ_NO_BUDGET: Final = 1e9  # the evaluator's CPU budgets are off: the tick and wall bounds hold
#: Past the longest gap timeout a window's own samples give (3 periods of at most the horizon).
_RJ_DENSE_QUIET: Final = math.ceil(STREAM_GAP_PERIODS * TREND_HORIZON_SECONDS) + 2
_RJ_SPARSE_QUIET: Final = 60  # then one tick a recorded minute until a packet comes
#: Ticks between two folds of the raised rows' windows: a row keeps its latest 20 evidence items
#: (`MAX_EVIDENCE_ITEMS`) and a tick adds one a window, two at most in a busy second.
_RJ_FOLD_TICKS: Final = 8
#: The failed mark's save: one that cannot save in this is logged and given up, so a cancellation
#: (the runner's backstop, a shutdown) and a failure always end.
_RJ_MARK_SECONDS: Final = 30.0

type _RjParts = Mapping[UUID, Mapping[str, datetime]]
type _RjFolded = Mapping[UUID, Sequence[FindingOccurrence]]


@dataclass(frozen=True)
class JudgeOutcome:
    """One judging: the run's findings after it, the parts it judged, whether it failed, and
    whether a bound ended it (the judge's own, or the runner's backstop)."""

    findings: int
    parts: int
    failed: bool
    timed_out: bool = False


@dataclass
class JudgeProgress:
    """What a judging committed, for its caller to read after a cancellation: `saved`, the
    `done` save committed, with the run's findings and the parts judged it saved."""

    saved: bool = False
    findings: int = 0
    parts: int = 0


@dataclass
class _RjState:
    """`progress.saved`: the `done` save committed. Set by the commit listener (so a cancellation
    that lands after it, while the old manifest's bytes are deleted, leaves the run `done`), or by
    the failed mark under the lock when an artifact row with the id `wrote` exists in the run's
    project (`_rj_committed`: the commit's reply was lost, so the listener never ran). `wrote` is
    the checkpoint the `done` save's COMMIT was about to make the run's, read as it began."""

    progress: JudgeProgress = field(default_factory=JudgeProgress)
    timed_out: bool = False  # the wall bound fired (`JudgeOutcome.timed_out`)
    wrote: str | None = None

    @property
    def saved(self) -> bool:
        return self.progress.saved

    def committed(self, _session: object) -> None:
        self.progress.saved = True

    def writes(self, entity: GraphEntity, _session: object) -> None:
        named = entity.attrs.get("checkpoint_id")
        self.wrote = None if named is None else str(named)


@dataclass(frozen=True)
class _RjJob:
    """One judging's seams; it reads as `user_id` (the importer, or who mapped a part)."""

    sessions: Sessions
    artifacts: ArtifactStore
    envelopes: EnvelopeCache
    ttl: int
    project_id: UUID
    user_id: UUID
    run_id: UUID
    state: _RjState = field(default_factory=_RjState)

    @property
    def ids(self) -> tuple[UUID, UUID]:
        """The project and the run, in the order every line names them (`project=%s run=%s`)."""
        return self.project_id, self.run_id

    @contextlib.asynccontextmanager
    async def reading(self) -> AsyncIterator[AsyncSession]:
        """A session bound to the reader's own graph scope (decision 17)."""
        async with self.sessions() as session:
            with bind_scope(await resolve_scope(session, self.project_id, self.user_id)):
                yield session

    async def record(self, session: AsyncSession, *, lock: bool = False) -> GraphEntity:
        return await store.record(session, self.project_id, self.run_id, lock=lock)


@dataclass(frozen=True)
class _RjPlan:
    """The run's summary, the recorded seconds, devices -> parts, the segments, and when the
    run was filed (its record's `created_at`: every row of the run was raised after it)."""

    info: store.RunRead
    ticks: int
    devices: Mapping[str, UUID]
    segments: tuple[rt.RecordingSegment, ...]
    filed: datetime

    @property
    def started_at(self) -> datetime:
        """The first recorded instant."""
        return self.info.started_at


@dataclass
class _RjClock:
    """The evaluator's clock: the recorded instant the judging has reached."""

    at: datetime

    def __call__(self) -> datetime:
        return self.at


class _RjFeed:
    """The recorded packets, segment after segment, handed out a recorded second at a time."""

    def __init__(self, packets: AsyncIterator[RecordedPacket]) -> None:
        self._packets = packets
        self._held: RecordedPacket | None = None

    async def until(self, end: datetime, *, last: bool) -> list[RecordedPacket]:
        """The packets before `end` (every one left, at the last second)."""
        taken: list[RecordedPacket] = []
        while (packet := self._held or await anext(self._packets, None)) is not None:
            self._held = None
            if not last and packet.timestamp >= end:
                self._held = packet
                break
            taken.append(packet)
        return taken


def _rj_ticks(entity: GraphEntity) -> int | str:
    """The stored span's recorded seconds, else why not: no recording, or past 6 h (the
    summary's span or the stored `source.duration_ms`, read before the recording validates)."""
    held = entity.attrs.get(store.RECORDING)
    source = held.get("source") if isinstance(held, Mapping) else None
    if not isinstance(source, Mapping):
        return "not_a_recording"
    stated, info = source.get("duration_ms"), store.summary(entity)
    if info.ended_at is None or not isinstance(stated, int):
        return "duration"
    span = (info.ended_at - info.started_at).total_seconds()
    if not 0 <= max(span, stated / 1000) <= it.MAX_RECORDING_SECONDS:
        return "duration"
    return max(1, math.ceil(span))


def _rj_devices(manifest: RunManifest, part_ids: Collection[UUID] | None) -> dict[str, UUID]:
    """Each mapped device -> its part (`part_ids`: those parts only), `MAX_RECORDING_CHANNELS`."""
    mapped = [(p.device_id, p.entity_id) for p in manifest.parts if part_ids is None or p.entity_id in part_ids]  # fmt: skip  # noqa: E501
    return dict(sorted(mapped)[: it.MAX_RECORDING_CHANNELS])


async def _rj_plan(job: _RjJob, part_ids: Collection[UUID] | None) -> _RjPlan | str:
    """The run as the importer reads it, or the word of why it is not judged."""
    async with job.reading() as session:
        entity = await job.record(session)
        ticks = _rj_ticks(entity)
        if isinstance(ticks, str):
            return ticks
        manifest = await load_visible(session, job.artifacts, entity, job.user_id, job.ttl)
    segments = tuple(sorted(manifest.segments, key=lambda segment: segment.index))
    devices = _rj_devices(manifest, part_ids)
    return _RjPlan(store.summary(entity), ticks, devices, segments, entity.created_at)


async def _rj_segment(job: _RjJob, segment: rt.RecordingSegment) -> bytes | None:
    """One segment's bytes through the run's own fetcher; None (logged) when it is refused."""
    async with job.reading() as session:
        entity = await job.record(session)
        fetch = segment_fetcher(session, job.artifacts, entity, user_id=job.user_id,
                                ttl_seconds=job.ttl)  # fmt: skip
        try:
            return await fetch(job.project_id, segment.artifact_id)
        except APIError:
            logger.warning(
                "recording judging: a segment unreadable, not judged: project=%s run=%s"
                " segment=%s",
                *job.ids, segment.index,
            )  # fmt: skip
            return None


async def _rj_packets(job: _RjJob, plan: _RjPlan) -> AsyncIterator[RecordedPacket]:
    """The mapped devices' packets, segment after segment, one segment in memory at a time."""
    devices, none = frozenset(plan.devices), frozenset[str]()
    for segment in plan.segments:
        data = await _rj_segment(job, segment)
        if data is None:
            continue
        try:
            for packet in iter_segment(data, devices=devices, placed=none, tally=ReadTally()):
                yield packet
        except ValueError:
            logger.warning(
                "recording judging: a segment stopped reading: project=%s run=%s segment=%s",
                *job.ids, segment.index,
            )  # fmt: skip
        del data


async def _rj_append(
    buffer: InMemoryTelemetryBuffer, job: _RjJob, plan: _RjPlan, parts: _RjParts,
    batch: Sequence[RecordedPacket],
) -> _RjParts:  # fmt: skip
    """One recorded second into the buffer; each part's channels at their first time (new)."""
    seen = {part: dict(channels) for part, channels in parts.items()}
    for packet in batch:
        part = plan.devices.get(packet.device_id)
        if part is None:
            continue
        for signal, value in packet.values.items():
            unit, at = packet.units.get(signal), packet.timestamp
            await buffer.append(job.project_id, part, signal, at, value, unit=unit)
            seen[part].setdefault(signal, at)
    return seen


def _rj_view(job: _RjJob, plan: _RjPlan, parts: _RjParts) -> SessionView:
    """The recorded view: no owner, every part its own root, every part present each second."""
    roots = {part: part for part in plan.devices.values()}
    return SessionView(job.project_id, job.run_id, next(iter(roots)), None, parts, roots=roots,
                       recorded=True)  # fmt: skip


def _rj_due(quiet: int) -> bool:
    """A silent second is ticked in a silence's first `_RJ_DENSE_QUIET` (each gap a window's own
    period gives fires as live), then once a `_RJ_SPARSE_QUIET`; only the gap rule reads it."""
    return quiet <= _RJ_DENSE_QUIET or quiet % _RJ_SPARSE_QUIET == 0


def _rj_cut(plan: _RjPlan, run_id: UUID) -> tuple[store.RunRead, datetime]:
    """The span a run's findings are cut on: the recorded span AND the wall clock from the run's
    filing to now (`raise_finding` stamps `first_seen`/`last_seen` with it: a bag rebased onto
    the conversion's clock or recorded ahead of the server keeps its findings and windows, and
    every judging of the run keeps the rows any of them raised); `session_ids` the run."""
    info, now = plan.info, utcnow()
    axis = {"session_ids": [run_id], "started_at": min(info.started_at, plan.filed)}
    return info.model_copy(update=axis), max(now, info.ended_at or now)


def _rj_found(
    job: _RjJob, plan: _RjPlan, rows: Sequence[GraphEntity], folded: _RjFolded
) -> list[RunFinding]:
    """The rows as the run keeps them, each with the windows folded in before (`folded`)."""
    axis, end = _rj_cut(plan, job.run_id)
    found = [f for row in rows if (f := run_finding_of(row, axis, end)) is not None]
    return [_rj_folded(f, folded.get(f.finding_id, ())) for f in found]


def _rj_folded(finding: RunFinding, kept: Sequence[FindingOccurrence]) -> RunFinding:
    windows = merge_occurrences(kept, finding.occurrences)
    return finding.model_copy(update={"occurrences": windows})


class _RjFolds:
    """Live capture's K2 offline: a row holds only its latest `MAX_EVIDENCE_ITEMS` (20) items
    and a tick adds one a window, so every `_RJ_FOLD_TICKS` ticks the rows raised since are read
    back by id and their windows folded (`merge_occurrences`: the first kept, then the latest)."""

    def __init__(self, job: _RjJob, plan: _RjPlan) -> None:
        self._job, self._plan = job, plan
        self._pending: set[UUID] = set()
        self._ticks = 0
        self.folded: _RjFolded = {}

    async def after(self, raised: Sequence[UUID]) -> None:
        self._pending.update(raised)
        self._ticks += 1
        if self._pending and self._ticks % _RJ_FOLD_TICKS == 0:
            ids, self._pending = sorted(self._pending), set()
            async with self._job.reading() as session:
                rows = [await _rj_row(session, self._job, finding_id) for finding_id in ids]
            found = _rj_found(self._job, self._plan, [r for r in rows if r], self.folded)
            self.folded = {**self.folded, **{f.finding_id: f.occurrences for f in found}}


async def _rj_row(session: AsyncSession, job: _RjJob, finding_id: UUID) -> GraphEntity | None:
    with contextlib.suppress(APIError):  # gone since it was raised: nothing to fold
        return await load_finding(session, job.project_id, finding_id)
    return None


async def _rj_drive(job: _RjJob, plan: _RjPlan) -> tuple[CheckLedger, _RjFolded]:
    """The one evaluator over the recording, a tick a recorded second it is due; its ledger and
    the windows folded on the way."""
    buffer, clock = InMemoryTelemetryBuffer(_RJ_BUFFER), _RjClock(plan.started_at)
    ledger, folds = CheckLedger(), _RjFolds(job, plan)
    evaluator = WindowEvaluator(
        buffer, job.sessions, job.envelopes, SIGNAL_RULES, BenchEventRing(), on_raised=None,
        cpu_budget_ms=_RJ_NO_BUDGET, cpu_budget_ms_per_part=_RJ_NO_BUDGET, tick_seconds=1.0,
        artifacts=job.artifacts, now=clock, ledger=ledger,
    )  # fmt: skip
    feed, quiet = _RjFeed(_rj_packets(job, plan)), 0
    parts: _RjParts = {part: {} for part in plan.devices.values()}
    for second in range(plan.ticks):
        end, last = plan.started_at + timedelta(seconds=second + 1), second == plan.ticks - 1
        batch = await feed.until(end, last=last)
        quiet = 0 if batch else quiet + 1
        if last or _rj_due(quiet):
            parts = await _rj_append(buffer, job, plan, parts, batch)
            clock.at = end
            await folds.after(await evaluator.tick(_rj_view(job, plan, parts)))
    return ledger, folds.folded


async def _rj_read_back(session: AsyncSession, job: _RjJob) -> list[GraphEntity]:
    """Every finding of the run in every status, by the run, to the last page (`_RJ_PAGES`),
    but a look's: a look enters a run only through `file_look_finding` (its recorder's), and the
    merge keeps one the manifest holds; a teammate's look never reaches the run this way."""
    rows: list[GraphEntity] = []
    for status in get_args(FindingStatus):
        cursor: str | None = None
        for _ in range(_RJ_PAGES):
            page, meta = await list_findings(session, job.project_id, status=status, run=job.run_id,
                                             cursor=cursor, limit=MAX_LIMIT)  # fmt: skip
            rows.extend(row for row in page if (row.attrs or {}).get("rule_id") != LOOK_RULE_ID)
            if (cursor := meta["next_cursor"]) is None:
                break
        else:
            logger.warning(
                "recording judging: findings past the read bound: project=%s run=%s", *job.ids
            )
    return rows


def _rj_merge(held: Sequence[RunFinding], found: Sequence[RunFinding]) -> list[RunFinding]:
    """By id, a new row winning with the windows of both; the latest `MAX_RUN_FINDINGS`."""
    kept = {finding.finding_id: finding for finding in held}
    for f in found:
        windows = merge_occurrences(kept[f.finding_id].occurrences if f.finding_id in kept else [], f.occurrences)  # fmt: skip  # noqa: E501
        kept = {**kept, f.finding_id: f.model_copy(update={"occurrences": windows})}
    return sorted(kept.values(), key=lambda f: f.last_seen, reverse=True)[:MAX_RUN_FINDINGS]


def _rj_judged(
    held: Sequence[rt.RecordingJudged], checks: SessionChecks, judged: Collection[UUID]
) -> list[rt.RecordingJudged]:
    """Each judged part's unmet rows (after set-aside) and rules set aside (decision 33), beside
    the rows of the parts this judging did not judge."""
    fresh = {
        p.part_id: rt.RecordingJudged(
            part_id=p.part_id, unmet=min(len(p.unmet), _RJ_COUNT_MAX),
            set_aside=min(p.set_aside, _RJ_COUNT_MAX),
        )
        for p in checks.parts if p.part_id in judged
    }  # fmt: skip
    kept = [row for row in held if row.part_id not in fresh]
    return sorted([*kept, *fresh.values()], key=lambda row: str(row.part_id))[:_RJ_COUNT_MAX]


@dataclass(frozen=True)
class _RjDone:
    """A judging that ran: its ledger, the run's findings read back, the parts it judged."""

    ledger: CheckLedger
    found: tuple[RunFinding, ...]
    judged: frozenset[UUID]


async def _rj_done(job: _RjJob, plan: _RjPlan, ledger: CheckLedger, folded: _RjFolded) -> _RjDone:
    """The run's findings read back BY THE RUN, outside the project lock (all committed)."""
    async with job.reading() as session:
        rows = await _rj_read_back(session, job)
    found = tuple(_rj_found(job, plan, rows, folded))
    return _RjDone(ledger, found, frozenset(plan.devices.values()))


async def _rj_committed(session: AsyncSession, job: _RjJob) -> bool:
    """Read under the lock by the failed mark: this judging's `done` save committed, proved by
    the row of the artifact it wrote (retired or not: a later writer, a recorded look's filing,
    may have retired it; another writer moving the checkpoint proves nothing). Then
    `progress.saved` is set and the run is left; else the counts it held were never saved."""
    progress, wrote = job.state.progress, job.state.wrote
    if not progress.saved and wrote is not None:
        query = select(Artifact.id).where(
            Artifact.id == UUID(wrote), Artifact.project_id == job.project_id
        )
        progress.saved = await session.scalar(query) is not None
    if not progress.saved:
        progress.findings = progress.parts = 0
    return progress.saved


async def _rj_save(job: _RjJob, done: _RjDone | None) -> int:
    """The final save, locked, on the manifest the run holds now: its findings merged and done
    or failed (None, a run that does not read is left, as one this judging's `done` save
    committed: `_rj_committed`); the run's findings."""
    async with job.reading() as session:
        await lock_project(session, job.project_id)
        entity = await job.record(session, lock=True)
        recording = rt.RunRecording.model_validate(entity.attrs.get(store.RECORDING))
        info, source = store.summary(entity), recording.source
        if source is None or (done is None and await _rj_committed(session, job)):
            return 0
        manifest = await store.load(session, job.artifacts, entity, job.user_id, job.ttl)
        count, marked = 0, source.model_copy(update={"judged": "failed"})
        if done is not None:
            merged, count = _rj_merge(manifest.findings, done.found), len(done.found)
            manifest = manifest.model_copy(update={"findings": merged})
            checks = done.ledger.snapshot(job.run_id, utcnow())
            parts = _rj_judged(source.judged_parts, checks, done.judged)
            marked = source.model_copy(update={"judged": "done", "judged_parts": parts})
            job.state.progress.findings, job.state.progress.parts = count, len(done.judged)
            writes = functools.partial(job.state.writes, entity)  # `store.save` names it by then
            sa_event.listen(session.sync_session, "before_commit", writes, once=True)
            sa_event.listen(session.sync_session, "after_commit", job.state.committed, once=True)
        await store.save(
            session, job.artifacts, entity, info, manifest, job.user_id, final=True,
            recording=recording.model_copy(update={"source": marked}),
        )  # fmt: skip
    return count


async def _rj_judge(job: _RjJob, part_ids: Collection[UUID] | None) -> JudgeOutcome | None:
    """The plan and the drive under the wall bound (never the read-back or the save), the drive
    in the system view: the task copies the request's scope, and no one person's view may
    filter what is judged (as a live session's evaluator); `job.reading()` stays the user's."""
    bound = asyncio.timeout(it.JUDGE_WALL_SECONDS)
    try:
        async with bound:
            plan = await _rj_plan(job, part_ids)
            if isinstance(plan, str):
                logger.warning(
                    "recording judging refused: project=%s run=%s reason=%s", *job.ids, plan
                )
                return None
            with system_view():
                ledger, folded = await _rj_drive(job, plan) if plan.devices else (CheckLedger(), {})  # fmt: skip  # noqa: E501
    finally:
        job.state.timed_out = bound.expired()  # this bound fired, not any TimeoutError
    done = await _rj_done(job, plan, ledger, folded)
    found = await _rj_save(job, done)
    return JudgeOutcome(findings=found, parts=len(done.judged), failed=False)


async def _rj_mark_failed(job: _RjJob) -> None:
    """`judged: "failed"` on what the run holds, in `_RJ_MARK_SECONDS`; a save that fails or
    hangs is logged and given up, never raised."""
    try:
        async with asyncio.timeout(_RJ_MARK_SECONDS):
            await _rj_save(job, None)
    except Exception as exc:  # TimeoutError too: a hung save is given up
        logger.warning(
            "recording judging: the failed mark was not saved: project=%s run=%s error=%s",
            *job.ids, type(exc).__name__,
        )  # fmt: skip


async def _rj_mark_settled(job: _RjJob) -> None:
    """The failed mark, shielded. A cancellation landing while it decides (the runner's
    backstop, a shutdown) waits for it, bounded by the mark's own `_RJ_MARK_SECONDS` and the
    save's drop, so `progress` is read only once the mark decided; the cancellation goes on."""
    mark = asyncio.ensure_future(_rj_mark_failed(job))
    try:
        await asyncio.shield(mark)
    except asyncio.CancelledError:
        while not mark.done():  # a second cancellation waits too
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait([mark])
        raise


def _rj_after_mark(job: _RjJob) -> JudgeOutcome:
    """A judging that raised: `done` when the mark found its `done` commit applied (its reply
    was lost to an error), with what that save held; else `failed`."""
    progress = job.state.progress
    if progress.saved:
        return JudgeOutcome(findings=progress.findings, parts=progress.parts, failed=False)
    return JudgeOutcome(findings=0, parts=0, failed=True, timed_out=job.state.timed_out)


async def mark_judged_failed(
    sessionmaker: Sessions, artifacts: ArtifactStore, envelopes: EnvelopeCache,
    settings: Settings, *, project_id: UUID, user_id: UUID, run_id: UUID,
) -> None:  # fmt: skip
    """`judged: "failed"` on a filed run no judging will reach (its import was interrupted
    after its filing committed), as `user_id`; bounded, logged, never raises."""
    ttl = settings.artifact_ttl_seconds
    await _rj_mark_failed(
        _RjJob(sessionmaker, artifacts, envelopes, ttl, project_id, user_id, run_id)
    )


async def judge_recording(
    sessionmaker: Sessions, artifacts: ArtifactStore, envelopes: EnvelopeCache,
    settings: Settings, *, project_id: UUID, user_id: UUID, run_id: UUID,
    part_ids: Collection[UUID] | None = None, progress: JudgeProgress | None = None,
) -> JudgeOutcome:  # fmt: skip
    """Judge a filed recording once, offline, as `user_id` (1.14): every mapped part (`part_ids`
    None) or those parts. Never raises but a cancellation: a refusal, a failure and the wall
    bound (`JUDGE_WALL_SECONDS`, the plan and the drive) save `judged: "failed"` and answer
    `failed`; a cancellation (a shutdown) saves it shielded, then is raised again. `progress`,
    when given, is filled as the `done` save commits (read by a caller that cancelled it)."""
    ttl = settings.artifact_ttl_seconds
    state = _RjState(progress=JudgeProgress() if progress is None else progress)
    job = _RjJob(sessionmaker, artifacts, envelopes, ttl, project_id, user_id, run_id, state)
    try:
        outcome = await _rj_judge(job, part_ids)
    except asyncio.CancelledError:
        logger.warning("recording judging cancelled: project=%s run=%s", *job.ids)
        if not job.state.saved:  # once `done` committed, the run is done
            await _rj_mark_settled(job)
        raise
    except Exception as exc:
        if job.state.timed_out:
            logger.warning("recording judging past its wall bound: project=%s run=%s", *job.ids)
        else:
            logger.error(
                "recording judging failed: project=%s run=%s error=%s",
                *job.ids, type(exc).__name__,
            )  # fmt: skip
        outcome = None
    if outcome is None:
        await _rj_mark_settled(job)
        return _rj_after_mark(job)
    logger.info(
        "recording judged: project=%s run=%s findings=%s parts=%s",
        *job.ids, outcome.findings, outcome.parts,
    )  # fmt: skip
    return outcome
