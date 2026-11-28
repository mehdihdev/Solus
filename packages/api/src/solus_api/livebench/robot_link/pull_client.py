"""The pull of a robot's recording (P10-18; spec 1.12 "The pull", 1.7 `rec_*`, 1.2).

`rec_list`, ranged `rec_read`s into `<spool>/robot/<run id>/<name>.part`, the file's digest,
the rename, the filer, then `rec_done`. A robot's name, size, offset, length and digest are each
checked before a byte is written; decode, hash and writes run in a thread; 0600 files, 0700
folders, `O_NOFOLLOW`; a side file of verified ends lets a pull resume; asks are paced (1.7).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import logging
import math
import os
import re
import stat
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final, Literal
from uuid import UUID

from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link.link_control import LinkControl, LinkEndedError
from solus_api.livebench.robot_link.link_types import PULL_PART_TTL_S
from solus_api.livebench.runs.recording_budget import RecordingBudget
from solus_api.livebench.runs.recording_types import PROJECT_RECORDING_CAP

logger = logging.getLogger(__name__)

PullEndWord = Literal[
    "done", "cancelled", "interrupted", "refused", "digest", "session_cap", "project_cap",
    "converter_failed", "over_budget", "failed",
]  # fmt: skip
PULL_KEEPS: Final[frozenset[PullEndWord]] = frozenset({"cancelled", "interrupted"})  # keep parts
PULL_DIGEST_RETRIES: Final = 2  # digest failures a segment may have before the pull stops
PULL_SIDE_MAX: Final = 1024  # verified ends one side file notes
PULL_PROGRESS_EVERY_S: Final = 1.0
PULL_PACE_BYTES_PER_S: Final = 6 * 1024 * 1024  # under CONTROL_BYTES_PER_S (8 MiB/s)
PULL_PACE_RECORDS_PER_S: Final = 48  # under CONTROL_RECORDS_PER_S (64)
PULL_DIR_MODE: Final = 0o700
PULL_FILE_MODE: Final = 0o600
_PC_PART: Final = ".part"
_PC_SIDE: Final = ".ranges"
_PC_LINE_SLACK: Final = 256  # the JSON around one `rec_data`'s base64
_PC_NAME: Final = re.compile(lt.SEGMENT_NAME_PATTERN)
_PC_RUN: Final = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_PC_LINK_ENDS: Final[dict[str, PullEndWord]] = {
    "over_budget": "over_budget", "protocol": "refused", "streamer_mismatch": "refused",
    "robot_error": "refused", "counter_exhausted": "refused",
}  # fmt: skip


@dataclass(frozen=True, slots=True)
class PullQuota:
    """Filed bytes (`recording_bytes_used`), held bytes (`pull_held_bytes`, threaded), the cap."""

    filed_bytes: Callable[[], Awaitable[int]]
    held_bytes: Callable[[], int]
    cap: int = PROJECT_RECORDING_CAP


@dataclass(frozen=True, slots=True)
class PullProgress:
    segments_done: int
    segments_total: int
    bytes_done: int
    bytes_total: int


@dataclass(frozen=True, slots=True)
class PullResult(PullProgress):
    end: PullEndWord


@dataclass(frozen=True, slots=True)
class PulledSegment:
    """One whole, digest-checked segment at `path`, handed to the filer (P10-19)."""

    run_id: UUID
    name: str
    path: Path
    size: int
    sha256: str
    index: int


PullFiler = Callable[[PulledSegment, Callable[[], Awaitable[None]]], Awaitable[None]]


class _PcStopError(Exception):
    def __init__(self, end: PullEndWord) -> None:
        super().__init__(end)
        self.end: PullEndWord = end


# --- the files (worker-thread code; a link is never followed) --------------------------------
def _pc_decode(text: str, sha256: str) -> tuple[bytes, bool]:
    """One `rec_data`'s base64 decoded and its SHA-256 compared; `ValueError` when invalid."""
    data = base64.b64decode(text, validate=True)
    return data, hmac.compare_digest(hashlib.sha256(data).hexdigest(), sha256)


