"""SOLUSDEV-330 P6-11 (P6 spec 1.7, amendments C1, C4): the parent converter. It makes `out`,
starts the child (argv only, six environment names, own session), bounds it by the wall clock and
a fail-closed watch of `out` and `work` by identity, ends its group past a bound or on cancellation
and its session at any exit, and validates (and hashes) all it wrote as untrusted, in a thread,
telemetry bounded before any chunk is opened. Its stderr is never read."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import io
import itertools
import logging
import operator
import os
import re
import signal
import stat
import struct
import sys
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Self
from uuid import UUID, uuid5

import zstandard
from mcap.reader import SeekingReader
from pydantic import TypeAdapter, ValidationError, model_validator

from solus_api.connectors.contracts import FrozenModel
from solus_api.livebench import child_cage as cg
from solus_api.livebench.recordings import convert_cage as ck
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings import sensor_segments as ss
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import video_frames as vf
from solus_api.livebench.runs.models import RunManifest, parse_manifest
from solus_api.livebench.runs.recording_reader import ReadTally, iter_segment
from solus_api.livebench.runs.recording_writer import claim_spool

logger = logging.getLogger(__name__)

_CV_RESULT: Final = "result.json"
_CV_MANIFEST: Final = "manifest.json"
_CV_STDERR: Final = "stderr.txt"
#: a segment the child writes: `<run id>-NNNNN.mcap` (telemetry) or `<run id>-sNNN-NNNNN.mcap`
_CV_SEGMENT: Final = re.compile(r"^([0-9a-f-]{36})-(s[0-9]{3}-)?[0-9]{5}\.mcap$")
_CV_EXIT_CONVERTED: Final = 0  # convert_child.EXIT_CONVERTED (not imported: it loads the adapter)
_CV_EXIT_REFUSED: Final = 3  # convert_child.EXIT_REFUSED
_CV_DIR_MODE: Final = 0o700
_CV_FILE_MODE: Final = 0o600
_CV_READ_FLAGS: Final = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_CV_DIR_FLAGS: Final = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_CV_STDERR_FLAGS: Final = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
_CV_CHUNK_OPCODE: Final = b"\x06"
_CV_CHUNK_SIZE_AT: Final = 25  # past opcode, length, start, end: uncompressed size (u64), CRC (u32)
_CV_CHUNK_WORD_AT: Final = 37  # compression (u32 length, then the word), records (u64 length, ...)
_CV_COMPRESSIONS: Final = (b"", b"zstd")  # the run reader bounds no other decompression
_CV_UNSIZED: Final = -1  # zstandard.frame_content_size: the frame's header states no size
_CV_KEY: Final = operator.attrgetter("chunk_start_offset", "chunk_length", "uncompressed_size")
_CV_PROC: Final = Path("/proc")
_CV_SESSION_FIELD: Final = 3  # after the last ')' of /proc/<n>/stat: state, ppid, pgrp, session
_CV_ZOMBIE: Final = b"Z"  # the state of a process that is dead already (no member)
_CV_SWEEP_PASSES: Final = 5  # the sweep's passes at most (C4(c)) ...
_CV_SWEEP_SECONDS: Final = 2.0  # ... and its time at most
_CV_BLOCK_BYTES: Final = 512  # the unit of `st_blocks` (POSIX), whatever the filesystem's block
_CvPlace = tuple[Path, tuple[int, int]]  # a directory and its (device, inode) when it was made
_CV_JPEG: Final = b"\xff\xd8\xff"
_CV_PNG: Final = b"\x89PNG\r\n\x1a\n"
_CV_COUNT_BYTES: Final = 4
_CV_SCAN_LAYOUT: Final = (12, 4)  # angle_min, angle_increment, count; then 4 bytes a range
_CV_POINTS_LAYOUT: Final = (4, 12)  # count; then 12 bytes a point
_CV_ENCODINGS: Final = {  # any other codec the models let through is `avc1.*`: H.264's encoding
    "image/jpeg": ss.IMAGE_MESSAGE_ENCODING, "image/png": ss.IMAGE_MESSAGE_ENCODING,
    "solus.scan": ss.SCAN_MESSAGE_ENCODING, "solus.points": ss.POINTS_MESSAGE_ENCODING,
}  # fmt: skip


@dataclass(frozen=True)
class Converted:
    """A child's run, validated: its result, manifest (provisional ids), directory, and the SHA-256
    (hex) of the bytes validated per file name: a filer stores only bytes of that hash (C1(d))."""

    result: it.ConvertResult
    manifest: RunManifest
    out_dir: Path
    digests: Mapping[str, str]


@dataclass(frozen=True)
class ImportFailure:
    """Why a conversion gave no run; `limit` only with `limit_exceeded`."""

    reason: it.ImportReason
    limit: it.ImportLimit | None = None


_CV_OVER: Final = ImportFailure("limit_exceeded", "file_size")
_CV_LATE: Final = ImportFailure("timed_out")
#: the child's soft CPU bound sends SIGXCPU (convert_child `_CC_BOUNDS`), which ends it by that
#: signal: the one end the parent reads as the CPU limit (a SIGKILL may be memory or anything)
_CV_EXIT_CPU: Final = -signal.SIGXCPU
_CV_CPU: Final = ImportFailure("limit_exceeded", "cpu")


class _CvRefusal(FrozenModel):
    """A child's exit-3 `result.json`: its reason and limit, nothing else."""

    reason: it.ImportReason
    limit: it.ImportLimit | None

    @model_validator(mode="after")
    def _as_a_refusal_states(self) -> Self:
        if self.limit is not None and self.reason != "limit_exceeded":
            raise ValueError("a refusal names a limit only with limit_exceeded")
        return self


