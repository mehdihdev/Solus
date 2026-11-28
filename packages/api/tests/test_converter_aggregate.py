"""The parent converter, round 2 (SOLUSDEV-330 P6, amendment C4 (a) and (b)): telemetry bounded
in aggregate before any chunk is opened, and a watch that moving a directory cannot blind."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import io
import json
import logging
import os
import shutil
import signal
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import mcap.writer
import pytest
import zstandard
from mcap.reader import SeekingReader
from mcap.records import Chunk, ChunkIndex
from mcap.writer import CompressionType, Writer
from solus_api.livebench.recordings import convert_child as cc
from solus_api.livebench.recordings import converter as cv
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.runs import recording_reader
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import recording_writer as rw
from solus_api.livebench.runs import video_frames as vf

_TCA_BAG = Path(__file__).parent / "fixtures" / "recordings" / "bench_mcap_plain.mcap"
_TCA_EXEC = asyncio.create_subprocess_exec
_TCA_SPLIT_SECONDS = 1.0  # segments cut by this much recorded time: the fixture gives several
_TCA_PAST = 8 * 1024 * 1024  # what an unsized frame expands to past its chunk
_TCA_CONVERT = (
    "import os, sys\n"
    "from pathlib import Path\n"
    "from uuid import UUID\n"
    "from solus_api.livebench.recordings import convert_child as cc\n"
    "out = Path(sys.argv[2])\n"
    "code = cc.convert(Path(sys.argv[1]), out, UUID(sys.argv[3]), sys.argv[4])\n"
)
# the test children: sys.argv is ["-c", bag, out, run id, format]; cwd is `work`
_TCA_SOURCES = {
    "tca.renames": (
        "import os, sys, time\n"
        "out = sys.argv[2]\n"
        "os.rename(out, out + '.moved')\n"
        "with open(out + '.moved/result.json', 'wb') as f:\n"
        "    f.write(b'x' * 4096)\n"
        "time.sleep(30)\n"
    ),
    "tca.links": _TCA_CONVERT
    + "os.rename(out, str(out) + '.moved')\nos.symlink(str(out) + '.moved', out)\nsys.exit(code)\n",
}

_Forged = tuple[Path, UUID]


# ── the rigs ─────────────────────────────────────────────────────────────────────────────────


class _TcaSpawn:
    """Records every start; runs a test module's source in place of `-m <its name>`."""

    def __init__(self) -> None:
        self.processes: list[asyncio.subprocess.Process] = []

    async def __call__(self, *argv: str, **kwargs: Any) -> asyncio.subprocess.Process:
        run = list(argv)
        if argv[3] in _TCA_SOURCES:
            run = [argv[0], "-I", "-c", _TCA_SOURCES[argv[3]], *argv[4:]]
        process = await _TCA_EXEC(*run, **kwargs)
        self.processes.append(process)
        return process


@pytest.fixture
def spawn(monkeypatch: pytest.MonkeyPatch) -> Iterator[_TcaSpawn]:
    double = _TcaSpawn()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", double)
    yield double
    for process in double.processes:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)


@pytest.fixture
def job(tmp_path: Path) -> tuple[Path, Path]:
    spool = tmp_path / "imports"
    spool.mkdir(mode=0o700)
    return spool / "job.work", spool / "job.out"


async def _tca_run(job: tuple[Path, Path], module: str) -> Any:
    kept = it.CHILD_MODULE
    it.CHILD_MODULE = module  # type: ignore[misc]
    try:
        return await cv.run_converter(
            _TCA_BAG, run_id=uuid4(), format="mcap", work=job[0], out=job[1]
        )
    finally:
        it.CHILD_MODULE = kept  # type: ignore[misc]


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> _Forged:
    out, run_id = tmp_path_factory.mktemp("tca") / "out", uuid4()
    assert cc.convert(_TCA_BAG, out, run_id, "mcap") == 0
    return out, run_id


@pytest.fixture(scope="module")
def split(tmp_path_factory: pytest.TempPathFactory) -> _Forged:
    """The fixture converted into several telemetry segments (cut by recorded time)."""
    out, run_id = tmp_path_factory.mktemp("tca_split") / "out", uuid4()
    with pytest.MonkeyPatch.context() as patch:
        cut = functools.partial(rw.SegmentWriter, max_seconds=_TCA_SPLIT_SECONDS)
        patch.setattr(rw, "SegmentWriter", cut)  # the module the child writes through
        assert cc.convert(_TCA_BAG, out, run_id, "mcap") == 0
    return out, run_id


