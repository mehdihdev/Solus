"""SOLUSDEV-330 P6-15: the in-process job runner of recordings opened from a file (P6 spec 1.6;
C2, C7, C8), one a process. ONE task runs the queue, one conversion at a time: `converting`,
`filing` (the run exists from here), `judging`, `done`. A job's four paths are made from its id
and removed on every exit, following no link. Re-judges after a mapping have their own bounded
queue; the member is checked when each STARTS. Events and logs: ids, words and counts only."""

from __future__ import annotations

import asyncio
import contextvars
import fcntl
import logging
import os
import stat
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Coroutine
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal, cast
from uuid import UUID, uuid4

from sqlalchemy import select

from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings.converter import Converted, ImportFailure, run_converter
from solus_api.livebench.recordings.import_filing import (
    FilingRefusedError,
    file_recording,
    refile_mapping,
)
from solus_api.livebench.recordings.recording_judge import (
    JudgeOutcome,
    JudgeProgress,
    judge_recording,
    mark_judged_failed,
)
from solus_api.livebench.runs.recording_writer import default_spool_dir
from solus_api.livebench.runs.store import RUN_KIND
from solus_api.models import ROLE_RANK, GraphEntity, Membership, Project, Role, User, utcnow
from solus_api.services.events import emit_event

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from solus_api.core.config import Settings
    from solus_api.livebench.findings.envelopes import EnvelopeCache
    from solus_api.storage import ArtifactStore

    type Sessions = async_sessionmaker[AsyncSession]

logger = logging.getLogger(__name__)

_IJ_SUFFIXES: Final = (".part", ".bag", ".work", ".out")  # a job's four paths, in this order
_IJ_DIR_MODE: Final = 0o700
_IJ_DIR_FLAGS: Final = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_IJ_DEPTH_MAX: Final = 64  # nesting a removal follows; anything deeper is left and logged
#: past the judge's own wall bound (its read and drive only): room for its read-back and final
#: save (or its save of `failed`); a backstop against a save that never ends, not a bound on one
_IJ_JUDGE_GRACE_SECONDS: Final = 300.0
_IJ_ENDED: Final = frozenset({"done", "failed"})
Stage = Literal["queued", "converting", "filing", "judging"]


#: `run_converter`'s shape (P6-11): `(bag, *, run_id, format, work, out)`; never raises on a bad
#: child, re-raises a cancellation
type Converter = Callable[..., Awaitable[Converted | ImportFailure]]


@dataclass(frozen=True)
class ImportSlot:
    """One person's reservation: an upload reading, until it is queued or released."""

    token: UUID
    user_id: UUID


@dataclass(frozen=True)
class _IjWho:
    project_id: UUID
    team_id: UUID
    user_id: UUID


@dataclass(frozen=True)
class _IjEntry:
    job: it.ImportJobOut
    who: _IjWho
    robot_id: UUID | None
    spool_file: Path


@dataclass(frozen=True)
class _IjEnding:  # why a job failed, at which stage, and whether it has no run (filing refused)
    failure: ImportFailure
    stage: Stage
    no_run: bool = False


@dataclass(frozen=True)
class _IjRejudge:
    project_id: UUID
    user_id: UUID
    run_id: UUID
    part_id: UUID
    device_id: str


def import_spool_dir(settings: Settings) -> Path:
    """The import spool: the setting, else `<the recording spool>/imports`."""
    spool = default_spool_dir(settings.bench_recording_spool_dir, settings.bench_data_root)
    return settings.bench_recording_import_spool_dir or spool / "imports"


def _ij_paths(spool_file: Path, import_id: UUID) -> list[Path]:
    return [spool_file.parent / f"{import_id}{suffix}" for suffix in _IJ_SUFFIXES]


def _ij_tree(name: str | Path, dir_fd: int | None, depth: int) -> int:
    """`name` removed: a file or a link itself (never its target); a directory with all it holds,
    made 0700 first when it is ours and is not. The count of entries left (nested too deep)."""
    info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode):
        os.unlink(name, dir_fd=dir_fd)
        return 0
    if depth > _IJ_DEPTH_MAX:
        return 1
    if info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) & _IJ_DIR_MODE != _IJ_DIR_MODE:
        # No link is followed: one swapped in since the look raises here (ValueError with
        # `dir_fd`, NotImplementedError without) with its target untouched, and the open refuses.
        with suppress(ValueError, NotImplementedError):
            os.chmod(name, _IJ_DIR_MODE, dir_fd=dir_fd, follow_symlinks=False)
    fd = os.open(name, _IJ_DIR_FLAGS, dir_fd=dir_fd)
    try:
        left = sum(_ij_tree(inner, fd, depth + 1) for inner in os.listdir(fd))
    finally:
        os.close(fd)
    if left == 0:
        os.rmdir(name, dir_fd=dir_fd)
    return left


