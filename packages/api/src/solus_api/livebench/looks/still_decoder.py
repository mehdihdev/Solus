"""SOLUSDEV-330 P7-22 (spec 1.19; amendment B6): the decoder's parent, `ChildStillDecoder`.

Stills made by the sandboxed child (`decode_child`) in a work dir this parent made and holds; the
binary never runs here, its probe included; all the child leaves is untrusted (B6 a-g). No session
sweep follows the group kill (h): the child's filter refuses every new process before the binary
runs and a child whose filter did not install exits before the exec, so the group kill and the
wait are the whole end. `stderr.txt` is never read: only its size is logged."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import itertools
import json
import logging
import os
import signal
import stat
import sys
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Final, Literal
from uuid import UUID, uuid4

from solus_api.agent.vision.look_stills import fit_still
from solus_api.bridge.service import ImageRefusedError, checked_image
from solus_api.livebench.looks import decode_argv as da
from solus_api.livebench.looks import decode_child as dc
from solus_api.livebench.looks import look_types as lt
from solus_api.livebench.looks.look_types import DecodedStill, DecodeRefusal, DecodeRequest
from solus_api.livebench.runs.recording_writer import claim_spool

logger = logging.getLogger(__name__)

_SD_CHILD: Final = (sys.executable, "-I", "-m", "solus_api.livebench.looks.decode_child")
_SD_WALL_S: float = lt.DECODE_WALL_S  # read at each wait (a test patches it)
_SD_TICK_S, _SD_PROBE_RETRY_S = 0.25, 60.0
_SD_OUTPUT_BYTES: Final = lt.DECODE_MAX_STILLS * lt.LOOK_STILL_MAX_BYTES + 64 * 1024
_SD_MAX_FILES, _SD_DEPTH_MAX, _SD_DIR_MODE = 8, 256, 0o700
_SD_CONFINED_BYTES, _SD_VERSION_BYTES, _SD_STDERR = 256, 4 * 1024, "stderr.txt"
_SD_BLOCK_BYTES: Final = 512  # the unit of `st_blocks`, whatever the filesystem's block
_sd_now: Callable[[], float] = time.monotonic  # the probe's clock (a test patches it)
_SD_DIR_FLAGS: Final = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_SD_READ_FLAGS: Final = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_SD_NEW_FLAGS: Final = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
_SD_CONFINED_KEYS: Final = frozenset({"seccomp", "landlock", "landlock_abi"})
_SD_ABI_MAX: Final = 64
_SD_STALE_S: Final = 600.0  # a work dir older than this was left by a killed process (B10 c)
_SD_CHILDREN_MAX: Final = 2  # decoder children at once per decoder; the rest wait

Reason = Literal["unavailable", "too_long", "timed_out", "failed", "refused_output"]
Kind = Literal["solus", "other"]
Report = Mapping[str, object]
Listing = dict[str, os.stat_result]


class _SdRefusedError(Exception):
    """One check failed: its fixed name, and the reason it answers."""

    def __init__(self, check: str, reason: Reason = "refused_output") -> None:
        super().__init__(check)
        self.check, self.reason = check, reason


@dataclass(frozen=True, slots=True)
class _SdWork:
    """A work dir this parent made, held: every listing and read goes through `fd` (B6 c)."""

    path: Path
    fd: int
    ident: tuple[int, int]

    @classmethod
    def held(cls, path: Path) -> _SdWork:
        fd = os.open(path, _SD_DIR_FLAGS)
        info = os.fstat(fd)
        return cls(path, fd, (info.st_dev, info.st_ino))

    @staticmethod
    def allocated(info: os.stat_result) -> int:
        """A file's bytes as the disk holds them: its size, or its blocks when more (B6 a)."""
        return max(info.st_size, info.st_blocks * _SD_BLOCK_BYTES)

    def same(self) -> bool:
        """The path still names the directory held (not removed, moved, replaced or a link)."""
        with contextlib.suppress(OSError):
            info = os.lstat(self.path)
            return stat.S_ISDIR(info.st_mode) and (info.st_dev, info.st_ino) == self.ident
        return False

    def names(self, most: int | None = None) -> list[str]:
        """`most` names at most, by a new open of `fd` (each dup of `fd` shares one offset)."""
        fd = os.open(".", _SD_DIR_FLAGS, dir_fd=self.fd)
        try:
            with os.scandir(fd) as entries:
                return [entry.name for entry in itertools.islice(entries, most)]
        finally:
            os.close(fd)

    def listed(self, allowed: Mapping[str, int]) -> Listing:
        """Each entry by `lstat`: a name `allowed` names, this uid's regular file within its
        bound, 8 at most; else refused (B6 b). Only a file gone since the listing is skipped."""
        if not self.same():
            raise _SdRefusedError("directory")
        if len(names := self.names(_SD_MAX_FILES + 1)) > _SD_MAX_FILES:
            raise _SdRefusedError("files")
        found: Listing = {}
        for name in names:
            try:
                info = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            bound = allowed.get(name)
            if bound is None or not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise _SdRefusedError("directory")
            if info.st_size > bound:
                raise _SdRefusedError("size")
            found[name] = info
        return found

    def within(self, allowed: Mapping[str, int], limit: int) -> bool:
        """A tick: as `listed` wants it, `limit` bytes allocated at most; else over (B6 a)."""
        try:
            found = self.listed(allowed)
        except (OSError, _SdRefusedError):
            return False
        return sum(self.allocated(info) for info in found.values()) <= limit

    def used(self) -> int:
        return sum(self.allocated(os.lstat(n, dir_fd=self.fd)) for n in self.names())

    def read(self, name: str, found: Listing, cap: int) -> bytes:
        """`name` read once: this uid's single-link regular file, at most `cap` bytes (B6 d)."""
        if name not in found:
            raise _SdRefusedError("listed")
        try:
            with os.fdopen(os.open(name, _SD_READ_FLAGS, dir_fd=self.fd), "rb") as stream:
                info = os.fstat(stream.fileno())
                mine = info.st_uid == os.getuid() and info.st_nlink == 1
                if not (stat.S_ISREG(info.st_mode) and mine):
                    raise _SdRefusedError("file")
                data = stream.read(cap + 1)
        except OSError:
            raise _SdRefusedError("read") from None
        if len(data) > cap:
            raise _SdRefusedError("size")
        return data

    def remove(self) -> int:
        """Emptied, removed, the descriptor closed; `stderr.txt`'s size (-1: none); never raises."""
        errors = -1
        with contextlib.suppress(OSError):
            info = os.stat(_SD_STDERR, dir_fd=self.fd, follow_symlinks=False)
            errors = info.st_size if stat.S_ISREG(info.st_mode) else -1
        try:
            os.fchmod(self.fd, _SD_DIR_MODE)
            left = sum(_sd_tree(name, self.fd, 0) for name in self.names())
            if left == 0 and self.same():
                os.rmdir(self.path)
            elif left:
                logger.error("look decoder work dir left: left=%s", left)
            else:  # emptied, but the path names another directory now: never silent
                logger.error("look decoder work dir moved")
        except OSError as exc:
            logger.error("look decoder work dir kept: error=%s", type(exc).__name__)
        finally:
            os.close(self.fd)
        return errors