def _tca_copy(source: _Forged, tmp_path: Path) -> _Forged:
    out = tmp_path / "out"
    shutil.copytree(source[0], out)
    os.chmod(out, 0o700)
    return out, source[1]


@pytest.fixture
def forged(template: _Forged, tmp_path: Path) -> _Forged:
    return _tca_copy(template, tmp_path)


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Every call of the run reader the converter makes; the reader is never run here."""
    calls: list[int] = []

    def never(data: bytes, **_kwargs: Any) -> Iterator[Any]:
        calls.append(len(data))
        raise AssertionError("the run reader was called")

    monkeypatch.setattr(cv, "iter_segment", never)
    return calls


def _tca_checked(forged: _Forged) -> Any:
    out, run_id = forged
    return cv._cv_checked(cv._cv_place(out), run_id)


def _tca_checks(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The check word of each `recording output refused` line, read off its message (L1b)."""
    said = (r.getMessage() for r in caplog.records)
    return [m.rpartition(" check=")[2] for m in said if m.startswith("recording output refused: ")]


def _tca_refused(forged: _Forged, caplog: pytest.LogCaptureFixture, check: str) -> None:
    caplog.set_level(logging.DEBUG)
    assert _tca_checked(forged) is None
    assert _tca_checks(caplog) == [check]


def _tca_segment(forged: _Forged) -> Path:
    return forged[0] / f"{forged[1]}-00000.mcap"


def _tca_rows(forged: _Forged) -> list[Any]:
    data = _tca_segment(forged).read_bytes()
    return list(SeekingReader(io.BytesIO(data)).iter_messages(log_time_order=True))


@functools.cache
def _tca_zeros(declared: int) -> bytes:
    """A zstd frame of `declared` zero bytes that states its size: tiny, and honest per chunk."""
    return zstandard.ZstdCompressor().compress(b"\x00" * declared)


def _tca_unsized(chunk: bytes) -> bytes:
    """A frame with no content size in its header, expanding far past its chunk."""
    compressor = zstandard.ZstdCompressor(write_content_size=False).compressobj()
    return compressor.compress(chunk + b"\x00" * _TCA_PAST) + compressor.flush()


def _tca_register(writer: Writer, schema: Any, channel: Any) -> int:
    schema_id = (
        0 if schema is None else writer.register_schema(schema.name, schema.encoding, schema.data)
    )
    return int(
        writer.register_channel(
            channel.topic, channel.message_encoding, schema_id, channel.metadata
        )
    )


def _tca_write(
    forged: _Forged,
    rows: list[Any],
    *,
    chunk_size: int = 1024 * 1024,
    declared: int | None = None,
    compress: Callable[[bytes], bytes] | None = None,
    longer: int = 0,
) -> None:
    """The telemetry segment written again from `rows`: each chunk declaring `declared` (record and
    index alike) when given, compressed by `compress`, its index `longer` than its record."""
    with pytest.MonkeyPatch.context() as patch:
        if declared is not None:
            size = declared
            patch.setattr(
                mcap.writer, "Chunk", lambda **kw: Chunk(**{**kw, "uncompressed_size": size})
            )
            patch.setattr(zstandard, "compress", lambda _data: _tca_zeros(size))
        if compress is not None:
            patch.setattr(zstandard, "compress", compress)
        if longer:
            patch.setattr(
                mcap.writer,
                "ChunkIndex",
                lambda **kw: ChunkIndex(**{**kw, "chunk_length": kw["chunk_length"] + longer}),
            )
        with _tca_segment(forged).open("wb") as stream:
            writer = Writer(stream, chunk_size=chunk_size, compression=CompressionType.ZSTD)
            writer.start()
            channels: dict[int, int] = {}
            for schema, channel, message in rows:
                if channel.id not in channels:
                    channels[channel.id] = _tca_register(writer, schema, channel)
                writer.add_message(
                    channels[channel.id], message.log_time, message.data, message.publish_time
                )
            writer.finish()
    result = json.loads((forged[0] / "result.json").read_bytes())
    result["segments"][0]["bytes"] = _tca_segment(forged).stat().st_size
    result["segments"][0]["message_count"] = len(rows)
    (forged[0] / "result.json").write_text(json.dumps(result))


def _tca_declared(out: Path, file: str) -> list[int]:
    return [i.uncompressed_size for i in vf._vf_chunk_indexes((out / file).read_bytes())]


# ── (a) telemetry bounded in aggregate ───────────────────────────────────────────────────────


def test_an_honest_segment_rewritten_is_accepted(forged: _Forged) -> None:
    _tca_write(forged, _tca_rows(forged)[:50])
    assert isinstance(_tca_checked(forged), cv.Converted)