_CV_CHECKS: Final = frozenset({
    "directory", "files", "size", "listed", "read", "ids", "sensor_device", "channels",
    "sensor_kind", "totals", "telemetry", "deadline", "sensor", "result", "manifest", "refusal",
})  # fmt: skip


class _CvRefusedError(Exception):
    """One check of the child's output failed; its one argument is the check's fixed name."""


@contextlib.contextmanager
def _cv_stage(check: str) -> Iterator[None]:
    """Any failure inside is the check `check`; its text, which may quote a file, goes nowhere."""
    try:
        yield
    except _CvRefusedError:
        raise
    except Exception:  # hostile bytes raise many unrelated types
        raise _CvRefusedError(check) from None


def _cv_log_refused(run_id: UUID, exc: _CvRefusedError) -> None:
    """The check's fixed name, from the closed set the parent's own checks raise ("other" else:
    no word the child's output could have shaped reaches the log)."""
    check = exc.args[0] if exc.args and exc.args[0] in _CV_CHECKS else "other"
    logger.warning("recording output refused: run=%s check=%s", run_id, check)


def _cv_bound(name: str, run_id: UUID) -> int | None:
    """The size bound of a name the child may write; None for any other name."""
    if name in (_CV_RESULT, _CV_MANIFEST):
        return it.CHILD_RESULT_MAX_BYTES if name == _CV_RESULT else it.CHILD_MANIFEST_MAX_BYTES
    match = _CV_SEGMENT.fullmatch(name)
    return it.CHILD_FILE_BYTES if match is not None and match.group(1) == str(run_id) else None


def _cv_place(path: Path) -> _CvPlace:
    """`path` with the identity it has now (a directory the parent has just made)."""
    info = os.lstat(path)
    return path, (info.st_dev, info.st_ino)


@contextlib.contextmanager
def _cv_held(place: _CvPlace) -> Iterator[int]:
    """A descriptor of `place` while it is that directory (no link, not moved or remade), closed
    after; else the check `directory` (C4(b))."""
    with _cv_stage("directory"):
        fd = os.open(place[0], _CV_DIR_FLAGS)
    try:
        with _cv_stage("directory"):
            info = os.fstat(fd)
        if (info.st_dev, info.st_ino) != place[1]:
            raise _CvRefusedError("directory")
        yield fd
    finally:
        os.close(fd)


def _cv_bytes(info: os.stat_result) -> int:
    """A file's bytes as the disk holds them: its size, or its blocks when more (C5(c): fallocate
    with KEEP_SIZE allocates blocks while the size stays 0, and the file size limit lets it)."""
    return max(info.st_size, info.st_blocks * _CV_BLOCK_BYTES)