def _pc_run_dir(spool: Path, run_id: UUID) -> Path:
    return spool / "robot" / str(run_id)


def _pc_stat(path: Path) -> tuple[bool, int]:
    """Whether `path` is a folder (not a link to one), and its size when a regular file."""
    try:
        mode, size = (info := path.lstat()).st_mode, info.st_size
    except FileNotFoundError:
        return False, 0
    return stat.S_ISDIR(mode), size if stat.S_ISREG(mode) else 0


def _pc_folders(spool: Path, run_id: UUID) -> None:
    """`<spool>/robot/<run id>/` as 0700 folders of ours; a link or a file planted is refused."""
    spool.mkdir(parents=True, exist_ok=True)
    for path in (spool / "robot", _pc_run_dir(spool, run_id)):
        with contextlib.suppress(FileExistsError):
            path.mkdir(mode=PULL_DIR_MODE)
        if not _pc_stat(path)[0]:
            raise OSError("not a folder")
        path.chmod(PULL_DIR_MODE)


def _pc_open(path: Path, flags: int) -> int:
    """Open (or make, 0600) a file of ours, never through a link, never a file linked twice."""
    fd = os.open(path, flags | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, PULL_FILE_MODE)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise OSError("not a file of ours")
    os.fchmod(fd, PULL_FILE_MODE)
    return fd


def _pc_ends(raw: bytes, size: int) -> list[int]:
    """The verified ends a side file notes: ascending, within the `.part`; a bad line ends it."""
    ends: list[int] = []
    for line in raw.split(b"\n")[:PULL_SIDE_MAX]:
        end = int(line) if line.isdigit() and len(line) <= 10 else -1
        if end <= (ends[-1] if ends else 0) or end > size:
            break
        ends.append(end)
    return ends


class _PcPart:
    """One segment's `.part` and the side file of its verified ends."""

    def __init__(self, folder: Path, name: str) -> None:
        self.path = folder / f"{name}{_PC_PART}"
        self.held = self.entries = 0
        self.hasher = hashlib.sha256()
        self._fds: list[int] = []
        try:
            self._fds = [_pc_open(self.path, os.O_RDWR)]
            self._fds.append(_pc_open(folder / f"{name}{_PC_SIDE}", os.O_RDWR | os.O_APPEND))
            self._resume()
        except OSError:
            self.close()
            raise

    def _resume(self) -> None:
        """Back to the last verified end: unverified bytes go, the kept prefix is hashed."""
        part, side = self._fds
        ends = _pc_ends(os.pread(side, PULL_SIDE_MAX * 16, 0), os.fstat(part).st_size)
        self.held, self.entries = (ends[-1] if ends else 0), len(ends)
        os.ftruncate(part, self.held)
        os.ftruncate(side, 0)
        os.write(side, "".join(f"{end}\n" for end in ends).encode())
        if len(prefix := os.pread(part, self.held, 0)) != self.held:  # at most 17 MiB
            raise OSError("a short part")
        self.hasher.update(prefix)

    def append(self, data: bytes) -> None:
        part, side = self._fds
        view, offset = memoryview(data), self.held
        while view:
            written = os.pwrite(part, view, offset)
            view, offset = view[written:], offset + written
        self.hasher.update(data)
        self.held, self.entries = offset, self.entries + 1
        os.write(side, f"{offset}\n".encode())

    def reset(self) -> None:
        for fd in self._fds:
            os.ftruncate(fd, 0)
        self.held = self.entries = 0
        self.hasher = hashlib.sha256()

    def finish(self, final: Path) -> None:
        self.close()
        os.replace(self.path, final)

    def close(self) -> None:
        for fd in self._fds:
            with contextlib.suppress(OSError):
                os.close(fd)
        self._fds = []


def _pc_part(spool: Path, run_id: UUID, name: str) -> _PcPart:
    """The run's folders (again: a sweep may have removed the empty one), then the part."""
    _pc_folders(spool, run_id)
    return _PcPart(_pc_run_dir(spool, run_id), name)