def _ij_label(name: str) -> tuple[str, str]:
    """A job path's import id and suffix word (only the canonical `str(UUID)` spelling, the one a
    job writes), else `-` twice: a stray name never reaches a log."""
    stem, dot, word = name.rpartition(".")
    try:
        canonical = dot + word in _IJ_SUFFIXES and str(UUID(stem)) == stem
    except ValueError:
        canonical = False
    return (stem, word) if canonical else ("-", "-")


def _ij_remove(path: Path, import_id: str = "-", word: str = "-") -> None:
    """`path` gone, whatever it is; never raises (logged: its import, its suffix word, the error's
    type and counts, never a path or a name)."""
    try:
        left = _ij_tree(path, None, 0)
    except FileNotFoundError:
        return
    except OSError as exc:
        error = type(exc).__name__
        logger.error(
            "recording import path not removed: import=%s path=%s error=%s", import_id, word, error
        )
        return
    if left:
        logger.error("recording import path left: import=%s path=%s left=%s", import_id, word, left)


def _ij_old(path: Path, now: float) -> bool:
    try:
        return now - os.lstat(path).st_mtime > it.CHILD_WALL_SECONDS
    except OSError:
        return False


def _ij_sweep(spool: Path, now: float) -> tuple[int, int | None]:
    """A killed process's leftovers: every job path older than the child's wall bound. It removes
    by age alone, so only the one runner that holds the spool's lock sweeps (C10): the count, and
    the lock's descriptor for the runner to keep (None: another process holds it; nothing swept)."""
    try:
        lock = os.open(spool, _IJ_DIR_FLAGS | os.O_CLOEXEC)
    except OSError:
        return 0, None
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        names = os.listdir(lock)
    except OSError:
        os.close(lock)
        return 0, None
    old = [spool / n for n in names if n.endswith(_IJ_SUFFIXES) and _ij_old(spool / n, now)]
    for path in old:
        _ij_remove(path, *_ij_label(path.name))
    return len(old), lock