def _cv_scan(fd: int, run_id: UUID) -> dict[str, int]:
    """Each file's `lstat` size: few enough, the child's names, ours, regular, within bounds."""
    with _cv_stage("directory"), os.scandir(fd) as entries:
        listed = list(itertools.islice(entries, it.CHILD_OUTPUT_MAX_FILES + 1))
    if len(listed) > it.CHILD_OUTPUT_MAX_FILES:
        raise _CvRefusedError("files")
    sizes: dict[str, int] = {}
    for entry in listed:
        with _cv_stage("directory"):
            info = entry.stat(follow_symlinks=False)
        bound = _cv_bound(entry.name, run_id)
        if bound is None or not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise _CvRefusedError("directory")
        if _cv_bytes(info) > bound:
            raise _CvRefusedError("size")
        sizes[entry.name] = info.st_size
    return sizes


def _cv_read(
    fd: int, name: str, sizes: dict[str, int], digests: dict[str, str] | None = None
) -> bytes:
    """One scanned file, opened by name under `fd`, whole: still the child's single-link regular
    file of its scanned size (C4(d)). Hashed into `digests`; a second read must hash the same."""
    if name not in sizes:
        raise _CvRefusedError("listed")
    flags = _CV_READ_FLAGS
    with _cv_stage("read"), os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as stream:
        info = os.fstat(stream.fileno())
        if info.st_uid != os.getuid() or info.st_nlink != 1:
            raise _CvRefusedError("directory")  # the scan's own refusal
        if not stat.S_ISREG(info.st_mode) or info.st_size != sizes[name]:
            raise _CvRefusedError("read")
        data = stream.read(sizes[name] + 1)
    if len(data) != sizes[name]:
        raise _CvRefusedError("read")
    if digests is not None:
        digest = hashlib.sha256(data).hexdigest()
        if digests.setdefault(name, digest) != digest:
            raise _CvRefusedError("read")
    return data


def _cv_listed(result: it.ConvertResult, sizes: dict[str, int]) -> None:
    """Every segment file is listed once, as its kind, with its size; nothing else is there."""
    stated = [(s.file, s.bytes, False) for s in result.segments]
    stated += [(s.segment.file, s.segment.bytes, True) for s in result.sensors]
    files = {file for file, _bytes, _sensor in stated}
    present = set(sizes) - {_CV_RESULT, _CV_MANIFEST}
    if len(files) != len(stated) or files != present:
        raise _CvRefusedError("listed")
    for file, size, is_sensor in stated:
        if sizes[file] != size or ("-s" in file) != is_sensor:  # a run id is hex: no `-s`
            raise _CvRefusedError("listed")


def _cv_ids(result: it.ConvertResult, manifest: RunManifest, run_id: UUID) -> None:
    """The manifest's provisional ids are the `uuid5` of the files listed, in their order."""
    files = [s.file for s in result.segments] + [s.segment.file for s in result.sensors]
    ids = [s.artifact_id for s in manifest.segments] + [s.artifact_id for s in manifest.sensors]
    same = ids == [uuid5(run_id, file) for file in files]
    if not same or len(manifest.segments) != len(result.segments):
        raise _CvRefusedError("ids")


def _cv_devices(result: it.ConvertResult, manifest: RunManifest) -> None:
    """Every sensor row's device is one of the run's devices, a channel of the row's kind; the
    channels are those devices."""
    devices = set(manifest.devices)
    rows = [s.device_id for s in result.sensors] + [s.device_id for s in manifest.sensors]
    if not devices.issuperset(rows):
        raise _CvRefusedError("sensor_device")
    channels = [channel.device_id for channel in result.channels]
    if sorted(channels) != sorted(manifest.devices) or len(devices) != len(channels):
        raise _CvRefusedError("channels")
    # a camera or lidar row names a device of that kind (never trusted to the child's parsers)
    kinds = {channel.device_id: channel.kind for channel in result.channels}
    stated = [(s.device_id, s.kind) for s in result.sensors]
    stated += [(s.device_id, s.kind) for s in manifest.sensors]
    if any(kinds[device] != kind for device, kind in stated):
        raise _CvRefusedError("sensor_kind")


def _cv_totals(result: it.ConvertResult, devices: frozenset[str]) -> None:
    """P5b's ledger, when kept: distinct run devices whose bytes sum to the sensors' bytes."""
    if result.sensor_devices is None:
        return
    names = [entry.device_id for entry in result.sensor_devices]
    total = sum(entry.bytes for entry in result.sensor_devices)
    distinct = len(set(names)) == len(names) and devices.issuperset(names)
    if not distinct or total != sum(sensor.segment.bytes for sensor in result.sensors):
        raise _CvRefusedError("totals")


