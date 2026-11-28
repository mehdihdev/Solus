"""SOLUSDEV-330 P6-11: the parent converter (P6 spec 1.7): it starts the child with the argv and the
six-name environment only, bounds it by the wall clock and by its output directory, ends its
process group, and reads its exit. The real child runs on a committed fixture; every other child is
a test module: a patched `CHILD_MODULE` that the spawn double runs as `-I -c <its source>` (a test
module is not importable under `-I`), with every other argument the converter gave unchanged.
Each test ends every child it started (the spawn fixture's teardown).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import stat
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4, uuid5

import pytest
from solus_api.core.logging import _ConsoleFormatter
from solus_api.livebench import child_cage as cg
from solus_api.livebench.recordings import converter as cv
from solus_api.livebench.recordings import import_types as it

_TCV_FIXTURES = Path(__file__).parent / "fixtures" / "recordings"
_TCV_REPO = Path(__file__).resolve().parents[3]
_TCV_EXEC = asyncio.create_subprocess_exec
_TCV_ENV_NAMES = {
    "PATH", "LC_ALL", "HOME", "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "SQLITE_TMPDIR",
}  # fmt: skip
_TCV_MIB = 1024 * 1024
_TCV_OPT_IN = "SOLUS_CONVERTER_WITHOUT_LANDLOCK"  # D: the operator's opt-in, and the allowance
_TCV_STDERR_MARK = "stderr-text-the-parent-never-shows"

# the test children: sys.argv is ["-c", bag, out, run id, format]
_TCV_SOURCES = {
    "tcv.sleeper": (
        "import json, os, resource, time\n"
        "resource.setrlimit(resource.RLIMIT_NPROC, (0, 0))\n"
        "pid = -1\n"
        "try:\n"
        "    pid = os.fork()\n"
        "except OSError:\n"
        "    pass\n"
        "if pid == 0:\n"
        "    time.sleep(120)\n"
        "    os._exit(0)\n"
        "with open('probe.json', 'w') as f:\n"
        "    json.dump({'grandchild': pid}, f)\n"
        "time.sleep(120)\n"
    ),
    "tcv.writer": (
        "import os, sys, time\n"
        "os.makedirs(sys.argv[2], mode=0o700, exist_ok=True)\n"
        "for i in range(64):\n"
        "    with open(os.path.join(sys.argv[2], f'f{i:03d}'), 'wb') as f:\n"
        "        f.write(b'x' * 1048576)\n"
        "    time.sleep(0.15)\n"
        "time.sleep(120)\n"
    ),
    "tcv.many": (
        "import os, sys, time\n"
        "os.makedirs(sys.argv[2], mode=0o700, exist_ok=True)\n"
        "for i in range(2049):\n"
        "    open(os.path.join(sys.argv[2], f'e{i:05d}'), 'wb').close()\n"
        "time.sleep(120)\n"
    ),
    "tcv.refuses": (
        "import os, sys\n"
        "os.makedirs(sys.argv[2], mode=0o700, exist_ok=True)\n"
        "with open(os.path.join(sys.argv[2], 'result.json'), 'w') as f:\n"
        "    f.write(REFUSAL)\n"
        "sys.exit(3)\n"
    ),
    # ended by the CPU bound's signal, and by a kill the parent cannot tell from a memory one
    "tcv.xcpu": (
        "import os, resource, signal\n"
        "resource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n"
        "os.kill(os.getpid(), signal.SIGXCPU)\n"
    ),
    "tcv.killed": "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n",
    # the real child's own bounds (its CPU bound patched to 3 s, so its soft bound is 1 s), then a
    # busy loop: the kernel's SIGXCPU at the soft bound ends it
    "tcv.spins": (
        "from solus_api.livebench.recordings import import_types as it\n"
        "it.CHILD_CPU_SECONDS = 3\n"
        "from solus_api.livebench.recordings import convert_child as cc\n"
        "cc._cc_limits(*cc._CC_BOUNDS)\n"
        "while True:\n"
        "    pass\n"
    ),
    "tcv.fails": f"import sys\nsys.stderr.write({_TCV_STDERR_MARK!r})\nsys.exit(1)\n",
    "tcv.silent": "import sys\nsys.exit(0)\n",
    "tcv.unconfined": "import sys\nsys.exit(4)\n",  # the child's cage did not apply (P6-28)
    "tcv.privileged": "import sys\nsys.exit(5)\n",  # the child found itself privileged
    "tcv.huge": (
        "import os, sys\n"
        "os.makedirs(sys.argv[2], mode=0o700, exist_ok=True)\n"
        "with open(os.path.join(sys.argv[2], 'result.json'), 'wb') as f:\n"
        "    f.write(b' ' * (1048576 + 1))\n"
        "sys.exit(0)\n"
    ),
}


class _TcvSpawn:
    """Records every start; runs a test module's source in place of `-m <its name>`."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple[str, ...], dict[str, Any]]] = []
        self.processes: list[asyncio.subprocess.Process] = []
        self.refusal = ""

    async def __call__(self, *argv: str, **kwargs: Any) -> asyncio.subprocess.Process:
        self.calls.append((argv, kwargs))
        run = list(argv)
        if argv[3] in _TCV_SOURCES:
            source = _TCV_SOURCES[argv[3]].replace("REFUSAL", repr(self.refusal))
            run = [argv[0], "-I", "-c", source, *argv[4:]]
        process = await _TCV_EXEC(*run, **kwargs)
        self.processes.append(process)
        return process


