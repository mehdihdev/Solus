"""The robot's recordings on disk: the list, the ranged reads, done, delete, leftovers (P10-06).

`~/.solus/recordings/<run id>/` (0700): `meta.json`, closed segments `NNNNNN.mcap`, the open one
`NNNNNN.open` (never listed), `done.json` once the recording ended, `.lock` held while a streamer
records into it. Every name is opened under its folder's descriptor with `O_NOFOLLOW`. A run is
complete with `done.json` and no open segment. Nothing is removed except by `rec_done` (a
segment whose SHA-256 the laptop matched; the folder after its last, unless one records into
it or a crash left an open segment there, which was never copied) and `rec_delete` (the
person's Delete). `stream_part` answers the four `rec_*` ops (in `pull` mode too) and gives
the hello `rec_used` and at most 64 `leftovers`, oldest first.
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import re
import stat
from typing import Any

REC_READ_MAX = 512 * 1024  # one ranged read (1.2); its base64 line stays under 1 MiB
LEFTOVERS_MAX = 64  # leftover run folders the hello lists (1.2)
ROBOT_SEGMENTS = 1024  # segments a run lists (1.2)
ROBOT_SEGMENT_MAX = 17 * 1024 * 1024  # the largest segment the laptop takes (1.2)
SCAN_MAX, ENTRIES_MAX = 1024, 4 * ROBOT_SEGMENTS  # run folders looked at; names in one folder
META_MAX, HASH_CHUNK = 4096, 1024 * 1024
META, DONE, LOCK, OPEN_SUFFIX = "meta.json", "done.json", ".lock", ".open"
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
RUN_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
SEGMENT_PATTERN = re.compile(r"[0-9]{6}\.mcap")
_RS_PIECE = re.compile(r"[0-9]{6}\.(?:mcap|open)")  # what `rec_delete` counts as a segment
_RS_TEXTS = (
    ("run", RUN_PATTERN, "bad_run"), ("name", SEGMENT_PATTERN, "bad_name"),
    ("sha256", re.compile(r"[0-9a-f]{64}"), "bad_digest"),
)  # fmt: skip


class RecordingRefusedError(ValueError):
    """A `rec_*` line the robot will not answer; `word` is the error line's code."""

    def __init__(self, word: str) -> None:
        super().__init__(word)
        self.word = word


def release_fds(*fds: int | None) -> None:
    for fd in (fd for fd in fds if fd is not None and fd >= 0):
        os.close(fd)


def _rs_dir(name: str, dir_fd: int | None, loose: int = 0o077) -> int | None:
    """A directory of ours without the `loose` bits (under `dir_fd`: no link); else None."""
    flags = DIR_FLAGS if dir_fd is not None else DIR_FLAGS ^ os.O_NOFOLLOW
    try:
        fd = os.open(name, flags, dir_fd=dir_fd)
    except OSError:
        return None
    info = os.fstat(fd)
    if stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & loose:
        return fd
    os.close(fd)
    return None


def recordings_root(home: str, make: bool = False) -> int | None:
    """`~/.solus/recordings/` (made 0700 when asked), None if absent or unsafe (the relay's
    installer's rules: others may not write the home, nor group or others `~/.solus`)."""
    home_fd = _rs_dir(home, None, 0o002)
    solus = None if home_fd is None else _rs_dir(".solus", home_fd, 0o022)
    release_fds(home_fd)
    if solus is None:
        return None
    if make:
        with contextlib.suppress(OSError):
            os.mkdir("recordings", 0o700, dir_fd=solus)
    found = _rs_dir("recordings", solus)
    os.close(solus)
    return found


def open_run_folder(root_fd: int, run: str) -> int | None:
    return _rs_dir(run, root_fd) if RUN_PATTERN.fullmatch(run) else None


def _rs_names(dir_fd: int, most: int) -> list[str]:
    with os.scandir(dir_fd) as entries:
        return [entry.name for _, entry in zip(range(most), entries)]


def entry_stat(dir_fd: int, name: str) -> os.stat_result | None:
    """The name itself (a link is not followed); None when nothing has it."""
    try:
        return os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except OSError:
        return None


def run_segments(run_fd: int) -> list[tuple[str, int]]:
    """The closed segments `(name, size)` in name order: regular files of the grammar."""
    found = []
    for name in _rs_names(run_fd, ENTRIES_MAX):
        info = entry_stat(run_fd, name) if SEGMENT_PATTERN.fullmatch(name) else None
        if info is not None and stat.S_ISREG(info.st_mode) and info.st_size <= ROBOT_SEGMENT_MAX:
            found.append((name, info.st_size))
    return sorted(found)[:ROBOT_SEGMENTS]