def _cv_chunk_record(data: bytes, at: int) -> tuple[int, bytes, memoryview, int]:
    """The chunk record at `at` by its own header: uncompressed size, compression word, records,
    own length; each inside the record, the record inside `data` (`struct.error` past `data`)."""
    end = at + 9 + struct.unpack_from("<Q", data, at + 1)[0]
    (declared,) = struct.unpack_from("<Q", data, at + _CV_CHUNK_SIZE_AT)
    word_at = at + _CV_CHUNK_WORD_AT + 4
    word_end = word_at + struct.unpack_from("<I", data, at + _CV_CHUNK_WORD_AT)[0]
    records_end = word_end + 8 + struct.unpack_from("<Q", data, word_end)[0]
    if data[at : at + 1] != _CV_CHUNK_OPCODE or records_end > end or end > len(data):
        raise _CvRefusedError("telemetry")
    return declared, data[word_at:word_end], memoryview(data)[word_end + 8 : records_end], end - at


def _cv_chunk_fits(data: bytes, index: Any) -> tuple[str, int]:
    """The word and declared size of the chunk `index` names, if as long as `index` states and
    bounded (C4(a)): none, or zstd whose frame states no size or the declared one (C1(a))."""
    declared, word, records, length = _cv_chunk_record(data, index.chunk_start_offset)
    most = max(declared, index.uncompressed_size)
    bounded = word in _CV_COMPRESSIONS and most <= it.TELEMETRY_CHUNK_MAX_BYTES
    if not bounded or length != index.chunk_length:
        raise _CvRefusedError("telemetry")
    sized = zstandard.frame_content_size(records) if word else len(records)
    if sized != declared and not (word and sized == _CV_UNSIZED):
        raise _CvRefusedError("telemetry")
    return word.decode(), most


def _cv_declared(data: bytes) -> int:
    """A telemetry segment's declared bytes before compression, no chunk opened: few chunks, each
    fitting, their sum bounded; the reader's own summary lists exactly those (`vf._vf_agreed`)."""
    indexes = vf._vf_chunk_indexes(data)
    if len(indexes) > it.TELEMETRY_SEGMENT_MAX_CHUNKS:
        raise _CvRefusedError("telemetry")
    fits = [(_CV_KEY(index), *_cv_chunk_fits(data, index)) for index in indexes]
    total = sum(most for _key, _word, most in fits)
    summary = SeekingReader(io.BytesIO(data), record_size_limit=vf._VF_RECORD_LIMIT).get_summary()
    listed = [] if summary is None else summary.chunk_indexes
    agreed = [(_CV_KEY(i), i.compression) for i in listed] == [f[:2] for f in fits]
    if not agreed or total > rt.SEGMENT_MAX_UNCOMPRESSED_BYTES + it.TELEMETRY_CHUNK_MAX_BYTES:
        raise _CvRefusedError("telemetry")
    return total


def _cv_in_time(start: float) -> None:
    """The check `deadline` once the validation began `it.CHILD_CHECK_SECONDS` ago (C5(b)), the
    bound read now; called before each segment of both passes, so none is opened past it."""
    if time.monotonic() - start >= it.CHILD_CHECK_SECONDS:
        raise _CvRefusedError("deadline")


def _cv_bounded(
    fd: int, files: list[str], sizes: dict[str, int], seen: dict[str, str], start: float
) -> None:
    """Every telemetry segment's bounds and their sum, before any chunk is opened (C4(a))."""
    total, most = 0, it.IMPORT_MAX_UNCOMPRESSED_BYTES + rt.SEGMENT_MAX_UNCOMPRESSED_BYTES
    for file in files:
        _cv_in_time(start)
        data = _cv_read(fd, file, sizes, seen)
        with _cv_stage("telemetry"):
            total += _cv_declared(data)
        if total > most + it.TELEMETRY_CHUNK_MAX_BYTES:
            raise _CvRefusedError("telemetry")


def _cv_telemetry(data: bytes, segment: it.ConvertedSegment, devices: frozenset[str]) -> None:
    """Re-read by the run reads' own reader, bounded (`_cv_bounded`): each a run device's packet."""
    tally = ReadTally()
    with _cv_stage("telemetry"):
        packets = iter_segment(data, devices=devices, placed=frozenset(), tally=tally)
        count = sum(1 for _packet in packets)
    left_out = tally.undecodable + tally.mismatched + tally.skipped_topics
    if count != segment.message_count or left_out:
        raise _CvRefusedError("telemetry")