def _sd_tree(name: str, dir_fd: int, depth: int) -> int:
    """`name` removed, a link itself, a directory made 0700 first (B6 f); the entries left."""
    info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode):
        os.unlink(name, dir_fd=dir_fd)
        return 0
    if depth > _SD_DEPTH_MAX:
        return 1
    if info.st_uid == os.getuid():  # no link followed: one swapped in raises, its target untouched
        with contextlib.suppress(ValueError, NotImplementedError):
            os.chmod(name, _SD_DIR_MODE, dir_fd=dir_fd, follow_symlinks=False)
    fd = os.open(name, _SD_DIR_FLAGS, dir_fd=dir_fd)
    try:
        left = sum(_sd_tree(inner, fd, depth + 1) for inner in os.listdir(fd))
    finally:
        os.close(fd)
    if left == 0:
        os.rmdir(name, dir_fd=dir_fd)
    return left


def _sd_swept(looks_fd: int, name: str, stale_before: float) -> bool:
    """`name` removed when it is a `*.work` entry whose `lstat` mtime is older than the cut."""
    info = os.stat(name, dir_fd=looks_fd, follow_symlinks=False)
    if not name.endswith(".work") or info.st_mtime >= stale_before:
        return False
    return _sd_tree(name, looks_fd, 0) == 0