def test_the_bomb_of_many_small_high_ratio_chunks_is_refused_fast_and_never_read(
    forged: _Forged, caplog: pytest.LogCaptureFixture, reads: list[int]
) -> None:
    most = it.TELEMETRY_CHUNK_MAX_BYTES
    count = (rt.SEGMENT_MAX_UNCOMPRESSED_BYTES + most) // most + 1  # the segment's sum past it
    assert count <= it.TELEMETRY_SEGMENT_MAX_CHUNKS  # so only the sum is past its bound
    _tca_write(forged, _tca_rows(forged)[:count], chunk_size=0, declared=most)
    assert _tca_declared(*_tca_split_of(forged)) == [most] * count
    started = time.monotonic()
    _tca_refused(forged, caplog, "telemetry")
    assert time.monotonic() - started < 1.0
    assert reads == []


def _tca_split_of(forged: _Forged) -> tuple[Path, str]:
    return forged[0], _tca_segment(forged).name


def test_a_segment_of_more_chunks_than_its_bound_is_refused_unread(
    forged: _Forged, caplog: pytest.LogCaptureFixture, reads: list[int]
) -> None:
    count = it.TELEMETRY_SEGMENT_MAX_CHUNKS + 1
    _tca_write(forged, _tca_rows(forged)[:count], chunk_size=0)
    assert len(_tca_declared(*_tca_split_of(forged))) == count
    _tca_refused(forged, caplog, "telemetry")
    assert reads == []


def test_a_chunk_declaring_more_than_the_telemetry_chunk_bound_is_refused_unread(
    forged: _Forged, caplog: pytest.LogCaptureFixture, reads: list[int]
) -> None:
    declared = it.TELEMETRY_CHUNK_MAX_BYTES + 1
    assert declared <= it.MAX_CHUNK_UNCOMPRESSED_BYTES  # the input bags' bound lets it through
    _tca_write(forged, _tca_rows(forged)[:1], declared=declared)
    _tca_refused(forged, caplog, "telemetry")
    assert reads == []


def test_a_chunk_record_shorter_than_its_index_states_is_refused_unread(
    forged: _Forged, caplog: pytest.LogCaptureFixture, reads: list[int]
) -> None:
    _tca_write(forged, _tca_rows(forged)[:50], longer=8)
    _tca_refused(forged, caplog, "telemetry")
    assert reads == []


def test_the_honest_split_conversion_is_accepted(split: _Forged, tmp_path: Path) -> None:
    forged = _tca_copy(split, tmp_path)
    result = json.loads((forged[0] / "result.json").read_bytes())
    assert len(result["segments"]) > 2
    assert isinstance(_tca_checked(forged), cv.Converted)


def test_segments_that_each_pass_but_sum_past_the_conversion_bound_are_refused_unread(
    split: _Forged,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    reads: list[int],
) -> None:
    forged = _tca_copy(split, tmp_path)
    files = [s["file"] for s in json.loads((forged[0] / "result.json").read_bytes())["segments"]]
    sums = [sum(_tca_declared(forged[0], file)) for file in files]
    chunk = max(max(_tca_declared(forged[0], file)) for file in files)
    segment = max(sums) - chunk  # every segment's sum exactly within its own bound
    monkeypatch.setattr(it, "TELEMETRY_CHUNK_MAX_BYTES", chunk, raising=False)
    monkeypatch.setattr(rt, "SEGMENT_MAX_UNCOMPRESSED_BYTES", segment, raising=False)
    monkeypatch.setattr(
        it, "IMPORT_MAX_UNCOMPRESSED_BYTES", sum(sums) - max(sums) - 1, raising=False
    )
    _tca_refused(forged, caplog, "telemetry")
    assert reads == []