def _cv_guarded(data: bytes) -> Iterator[tuple[Any, Any]]:
    """(channel, message) pairs behind the frames guard's checks (P6-16's `guarded_messages`)."""
    indexes = vf._vf_chunk_indexes(data)
    for index in indexes:
        vf._vf_plain(data, index)
    reader = SeekingReader(io.BytesIO(data), record_size_limit=vf._VF_RECORD_LIMIT)
    vf._vf_agreed(reader, indexes)
    for _schema, channel, message in reader.iter_messages(log_time_order=True):
        yield channel, message


def _cv_counted(data: bytes, head: int, each: int, most: int) -> bool:
    """A scan or cloud: its count (the head's last 4 bytes) within `most`, its length exact."""
    if len(data) < head:
        return False
    count = int.from_bytes(data[head - _CV_COUNT_BYTES : head], "little")
    return count <= most and len(data) == head + each * count


def _cv_picture(data: bytes, codec: str) -> bool:
    """A codec byte that names the row's codec, then a picture of that codec within its bound."""
    magic = _CV_JPEG if codec == "image/jpeg" else _CV_PNG
    stored = ss.IMAGE_CODECS.get(data[0]) if data else None
    return stored == codec and data[1:].startswith(magic) and len(data) - 1 <= it.IMAGE_MAX_BYTES


def _cv_unit_fits(codec: str, message: Any) -> bool:
    """One stored message parsed as its codec's unit or scan."""
    data: bytes = message.data
    if codec.startswith("image/"):
        return _cv_picture(data, codec)
    if codec == "solus.scan":
        return _cv_counted(data, *_CV_SCAN_LAYOUT, it.SCAN_MAX_POINTS)
    if codec == "solus.points":
        return _cv_counted(data, *_CV_POINTS_LAYOUT, it.POINTS_MAX_POINTS)
    return vf._vf_unit(data, message.log_time // 1000) is not None


def _cv_sensor(data: bytes, sensor: it.ConvertedSensor) -> None:
    """One channel, the device's, in its codec's encoding; every message its codec's unit."""
    codec = sensor.sensor.codec
    encoding = _CV_ENCODINGS.get(codec, vf.VIDEO_MESSAGE_ENCODING)
    count = 0
    with _cv_stage("sensor"):
        for channel, message in _cv_guarded(data):
            fits = channel.topic == sensor.device_id and channel.message_encoding == encoding
            if not (fits and _cv_unit_fits(codec, message)):
                raise _CvRefusedError("sensor")
            count += 1
    if count != sensor.segment.message_count:
        raise _CvRefusedError("sensor")


def _cv_validated(out: _CvPlace, run_id: UUID) -> Converted:
    """Every file read under one descriptor of `out`, still the directory made (C4(b))."""
    digests: dict[str, str] = {}
    start = time.monotonic()
    with _cv_held(out) as fd:
        sizes = _cv_scan(fd, run_id)
        with _cv_stage("result"):
            result = it.ConvertResult.model_validate_json(_cv_read(fd, _CV_RESULT, sizes, digests))
        with _cv_stage("manifest"):
            manifest = parse_manifest(_cv_read(fd, _CV_MANIFEST, sizes, digests))
        _cv_listed(result, sizes)
        _cv_ids(result, manifest, run_id)
        _cv_devices(result, manifest)
        devices = frozenset(manifest.devices)
        _cv_totals(result, devices)
        _cv_bounded(fd, [segment.file for segment in result.segments], sizes, digests, start)
        for segment in result.segments:
            _cv_in_time(start)
            _cv_telemetry(_cv_read(fd, segment.file, sizes, digests), segment, devices)
        for sensor in result.sensors:
            _cv_in_time(start)
            _cv_sensor(_cv_read(fd, sensor.segment.file, sizes, digests), sensor)
    return Converted(result, manifest, out[0], MappingProxyType(digests))


def _cv_checked(out: _CvPlace, run_id: UUID) -> Converted | None:
    """The child's exit-0 output, validated; None (one log line naming the check) when refused."""
    try:
        return _cv_validated(out, run_id)
    except _CvRefusedError as exc:
        _cv_log_refused(run_id, exc)
        return None


def _cv_refusal(out: _CvPlace, run_id: UUID) -> ImportFailure:
    """The child's exit-3 answer: its reason and limit, or `converter_failed` when unreadable."""
    try:
        with _cv_held(out) as fd:
            sizes = _cv_scan(fd, run_id)
            with _cv_stage("refusal"):
                refusal = _CvRefusal.model_validate_json(_cv_read(fd, _CV_RESULT, sizes))
    except _CvRefusedError as exc:
        _cv_log_refused(run_id, exc)
        return ImportFailure("converter_failed")
    return ImportFailure(refusal.reason, refusal.limit)


def _cv_answer(out: _CvPlace, work: _CvPlace, run_id: UUID, code: int) -> Converted | ImportFailure:
    """The child's answer by its exit code, while `work` too is still the directory kept."""
    checked = None
    try:
        with _cv_held(work):
            if code == _CV_EXIT_REFUSED:
                return _cv_refusal(out, run_id)
            if code == _CV_EXIT_CPU:
                return _CV_CPU

            checked = _cv_checked(out, run_id) if code == _CV_EXIT_CONVERTED else None
    except _CvRefusedError as exc:
        _cv_log_refused(run_id, exc)
    return checked or ImportFailure("converter_failed")


def _cv_env(work: Path) -> dict[str, str]:
    """The child's whole environment (never the API's: it holds secrets); BLAS kept to 1 thread;
    SQLite's temporary files (a sort past its cache) in `work`, the one place the cage writes."""
    allowed = {ck.CAGE_WITHOUT_LANDLOCK: "1"} if _cv_opted_in() else {}  # D: the operator's only
    return {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": str(work), "OPENBLAS_NUM_THREADS": "1",
            "OMP_NUM_THREADS": "1", "SQLITE_TMPDIR": str(work), **allowed}  # fmt: skip


async def _cv_start(
    bag: Path, run_id: UUID, fmt: it.BagFormat, work: Path, out: Path
) -> tuple[asyncio.subprocess.Process, _CvPlace, _CvPlace]:
    """The child, argv only, own session; `work` (0700, no parent made) its cwd, HOME, stderr;
    `out` made here, 0700, never an existing path. Both kept by identity (C4(b))."""
    work.mkdir(mode=_CV_DIR_MODE, exist_ok=True)
    claim_spool(work, create=False)
    os.mkdir(out, _CV_DIR_MODE)
    places = _cv_place(work), _cv_place(out)
    errors = os.open(work / _CV_STDERR, _CV_STDERR_FLAGS, _CV_FILE_MODE)
    try:
        return await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-m", it.CHILD_MODULE, str(bag), str(out), str(run_id), fmt,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=errors,
            cwd=work, env=_cv_env(work), start_new_session=True,
        ), *places  # fmt: skip
    finally:
        os.close(errors)