def _sd_sweep(looks: Path) -> None:
    """Work dirs a killed process left (B10 c): age alone decides, a live one is seconds old; no
    lock. Every entry through a descriptor of `looks/` (no link followed); never raises."""
    removed, stale_before = 0, time.time() - _SD_STALE_S
    try:
        fd = os.open(looks, _SD_DIR_FLAGS)
    except FileNotFoundError:
        fd = -1  # no looks/ yet: nothing to sweep
    except OSError as exc:
        logger.error("look decoder sweep failed: error=%s", type(exc).__name__)
        return
    try:
        for name in os.listdir(fd) if fd >= 0 else ():
            try:
                removed += _sd_swept(fd, name, stale_before)
            except OSError as exc:
                logger.error("look decoder sweep failed: error=%s", type(exc).__name__)
    finally:
        if fd >= 0:
            os.close(fd)
    logger.info("look decoder work dirs swept: removed=%s", removed)


def _sd_make(spool: Path, files: Mapping[str, bytes]) -> _SdWork:
    """`<spool>/looks/<uuid>.work` (0700, never an existing path), held, with `files` in it."""
    claim_spool(spool)
    looks = spool / "looks"
    looks.mkdir(mode=_SD_DIR_MODE, exist_ok=True)
    claim_spool(looks, create=False)
    os.mkdir(path := looks / f"{uuid4()}.work", _SD_DIR_MODE)
    work = _SdWork.held(path)
    try:
        for name, data in files.items():
            with os.fdopen(os.open(name, _SD_NEW_FLAGS, 0o600, dir_fd=work.fd), "wb") as out:
                out.write(data)
    except BaseException:
        work.remove()
        raise
    return work


def _sd_allowed(count: int | None) -> dict[str, int]:
    """Each name the work dir may hold, with its size bound (`count` None: the probe)."""
    allowed = {dc.REQUEST_FILE: dc.REQUEST_MAX_BYTES, _SD_STDERR: lt.DECODE_FILE_BYTES}
    allowed[dc.CONFINED_FILE] = _SD_CONFINED_BYTES
    if count is None:
        return allowed | {dc.VERSION_FILE: _SD_VERSION_BYTES}
    stills = dict.fromkeys(da.OUTPUT_NAMES[:count], lt.LOOK_STILL_MAX_BYTES)
    return allowed | {da.INPUT_NAME: lt.DECODE_MAX_INPUT_BYTES} | stills


def _sd_ended(work: _SdWork, code: int, allowed: Mapping[str, int]) -> tuple[Listing, Report]:
    """The listing and `confined.json` (the filter and Landlock, ABI 1..64), exit 0, else `failed`;
    a child that refused to run (no filter, no Landlock, root): `unavailable` with its word."""
    found = work.listed(allowed)
    if dc.CONFINED_FILE not in found:
        if (word := dc.UNAVAILABLE_EXITS.get(code)) is not None:
            raise _SdRefusedError(word, "unavailable")
        raise _SdRefusedError("unconfined", "failed")
    try:
        report = json.loads(work.read(dc.CONFINED_FILE, found, _SD_CONFINED_BYTES))
    except ValueError:
        raise _SdRefusedError("confined", "failed") from None
    shaped = isinstance(report, dict) and set(report) == _SD_CONFINED_KEYS
    abi = report["landlock_abi"] if shaped else None
    fit = shaped and report["seccomp"] is True and report["landlock"] is True
    if not (fit and type(abi) is int and 1 <= abi <= _SD_ABI_MAX) or code != 0:
        raise _SdRefusedError("exit" if fit else "confined", "failed")
    return found, report


def _sd_still(raw: bytes, request: DecodeRequest, at_us: int) -> DecodedStill:
    """A JPEG whose header is within the asked size (before any pixel, B6 e), re-encoded."""
    try:
        media, width, height = checked_image(raw)
    except ImageRefusedError:
        raise _SdRefusedError("image") from None
    if media != "image/jpeg" or width > request.max_width or height > request.max_height:
        raise _SdRefusedError("image")
    bounds = {"max_width": request.max_width, "max_height": request.max_height}
    fitted = fit_still(raw, **bounds, max_bytes=lt.LOOK_STILL_MAX_BYTES, at_us=at_us)
    if fitted is None:
        raise _SdRefusedError("image")
    return DecodedStill(at_us=at_us, jpeg=fitted.jpeg, width=fitted.width, height=fitted.height)