class RecordingImports:
    """The jobs of one API process: reservations, the import queue, the re-judge queue."""

    def __init__(
        self, sessionmaker: Sessions, artifacts: ArtifactStore, envelopes: EnvelopeCache,
        settings: Settings, *, converter: Converter = run_converter,
        now: Callable[[], datetime] = utcnow,
    ) -> None:  # fmt: skip
        self._sessions, self._artifacts, self._envelopes = sessionmaker, artifacts, envelopes
        self._settings, self._converter, self._now = settings, converter, now
        self._slots: dict[UUID, ImportSlot] = {}
        self._entries: dict[UUID, _IjEntry] = {}
        self._pending: asyncio.Queue[UUID] = asyncio.Queue()
        #: re-judge orders waiting, deferred ones included (`IMPORT_REJUDGE_QUEUE_MAX`), and the
        #: drain's wake: a new order, or a run's turn released
        self._rejudges: list[_IjRejudge] = []
        self._wake = asyncio.Event()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._judging: dict[UUID, tuple[asyncio.Lock, int]] = {}  # a run's lock, its users
        self._running: _IjRejudge | None = None  # the re-judge order being run
        self._lock: int | None = None  # the spool's lock, from the first job to `aclose`
        self._closing = False

    def _open(self) -> list[_IjEntry]:
        return [entry for entry in self._entries.values() if entry.job.state not in _IJ_ENDED]

    def reserve(self, user_id: UUID) -> ImportSlot | Literal["in_flight", "queue_full"]:
        """A slot for one upload (1.5 step 5); synchronous, so two requests cannot both pass."""
        if self._closing:
            return "queue_full"
        held = [slot for slot in self._slots.values() if slot.user_id == user_id]
        jobs = [entry for entry in self._open() if entry.who.user_id == user_id]
        if len(held) + len(jobs) >= it.IMPORT_IN_FLIGHT_PER_USER:
            return "in_flight"
        if len(self._slots) + len(self._open()) >= it.IMPORT_QUEUE_MAX:
            return "queue_full"
        slot = ImportSlot(token=uuid4(), user_id=user_id)
        self._slots[slot.token] = slot
        return slot

    def release(self, slot: ImportSlot) -> None:
        self._slots.pop(slot.token, None)

    def queue(
        self, slot: ImportSlot, job: it.ImportJobOut, *, spool_file: Path, project_id: UUID,
        team_id: UUID, user_id: UUID, robot_id: UUID | None,
    ) -> None:  # fmt: skip
        """The slot becomes the queued job; the queue's task starts with the first."""
        self._forget()  # nobody has to read a job for the old ones to be dropped
        self._slots.pop(slot.token, None)
        who = _IjWho(project_id=project_id, team_id=team_id, user_id=user_id)
        self._entries[job.import_id] = _IjEntry(job, who, robot_id, spool_file)
        if self._closing:
            self._removed(job.import_id)
            self._set(job.import_id, state="failed", reason="interrupted")
            return
        self._pending.put_nowait(job.import_id)
        self._started("imports", self._drain_imports)

    def read(self, project_id: UUID, user_id: UUID, import_id: UUID) -> it.ImportJobOut | None:
        """The job for its uploader in its project; None for anyone else and a forgotten id."""
        self._forget()
        entry = self._entries.get(import_id)
        if entry is None or (entry.who.project_id, entry.who.user_id) != (project_id, user_id):
            return None
        return entry.job

    def _forget(self) -> None:
        """Ended jobs past `IMPORT_JOB_KEPT_SECONDS`, then the oldest past `IMPORT_JOBS_KEPT`."""
        ended = [e for e in self._entries.values() if e.job.state in _IJ_ENDED]
        ended.sort(key=lambda entry: entry.job.updated_at)
        oldest = self._now() - timedelta(seconds=it.IMPORT_JOB_KEPT_SECONDS)
        stale = [e for e in ended if e.job.updated_at < oldest]
        kept = ended[len(stale) :]
        for entry in (*stale, *kept[: max(0, len(kept) - it.IMPORT_JOBS_KEPT)]):
            del self._entries[entry.job.import_id]

    def _set(self, import_id: UUID, **update: Any) -> _IjEntry:
        entry = self._entries[import_id]
        stated = entry.job.model_dump() | update | {"updated_at": self._now()}
        self._entries[import_id] = replace(entry, job=it.ImportJobOut.model_validate(stated))
        return self._entries[import_id]

    def _stage(self, import_id: UUID) -> Stage:
        state = self._entries[import_id].job.state
        return "judging" if state in _IJ_ENDED else cast(Stage, state)

    def _removed(self, import_id: UUID) -> None:
        paths = _ij_paths(self._entries[import_id].spool_file, import_id)
        for path, suffix in zip(paths, _IJ_SUFFIXES, strict=True):
            _ij_remove(path, str(import_id), suffix[1:])

    async def _fail(self, import_id: UUID, ending: _IjEnding) -> None:
        failure = ending.failure
        stated: dict[str, Any] = {"state": "failed", "reason": failure.reason}
        stated |= {"limit": failure.limit} | ({"run_id": None} if ending.no_run else {})
        entry = self._set(import_id, **stated)
        run_id = None if entry.job.run_id is None else str(entry.job.run_id)
        payload: dict[str, Any] = {"import_id": str(import_id), "run_id": run_id}
        payload["reason"] = failure.reason
        payload |= {"limit": failure.limit, "stage": ending.stage}
        logger.warning(
            "recording import failed: import=%s run=%s reason=%s limit=%s stage=%s",
            import_id, run_id, failure.reason, failure.limit, ending.stage,
        )  # fmt: skip
        await self._emit(entry.who, "bench.recording_import_failed", payload)

    async def _interrupted(self, import_id: UUID) -> None:
        """A running job cancelled (shutdown): `interrupted` at its stage. One cancelled while
        filing names its run only when the filing committed one (it settles before it raises),
        and that run, which no judging will reach, is judged `failed` (bounded, never raises)."""
        entry, stage = self._entries[import_id], self._stage(import_id)
        run_id = entry.job.run_id
        filing = stage == "filing" and run_id is not None
        filed = filing and run_id is not None and await self._filed_marked(entry, run_id)
        ending = _IjEnding(ImportFailure("interrupted"), stage, no_run=filing and not filed)
        await self._fail(import_id, ending)

    async def _filed_marked(self, entry: _IjEntry, run_id: UUID) -> bool:
        """Whether a filing that may have committed (cancelled, or its COMMIT in doubt) left its
        run (`_filed`); when it did, that run, which no judging will reach, is judged `failed`
        (bounded, never raises). One rule for both paths, so they cannot drift. The check and the
        mark hold the run's turn (review round 7, finding 2): a re-judge order for the run waits
        for the mark (neither caller holds the turn, so this never waits on itself)."""
        async with self._run_turn(run_id):
            filed = await self._filed(entry, run_id)
            if filed:
                who = entry.who
                await mark_judged_failed(
                    self._sessions, self._artifacts, self._envelopes, self._settings,
                    project_id=who.project_id, user_id=who.user_id, run_id=run_id,
                )  # fmt: skip
        return filed

    async def _filed(self, entry: _IjEntry, run_id: UUID) -> bool:
        """Whether the run record exists; True (the id kept) when that cannot be read."""
        try:
            async with self._sessions() as session:
                found = await session.scalar(select(GraphEntity.id).where(
                    GraphEntity.id == run_id, GraphEntity.project_id == entry.who.project_id,
                    GraphEntity.kind == RUN_KIND))  # fmt: skip
        except Exception as exc:
            logger.warning(
                "recording import run not checked: import=%s error=%s",
                entry.job.import_id, type(exc).__name__,
            )  # fmt: skip
            return True
        return found is not None

    async def _emit(self, who: _IjWho, event_type: str, payload: dict[str, Any]) -> None:
        """One event in its own short transaction as the job's user; a failure is logged."""
        try:
            async with self._sessions() as session:
                if (user := await session.get(User, who.user_id)) is not None:
                    emit_event(session, user=user, event_type=event_type, team_id=who.team_id,
                               project_id=who.project_id, payload=payload)  # fmt: skip
                    await session.commit()
        except Exception as exc:
            logger.warning(
                "recording import event not written: event=%s error=%s",
                event_type, type(exc).__name__,
            )  # fmt: skip

    def _started(self, name: str, work: Callable[[], Coroutine[Any, Any, None]]) -> None:
        """A queue's one task, in a clean context: it outlives the request that started it, so
        no bound graph scope (or any other context variable) of that request reaches a job."""
        task = self._tasks.get(name)
        if task is None or task.done():
            loop = asyncio.get_running_loop()
            self._tasks[name] = loop.create_task(work(), context=contextvars.Context())

    async def _drain_imports(self) -> None:
        if self._lock is None:  # once a runner: it keeps the spool's lock until it closes
            spool = import_spool_dir(self._settings)
            swept, self._lock = await asyncio.to_thread(_ij_sweep, spool, time.time())
            held = self._lock is not None
            logger.info("recording import spool swept: count=%s held=%s", swept, held)
        while True:
            await self._run_job(await self._pending.get())

    async def _run_job(self, import_id: UUID) -> None:
        """One job, every stage; its four paths removed before its end is stated, on any exit."""
        ending: _IjEnding | None = None
        try:
            ending = await self._stages(self._entries[import_id])
        except asyncio.CancelledError:
            self._removed(import_id)
            if self._entries[import_id].job.state not in _IJ_ENDED:  # a `done` job stays done
                await asyncio.shield(self._interrupted(import_id))
            raise
        except Exception as exc:
            name = type(exc).__name__
            logger.error("recording import broke: import=%s error=%s", import_id, name)
            ending = _IjEnding(ImportFailure("converter_failed"), self._stage(import_id))
        finally:
            self._removed(import_id)
        if ending is not None:
            await self._fail(import_id, ending)

    async def _stages(self, entry: _IjEntry) -> _IjEnding | None:
        import_id, job, who, run_id = entry.job.import_id, entry.job, entry.who, uuid4()
        work, out = _ij_paths(entry.spool_file, import_id)[2:]
        if (gone := await self._left(entry, "queued")) is not None:
            return gone
        self._set(import_id, state="converting")
        # the converter's lines carry only its run id: this one joins it to the import's
        logger.info("recording import converting: import=%s run=%s", import_id, run_id)
        converted = await self._converter(
            entry.spool_file, run_id=run_id, format=job.format, work=work, out=out
        )
        if isinstance(converted, ImportFailure):
            return _IjEnding(converted, "converting")
        if (gone := await self._left(entry, "filing")) is not None:
            return gone
        self._set(import_id, state="filing", run_id=run_id)
        try:
            filed = await file_recording(
                self._sessions, self._artifacts, project_id=who.project_id, user_id=who.user_id,
                run_id=run_id, name=job.name, robot_id=entry.robot_id, source_bytes=job.bytes,
                converted=converted,
            )  # fmt: skip
        except FilingRefusedError as exc:  # nothing filed (no run), unless its COMMIT is in doubt
            kept = exc.in_doubt and await self._filed_marked(entry, run_id)
            return _IjEnding(exc.failure, "filing", no_run=not kept)
        self._removed(import_id)  # the run holds its bytes: the spool is freed before judging
        self._set(import_id, state="judging")
        async with self._run_turn(run_id):
            outcome, failure = await self._judged(who, run_id, None, "import")
        if failure is not None:
            return _IjEnding(failure, "judging")
        self._set(import_id, state="done")
        result = converted.result
        duration = int((result.ended_at - result.started_at).total_seconds() * 1000)
        payload: dict[str, Any] = {"import_id": str(import_id), "run_id": str(run_id)}
        payload |= {"format": job.format, "channels": filed.channels, "mapped": filed.mapped}
        payload |= {"findings": outcome.findings, "duration_ms": duration}
        logger.info(
            "recording imported: import=%s run=%s format=%s channels=%s mapped=%s findings=%s"
            " duration_ms=%s",
            import_id, run_id, job.format, filed.channels, filed.mapped, outcome.findings,
            duration,
        )  # fmt: skip
        # the job is done: a cancellation from here on neither fails it nor cuts its event
        await asyncio.shield(self._emit(who, "bench.recording_imported", payload))
        return None

    async def _judged(
        self, who: _IjWho, run_id: UUID, part_ids: Collection[UUID] | None, word: str
    ) -> tuple[JudgeOutcome, ImportFailure | None]:
        """P6-14 under its own wall bound, plus a grace for it to save `failed`; the caller holds
        the run's turn, so an import's judging and a re-judge's never meet. A backstop that
        fires once the judge's `done` save committed answers that judging (`progress`)."""
        progress = JudgeProgress()
        try:
            async with asyncio.timeout(it.JUDGE_WALL_SECONDS + _IJ_JUDGE_GRACE_SECONDS):
                outcome = await judge_recording(
                    self._sessions, self._artifacts, self._envelopes, self._settings,
                    project_id=who.project_id, user_id=who.user_id, run_id=run_id,
                    part_ids=part_ids, progress=progress,
                )  # fmt: skip
        except TimeoutError:  # the backstop (the judge never raises one)
            found, parts, saved = progress.findings, progress.parts, progress.saved
            outcome = JudgeOutcome(findings=found, parts=parts, failed=False) if saved else (
                JudgeOutcome(findings=0, parts=0, failed=True, timed_out=True))  # fmt: skip
        payload: dict[str, Any] = {"run_id": str(run_id), "parts": outcome.parts}
        payload |= {"findings": outcome.findings, "pass": word, "failed": outcome.failed}
        await self._emit(who, "bench.recording_judged", payload)
        if not outcome.failed:
            return outcome, None
        return outcome, ImportFailure("timed_out" if outcome.timed_out else "converter_failed")

    @asynccontextmanager
    async def _run_turn(self, run_id: UUID) -> AsyncIterator[None]:
        """The run's judging lock, held for the block. An entry lives only while someone holds
        or waits for it (at most the two queues' tasks), so the map stays bounded. Its end wakes
        the re-judge drain (an order deferred behind this run may run now)."""
        lock, users = self._judging.get(run_id, (asyncio.Lock(), 0))
        self._judging[run_id] = (lock, users + 1)
        try:
            async with lock:
                yield
        finally:
            lock, users = self._judging[run_id]
            if users == 1:
                del self._judging[run_id]
            else:
                self._judging[run_id] = (lock, users - 1)
            self._wake.set()

    def rejudge(
        self, *, project_id: UUID, user_id: UUID, run_id: UUID, part_id: UUID, device_id: str
    ) -> bool:
        """P6-17's approval: `refile_mapping`, then that part judged, as its own job. False
        (logged) when it could not be queued; never raises."""
        try:
            if self._closing or len(self._rejudges) >= it.IMPORT_REJUDGE_QUEUE_MAX:
                raise asyncio.QueueFull
            self._started(
                "rejudges", self._drain_rejudges
            )  # outside a loop: raises, nothing queued
            self._rejudges.append(_IjRejudge(project_id, user_id, run_id, part_id, device_id))
            self._wake.set()
        except Exception as exc:
            logger.warning(
                "recording re-judge not queued: project=%s run=%s part=%s error=%s",
                project_id, run_id, part_id, type(exc).__name__,
            )  # fmt: skip
            return False
        return True

    def _runnable(self) -> _IjRejudge | None:
        """The oldest order whose run nobody holds or waits for (taken off the list); the
        others stay, in order, deferred behind their run."""
        for index, order in enumerate(self._rejudges):
            if order.run_id not in self._judging:
                return self._rejudges.pop(index)
        return None

    async def _drain_rejudges(self) -> None:
        """One re-judge at a time, never behind a held run while another run's order waits. With
        nothing runnable it sleeps until an order comes or a run's turn ends (no busy loop)."""
        while True:
            self._wake.clear()
            if (order := self._runnable()) is None:
                await self._wake.wait()
                continue
            try:
                await self._rejudge_one(order)
            except Exception as exc:
                name = type(exc).__name__
                logger.error("recording re-judge failed: run=%s error=%s", order.run_id, name)

    async def _member(self, project_id: UUID, user_id: UUID) -> _IjWho | None:
        """The person, when still a member (or above) of the live project's team (C7, C10)."""
        async with self._sessions() as session:
            project = await session.get(Project, project_id)
            team_id = None if project is None or project.deleted_at else project.team_id
            role = await session.scalar(select(Membership.role).where(
                Membership.team_id == team_id, Membership.user_id == user_id,
                Membership.deleted_at.is_(None)))  # fmt: skip
        if team_id is None or role is None or ROLE_RANK[role] < ROLE_RANK[Role.MEMBER]:
            return None
        return _IjWho(project_id=project_id, team_id=team_id, user_id=user_id)

    async def _left(self, entry: _IjEntry, stage: Stage) -> _IjEnding | None:
        """C10: the uploader was a member when the body arrived, and the job runs later. The
        ending when the person is no member (or above) of the live project's team any more:
        nothing is converted (at the start) or filed (after the conversion); no run exists."""
        who = entry.who
        if await self._member(who.project_id, who.user_id) is not None:
            return None
        logger.warning(
            "recording import refused: import=%s user=%s reason=member",
            entry.job.import_id, who.user_id,
        )  # fmt: skip
        return _IjEnding(ImportFailure("filing_failed"), stage, no_run=True)

    async def _rejudge_one(self, order: _IjRejudge) -> None:
        """The run's turn taken first (it is free: `_runnable`), the member check, the refile
        and the judging inside it."""
        self._running = order
        try:
            async with self._run_turn(order.run_id):
                await self._rejudge_turn(order)
        finally:
            self._running = None

    def pending_part(self, run_id: UUID, part_id: UUID) -> bool:
        """Whether a re-judge order for the run and the part is queued, deferred or running (a
        mapping card for that part must not claim a refile that order's will refuse)."""
        orders = [*self._rejudges, *([self._running] if self._running else [])]
        return any(o.run_id == run_id and o.part_id == part_id for o in orders)

    async def _rejudge_turn(self, order: _IjRejudge) -> None:
        who = await self._member(order.project_id, order.user_id)
        refiled = who is not None and await refile_mapping(
            self._sessions, self._artifacts, project_id=order.project_id, user_id=order.user_id,
            run_id=order.run_id, part_id=order.part_id, device_id=order.device_id,
        )  # fmt: skip
        if who is None or not refiled:
            reason = "member" if who is None else "refile"
            logger.warning(
                "recording re-judge refused: run=%s part=%s reason=%s",
                order.run_id, order.part_id, reason,
            )  # fmt: skip
            return
        await self._judged(who, order.run_id, [order.part_id], "mapping")

    async def aclose(self) -> None:
        """App shutdown: the tasks ended, running and queued jobs `interrupted`, files removed."""
        self._closing = True
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if dropped := len(self._rejudges):  # waiting or deferred: never run, logged
            logger.warning("recording re-judges dropped at shutdown: count=%s", dropped)
            self._rejudges.clear()
        if self._lock is not None:
            os.close(self._lock)
            self._lock = None
        for import_id, entry in list(self._entries.items()):
            if entry.job.state == "queued":
                self._removed(import_id)
                await self._fail(import_id, _IjEnding(ImportFailure("interrupted"), "queued"))