@pytest.fixture
def spawn(monkeypatch: pytest.MonkeyPatch) -> Iterator[_TcvSpawn]:
    double = _TcvSpawn()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", double)
    yield double
    for process in double.processes:  # only the children this test started, still running
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)


@pytest.fixture(autouse=True)
def _tcv_no_opt_in(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No test inherits the operator's opt-in (D) from this process, nor a value read before."""
    monkeypatch.delenv(_TCV_OPT_IN, raising=False)
    cv._cv_opted_in.cache_clear()
    yield
    cv._cv_opted_in.cache_clear()


@pytest.fixture
def job(tmp_path: Path) -> tuple[Path, Path, Path]:
    spool = tmp_path / "imports"
    spool.mkdir(mode=0o700)
    import_id = uuid4()
    return spool, spool / f"{import_id}.work", spool / f"{import_id}.out"


async def _tcv_run(
    job: tuple[Path, Path, Path], run_id: UUID | None = None, module: str | None = None
) -> cv.Converted | cv.ImportFailure:
    _, work, out = job
    bag = _TCV_FIXTURES / "bench_mcap_plain.mcap"
    if module is not None:
        it_module = it.CHILD_MODULE
        it.CHILD_MODULE = module  # type: ignore[misc]
        try:
            return await cv.run_converter(
                bag, run_id=run_id or uuid4(), format="mcap", work=work, out=out
            )
        finally:
            it.CHILD_MODULE = it_module  # type: ignore[misc]
    return await cv.run_converter(bag, run_id=run_id or uuid4(), format="mcap", work=work, out=out)


def _tcv_ended(spawn: _TcvSpawn) -> None:
    assert spawn.processes and all(p.returncode is not None for p in spawn.processes)


# ── the real child ───────────────────────────────────────────────────────────────────────────


async def test_the_plain_fixture_gives_a_run_whose_manifest_and_result_agree(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn
) -> None:
    run_id = uuid4()
    answer = await _tcv_run(job, run_id)
    assert isinstance(answer, cv.Converted)
    assert answer.out_dir == job[2]
    result, manifest = answer.result, answer.manifest
    assert manifest.devices == [channel.device_id for channel in result.channels]
    assert [s.artifact_id for s in manifest.segments] == [
        uuid5(run_id, s.file) for s in result.segments
    ]
    assert [s.artifact_id for s in manifest.sensors] == [
        uuid5(run_id, s.segment.file) for s in result.sensors
    ]
    assert result.segments and result.sensors
    _tcv_ended(spawn)


async def test_the_child_starts_with_the_argv_and_the_six_names_only(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("SOLUS_TEST_CHILD_LIMITS", "SOLUS_DATABASE_URL", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(name, "1")
    spool, work, out = job
    run_id = uuid4()
    answer = await _tcv_run(job, run_id)
    assert isinstance(answer, cv.Converted)  # the switch would have added keys the parent refuses
    [(argv, kwargs)] = spawn.calls
    bag = str(_TCV_FIXTURES / "bench_mcap_plain.mcap")
    assert list(argv) == [
        sys.executable, "-I", "-m", it.CHILD_MODULE, bag, str(out), str(run_id), "mcap",
    ]  # fmt: skip
    assert "shell" not in kwargs
    assert kwargs["stdin"] == asyncio.subprocess.DEVNULL
    assert kwargs["stdout"] == asyncio.subprocess.DEVNULL
    assert kwargs["start_new_session"] is True
    assert set(kwargs["env"]) == _TCV_ENV_NAMES
    assert kwargs["env"] == {
        "PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": str(work),
        "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
        "SQLITE_TMPDIR": str(work),  # P6C G4: a sort that spills stays in the caged work dir
    }  # fmt: skip
    assert Path(kwargs["cwd"]) == work
    assert stat.S_IMODE(os.lstat(work).st_mode) == 0o700
    assert work.parent == out.parent == spool
    assert work.name.endswith(".work") and out.name == work.name.replace(".work", ".out")
    assert not work.resolve().is_relative_to(_TCV_REPO)
    _tcv_ended(spawn)


# ── the parent's bounds ──────────────────────────────────────────────────────────────────────


async def test_past_the_wall_bound_the_group_is_ended_and_the_answer_is_timed_out(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(it, "CHILD_WALL_SECONDS", 2)
    began = time.monotonic()
    answer = await _tcv_run(job, module="tcv.sleeper")
    assert answer == cv.ImportFailure("timed_out")
    assert time.monotonic() - began < 10
    _tcv_ended(spawn)
    assert spawn.processes[0].returncode == -signal.SIGKILL
    grandchild = json.loads((job[1] / "probe.json").read_text())["grandchild"]
    if os.getuid() == 0:  # NPROC does not bind root: the group kill ended the grandchild too
        for _ in range(50):
            try:
                os.kill(grandchild, 0)
            except ProcessLookupError:
                break
            await asyncio.sleep(0.1)
        with pytest.raises(ProcessLookupError):
            os.kill(grandchild, 0)
    else:  # a non-root uid cannot fork under NPROC 0: no grandchild exists
        assert grandchild == -1


async def test_an_output_past_its_bytes_is_ended_before_twice_the_bound(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(it, "CHILD_OUTPUT_MAX_BYTES", 8 * _TCV_MIB)
    monkeypatch.setattr(it, "CHILD_WATCH_SECONDS", 0.25)
    answer = await _tcv_run(job, module="tcv.writer")
    assert answer == cv.ImportFailure("limit_exceeded", "file_size")
    _tcv_ended(spawn)
    total = sum(entry.stat().st_size for entry in os.scandir(job[2]))
    assert 8 * _TCV_MIB < total < 16 * _TCV_MIB


async def test_an_output_past_its_file_count_is_ended(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(it, "CHILD_WATCH_SECONDS", 0.25)
    began = time.monotonic()
    answer = await _tcv_run(job, module="tcv.many")
    assert answer == cv.ImportFailure("limit_exceeded", "file_size")
    assert time.monotonic() - began < 30
    _tcv_ended(spawn)


def _tcv_free(monkeypatch: pytest.MonkeyPatch, free: int | None) -> list[int]:
    """`os.fstatvfs` answers `free` bytes available (None: an error); the descriptors asked."""
    asked: list[int] = []

    def fake(fd: int) -> os.statvfs_result:
        asked.append(fd)
        if free is None:
            raise OSError(5, "unreadable")
        return os.statvfs_result((4096, 1, 1 << 40, free, free, 1000, 1000, 1000, 0, 255))

    monkeypatch.setattr(os, "fstatvfs", fake)
    return asked


def test_the_watch_names_its_cause_and_the_output_s_comes_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, work = tmp_path / "out", tmp_path / "work"
    for place in (out, work):
        place.mkdir(mode=0o700)
    places = cv._cv_place(out), cv._cv_place(work)
    _tcv_free(monkeypatch, 5)
    assert cv._cv_trip(*places) == cv._CvTrip("disk", 5)
    (out / "inner").mkdir()  # a directory in the output: the output's fault, whatever the disk
    assert cv._cv_trip(*places) == cv._CvTrip("output")


@pytest.mark.parametrize(
    ("size", "free", "trip"),
    [
        (_TCV_MIB + 1, 5, cv._CvTrip("output")),  # C6a: past the bytes, whatever the disk
        (_TCV_MIB, 5, cv._CvTrip("disk", 5)),  # at the bytes: the disk's
        (_TCV_MIB + 1, it.IMPORT_SPOOL_FREE_SLACK, cv._CvTrip("output")),
        (_TCV_MIB, it.IMPORT_SPOOL_FREE_SLACK, None),
    ],
)
def test_the_output_s_bytes_are_compared_before_the_disk_s_free_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, size: int, free: int, trip: cv._CvTrip | None
) -> None:
    """C6a (containment review round 5, finding 1): the byte total is summed in full and
    compared before a free space under the floor is named."""
    monkeypatch.setattr(it, "CHILD_OUTPUT_MAX_BYTES", _TCV_MIB)
    out, work = tmp_path / "out", tmp_path / "work"
    for place in (out, work):
        place.mkdir(mode=0o700)
    (out / "a").write_bytes(b"x" * (size // 2))
    (work / "b").write_bytes(b"x" * (size - size // 2))
    _tcv_free(monkeypatch, free)
    assert cv._cv_trip(cv._cv_place(out), cv._cv_place(work)) == trip


def _tcv_end_watch(caplog: pytest.LogCaptureFixture) -> tuple[str, str, str]:
    """(bound, watch, free) of the one `recording converter ended` line."""
    (ended,) = _tcv_said(caplog.records, "recording converter ended")
    pairs = _tcv_pairs(ended, "recording converter ended")
    return pairs["bound"], pairs["watch"], pairs["free"]


async def _tcv_sleeper_under(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture, free: int | None,
) -> cv.Converted | cv.ImportFailure:  # fmt: skip
    asked = _tcv_free(monkeypatch, free)
    monkeypatch.setattr(it, "CHILD_WATCH_SECONDS", 0.1)
    monkeypatch.setattr(it, "CHILD_WALL_SECONDS", 15)
    caplog.set_level(logging.DEBUG, logger=cv.logger.name)
    answer = await _tcv_run(job, module="tcv.sleeper")
    assert asked
    _tcv_ended(spawn)
    assert spawn.processes[0].returncode == -signal.SIGKILL  # the group was ended
    return answer


@pytest.mark.parametrize("free", [it.IMPORT_SPOOL_FREE_SLACK - 1, 0])
async def test_a_filesystem_under_its_free_slack_ends_the_child_as_converter_failed_not_the_file(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture, free: int,
) -> None:  # fmt: skip
    """C3a (review round 2, finding 2) made the watch read the free space too (bytes the
    directory sum never sees still fill the disk). C4c (round 3, finding 5): other writers can
    take it under the floor, so the file is not blamed: `converter_failed`, no limit, and the
    end line names the disk and the free bytes."""
    answer = await _tcv_sleeper_under(job, spawn, monkeypatch, caplog, free)
    assert answer == cv.ImportFailure("converter_failed")
    assert _tcv_end_watch(caplog) == ("converter_failed", "disk", str(free))


async def test_an_unreadable_free_space_stays_over_the_output_bound(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """An error of the listing, not a full disk: fail closed as every other unreadable answer."""
    answer = await _tcv_sleeper_under(job, spawn, monkeypatch, caplog, None)
    assert answer == cv.ImportFailure("limit_exceeded", "file_size")
    assert _tcv_end_watch(caplog) == ("limit_exceeded", "output", "None")


async def test_an_output_past_its_bytes_names_the_output_on_the_end_line(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    monkeypatch.setattr(it, "CHILD_OUTPUT_MAX_BYTES", 2 * _TCV_MIB)
    monkeypatch.setattr(it, "CHILD_WATCH_SECONDS", 0.1)
    caplog.set_level(logging.DEBUG, logger=cv.logger.name)
    answer = await _tcv_run(job, module="tcv.writer")
    assert answer == cv.ImportFailure("limit_exceeded", "file_size")
    _tcv_ended(spawn)
    assert _tcv_end_watch(caplog) == ("limit_exceeded", "output", "None")


def _tcv_summed(entries: Iterator[os.DirEntry[str]], past: list[int]) -> Iterator[os.DirEntry[str]]:
    """The listing's entries as they are; once it is read whole, its bytes (as the watch counts
    them, from the same cached `stat`) join `past` when they pass the output's total."""
    total = 0
    for entry in entries:
        with contextlib.suppress(FileNotFoundError):
            total += cv._cv_bytes(entry.stat(follow_symlinks=False))
        yield entry
    if total > it.CHILD_OUTPUT_MAX_BYTES:
        past.append(total)


async def test_an_output_past_its_bytes_as_the_disk_falls_under_its_floor_names_the_output(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """C6a (containment review round 5, finding 1): the free space reads under the floor from
    the first listing whose own bytes pass the total, so the floor and the bytes trip in the
    same tick: the output's fault is named, not the disk's."""
    real_scandir, real_free = os.scandir, os.fstatvfs
    monkeypatch.setattr(it, "CHILD_OUTPUT_MAX_BYTES", 3 * _TCV_MIB // 2)
    monkeypatch.setattr(it, "CHILD_WATCH_SECONDS", 0.05)
    past: list[int] = []  # the listings that summed past the total
    lows: list[int] = []

    @contextlib.contextmanager
    def summing(fd: int) -> Iterator[Iterator[os.DirEntry[str]]]:
        with real_scandir(fd) as entries:
            yield _tcv_summed(entries, past)

    def low_once_past(fd: int) -> os.statvfs_result:
        if past:
            lows.append(fd)
            return os.statvfs_result((4096, 1, 1 << 40, 5, 5, 1000, 1000, 1000, 0, 255))
        return real_free(fd)

    monkeypatch.setattr(os, "scandir", summing)
    monkeypatch.setattr(os, "fstatvfs", low_once_past)
    caplog.set_level(logging.DEBUG, logger=cv.logger.name)
    answer = await _tcv_run(job, module="tcv.writer")
    _tcv_ended(spawn)
    assert lows
    assert answer == cv.ImportFailure("limit_exceeded", "file_size")
    assert _tcv_end_watch(caplog) == ("limit_exceeded", "output", "None")


@pytest.mark.parametrize("free", [it.IMPORT_SPOOL_FREE_SLACK, it.IMPORT_SPOOL_FREE_SLACK + 1])
async def test_a_filesystem_at_or_above_its_free_slack_changes_nothing(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture, free: int,
) -> None:  # fmt: skip
    asked = _tcv_free(monkeypatch, free)
    monkeypatch.setattr(it, "CHILD_WATCH_SECONDS", 0.05)  # ticks while the real child converts
    caplog.set_level(logging.DEBUG, logger=cv.logger.name)
    answer = await _tcv_run(job)
    assert isinstance(answer, cv.Converted)
    assert asked
    _tcv_ended(spawn)
    assert _tcv_end_watch(caplog) == ("None", "none", "None")


async def test_a_cancelled_caller_kills_the_child_and_the_cancellation_goes_on(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn
) -> None:
    task = asyncio.create_task(_tcv_run(job, module="tcv.sleeper"))
    for _ in range(100):
        if (job[1] / "probe.json").exists():
            break
        await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    _tcv_ended(spawn)
    assert spawn.processes[0].returncode == -signal.SIGKILL


# ── the exit ─────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("refusal", "expected"),
    [
        ({"reason": "limit_exceeded", "limit": "cpu"}, cv.ImportFailure("limit_exceeded", "cpu")),
        ({"reason": "unreadable", "limit": None}, cv.ImportFailure("unreadable")),
        ({"reason": "rm -rf", "limit": None}, cv.ImportFailure("converter_failed")),
        ({"reason": "unreadable", "limit": "cpu"}, cv.ImportFailure("converter_failed")),
        ({"reason": "unreadable", "limit": None, "x": 1}, cv.ImportFailure("converter_failed")),
    ],
)
async def test_exit_3_answers_the_reason_its_result_states(
    job: tuple[Path, Path, Path],
    spawn: _TcvSpawn,
    refusal: dict[str, Any],
    expected: cv.ImportFailure,
) -> None:
    spawn.refusal = json.dumps(refusal)
    assert await _tcv_run(job, module="tcv.refuses") == expected
    _tcv_ended(spawn)


@pytest.mark.parametrize("module", ["tcv.fails", "tcv.silent", "tcv.huge"])
async def test_another_exit_no_result_or_a_result_past_1_mib_is_converter_failed(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn, module: str
) -> None:
    assert await _tcv_run(job, module=module) == cv.ImportFailure("converter_failed")
    _tcv_ended(spawn)


async def test_stderr_text_reaches_no_log_record_and_no_answer(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    answer = await _tcv_run(job, module="tcv.fails")
    assert answer == cv.ImportFailure("converter_failed")
    assert _TCV_STDERR_MARK in (job[1] / "stderr.txt").read_text()  # the child did write it
    assert caplog.records
    for record in caplog.records:
        assert _TCV_STDERR_MARK not in record.getMessage()
        assert _TCV_STDERR_MARK not in repr(record.__dict__)
    assert _TCV_STDERR_MARK not in repr(answer)
    _tcv_ended(spawn)


# ── the CPU bound (finding 14): the child's soft bound sends SIGXCPU ───────────────────────────


@pytest.mark.parametrize(
    ("module", "code", "expected"),
    [
        ("tcv.xcpu", -signal.SIGXCPU, cv.ImportFailure("limit_exceeded", "cpu")),
        ("tcv.killed", -signal.SIGKILL, cv.ImportFailure("converter_failed")),
    ],
)
async def test_a_child_ended_by_sigxcpu_is_the_cpu_limit_and_a_killed_one_is_converter_failed(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn, caplog: pytest.LogCaptureFixture,
    module: str, code: int, expected: cv.ImportFailure,
) -> None:  # fmt: skip
    caplog.set_level(logging.DEBUG, logger=cv.logger.name)
    run_id = uuid4()
    assert await _tcv_run(job, run_id, module=module) == expected
    _tcv_ended(spawn)
    assert spawn.processes[0].returncode == code
    assert not any(name.startswith("core") for name in os.listdir(job[1]))  # no core file
    (ended,) = _tcv_said(caplog.records, "recording converter ended")
    pairs = _tcv_pairs(ended, "recording converter ended")
    assert list(pairs) == [
        "run", "exit_code", "bound", "watch", "free", "left_behind", "still_alive", "stderr_bytes"
    ]  # fmt: skip
    assert (pairs["run"], pairs["exit_code"], pairs["bound"]) == (str(run_id), str(code), "None")
    assert str(job[0]) not in ended.getMessage()


async def test_the_real_child_s_cpu_bound_ends_a_busy_child_as_the_cpu_limit(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn
) -> None:
    """The child's own bounds with its CPU bound patched to 3 s: the soft bound (1 s) fires first,
    by SIGXCPU, so a CPU kill is told apart from a memory one."""
    began = time.monotonic()
    assert await _tcv_run(job, module="tcv.spins") == cv.ImportFailure("limit_exceeded", "cpu")
    assert time.monotonic() - began < 30
    _tcv_ended(spawn)
    assert spawn.processes[0].returncode == -signal.SIGXCPU
    assert not any(name.startswith("core") for name in os.listdir(job[1]))


# ── the child's cage (P6-28): its two exits, and the note once a process ──────────────────────

_TCV_NOTES = {
    "recording converter confined", "recording converter files open",
    "recording converter unconfined platform", "recording converter refused without Landlock",
}  # fmt: skip


def _tcv_said(records: list[logging.LogRecord], fixed: str) -> list[logging.LogRecord]:
    """The records whose message is `fixed`, alone or followed by `: <pairs>` (L1b)."""
    return [r for r in records if f"{r.getMessage()}: ".startswith(f"{fixed}: ")]


def _tcv_pairs(record: logging.LogRecord, fixed: str) -> dict[str, str]:
    """The `key=value` pairs after `fixed: ` in the record's message, in their order."""
    message = record.getMessage()
    assert message.startswith(fixed + ": "), message
    return dict(pair.split("=", 1) for pair in message[len(fixed) + 2 :].split(" "))


def _tcv_extras(record: logging.LogRecord) -> dict[str, Any]:
    plain = {*vars(logging.makeLogRecord({})), "message", "asctime"}
    return {name: value for name, value in vars(record).items() if name not in plain}


def _tcv_no_path(records: list[logging.LogRecord], spool: Path) -> None:
    for record in records:
        assert str(spool) not in record.getMessage() + repr(_tcv_extras(record))
        assert str(_TCV_FIXTURES) not in repr(_tcv_extras(record))


@pytest.fixture
def note_cleared() -> Iterator[None]:
    cv._cv_cage_note.cache_clear()
    yield
    cv._cv_cage_note.cache_clear()


@pytest.mark.parametrize(
    ("module", "word"), [("tcv.unconfined", "unconfined"), ("tcv.privileged", "privileged")]
)
async def test_a_child_not_confined_answers_converter_failed_and_says_why(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn, caplog: pytest.LogCaptureFixture,
    module: str, word: str,
) -> None:  # fmt: skip
    caplog.set_level(logging.DEBUG, logger=cv.logger.name)
    run_id = uuid4()
    assert await _tcv_run(job, run_id, module=module) == cv.ImportFailure("converter_failed")
    _tcv_ended(spawn)
    (said,) = _tcv_said(caplog.records, "recording converter not confined")
    assert said.levelno == logging.ERROR
    assert _tcv_pairs(said, "recording converter not confined") == {
        "run": str(run_id),
        "cage": word,
    }
    _tcv_no_path(caplog.records, job[0])


@pytest.mark.parametrize(
    ("platform", "abi", "opt_in", "level", "message", "extra"),
    [
        ("linux", 8, None, logging.INFO, "recording converter confined", {"landlock_abi": 8}),
        ("linux", 0, "1", logging.WARNING, "recording converter files open", {"landlock_abi": 0}),
        ("linux", 0, None, logging.ERROR, "recording converter refused without Landlock",
         {"landlock_abi": 0}),
        ("darwin", 8, None, logging.WARNING, "recording converter unconfined platform",
         {"platform": "darwin"}),
        ("darwin", 0, None, logging.WARNING, "recording converter unconfined platform",
         {"platform": "darwin"}),  # macOS: nothing attempted, nothing refused (owner's decision)
    ],
)  # fmt: skip
async def test_the_cage_is_noted_once_a_process(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn, caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch, note_cleared: None, platform: str, abi: int,
    opt_in: str | None, level: int, message: str, extra: dict[str, object],
) -> None:  # fmt: skip
    caplog.set_level(logging.DEBUG, logger=cv.logger.name)
    monkeypatch.setattr(cg, "cage_landlock_abi", lambda: abi)
    monkeypatch.setattr(sys, "platform", platform)
    if opt_in is not None:
        monkeypatch.setenv(_TCV_OPT_IN, opt_in)
    spool = job[0]
    for again in (job, (spool, spool / "again.work", spool / "again.out")):
        assert await _tcv_run(again, module="tcv.silent") == cv.ImportFailure("converter_failed")
    assert len(spawn.calls) == (0 if level == logging.ERROR else 2)
    said = [r for note in sorted(_TCV_NOTES) for r in _tcv_said(caplog.records, note)]
    assert [(r.levelno, r.getMessage().partition(": ")[0]) for r in said] == [(level, message)]
    assert _tcv_pairs(said[0], message) == {name: str(value) for name, value in extra.items()}
    _tcv_no_path(caplog.records, spool)


# ── D (the owner, 2026-11-23): no Landlock on Linux refuses unless the operator opted in ──────


async def test_without_landlock_and_without_the_opt_in_nothing_is_spawned(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn, caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch, note_cleared: None,
) -> None:  # fmt: skip
    caplog.set_level(logging.DEBUG, logger=cv.logger.name)
    monkeypatch.setattr(cg, "cage_landlock_abi", lambda: 0)
    monkeypatch.setattr(sys, "platform", "linux")
    run_id = uuid4()
    assert await _tcv_run(job, run_id) == cv.ImportFailure("converter_failed")
    assert spawn.calls == []
    assert not job[1].exists() and not job[2].exists()  # neither work nor out was made
    # L1b: lines whose fixed words hold a colon take their pairs after a second one
    (said,) = _tcv_said(caplog.records, "recording converter refused: no Landlock")
    assert f"run={run_id}" in _ConsoleFormatter().format(said)  # the app's one console sink
    assert said.levelno == logging.ERROR
    assert _tcv_pairs(said, "recording converter refused: no Landlock") == {"run": str(run_id)}
    assert _tcv_extras(said) == {}
    _tcv_no_path(caplog.records, job[0])


async def test_a_child_that_does_not_start_is_logged_with_its_run_and_error_type(
    job: tuple[Path, Path, Path], caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """L1b: the error's type name only, never its text (which may name a path)."""

    async def refused(*_: object) -> None:
        raise PermissionError(13, "denied", str(job[0]))

    monkeypatch.setattr(cv, "_cv_start", refused)
    caplog.set_level(logging.DEBUG, logger=cv.logger.name)
    run_id = uuid4()
    assert await _tcv_run(job, run_id) == cv.ImportFailure("converter_failed")
    (said,) = _tcv_said(caplog.records, "recording converter did not start")
    assert said.levelno == logging.WARNING
    pairs = _tcv_pairs(said, "recording converter did not start")
    assert pairs == {"run": str(run_id), "error": "PermissionError"}
    _tcv_no_path(caplog.records, job[0])


@pytest.mark.parametrize("abi", [0, 8])
async def test_with_the_opt_in_the_child_converts_and_gets_the_allowance(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn, monkeypatch: pytest.MonkeyPatch, abi: int
) -> None:
    """The real child (on this machine Landlock still applies in it: the probe is the parent's)."""
    monkeypatch.setattr(cg, "cage_landlock_abi", lambda: abi)
    monkeypatch.setenv(_TCV_OPT_IN, "1")
    assert isinstance(await _tcv_run(job), cv.Converted)
    [(_argv, kwargs)] = spawn.calls
    assert set(kwargs["env"]) == {*_TCV_ENV_NAMES, _TCV_OPT_IN}
    assert kwargs["env"][_TCV_OPT_IN] == "1"


async def test_with_landlock_and_without_the_opt_in_nothing_changes(
    job: tuple[Path, Path, Path], spawn: _TcvSpawn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cg, "cage_landlock_abi", lambda: 8)
    assert isinstance(await _tcv_run(job), cv.Converted)
    [(_argv, kwargs)] = spawn.calls
    assert set(kwargs["env"]) == _TCV_ENV_NAMES


@pytest.mark.parametrize(
    ("value", "opted"),
    [(None, False), ("1", True), ("true", True), ("0", False), ("false", False), ("", False),
     ("maybe", False), ("2", False)],
)  # fmt: skip
def test_the_opt_in_is_read_from_the_process_environment_once(
    monkeypatch: pytest.MonkeyPatch, value: str | None, opted: bool
) -> None:
    """Parsed as `Settings` parses a bool, anything else off; a later change is not seen (once
    a process), and nothing but this process's own environment is consulted."""
    if value is not None:
        monkeypatch.setenv(_TCV_OPT_IN, value)
    assert cv._cv_opted_in() is opted
    monkeypatch.setenv(_TCV_OPT_IN, "0" if opted else "1")
    assert cv._cv_opted_in() is opted
    assert (_TCV_OPT_IN in cv._cv_env(Path("/w"))) is opted