@dataclass(frozen=True)
class _CvTrip:
    """Why the watch ended the child: `output` (its files), `disk` (free space, `free` bytes, under
    the slack: unnamed bytes or another writer: the file is not blamed), `none` (it did not)."""

    cause: str
    free: int | None = None


_CV_OUTPUT, _CV_UNTRIPPED = _CvTrip("output"), _CvTrip("none")
_CV_LOW_DISK: Final = ImportFailure("converter_failed")  # C4c: not `limit_exceeded`
_CvEnd = tuple[int | ImportFailure, _CvTrip]  # the child's exit or bound, and the watch's trip


def _cv_used(place: _CvPlace) -> tuple[int, int] | _CvTrip:
    """The bytes by `lstat` under `place`, still its directory, and its filesystem's free bytes;
    the output's trip past the files, for a directory in it or on any error but a file removed
    since the listing (fail closed, an unreadable free space too)."""
    files = total = 0
    try:
        with _cv_held(place) as fd, os.scandir(fd) as entries:
            for entry in entries:
                with contextlib.suppress(FileNotFoundError):  # removed since the listing
                    info = entry.stat(follow_symlinks=False)
                    files, total = files + 1, total + _cv_bytes(info)
                    if files > it.CHILD_OUTPUT_MAX_FILES or stat.S_ISDIR(info.st_mode):
                        return _CV_OUTPUT
            disk = os.fstatvfs(fd)
    except (OSError, _CvRefusedError):  # moved, replaced, removed or unreadable
        return _CV_OUTPUT
    return total, disk.f_bavail * disk.f_frsize