def _sd_decoded(
    work: _SdWork, code: int, *, request: DecodeRequest, indices: tuple[int, ...]
) -> tuple[Report, tuple[DecodedStill, ...]]:
    """One still per wanted time; `out_NN.jpg` is the NNth distinct frame index, in order."""
    distinct = sorted(set(indices))
    found, report = _sd_ended(work, code, _sd_allowed(len(distinct)))
    names = da.OUTPUT_NAMES[: len(distinct)]
    if any(name not in found for name in names):
        raise _SdRefusedError("stills", "failed")
    cap = lt.LOOK_STILL_MAX_BYTES
    raws = {i: work.read(n, found, cap) for i, n in zip(distinct, names, strict=True)}
    pairs = zip(indices, request.want_us, strict=True)
    return report, tuple(_sd_still(raws[i], request, at_us) for i, at_us in pairs)


def _sd_probed(work: _SdWork, code: int) -> tuple[Report, Kind]:
    """Solus's build when the version text's first line carries its tag; else another build."""
    found, report = _sd_ended(work, code, _sd_allowed(None))
    if dc.VERSION_FILE not in found:
        raise _SdRefusedError("version", "failed")
    text = work.read(dc.VERSION_FILE, found, _SD_VERSION_BYTES).decode("utf-8", "replace")
    first = text.splitlines()[0] if text else ""
    return report, "solus" if da.is_solus_build(first) else "other"


async def _sd_start(argv: Sequence[str], work: _SdWork, binary: Path) -> asyncio.subprocess.Process:
    """The child: argv only, its own session, three environment names, nothing inherited (B6 g)."""
    errors = os.open(_SD_STDERR, _SD_NEW_FLAGS, 0o600, dir_fd=work.fd)
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": str(work.path)}
    devnull = asyncio.subprocess.DEVNULL
    try:
        return await asyncio.create_subprocess_exec(
            *argv, str(work.path), str(binary), stdin=devnull, stdout=devnull, stderr=errors,
            cwd=work.path, env=env, start_new_session=True,
        )  # fmt: skip
    finally:
        os.close(errors)


def _sd_watch(work: _SdWork, allowed: Mapping[str, int], limit: int, stop: Event) -> bool:
    """In one thread: True once a tick (every 0.25 s) finds the work dir past its bound."""
    while not stop.wait(_SD_TICK_S):
        if not work.within(allowed, limit):
            return True
    return False