async def _pc_off_loop[T](
    fn: Callable[..., T], *args: object, undo: Callable[[T], object] | None = None
) -> T:
    """`fn(*args)` in a thread; a cancel waits for it to end, `undo`es its answer, then raises."""
    task = asyncio.ensure_future(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({task})
        if undo is not None and not task.cancelled() and task.exception() is None:
            undo(task.result())
        raise


def _pc_unlink(path: Path, *, folder: bool = False) -> int:
    """1: removed; 0: gone already; -1: it stays (the unlink, or a folder's rmdir, refused)."""
    try:
        path.rmdir() if folder else path.unlink()
    except FileNotFoundError:
        return 0
    except OSError:
        return -1
    return 1


def _pc_groups(folder: Path) -> dict[str, list[tuple[Path, float]]] | None:
    """Each segment's files and their times; an entry a pull renames meanwhile is skipped.
    None: the folder could not be listed (EACCES, EIO), so what it holds stays."""
    groups: dict[str, list[tuple[Path, float]]] = {}
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                with contextlib.suppress(OSError):
                    touched = entry.stat(follow_symlinks=False).st_mtime
                    found = (Path(entry.path), touched)
                    groups.setdefault(entry.name.split(".")[0], []).append(found)
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    return groups


def _pc_sweep_dir(folder: Path, cutoff: float) -> tuple[int, int]:
    """Remove each segment's files whose newest is older than `cutoff`; then the folder when
    this emptied it or it is untouched since `cutoff` (a live pull's, between segments, is not).
    Answers the files removed and the files whose removal was refused; a folder it could not
    list, or (nothing else refused) could not remove, counts as one refused."""
    try:
        info = folder.lstat()
    except OSError:
        return 0, 0
    groups = _pc_groups(folder) if stat.S_ISDIR(info.st_mode) else {}
    if groups is None:
        return 0, 1
    old = [files for files in groups.values() if max(t for _, t in files) < cutoff]
    done = [_pc_unlink(path) for files in old for path, _ in files]
    removing = stat.S_ISDIR(info.st_mode) and (done.count(1) or info.st_mtime < cutoff)
    stays = bool(removing) and _pc_unlink(folder, folder=True) < 0
    return done.count(1), done.count(-1) or int(stays)


def drop_pull_parts(spool: Path, run_id: UUID) -> int:
    """Remove a run's files and folder (the run was deleted, or its pull stopped for good);
    answers the files it could not remove."""
    return _pc_sweep_dir(_pc_run_dir(spool, run_id), math.inf)[1]


def sweep_pull_parts(spool: Path) -> int:
    """Remove what `<spool>/robot/` left untouched for `PULL_PART_TTL_S`; answers the count."""
    root = spool / "robot"
    if not _pc_stat(root)[0]:
        return 0
    cutoff = time.time() - PULL_PART_TTL_S
    with os.scandir(root) as entries:
        runs = [Path(entry.path) for entry in entries if _PC_RUN.fullmatch(entry.name)]
    return sum(_pc_sweep_dir(folder, cutoff)[0] for folder in runs)


def pull_held_bytes(spool: Path, runs: Iterable[UUID]) -> int:
    """The bytes the pulls of `runs` hold on this disk (worker-thread code)."""
    total = 0
    for folder in (_pc_run_dir(spool, run_id) for run_id in runs):
        if _pc_stat(folder)[0]:
            with os.scandir(folder) as entries:
                total += sum(_pc_stat(Path(entry.path))[1] for entry in entries)
    return total


def _pc_listed_ok(run_id: UUID, got: lt.StreamerRecList, segments: list[lt.RecSegment]) -> bool:
    names, sizes = [s.name for s in segments], [s.size for s in segments]
    unique = len(set(names)) == len(names) <= lt.ROBOT_SEGMENTS
    named = all(_PC_NAME.fullmatch(name) for name in names)
    sized = all(0 <= size <= lt.ROBOT_SEGMENT_MAX for size in sizes)
    return got.run == run_id and unique and named and sized and sum(sizes) <= lt.ROBOT_RUN_CAP


# --- the pull -------------------------------------------------------------------------------
class RobotPull:
    """One run's pull over a `LinkControl` in `pull` mode; `run()` answers how it ended."""

    def __init__(
        self, control: LinkControl, *, run_id: UUID, spool: Path, budget: RecordingBudget,
        quota: PullQuota, filer: PullFiler,
        on_progress: Callable[[PullProgress], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:  # fmt: skip
        self._control, self._run, self._spool = control, run_id, spool
        self._budget, self._quota, self._filer = budget, quota, filer
        self._on_progress, self._clock, self._sleep = on_progress, clock, sleep
        self._folder, self._progress = _pc_run_dir(spool, run_id), PullProgress(0, 0, 0, 0)
        self._cancelled, self._digest_failures = False, 0
        self._next_ask, self._reported = -math.inf, -math.inf

    def cancel(self) -> None:
        """Stop the pull (R3): the robot keeps the rest, the laptop its parts (within the TTL)."""
        self._cancelled = True
        self._control.end("closed")

    async def run(self) -> PullResult:
        """Pull, file and confirm every listed segment. Never raises but for cancellation."""
        try:
            end = await self._ended()
            if end not in PULL_KEEPS:
                await self._drop()
        finally:
            await self._control.aclose()
        p = self._progress
        said = "robot_link.pull_end: run=%s end=%s segments=%s bytes=%s"
        logger.info(said, self._run, end, p.segments_done, p.bytes_done)
        return PullResult(p.segments_done, p.segments_total, p.bytes_done, p.bytes_total, end)

    async def _drop(self) -> None:
        """The run's files removed; one it could not remove stays for the sweep, and is said."""
        if failed := await _pc_off_loop(drop_pull_parts, self._spool, self._run):
            logger.warning("robot_link.pull_drop_failed: run=%s files=%s", self._run, failed)

    async def _ended(self) -> PullEndWord:
        try:
            await self._pull()
        except _PcStopError as exc:
            return exc.end
        except LinkEndedError as exc:
            return "cancelled" if self._cancelled else _PC_LINK_ENDS.get(exc.reason, "interrupted")
        except TimeoutError:
            return "interrupted"
        except Exception as exc:  # a disk error, or a caller's callable: the pull stops `failed`
            error = type(exc).__name__
            logger.warning("robot_link.pull_failed: run=%s error=%s", self._run, error)
            return "failed"
        return "cancelled" if self._cancelled else "done"

    async def _pull(self) -> None:
        await self._control.start()
        ask = lt.LinkRunAsk(op="rec_list", run=self._run)
        got = await self._control.ask(ask, lt.StreamerRecList)
        listed = sorted(got.segments, key=lambda segment: segment.name)
        if not _pc_listed_ok(self._run, got, listed):
            raise _PcStopError("refused")
        self._progress = PullProgress(0, len(listed), 0, sum(s.size for s in listed))
        for index, segment in enumerate(listed):
            await self._check_project(segment)
            final = self._folder / segment.name
            await self._fetch(segment, final)
            await self._file(index, segment, final)

    async def _check_project(self, segment: lt.RecSegment) -> None:
        """Filed bytes, plus held bytes, plus what this segment still needs, against the cap."""
        filed = await self._quota.filed_bytes()
        held = await _pc_off_loop(self._quota.held_bytes)
        mine = (await _pc_off_loop(_pc_stat, self._folder / f"{segment.name}{_PC_PART}"))[1]
        if filed + held + segment.size - min(mine, segment.size) > self._quota.cap:
            raise _PcStopError("project_cap")

    async def _fetch(self, segment: lt.RecSegment, final: Path) -> None:
        part = await _pc_off_loop(
            _pc_part, self._spool, self._run, segment.name, undo=_PcPart.close
        )
        self._digest_failures = 0
        try:  # every disk call through `_pc_off_loop`: no thread holds the part at `close`
            self._advance(part.held)
            await self._ranges(segment, part)
            while not hmac.compare_digest(part.hasher.hexdigest(), segment.sha256):
                self._digest_failed()
                self._advance(-part.held)
                await _pc_off_loop(part.reset)
                await self._ranges(segment, part)
            await _pc_off_loop(part.finish, final)
        finally:
            part.close()

    async def _ranges(self, segment: lt.RecSegment, part: _PcPart) -> None:
        while part.held < segment.size:
            n = min(lt.REC_READ_MAX, segment.size - part.held)
            await self._pace(n)
            ask = lt.LinkRecRead(run=self._run, name=segment.name, offset=part.held, n=n)
            got = await self._control.ask(ask, lt.StreamerRecData, timeout=lt.REC_READ_S)
            data = await self._checked(ask, got)
            if data is None:
                self._digest_failed()
                continue
            if self._budget.used + len(data) > self._budget.cap:
                raise _PcStopError("session_cap")
            if part.entries >= PULL_SIDE_MAX:
                raise _PcStopError("refused")
            await _pc_off_loop(part.append, data)
            self._budget.add(len(data))
            self._advance(len(data))

    async def _checked(self, ask: lt.LinkRecRead, got: lt.StreamerRecData) -> bytes | None:
        """The range's bytes, or None when its digest is not of them; anything else refused."""
        same = (got.run, got.name, got.offset) == (ask.run, ask.name, ask.offset)
        if not same or len(got.data) > 4 * ((ask.n + 2) // 3):
            raise _PcStopError("refused")
        try:
            data, matches = await asyncio.to_thread(_pc_decode, got.data, got.sha256)
        except ValueError:
            raise _PcStopError("refused") from None
        if matches and (not data or len(data) > ask.n):
            raise _PcStopError("refused")
        return data if matches else None

    def _digest_failed(self) -> None:
        self._digest_failures += 1
        if self._digest_failures > PULL_DIGEST_RETRIES:
            raise _PcStopError("digest")

    async def _pace(self, n: int) -> None:
        """Space the asks so their answers stay under the control client's budget (1.7)."""
        now = self._clock()
        start = max(self._next_ask, now)
        cost = (4 * ((n + 2) // 3) + _PC_LINE_SLACK) / PULL_PACE_BYTES_PER_S
        self._next_ask = start + max(cost, 1.0 / PULL_PACE_RECORDS_PER_S)
        if start > now:
            await self._sleep(start - now)

    async def _file(self, index: int, segment: lt.RecSegment, final: Path) -> None:
        """Hand the segment to the filer; `rec_done` only when the filer says it is filed."""
        filed: list[bool] = []

        async def confirm() -> None:
            done = lt.LinkRecDone(run=self._run, name=segment.name, sha256=segment.sha256)
            got = await self._control.ask(done, lt.StreamerRecDone)
            if got.run != self._run or got.name != segment.name:
                raise _PcStopError("refused")
            filed.append(got.removed)

        pulled = PulledSegment(self._run, segment.name, final, segment.size, segment.sha256, index)
        try:
            await self._filer(pulled, confirm)
        except (_PcStopError, LinkEndedError, TimeoutError):
            raise
        except Exception as exc:
            said = "robot_link.pull_filer_failed: run=%s segment=%s error=%s"
            logger.warning(said, self._run, index, type(exc).__name__)
            raise _PcStopError("converter_failed") from None
        if not filed:
            raise _PcStopError("cancelled" if self._cancelled else "converter_failed")
        for suffix in ("", _PC_SIDE):
            await _pc_off_loop(_pc_unlink, self._folder / f"{segment.name}{suffix}")
        self._progress = replace(self._progress, segments_done=self._progress.segments_done + 1)
        self._report()

    def _advance(self, n: int) -> None:
        self._progress = replace(self._progress, bytes_done=self._progress.bytes_done + n)
        self._report()

    def _report(self) -> None:
        """Progress to the caller, at most once every `PULL_PROGRESS_EVERY_S`."""
        now = self._clock()
        if self._on_progress is None or now - self._reported < PULL_PROGRESS_EVERY_S:
            return
        self._reported = now
        self._on_progress(self._progress)