def _cv_trip(*places: _CvPlace) -> _CvTrip | None:
    """The output's trip (a place past its files, a directory, uncountable; both past bytes),
    decided from every place's whole numbers before the disk's (a free space under the slack);
    None while neither."""
    used = [_cv_used(place) for place in places]
    counted = [u for u in used if isinstance(u, tuple)]
    if len(counted) < len(used) or sum(b for b, _ in counted) > it.CHILD_OUTPUT_MAX_BYTES:
        return _CV_OUTPUT
    low = next((free for _, free in counted if free < it.IMPORT_SPOOL_FREE_SLACK), None)
    return None if low is None else _CvTrip("disk", low)


async def _cv_watch(*places: _CvPlace) -> _CvTrip:
    """The trip, once one is found (`_cv_trip`, every CHILD_WATCH_SECONDS, in a thread)."""
    while True:
        await asyncio.sleep(it.CHILD_WATCH_SECONDS)
        if (trip := await asyncio.to_thread(_cv_trip, *places)) is not None:
            return trip


async def _cv_wait(child: asyncio.subprocess.Process, *places: _CvPlace) -> _CvEnd:
    """The child's exit code or the bound it passed first (the disk's: failed); the watch's trip."""
    waiting = asyncio.ensure_future(child.wait())
    watching = asyncio.ensure_future(_cv_watch(*places))
    try:
        done, _ = await asyncio.wait(
            (waiting, watching), timeout=it.CHILD_WALL_SECONDS, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        waiting.cancel()
        watching.cancel()
    if waiting in done:
        return waiting.result(), _CV_UNTRIPPED
    if watching not in done:
        return _CV_LATE, _CV_UNTRIPPED
    trip = watching.result()
    return (_CV_LOW_DISK if trip.cause == "disk" else _CV_OVER), trip


def _cv_session_of(line: bytes) -> int | None:
    """The session id of a `/proc/<n>/stat` line, after its LAST ')' (a name holds any); or None."""
    try:
        fields = line[line.rindex(b")") + 1 :].split()
        return None if fields[0] == _CV_ZOMBIE else int(fields[_CV_SESSION_FIELD])
    except (IndexError, ValueError):
        return None


def _cv_session(pid: str) -> int | None:
    try:
        return _cv_session_of((_CV_PROC / pid / "stat").read_bytes())
    except OSError:  # gone, or not ours to read
        return None


def _cv_end_one(pid: str, session: int) -> bool:
    """Kills one process of `session` through a pidfd, its session read again after the open."""
    try:
        fd = os.pidfd_open(int(pid))
    except OSError:
        return False
    try:
        if _cv_session(pid) != session:
            return False
        signal.pidfd_send_signal(fd, signal.SIGKILL)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def _cv_members(session: int) -> list[str]:
    """The pids `/proc` lists now in `session` (a zombie is dead already: no member)."""
    try:
        names = os.listdir(_CV_PROC)
    except OSError:
        return []
    return [name for name in names if name.isdigit() and _cv_session(name) == session]


def _cv_sweep(session: int) -> tuple[int, bool]:
    """The processes killed in the child's own session (id = its pid), by passes until one finds
    none, at most `_CV_SWEEP_PASSES` or `_CV_SWEEP_SECONDS`; none without `/proc` or pidfds (C4(c));
    and whether the last pass still found a member (C5(d)).
    Residual: a pid reused by another session leader between the child's reap and the sweep is
    that session's id, and the sweep would end its members.
    Residual: a descendant that left the session (`setsid`) is not found."""
    if not (hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")):
        return 0, False
    ended: set[str] = set()
    members: list[str] = []
    deadline = time.monotonic() + _CV_SWEEP_SECONDS
    for _pass in range(_CV_SWEEP_PASSES):
        members = _cv_members(session)
        ended.update(pid for pid in members if _cv_end_one(pid, session))
        if not members or time.monotonic() >= deadline:
            break
    return len(ended), bool(members)


async def _cv_ended(process: asyncio.subprocess.Process) -> tuple[int, bool]:
    """Ends a running child's process group and waits; then sweeps its session (`_cv_sweep`)."""
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        await process.wait()
    return await asyncio.to_thread(_cv_sweep, process.pid)


async def _cv_end(process: asyncio.subprocess.Process) -> tuple[int, bool]:
    """`_cv_ended`, shielded: a cancellation that arrives meanwhile is re-raised once it ended."""
    ending = asyncio.ensure_future(_cv_ended(process))
    cancelled: asyncio.CancelledError | None = None
    while not ending.done():
        try:
            await asyncio.shield(ending)
        except asyncio.CancelledError as exc:
            cancelled = exc
    if cancelled is not None:
        raise cancelled
    return ending.result()


def _cv_stderr_bytes(work: _CvPlace) -> int:
    """`stderr.txt`'s size, by name under a held descriptor of `work` (still the directory kept),
    no link followed (C5(d)); -1 when it is not there as a regular file: a link's own size names
    no stderr, and a moved `work` or a link to a file elsewhere must put no other file's size in
    the log."""
    with contextlib.suppress(OSError, _CvRefusedError), _cv_held(work) as fd:
        info = os.stat(_CV_STDERR, dir_fd=fd, follow_symlinks=False)
        if stat.S_ISREG(info.st_mode):
            return info.st_size
    return -1


def _cv_log_end(run_id: UUID, work: _CvPlace, waited: _CvEnd, swept: tuple[int, bool]) -> None:
    """One line: the exit code or bound, the watch's cause and free bytes, stderr's size (never its
    text), the count the sweep ended and whether its last pass still found a member."""
    (ended, trip), err = waited, _cv_stderr_bytes(work)
    code, bound = (ended, None) if isinstance(ended, int) else (None, ended.reason)
    logger.info(
        "recording converter ended: run=%s exit_code=%s bound=%s watch=%s free=%s left_behind=%s "
        "still_alive=%s stderr_bytes=%s", run_id, code, bound, trip.cause, trip.free, *swept, err,
    )  # fmt: skip


def _cv_log_cage(run_id: UUID, ended: int | ImportFailure) -> None:
    """A child that would not run unconfined (4) or privileged (5): one line, fixed words."""
    if isinstance(ended, int) and ended in ck.CAGE_EXIT_WORDS:
        cage = ck.CAGE_EXIT_WORDS[ended]
        logger.error("recording converter not confined: run=%s cage=%s", run_id, cage)


@functools.cache
def _cv_opted_in() -> bool:
    """`Settings.converter_without_landlock`, from this process's environment only, read once."""
    with contextlib.suppress(ValidationError):
        return TypeAdapter(bool).validate_python(os.environ.get(ck.CAGE_WITHOUT_LANDLOCK, "0"))
    return False


@functools.cache
def _cv_cage_note() -> None:
    """Once a process: how far this platform confines the child (P6C 1.6; D)."""
    if sys.platform != "linux":
        logger.warning("recording converter unconfined platform: platform=%s", sys.platform)
    elif (abi := cg.cage_landlock_abi()) >= 1:
        logger.info("recording converter confined: landlock_abi=%s", abi)
    elif _cv_opted_in():
        logger.warning("recording converter files open: landlock_abi=%s", 0)
    else:
        logger.error("recording converter refused without Landlock: landlock_abi=%s", 0)


async def run_converter(
    bag: Path, *, run_id: UUID, format: it.BagFormat, work: Path, out: Path
) -> Converted | ImportFailure:
    """`bag` into a validated run under `out`, by the child; `work` and `out` are the job's (1.6:
    the runner deletes both; `out` must not exist: it is made here). A cancellation ends the
    child's process group and is re-raised."""
    _cv_cage_note()
    if sys.platform == "linux" and cg.cage_landlock_abi() < 1 and not _cv_opted_in():  # D
        logger.error("recording converter refused: no Landlock: run=%s", run_id)
        return ImportFailure("converter_failed")  # no child: every file of the user is open
    try:
        process, work_at, out_at = await _cv_start(bag, run_id, format, work, out)
    except OSError as exc:
        error = type(exc).__name__  # its type only: its text may name a path
        logger.warning("recording converter did not start: run=%s error=%s", run_id, error)
        return ImportFailure("converter_failed")
    try:
        waited = await _cv_wait(process, out_at, work_at)
    finally:
        swept = await _cv_end(process)
    _cv_log_end(run_id, work_at, waited, swept)
    ended = waited[0]
    _cv_log_cage(run_id, ended)
    if isinstance(ended, ImportFailure):
        return ended
    return await asyncio.to_thread(_cv_answer, out_at, work_at, run_id, ended)