def run_bytes(run_fd: int) -> int:
    """Every regular file's bytes in a run folder (what it holds on the disk)."""
    infos = [entry_stat(run_fd, name) for name in _rs_names(run_fd, ENTRIES_MAX)]
    return sum(i.st_size for i in infos if i is not None and stat.S_ISREG(i.st_mode))


def run_held(run_fd: int) -> bool:
    """True while a streamer records into this folder (its `.lock` is held)."""
    try:
        fd = os.open(LOCK, READ_FLAGS, dir_fd=run_fd)
    except OSError as exc:
        return not isinstance(exc, FileNotFoundError)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def run_unfinished(run_fd: int) -> bool:
    """True while the folder holds an open segment (a crash's last one: never copied)."""
    return any(n.endswith(OPEN_SUFFIX) for n in _rs_names(run_fd, ENTRIES_MAX))


def run_complete(run_fd: int) -> bool:
    names = _rs_names(run_fd, ENTRIES_MAX)
    done = entry_stat(run_fd, DONE) if DONE in names else None
    return done is not None and stat.S_ISREG(done.st_mode) and not run_unfinished(run_fd)


def recordings_used(root_fd: int) -> int:
    """Every run folder's bytes together (the total cap's measure)."""
    total = 0
    for name in _rs_names(root_fd, SCAN_MAX):
        run_fd = open_run_folder(root_fd, name)
        if run_fd is not None:
            total += run_bytes(run_fd)
            os.close(run_fd)
    return total


def _rs_open_segment(run_fd: int, name: str) -> tuple[int, int] | None:
    """`(fd, size)` of a closed segment, a regular file opened without following a link."""
    try:
        fd = os.open(name, READ_FLAGS, dir_fd=run_fd) if SEGMENT_PATTERN.fullmatch(name) else -1
    except OSError:
        return None
    info = os.fstat(fd) if fd >= 0 else None
    if info is not None and stat.S_ISREG(info.st_mode) and info.st_size <= ROBOT_SEGMENT_MAX:
        return fd, info.st_size
    release_fds(fd)
    return None


def segment_sha256(run_fd: int, name: str) -> str | None:
    opened = _rs_open_segment(run_fd, name)
    if opened is None:
        return None
    digest, at = hashlib.sha256(), 0
    try:
        while at < opened[1]:
            chunk = os.pread(opened[0], min(HASH_CHUNK, opened[1] - at), at)
            if not chunk:
                return None
            digest.update(chunk)
            at += len(chunk)
    finally:
        os.close(opened[0])
    return digest.hexdigest()


def remove_run_folder(root_fd: int, run: str, run_fd: int) -> int:
    """Every name in it (a link, never what it names), then the folder; the distinct segment
    files removed (a close cut short by a crash leaves `.open` and `.mcap` names of one file)."""
    removed: set[tuple[int, int]] = set()
    for name in _rs_names(run_fd, ENTRIES_MAX):
        info = entry_stat(run_fd, name)
        segment = (  # a closed segment, or the open one a crashed recorder left
            info is not None and stat.S_ISREG(info.st_mode) and _RS_PIECE.fullmatch(name)
        )
        if info is not None and not stat.S_ISDIR(info.st_mode):
            with contextlib.suppress(OSError):
                os.unlink(name, dir_fd=run_fd)
                removed |= {(info.st_dev, info.st_ino)} if segment else set()
    with contextlib.suppress(OSError):
        os.rmdir(run, dir_fd=root_fd)
    return len(removed)


def _rs_started(run_fd: int, run: str) -> int:
    """`meta.json`'s `started_us`, 0 when it is missing or not as the recorder writes it."""
    meta: Any = None
    with contextlib.suppress(OSError, ValueError, RecursionError):
        fd = os.open(META, READ_FLAGS, dir_fd=run_fd)
        try:
            meta = (
                json.loads(os.read(fd, META_MAX + 1)) if stat.S_ISREG(os.fstat(fd).st_mode) else 0
            )
        finally:
            os.close(fd)
    started = meta.get("started_us") if type(meta) is dict and meta.get("run") == run else None
    return started if type(started) is int and 0 <= started < 2**63 else 0


def _rs_check(req: dict[str, Any]) -> None:
    """The bounds the streamer's parser holds, held again here (defence in depth)."""
    for key, pattern, word in _RS_TEXTS:
        value = req.get(key, "" if key == "run" else None)
        if value is not None and (type(value) is not str or not pattern.fullmatch(value)):
            raise RecordingRefusedError(word)
    offset, n = req.get("offset", 0), req.get("n", 1)
    if type(offset) is not int or type(n) is not int or offset < 0 or not 1 <= n <= REC_READ_MAX:
        raise RecordingRefusedError("bad_range")