async def _sd_wait(
    process: asyncio.subprocess.Process, work: _SdWork, allowed: Mapping[str, int], limit: int
) -> int | DecodeRefusal:
    """The child's exit code, or the bound it passed first; the watch's thread stopped, ended."""
    stop = Event()
    waiting = asyncio.ensure_future(process.wait())
    watching = asyncio.ensure_future(asyncio.to_thread(_sd_watch, work, allowed, limit, stop))
    try:
        done, _ = await asyncio.wait(
            (waiting, watching), timeout=_SD_WALL_S, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        waiting.cancel()
        stop.set()
        await _sd_shielded(watching)
    over: Reason = "refused_output" if watching in done else "timed_out"
    return waiting.result() if waiting in done else DecodeRefusal(over)


async def _sd_finish(process: asyncio.subprocess.Process | None, work: _SdWork) -> int:
    """The child's group killed (while it runs) and waited for, then the work dir removed."""
    if process is not None:
        # accepted residual (B10 d): the event loop's watcher reaps the child, so between that
        # reap and this check its pid could in theory be reused by another process's group
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
        await process.wait()
    return await asyncio.to_thread(work.remove)


async def _sd_shielded[T](ending: Awaitable[T]) -> T:
    """`ending` to its end; a cancellation that arrives meanwhile is re-raised after it (B6 f)."""
    task = asyncio.ensure_future(ending)
    cancelled: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            cancelled = exc
    if cancelled is not None:
        raise cancelled
    return task.result()


class ChildStillDecoder:
    """1.19's `StillDecoder` on a named binary; never raises. `child_argv`: a test seam only."""

    def __init__(
        self, binary: Path | None, spool: Path, *, dev: bool, child_argv: Sequence[str] = _SD_CHILD
    ) -> None:
        self._binary, self._spool, self._dev = binary, spool, dev
        self._child_argv = tuple(child_argv)
        self._kind: Kind | None = None
        self._probed_at: float | None = None
        self._probing = asyncio.Lock()
        self._children = asyncio.Semaphore(_SD_CHILDREN_MAX)
        self._warned = self._told_confined = self._swept = False

    async def decode(self, request: DecodeRequest) -> lt.DecodeAnswer:
        try:
            return await self._decode(request)
        except Exception as exc:  # never raises (a cancellation is no `Exception`): one log line
            run, error = request.scope.run_id, type(exc).__name__
            logger.warning("look decoder failed: run=%s error=%s", run, error)
            return DecodeRefusal("failed")

    async def _decode(self, request: DecodeRequest) -> lt.DecodeAnswer:
        if (binary := self._binary) is None or not da.runnable_binary(binary):
            return DecodeRefusal("unavailable")
        if (refusal := da.request_refusal(request)) is not None:
            return refusal
        if not await self._usable(binary):
            return DecodeRefusal("unavailable")
        indices = da.wanted_frames(request.units, request.want_us)
        kept = sorted(set(indices))
        asked = da.request_json("decode", kept, request.max_width, request.max_height)
        files = {da.INPUT_NAME: b"".join(u.payload for u in request.units), dc.REQUEST_FILE: asked}
        check = functools.partial(_sd_decoded, request=request, indices=indices)
        return await self._run(binary, files, len(kept), check, request.scope.run_id)

    async def _usable(self, binary: Path) -> bool:
        """The probe's answer, kept; a failure retried at most once a minute; `dev` builds: dev."""
        async with self._probing:
            due = self._probed_at is None or _sd_now() - self._probed_at >= _SD_PROBE_RETRY_S
            if self._kind is None and due:
                self._probed_at = _sd_now()
                files = {dc.REQUEST_FILE: da.request_json("version", (), 0, 0)}
                answer = await self._run(binary, files, None, _sd_probed, None)
                self._kind = None if isinstance(answer, DecodeRefusal) else answer
        if self._kind == "other" and self._dev and not self._warned:
            self._warned = True
            logger.warning("look decoder is a development build")
        return self._kind == "solus" or (self._kind == "other" and self._dev)

    async def _run[T](
        self, binary: Path, files: Mapping[str, bytes], count: int | None,
        check: Callable[[_SdWork, int], tuple[Report, T]], run: UUID | None,
    ) -> T | DecodeRefusal:  # fmt: skip
        """`_child` under the bound of children at once; the first one (decode or probe) of this
        decoder sweeps what a killed process left first, in a thread."""
        async with self._children:
            if not self._swept:
                self._swept = True
                await asyncio.to_thread(_sd_sweep, self._spool / "looks")
            return await self._child(binary, files, count, check, run)

    async def _child[T](
        self, binary: Path, files: Mapping[str, bytes], count: int | None,
        check: Callable[[_SdWork, int], tuple[Report, T]], run: UUID | None,
    ) -> T | DecodeRefusal:  # fmt: skip
        """One child in a fresh work dir: started, watched, ended, its answer checked."""
        work = _sd_make(self._spool, files)
        process: asyncio.subprocess.Process | None = None
        ended: int | DecodeRefusal | None = None
        try:
            limit = work.used() + _SD_OUTPUT_BYTES
            process = await _sd_start(self._child_argv, work, binary)
            ended = await _sd_wait(process, work, _sd_allowed(count), limit)
            if isinstance(ended, DecodeRefusal):
                return ended
            # the check's thread cannot be cancelled: the work dir is removed only after it ended
            report, answer = await _sd_shielded(asyncio.to_thread(check, work, ended))
        except _SdRefusedError as exc:
            logger.warning("look decoder output refused: run=%s check=%s", run, exc.check)
            return DecodeRefusal(exc.reason)
        finally:
            errors = await _sd_shielded(_sd_finish(process, work))
            code = ended if isinstance(ended, int) else None
            bound = ended.reason if isinstance(ended, DecodeRefusal) else None
            ending = "look decoder ended: run=%s exit_code=%s bound=%s stderr_bytes=%s"
            logger.info(ending, run, code, bound, errors)
        if not self._told_confined:
            self._told_confined = True
            confined = "look decoder confined: landlock=%s landlock_abi=%s"
            logger.info(confined, report["landlock"], report["landlock_abi"])
        return answer
