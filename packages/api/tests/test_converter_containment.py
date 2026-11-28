"""SOLUSDEV-330 P6-11, amendment C1: the parent converter contains a child it does not trust.
(a) a telemetry chunk is bounded by what the run reader will really decompress, checked on the chunk
record itself; (b) the watch fails closed and also counts `work`; (c) whatever the child left
running in its own session is ended at any exit; (d) what is filed is what was validated
(`Converted.digests`). Each test ends every process it started (the spawn fixture's teardown and
`_tcc2_end`).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import logging
import os
import shutil
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import lz4.frame  # type: ignore[import-untyped]
import mcap.writer
import pytest
import zstandard
from mcap.reader import SeekingReader
from mcap.records import Chunk
from mcap.writer import CompressionType, Writer
from solus_api.livebench.recordings import convert_child as cc
from solus_api.livebench.recordings import converter as cv
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.runs import video_frames as vf

_TCC2_FIXTURES = Path(__file__).parent / "fixtures" / "recordings"
_TCC2_EXEC = asyncio.create_subprocess_exec
_TCC2_BOMB_BYTES = 8 * 1024 * 1024
_TCC2_NO_SESSION = 2**31 - 1  # past any pid_max: no process has this session id
_TCC2_WAIT_STEPS = 30  # 30 x 0.1 s

_Forged = tuple[Path, UUID]

# the test children: sys.argv is ["-c", bag, out, run id, format]; cwd is `work`
_TCC2_SOURCES = {
    "tcc2.leaves": (
        "import os, time\n"
        "pid = os.fork()\n"
        "if pid == 0:\n"
        "    time.sleep(120)\n"
        "    os._exit(0)\n"
        "with open('left.tmp', 'w') as f:\n"
        "    f.write(str(pid))\n"
        "os.rename('left.tmp', 'left.txt')\n"
    ),
    "tcc2.escapes": (
        "import os, time\n"
        "pid = os.fork()\n"
        "if pid == 0:\n"
        "    os.setsid()\n"
        "    with open('escaped.tmp', 'w') as f:\n"
        "        f.write(str(os.getpid()))\n"
        "    os.rename('escaped.tmp', 'escaped.txt')\n"
        "    time.sleep(120)\n"
        "    os._exit(0)\n"
        "for _ in range(100):\n"
        "    if os.path.exists('escaped.txt'):\n"
        "        break\n"
        "    time.sleep(0.05)\n"
    ),
    "tcc2.links": (  # a real conversion, then a second hard link to its first segment
        "import os, sys\n"
        "from pathlib import Path\n"
        "from uuid import UUID\n"
        "from solus_api.livebench.recordings import convert_child as cc\n"
        "out, run = Path(sys.argv[2]), UUID(sys.argv[3])\n"
        "code = cc.convert(Path(sys.argv[1]), out, run, sys.argv[4])\n"
        "os.link(out / f'{run}-00000.mcap', 'second.mcap')\n"
        "sys.exit(code)\n"
    ),
    "tcc2.swaps_work": (  # work moved away, a link in its place to a directory of a big stderr.txt
        "import os\n"
        "work = os.getcwd()\n"
        "os.mkdir(work + '.elsewhere')\n"
        "with open(work + '.elsewhere/stderr.txt', 'wb') as f:\n"
        "    f.truncate(1048576)\n"
        "os.rename(work, work + '.moved')\n"
        "os.symlink(work + '.elsewhere', work)\n"
    ),
    "tcc2.links_stderr": (  # stderr.txt replaced by a link to a big file outside work
        "import os\n"
        "big = os.getcwd() + '.big'\n"
        "with open(big, 'wb') as f:\n"
        "    f.truncate(1048576)\n"
        "os.remove('stderr.txt')\n"
        "os.symlink(big, 'stderr.txt')\n"
    ),
}


# ── the rigs ─────────────────────────────────────────────────────────────────────────────────


class _Tcc2Spawn:
    """Records every start; runs a test module's source in place of `-m <its name>`."""

    def __init__(self) -> None:
        self.processes: list[asyncio.subprocess.Process] = []

    async def __call__(self, *argv: str, **kwargs: Any) -> asyncio.subprocess.Process:
        run = list(argv)
        if argv[3] in _TCC2_SOURCES:
            run = [argv[0], "-I", "-c", _TCC2_SOURCES[argv[3]], *argv[4:]]
        process = await _TCC2_EXEC(*run, **kwargs)
        self.processes.append(process)
        return process