class RecordingsPart:
    """The streamer's recordings part (K20's seam). It holds no descriptor between lines."""

    ops = frozenset(("rec_list", "rec_read", "rec_done", "rec_delete"))

    def __init__(self, host: Any) -> None:
        self.home = host.home

    def answer(self, req: dict[str, Any]) -> dict[str, Any]:
        _rs_check(req)
        root = recordings_root(self.home)
        run_fd = None if root is None else open_run_folder(root, req["run"])
        try:
            return getattr(self, "_" + req["op"])(req, root, run_fd)  # type: ignore[no-any-return]
        finally:
            release_fds(run_fd, root)

    def _rec_list(self, req: dict[str, Any], _root: Any, run_fd: int | None) -> dict[str, Any]:
        listed: list[dict[str, Any]] = []
        for name, size in [] if run_fd is None else run_segments(run_fd):
            sha = segment_sha256(run_fd, name)  # type: ignore[arg-type]
            if sha is not None:
                listed.append({"name": name, "size": size, "sha256": sha})
        complete = run_fd is not None and run_complete(run_fd)
        return {"op": "rec_list", "run": req["run"], "segments": listed, "complete": complete}

    def _rec_read(self, req: dict[str, Any], _root: Any, run_fd: int | None) -> dict[str, Any]:
        opened = None if run_fd is None else _rs_open_segment(run_fd, req["name"])
        if opened is None:
            raise RecordingRefusedError("no_run" if run_fd is None else "no_segment")
        try:
            if req["offset"] > opened[1]:
                raise RecordingRefusedError("bad_range")
            data = os.pread(opened[0], req["n"], req["offset"])
        finally:
            os.close(opened[0])
        return {
            "op": "rec_data", "run": req["run"], "name": req["name"], "offset": req["offset"],
            "data": base64.b64encode(data).decode("ascii"),
            "sha256": hashlib.sha256(data).hexdigest(),
        }  # fmt: skip

    def _rec_done(self, req: dict[str, Any], root: Any, run_fd: int | None) -> dict[str, Any]:
        sha = None if run_fd is None else segment_sha256(run_fd, req["name"])
        removed = sha is not None and hmac.compare_digest(sha, req["sha256"])
        if removed:
            os.unlink(req["name"], dir_fd=run_fd)
            assert run_fd is not None  # a digest was read from it
            if not (run_segments(run_fd) or run_held(run_fd) or run_unfinished(run_fd)):
                remove_run_folder(root, req["run"], run_fd)
        return {"op": "rec_done", "run": req["run"], "name": req["name"], "removed": removed}

    def _rec_delete(self, req: dict[str, Any], root: Any, run_fd: int | None) -> dict[str, Any]:
        held = run_fd is None or run_held(run_fd)
        gone = 0 if held else remove_run_folder(root, req["run"], run_fd)  # type: ignore[arg-type]
        return {"op": "rec_deleted", "run": req["run"], "removed": gone}

    def facts(self) -> dict[str, Any]:
        """The hello's `rec_used` (every run folder) and `leftovers` (those none records into)."""
        rows: list[dict[str, Any]] = []
        root, used = recordings_root(self.home), 0
        for name in [] if root is None else _rs_names(root, SCAN_MAX):
            run_fd = open_run_folder(root, name)  # type: ignore[arg-type]
            if run_fd is not None:
                used += self._leftover(run_fd, name, rows)
                os.close(run_fd)
        release_fds(root)
        rows.sort(key=lambda row: (row["started_us"], row["run"]))
        return {"rec_used": used, "leftovers": rows[:LEFTOVERS_MAX]}

    def _leftover(self, run_fd: int, run: str, rows: list[dict[str, Any]]) -> int:
        size = run_bytes(run_fd)
        if not run_held(run_fd):
            rows.append({
                "run": run, "bytes": size, "segments": len(run_segments(run_fd)),
                "complete": run_complete(run_fd), "started_us": _rs_started(run_fd, run),
            })  # fmt: skip
        return size

    def fds(self) -> list[int]:
        return []

    def ready(self, fd: int) -> None:
        return None

    def opened(self, req: dict[str, Any], link: Any, run_dir: str) -> dict[str, Any]:
        return {"video": [], "taken": [], "refused": []}

    def counters(self) -> dict[str, Any]:
        return {}

    def close(self) -> None:
        return None


# The wiring seam's name (`streamer._st_parts` calls `recordings.stream_part(streamer)`).
stream_part = RecordingsPart