def test_an_unsized_frame_expanding_past_its_chunk_makes_the_run_reader_fail(
    forged: _Forged, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The library behaviour the bounds rely on, pinned: the declared size caps the read."""
    _tca_write(forged, _tca_rows(forged)[:50], compress=_tca_unsized)
    data = _tca_segment(forged).read_bytes()
    at = vf._vf_chunk_indexes(data)[0].chunk_start_offset
    assert zstandard.frame_content_size(data[at + 53 :]) == -1
    calls: list[int] = []
    real = recording_reader.iter_segment

    def spy(data: bytes, **kwargs: Any) -> Iterator[Any]:
        calls.append(len(data))
        return real(data, **kwargs)

    monkeypatch.setattr(cv, "iter_segment", spy)
    _tca_refused(forged, caplog, "telemetry")
    assert calls  # the reader was asked, and failed rather than expand


# ── (b) the watch cannot be blinded ──────────────────────────────────────────────────────────


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path]:
    out, work = tmp_path / "out", tmp_path / "work"
    for path in (out, work):
        path.mkdir(mode=0o700)
    (work / "stderr.txt").write_bytes(b"e" * 16)
    return out, work


def _tca_places(dirs: tuple[Path, Path]) -> tuple[Any, Any]:
    return cv._cv_place(dirs[0]), cv._cv_place(dirs[1])


def test_an_out_renamed_away_and_made_again_is_over(dirs: tuple[Path, Path]) -> None:
    places = _tca_places(dirs)
    assert cv._cv_trip(*places) is None
    os.rename(dirs[0], dirs[0].with_name("moved"))
    dirs[0].mkdir(mode=0o700)  # the same name, another inode
    assert cv._cv_trip(*places) == cv._CvTrip("output")


def test_an_out_replaced_by_a_link_to_a_directory_is_over(dirs: tuple[Path, Path]) -> None:
    places = _tca_places(dirs)
    moved = dirs[0].with_name("moved")
    os.rename(dirs[0], moved)
    os.symlink(moved, dirs[0])  # the link resolves to the very directory kept
    assert cv._cv_trip(*places) == cv._CvTrip("output")


def test_a_missing_out_or_a_work_made_again_is_over(dirs: tuple[Path, Path]) -> None:
    places = _tca_places(dirs)
    dirs[0].rmdir()
    assert cv._cv_trip(*places) == cv._CvTrip("output")
    dirs[0].mkdir(mode=0o700)
    places = _tca_places(dirs)
    os.rename(dirs[1], dirs[1].with_name("work.moved"))
    dirs[1].mkdir(mode=0o700)
    assert cv._cv_trip(*places) == cv._CvTrip("output")


def test_an_out_replaced_by_a_link_is_refused_at_validation(
    forged: _Forged, caplog: pytest.LogCaptureFixture
) -> None:
    place = cv._cv_place(forged[0])
    moved = forged[0].with_name("moved")
    os.rename(forged[0], moved)
    os.symlink(moved, forged[0])
    caplog.set_level(logging.DEBUG)
    assert cv._cv_checked(place, forged[1]) is None
    assert _tca_checks(caplog) == ["directory"]


async def test_a_child_that_renames_out_away_and_writes_on_is_over(
    job: tuple[Path, Path], spawn: _TcaSpawn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(it, "CHILD_OUTPUT_MAX_BYTES", 1024)
    monkeypatch.setattr(it, "CHILD_WATCH_SECONDS", 0.1)
    monkeypatch.setattr(it, "CHILD_WALL_SECONDS", 5)
    answer = await _tca_run(job, "tca.renames")
    assert answer == cv.ImportFailure("limit_exceeded", "file_size")
    assert all(p.returncode is not None for p in spawn.processes)


async def test_a_child_that_swaps_out_for_a_link_is_refused_at_validation(
    job: tuple[Path, Path],
    spawn: _TcaSpawn,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(it, "CHILD_WATCH_SECONDS", 60)  # no tick: validation alone answers
    caplog.set_level(logging.DEBUG)
    answer = await _tca_run(job, "tca.links")
    assert spawn.processes[0].returncode == 0
    assert answer == cv.ImportFailure("converter_failed")
    assert _tca_checks(caplog) == ["directory"]


async def test_an_existing_out_is_refused_before_the_spawn(
    job: tuple[Path, Path], spawn: _TcaSpawn
) -> None:
    job[1].mkdir(mode=0o700)
    answer = await _tca_run(job, "tca.renames")
    assert answer == cv.ImportFailure("converter_failed")
    assert spawn.processes == []


async def test_the_parent_makes_out_private_before_the_spawn(
    job: tuple[Path, Path], spawn: _TcaSpawn
) -> None:
    answer = await _tca_run(job, it.CHILD_MODULE)
    assert isinstance(answer, cv.Converted), answer
    assert job[1].stat().st_mode & 0o777 == 0o700


# ── C5(b) the validation has a deadline ──────────────────────────────────────────────────────


class _TcaClock:
    """`time` as converter.py reads it: a monotonic clock that moves only when told."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now


def _tca_spied(monkeypatch: pytest.MonkeyPatch, name: str, clock: _TcaClock) -> list[int]:
    """`cv.<name>` still run, each call counted, the clock past any bound after the call."""
    calls: list[int] = []
    real = getattr(cv, name)

    def spy(data: bytes, *args: Any, **kwargs: Any) -> Any:
        calls.append(len(data))
        answer = real(data, *args, **kwargs)
        clock.now = 10.0 * it.CHILD_CHECK_SECONDS
        return answer

    monkeypatch.setattr(cv, name, spy)
    monkeypatch.setattr(cv, "time", clock)
    return calls


def test_a_validation_with_no_time_left_is_refused_before_any_segment(
    forged: _Forged,
    caplog: pytest.LogCaptureFixture,
    reads: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(it, "CHILD_CHECK_SECONDS", 0, raising=False)
    _tca_refused(forged, caplog, "deadline")
    assert reads == []


def test_a_clock_past_the_deadline_after_one_read_segment_stops_the_read_pass(
    split: _Forged,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    forged = _tca_copy(split, tmp_path)
    assert len(json.loads((forged[0] / "result.json").read_bytes())["segments"]) >= 2
    calls = _tca_spied(monkeypatch, "iter_segment", _TcaClock())
    _tca_refused(forged, caplog, "deadline")
    assert len(calls) == 1  # the run reader read one segment, and no other was opened


def test_a_clock_past_the_deadline_in_the_bounds_pass_stops_it_unread(
    split: _Forged,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    reads: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    forged = _tca_copy(split, tmp_path)
    calls = _tca_spied(monkeypatch, "_cv_declared", _TcaClock())
    _tca_refused(forged, caplog, "deadline")
    assert len(calls) == 1
    assert reads == []


def test_the_honest_split_conversion_is_accepted_within_the_real_deadline(
    split: _Forged, tmp_path: Path
) -> None:
    assert it.CHILD_CHECK_SECONDS == 600
    assert isinstance(_tca_checked(_tca_copy(split, tmp_path)), cv.Converted)


# ── C5(c) the watch and the scan count what is allocated ─────────────────────────────────────

_TCA_KEEP_SIZE = 1  # FALLOC_FL_KEEP_SIZE
_TCA_MIB = 1024 * 1024


def _tca_allocate(path: Path, length: int) -> None:
    """`length` bytes of blocks for `path` by `fallocate(fd, KEEP_SIZE, 0, length)`: its size stays
    what it was. Skips where libc or the filesystem has no such call."""
    import ctypes

    call = getattr(ctypes.CDLL(None, use_errno=True), "fallocate", None)
    if call is None:
        pytest.skip("no fallocate in this libc")
    call.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_int64, ctypes.c_int64)
    size = path.stat().st_size if path.exists() else 0
    fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        failed = call(fd, _TCA_KEEP_SIZE, 0, length) != 0
        errno = ctypes.get_errno()
    finally:
        os.close(fd)
    if failed:
        pytest.skip(f"fallocate(KEEP_SIZE) is not supported here: {os.strerror(errno)}")
    info = path.stat()
    assert info.st_size == size and info.st_blocks * 512 >= length


def test_blocks_allocated_past_the_bound_with_the_size_kept_are_over_at_the_watch(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(it, "CHILD_OUTPUT_MAX_BYTES", _TCA_MIB)
    places = _tca_places(dirs)
    assert cv._cv_trip(*places) is None
    _tca_allocate(dirs[0] / "result.json", 2 * _TCA_MIB)
    assert (dirs[0] / "result.json").stat().st_size == 0
    assert cv._cv_trip(*places) == cv._CvTrip("output")


def test_a_sparse_file_still_counts_by_its_size_at_the_watch(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(it, "CHILD_OUTPUT_MAX_BYTES", _TCA_MIB)
    places = _tca_places(dirs)
    os.truncate(dirs[1] / "stderr.txt", 2 * _TCA_MIB)  # a size, (almost) no blocks
    assert cv._cv_trip(*places) == cv._CvTrip("output")


def test_blocks_allocated_past_a_files_bound_are_refused_by_the_scan(
    forged: _Forged, caplog: pytest.LogCaptureFixture, reads: list[int]
) -> None:
    result = forged[0] / "result.json"
    size = result.stat().st_size
    _tca_allocate(result, it.CHILD_RESULT_MAX_BYTES + _TCA_MIB)
    assert result.stat().st_size == size
    _tca_refused(forged, caplog, "size")
    assert reads == []


def test_the_scan_states_an_ordinary_files_size(forged: _Forged) -> None:
    with cv._cv_held(cv._cv_place(forged[0])) as fd:
        sizes = cv._cv_scan(fd, forged[1])
    assert sizes == {path.name: path.stat().st_size for path in forged[0].iterdir()}