def _tcc2_session(pid: int) -> int | None:
    try:
        line = Path(f"/proc/{pid}/stat").read_bytes()
    except OSError:
        return None
    return int(line[line.rindex(b")") + 1 :].split()[3])


def _tcc2_end(pid: int, session: int) -> None:
    """Kill `pid` only while it is still the process this test started (still in `session`)."""
    if _tcc2_session(pid) == session:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


@pytest.fixture
def spawn(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Tcc2Spawn]:
    double = _Tcc2Spawn()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", double)
    yield double
    for process in double.processes:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)


@pytest.fixture
def job(tmp_path: Path) -> Iterator[tuple[Path, Path]]:
    spool = tmp_path / "imports"
    spool.mkdir(mode=0o700)
    import_id = uuid4()
    yield spool / f"{import_id}.work", spool / f"{import_id}.out"
    for path in (spool / f"{import_id}.work", spool / f"{import_id}.out"):
        with contextlib.suppress(OSError):
            os.chmod(path, 0o700)


async def _tcc2_run(job: tuple[Path, Path], module: str | None = None) -> Any:
    work, out = job
    bag = _TCC2_FIXTURES / "bench_mcap_plain.mcap"
    kept = it.CHILD_MODULE
    if module is not None:
        it.CHILD_MODULE = module  # type: ignore[misc]
    try:
        return await cv.run_converter(bag, run_id=uuid4(), format="mcap", work=work, out=out)
    finally:
        it.CHILD_MODULE = kept  # type: ignore[misc]


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> _Forged:
    out, run_id = tmp_path_factory.mktemp("tcc2") / "out", uuid4()
    assert cc.convert(_TCC2_FIXTURES / "bench_mcap_plain.mcap", out, run_id, "mcap") == 0
    return out, run_id


@pytest.fixture
def forged(template: _Forged, tmp_path: Path) -> _Forged:
    out = tmp_path / "out"
    shutil.copytree(template[0], out)
    os.chmod(out, 0o700)
    return out, template[1]


@pytest.fixture
def spies(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every decompression the run reader makes, by name."""
    calls: list[str] = []
    real_zstd, real_lz4 = zstandard.decompress, lz4.frame.decompress

    def zstd(*args: Any, **kwargs: Any) -> Any:
        calls.append("zstd")
        return real_zstd(*args, **kwargs)

    def lz4_(*args: Any, **kwargs: Any) -> Any:
        calls.append("lz4")
        return real_lz4(*args, **kwargs)

    monkeypatch.setattr(zstandard, "decompress", zstd)
    monkeypatch.setattr(lz4.frame, "decompress", lz4_)
    return calls


def _tcc2_segment(forged: _Forged) -> Path:
    return forged[0] / f"{forged[1]}-00000.mcap"


def _tcc2_resize(forged: _Forged) -> None:
    """result.json states the forged segment's new size."""
    result = json.loads((forged[0] / "result.json").read_bytes())
    result["segments"][0]["bytes"] = _tcc2_segment(forged).stat().st_size
    (forged[0] / "result.json").write_text(json.dumps(result))


def _tcc2_rewrite(
    forged: _Forged,
    monkeypatch: pytest.MonkeyPatch,
    compression: CompressionType,
    compress: Callable[[bytes], bytes] | None = None,
    word: str | None = None,
) -> None:
    """The telemetry segment written again by the MCAP writer, its chunks compressed by
    `compress` and named `word` when given (the record's and the index's alike)."""
    path = _tcc2_segment(forged)
    rows = list(SeekingReader(io.BytesIO(path.read_bytes())).iter_messages(log_time_order=True))
    with monkeypatch.context() as patch:
        if compress is not None:
            patch.setattr(zstandard, "compress", compress)
        if word is not None:
            patch.setattr(mcap.writer, "Chunk", lambda **kw: Chunk(**{**kw, "compression": word}))
        with path.open("wb") as stream:
            writer = Writer(stream, compression=compression)
            writer.start()
            channels: dict[int, int] = {}
            for schema, channel, message in rows:
                if channel.id not in channels:
                    schema_id = 0
                    if schema is not None:
                        schema_id = writer.register_schema(
                            schema.name, schema.encoding, schema.data
                        )
                    channels[channel.id] = writer.register_channel(
                        channel.topic, channel.message_encoding, schema_id, channel.metadata
                    )
                writer.add_message(
                    channels[channel.id], message.log_time, message.data, message.publish_time
                )
            writer.finish()
    _tcc2_resize(forged)


def _tcc2_patch(forged: _Forged, at: Callable[[bytes, int], int], width: int, value: int) -> None:
    """`width` little-endian bytes of the segment's first chunk record set to `value`;
    `at(data, chunk_start)` names where."""
    path = _tcc2_segment(forged)
    data = bytearray(path.read_bytes())
    start = vf._vf_chunk_indexes(bytes(data))[0].chunk_start_offset
    where = at(bytes(data), start)
    data[where : where + width] = value.to_bytes(width, "little")
    path.write_bytes(bytes(data))


def _tcc2_refused(forged: _Forged, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    out, run_id = forged
    assert cv._cv_checked(cv._cv_place(out), run_id) is None
    assert _tcc2_checks(caplog) == ["telemetry"]
    for record in caplog.records:
        text = record.getMessage() + repr(record.__dict__)
        assert "\\x" not in text and "/cmd_vel" not in text and "MCAP" not in text


def _tcc2_bomb(chunk: bytes) -> bytes:
    """A zstd frame whose header declares 8 MiB, whatever the chunk holds."""
    return zstandard.ZstdCompressor().compress(b"\x00" * _TCC2_BOMB_BYTES)


def _tcc2_unsized(chunk: bytes) -> bytes:
    """An honest zstd frame with no content size in its header."""
    compressor = zstandard.ZstdCompressor(write_content_size=False).compressobj()
    return compressor.compress(chunk) + compressor.flush()


# ── (a) the telemetry chunk ──────────────────────────────────────────────────────────────────


def test_a_frame_declaring_more_than_its_record_is_refused_before_any_decompress(
    forged: _Forged,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    spies: list[str],
) -> None:
    _tcc2_rewrite(forged, monkeypatch, CompressionType.ZSTD, compress=_tcc2_bomb)
    data = _tcc2_segment(forged).read_bytes()
    for index in vf._vf_chunk_indexes(data):
        assert index.uncompressed_size < _TCC2_BOMB_BYTES  # the record and index declare little
        frame = data[index.chunk_start_offset + 53 :]
        assert zstandard.frame_content_size(frame) == _TCC2_BOMB_BYTES
    spies.clear()
    _tcc2_refused(forged, caplog)
    assert "zstd" not in spies


def test_an_lz4_chunk_is_refused_before_any_decompress(
    forged: _Forged,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    spies: list[str],
) -> None:
    _tcc2_rewrite(forged, monkeypatch, CompressionType.LZ4)
    spies.clear()
    _tcc2_refused(forged, caplog)
    assert spies == []


@pytest.mark.parametrize("word", ["ZSTD", "zst", "zstd\x00", "lz4"])
def test_a_compression_word_other_than_none_or_zstd_is_refused(
    forged: _Forged,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    spies: list[str],
    word: str,
) -> None:
    _tcc2_rewrite(forged, monkeypatch, CompressionType.ZSTD, word=word)
    spies.clear()
    _tcc2_refused(forged, caplog)
    assert spies == []


def _tcc2_records_length(data: bytes, at: int) -> int:
    return at + 41 + int.from_bytes(data[at + 37 : at + 41], "little")


@pytest.mark.parametrize(
    ("where", "width", "value"),
    [
        (lambda _d, at: at + 1, 8, 2**40),  # the record runs past the file
        (lambda _d, at: at + 37, 4, 2**31),  # the compression word runs past the record
        (_tcc2_records_length, 8, 2**40),  # the records run past the record
        (lambda _d, at: at + 25, 8, it.MAX_CHUNK_UNCOMPRESSED_BYTES + 1),  # past the bound
    ],
)
def test_a_chunk_record_whose_lengths_run_past_it_or_the_bound_is_refused(
    forged: _Forged,
    caplog: pytest.LogCaptureFixture,
    spies: list[str],
    where: Callable[[bytes, int], int],
    width: int,
    value: int,
) -> None:
    _tcc2_patch(forged, where, width, value)
    _tcc2_refused(forged, caplog)
    assert spies == []


def test_an_uncompressed_chunk_whose_records_differ_from_its_size_is_refused(
    forged: _Forged, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tcc2_rewrite(forged, monkeypatch, CompressionType.NONE)
    declared = vf._vf_chunk_indexes(_tcc2_segment(forged).read_bytes())[0].uncompressed_size
    _tcc2_patch(forged, lambda _d, at: at + 25, 8, declared - 1)
    _tcc2_refused(forged, caplog)


def test_an_honest_uncompressed_chunk_is_accepted(
    forged: _Forged, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tcc2_rewrite(forged, monkeypatch, CompressionType.NONE)
    assert isinstance(cv._cv_checked(cv._cv_place(forged[0]), forged[1]), cv.Converted)


def test_a_frame_with_no_content_size_and_an_honest_size_is_accepted(
    forged: _Forged, monkeypatch: pytest.MonkeyPatch, spies: list[str]
) -> None:
    _tcc2_rewrite(forged, monkeypatch, CompressionType.ZSTD, compress=_tcc2_unsized)
    data = _tcc2_segment(forged).read_bytes()
    at = vf._vf_chunk_indexes(data)[0].chunk_start_offset
    assert zstandard.frame_content_size(data[at + 53 :]) == -1
    assert isinstance(cv._cv_checked(cv._cv_place(forged[0]), forged[1]), cv.Converted)
    assert "zstd" in spies  # the library's own cap held the read


def test_a_summary_whose_index_names_another_compression_than_the_record_is_refused(
    forged: _Forged, caplog: pytest.LogCaptureFixture, spies: list[str]
) -> None:
    path = _tcc2_segment(forged)
    data = path.read_bytes()
    word = b"\x04\x00\x00\x00zstd"
    start = vf._vf_chunk_indexes(data)[0].chunk_start_offset
    at = data.index(word, start + 41)  # the first after the record's own: the summary's index
    path.write_bytes(data[:at] + b"\x04\x00\x00\x00ZSTD" + data[at + len(word) :])
    _tcc2_refused(forged, caplog)
    assert spies == []


def test_a_summary_index_naming_no_chunk_record_is_refused(
    forged: _Forged, caplog: pytest.LogCaptureFixture
) -> None:
    path = _tcc2_segment(forged)
    data = path.read_bytes()
    start = vf._vf_chunk_indexes(data)[0].chunk_start_offset
    offset = start.to_bytes(8, "little")
    at = data.index(offset, start + 9 + int.from_bytes(data[start + 1 : start + 9], "little"))
    path.write_bytes(data[:at] + (start + 1).to_bytes(8, "little") + data[at + 8 :])
    _tcc2_refused(forged, caplog)


# ── (b) the watch ────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def dirs(tmp_path: Path) -> Iterator[tuple[Path, Path]]:
    work, out = tmp_path / "work", tmp_path / "out"
    for path in (out, work):
        path.mkdir(mode=0o700)
    (work / "stderr.txt").write_bytes(b"e" * 16)
    yield out, work
    for path in (out, work):
        with contextlib.suppress(OSError):
            os.chmod(path, 0o700)


def _tcc2_over(dirs: tuple[Path, Path]) -> bool:
    """Over its output bound (C4c: `_cv_trip` names the cause; these are all the output's)."""
    trip = cv._cv_trip(cv._cv_place(dirs[0]), cv._cv_place(dirs[1]))
    assert trip in (None, cv._CvTrip("output"))
    return trip is not None


def test_an_empty_out_and_stderr_alone_are_not_over(dirs: tuple[Path, Path]) -> None:
    assert _tcc2_over(dirs) is False


@pytest.mark.skipif(os.getuid() == 0, reason="mode 000 does not bind root")
def test_an_unlistable_out_is_over(dirs: tuple[Path, Path]) -> None:
    out, _ = dirs
    (out / "result.json").write_bytes(b"{}")
    os.chmod(out, 0)
    assert _tcc2_over(dirs) is True


def test_a_file_removed_between_the_listing_and_the_stat_is_not_over(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    out, _ = dirs
    (out / "gone.mcap").write_bytes(b"x")
    real = os.scandir
    raised: list[str] = []

    class Gone:
        def __init__(self, entry: Any) -> None:
            self.entry, self.name = entry, entry.name

        def stat(self, *, follow_symlinks: bool = True) -> Any:
            if not raised:
                raised.append(self.name)
                raise FileNotFoundError(self.name)
            return self.entry.stat(follow_symlinks=follow_symlinks)

    @contextlib.contextmanager
    def scandir(path: Any) -> Iterator[list[Any]]:
        with real(path) as entries:
            yield [Gone(entry) for entry in entries]

    monkeypatch.setattr(os, "scandir", scandir)
    assert _tcc2_over(dirs) is False
    assert raised


_TCC2_SMALL_BOUND = 64 * 1024  # past a 16-byte file's blocks (C5(c) counts those: 4 KiB on ext4)


def _tcc2_big_work_file(work: Path) -> None:
    (work / "other.bin").write_bytes(b"x" * 2 * _TCC2_SMALL_BOUND)


def _tcc2_many_work_files(work: Path) -> None:
    for i in range(4):
        (work / f"f{i}").touch()


def _tcc2_work_directory(work: Path) -> None:
    (work / "sub").mkdir()


@pytest.mark.parametrize(
    "forge", [_tcc2_big_work_file, _tcc2_many_work_files, _tcc2_work_directory]
)
def test_work_past_its_bounds_or_holding_a_directory_is_over(
    dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, forge: Callable[[Path], None]
) -> None:
    monkeypatch.setattr(it, "CHILD_OUTPUT_MAX_BYTES", _TCC2_SMALL_BOUND)
    monkeypatch.setattr(it, "CHILD_OUTPUT_MAX_FILES", 4)
    assert _tcc2_over(dirs) is False  # stderr.txt alone, under both bounds
    forge(dirs[1])
    assert _tcc2_over(dirs) is True


# ── (c) what the child left running ──────────────────────────────────────────────────────────


async def _tcc2_gone(pid: int) -> bool:
    for _ in range(_TCC2_WAIT_STEPS):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        await asyncio.sleep(0.1)
    return False


def _tcc2_checks(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The check word of each `recording output refused` line, read off its message (L1b)."""
    said = (r.getMessage() for r in caplog.records)
    return [m.rpartition(" check=")[2] for m in said if m.startswith("recording output refused: ")]


def _tcc2_left_behind(caplog: pytest.LogCaptureFixture) -> list[Any]:
    return _tcc2_end_field(caplog, "left_behind")


async def test_a_grandchild_in_the_childs_session_is_ended_after_an_exit_0(
    job: tuple[Path, Path], spawn: _Tcc2Spawn, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    left: int | None = None
    try:
        answer = await _tcc2_run(job, "tcc2.leaves")
        assert spawn.processes[0].returncode == 0
        left = int((job[0] / "left.txt").read_text())
        assert answer == cv.ImportFailure("converter_failed")  # it wrote no run
        assert await _tcc2_gone(left)
        assert _tcc2_left_behind(caplog) == [1]
    finally:
        if left is not None:
            _tcc2_end(left, spawn.processes[0].pid)


async def test_a_grandchild_that_left_the_session_is_not_found_the_stated_residual(
    job: tuple[Path, Path], spawn: _Tcc2Spawn, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    escaped: int | None = None
    try:
        await _tcc2_run(job, "tcc2.escapes")
        escaped = int((job[0] / "escaped.txt").read_text())
        assert _tcc2_session(escaped) == escaped  # alive, its own session: the sweep missed it
        assert _tcc2_left_behind(caplog) == [0]
    finally:
        if escaped is not None:
            _tcc2_end(escaped, escaped)
            assert await _tcc2_gone(escaped)


def test_the_stat_parser_takes_the_fields_after_the_last_parenthesis() -> None:
    line = b"4242 (a) b ) (c)) S 7 8 99 0 -1 4194560 0 0\n"
    assert cv._cv_session_of(line) == 99
    assert cv._cv_session_of(b"garbage") is None
    assert cv._cv_session_of(b"1 (x) S 2") is None


def test_a_sweep_for_a_session_no_process_has_ends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[Any] = []
    monkeypatch.setattr(signal, "pidfd_send_signal", lambda *a, **k: sent.append(a))
    assert cv._cv_sweep(_TCC2_NO_SESSION) == (0, False)
    assert sent == []


def test_a_platform_without_pidfds_skips_the_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(os, "pidfd_open", raising=False)
    assert cv._cv_sweep(os.getsid(0)) == (0, False)  # our own session: nothing may be signalled


def test_a_zombie_is_no_member_of_its_session() -> None:
    assert cv._cv_session_of(b"7 (x) Z 2 3 99 0 -1\n") is None
    assert cv._cv_session_of(b"7 (x) S 2 3 99 0 -1\n") == 99


def _tcc2_fake_proc(monkeypatch: pytest.MonkeyPatch, passes: list[list[str]]) -> list[str]:
    """`/proc` listed as `passes` (the last one again past them), every pid a member of
    `_TCC2_NO_SESSION`; returns the pids the sweep ended, in order, and one "pass" a listing."""
    events: list[str] = []
    real = os.listdir

    def listdir(path: Any = ".") -> list[str]:
        if Path(path) != cv._CV_PROC:
            return real(path)
        listed = passes[min(events.count("pass"), len(passes) - 1)]
        events.append("pass")
        return listed

    def end_one(pid: str, session: int) -> bool:
        events.append(pid)
        return session == _TCC2_NO_SESSION

    monkeypatch.setattr(os, "listdir", listdir)
    monkeypatch.setattr(cv, "_cv_session", lambda _pid: _TCC2_NO_SESSION)
    monkeypatch.setattr(cv, "_cv_end_one", end_one)
    return events


def test_a_member_that_appears_during_the_sweep_is_ended_by_a_later_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = _tcc2_fake_proc(monkeypatch, [["101"], ["102"], []])
    assert cv._cv_sweep(_TCC2_NO_SESSION) == (2, False)  # the last pass found none
    assert events == ["pass", "101", "pass", "102", "pass"]


def test_a_member_that_never_goes_away_stops_the_sweep_at_its_pass_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = _tcc2_fake_proc(monkeypatch, [["101"]])
    # one process however often signalled, and still there at the last pass
    assert cv._cv_sweep(_TCC2_NO_SESSION) == (1, True)
    assert events.count("pass") == cv._CV_SWEEP_PASSES


# ── C5(d) the end-of-run line: stderr read through `work`'s descriptor, and who is still alive ──


def _tcc2_end_field(caplog: pytest.LogCaptureFixture, name: str) -> list[Any]:
    """`name`'s value in each `recording converter ended` line, read off its message (L1b): an
    integer, a boolean or None as written."""
    fixed, words = "recording converter ended: ", {"True": True, "False": False, "None": None}
    said = [r.getMessage() for r in caplog.records]
    pairs = [dict(p.split("=", 1) for p in m[len(fixed) :].split(" ")) for m in said
             if m.startswith(fixed)]  # fmt: skip
    return [words[p[name]] if p[name] in words else int(p[name]) for p in pairs]


async def test_a_work_swapped_for_a_link_logs_no_stderr_size_through_it(
    job: tuple[Path, Path],
    spawn: _Tcc2Spawn,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(it, "CHILD_WATCH_SECONDS", 60)  # no tick: the end line alone reads it
    caplog.set_level(logging.INFO)
    answer = await _tcc2_run(job, "tcc2.swaps_work")
    assert job[0].is_symlink() and (job[0] / "stderr.txt").stat().st_size == 1024 * 1024
    assert answer == cv.ImportFailure("converter_failed")
    assert _tcc2_end_field(caplog, "stderr_bytes") == [-1]


async def test_a_stderr_swapped_for_a_link_to_a_big_file_logs_minus_one(
    job: tuple[Path, Path],
    spawn: _Tcc2Spawn,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(it, "CHILD_WATCH_SECONDS", 60)
    caplog.set_level(logging.INFO)
    await _tcc2_run(job, "tcc2.links_stderr")
    assert (job[0] / "stderr.txt").is_symlink()
    assert _tcc2_end_field(caplog, "stderr_bytes") == [-1]  # neither the target's nor the link's


async def test_an_honest_run_logs_its_stderr_size_and_no_one_still_alive(
    job: tuple[Path, Path], spawn: _Tcc2Spawn, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    answer = await _tcc2_run(job)
    assert isinstance(answer, cv.Converted), answer
    assert _tcc2_end_field(caplog, "stderr_bytes") == [(job[0] / "stderr.txt").stat().st_size]
    assert _tcc2_end_field(caplog, "still_alive") == [False]
    assert _tcc2_end_field(caplog, "left_behind") == [0]


async def test_a_member_that_never_goes_away_is_logged_still_alive(
    job: tuple[Path, Path],
    spawn: _Tcc2Spawn,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cv, "_cv_members", lambda _session: ["101"])  # never signalled for real
    monkeypatch.setattr(cv, "_cv_end_one", lambda _pid, _session: True)
    caplog.set_level(logging.INFO)
    await _tcc2_run(job)
    assert _tcc2_end_field(caplog, "still_alive") == [True]
    assert _tcc2_end_field(caplog, "left_behind") == [1]


class _Tcc2Ended:
    """A child that has exited: `_cv_end` goes straight to the sweep."""

    pid = _TCC2_NO_SESSION
    returncode = 0


async def test_a_cancellation_during_the_sweep_is_re_raised_after_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    started = threading.Event()

    def sweep(_session: int) -> tuple[int, bool]:
        order.append("sweep started")
        started.set()
        time.sleep(0.3)
        order.append("sweep ended")
        return 0, False

    monkeypatch.setattr(cv, "_cv_sweep", sweep)
    ending = asyncio.ensure_future(cv._cv_end(_Tcc2Ended()))  # type: ignore[arg-type]
    assert await asyncio.to_thread(started.wait, 5)
    ending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await ending
    order.append("cancellation raised")
    await asyncio.sleep(0.5)  # a sweep the cancellation did not wait for ends before the check
    assert order == ["sweep started", "sweep ended", "cancellation raised"]


# ── (d) what is filed is what was validated ──────────────────────────────────────────────────


async def test_a_segment_with_a_second_hard_link_is_refused(
    job: tuple[Path, Path], spawn: _Tcc2Spawn, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    answer = await _tcc2_run(job, "tcc2.links")
    assert spawn.processes[0].returncode == 0
    assert any(os.lstat(path).st_nlink == 2 for path in job[1].iterdir())
    assert answer == cv.ImportFailure("converter_failed")
    assert _tcc2_checks(caplog) == ["directory"]


async def test_the_digests_are_the_validated_bytes_of_each_file_read_once(
    job: tuple[Path, Path], spawn: _Tcc2Spawn, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    through: list[str] = []  # opened by a path, not by a name under the directory's descriptor
    real_open = os.open

    def os_open(path: Any, *args: Any, **kwargs: Any) -> int:
        (opened if kwargs.get("dir_fd") is not None else through).append(str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", os_open)
    answer = await _tcc2_run(job)
    assert isinstance(answer, cv.Converted), answer
    out = job[1]
    files = set(os.listdir(out))
    assert set(answer.digests) == files
    assert {"result.json", "manifest.json"} <= files
    for name, digest in answer.digests.items():
        assert digest == hashlib.sha256((out / name).read_bytes()).hexdigest()
    assert [p for p in through if Path(p).parent == out] == []  # never through the path again
    telemetry = {s.file for s in answer.result.segments}
    # a telemetry segment twice (its bounds, then the reader: the same digest), the rest once
    assert sorted(opened) == sorted([*files, *telemetry])
    assert all(p.returncode is not None for p in spawn.processes)
    assert sys.executable  # the real child ran
