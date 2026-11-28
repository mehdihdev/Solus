"""SOLUSDEV-330 P7-22 (spec 1.19; amendment B6): the decoder's parent, `ChildStillDecoder`.

The child here is `fixtures/looks/fake_decode_child.py` (the `child_argv` seam): it confines
nothing and never runs a binary; each case makes it leave what a well-behaved child, or a decoder
taken over by a hostile recording, could leave in the work dir. The parent must answer every case
with its fixed words, end the child's process group, and leave no work dir behind."""

import asyncio
import contextlib
import json
import logging
import os
import signal
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from uuid import uuid4

import pytest
from solus_api.core.logging import _ConsoleFormatter
from solus_api.livebench.looks import still_decoder as sd
from solus_api.livebench.looks.look_types import (
    DECODE_MAX_INPUT_BYTES,
    DECODE_MAX_SPAN_MS,
    DECODE_MAX_UNITS,
    DecodedStill,
    DecodeRefusal,
    DecodeRequest,
    DecodeScope,
)
from solus_api.livebench.media_units import AccessUnit

_TSD_FAKE = Path(__file__).parent / "fixtures" / "looks" / "fake_decode_child.py"
_TSD_BINARY = Path("/bin/true")
_TSD_STEP_US = 66_667
_TSD_START_US = 1_700_000_000_000_000
_TSD_MARK = "stderr-mark-7022-never-logged"
_TSD_DEV_LINE = "look decoder is a development build"
_TSD_REFUSED = "look decoder output refused"


def _tsd_units(
    count: int = 45, payload: bytes = b"\x00\x00\x00\x01\x65\x88"
) -> tuple[AccessUnit, ...]:
    return tuple(
        AccessUnit(key=i % 15 == 0, capture_us=_TSD_START_US + i * _TSD_STEP_US, payload=payload,
                   nal_types=())
        for i in range(count)
    )  # fmt: skip


def _tsd_request(
    want: tuple[int, ...] = (5, 22, 40),
    units: tuple[AccessUnit, ...] | None = None,
    /,
    *,
    max_width: int = 640,
    max_height: int = 360,
) -> DecodeRequest:
    scope = DecodeScope(viewer_id=uuid4(), run_id=uuid4(), artifact_id=uuid4())
    times = tuple(_TSD_START_US + f * _TSD_STEP_US + 5 for f in want)
    return DecodeRequest(scope, units or _tsd_units(), times, max_width, max_height)


def _tsd_decoder(
    tmp_path: Path, behaviour: str = "ok", *, dev: bool = False
) -> sd.ChildStillDecoder:
    argv = (sys.executable, "-I", str(_TSD_FAKE), behaviour)
    return sd.ChildStillDecoder(_TSD_BINARY, tmp_path / "spool", dev=dev, child_argv=argv)


def _tsd_said(caplog: pytest.LogCaptureFixture, words: str) -> list[str]:
    """The messages of the lines of `words`, as the app's one console sink writes them."""
    sink = _ConsoleFormatter()
    lines = [r for r in caplog.records if r.getMessage().partition(":")[0] == words]
    return [str(json.loads(sink.format(r))["message"]) for r in lines]


def _tsd_left(tmp_path: Path) -> list[str]:
    looks = tmp_path / "spool" / "looks"
    return sorted(p.name for p in looks.iterdir()) if looks.exists() else []


def _tsd_probes(tmp_path: Path) -> int:
    log = tmp_path / "spool" / "probes.log"
    return len(log.read_text().splitlines()) if log.exists() else 0


# --- what starts nothing -------------------------------------------------------------------------


@pytest.mark.parametrize("binary", ["none", "missing", "not-executable", "relative", "directory"])
async def test_a_binary_that_is_not_a_regular_executable_file_is_unavailable(
    tmp_path: Path, binary: str
) -> None:
    plain = tmp_path / "plain"
    plain.write_bytes(b"#!/bin/sh\n")
    plain.chmod(0o644)
    named = {"none": None, "missing": tmp_path / "nope", "not-executable": plain,
             "relative": Path("bin/true"), "directory": tmp_path}[binary]  # fmt: skip
    decoder = sd.ChildStillDecoder(named, tmp_path / "spool", dev=True)
    assert await decoder.decode(_tsd_request()) == DecodeRefusal("unavailable")
    assert not (tmp_path / "spool").exists()


@pytest.mark.parametrize(
    "units",
    ["units", "bytes", "span"],
    ids=["601-units", "4-mib-and-1", "10-s-and-1"],
)
async def test_a_request_past_its_bounds_is_too_long_with_no_child(
    tmp_path: Path, units: str
) -> None:
    if units == "units":
        request = _tsd_request((0, 1), _tsd_units(DECODE_MAX_UNITS + 1))
    elif units == "bytes":
        each = DECODE_MAX_INPUT_BYTES // 2 + 1
        request = _tsd_request((0, 1), _tsd_units(2, b"\x00\x00\x00\x01\x65" + b"x" * (each - 5)))
    else:
        base = _tsd_request((0,))
        span = (base.want_us[0], base.want_us[0] + DECODE_MAX_SPAN_MS * 1000 + 1)
        request = DecodeRequest(base.scope, base.units, span, 640, 360)
    decoder = _tsd_decoder(tmp_path)
    assert await decoder.decode(request) == DecodeRefusal("too_long")
    assert _tsd_probes(tmp_path) == 0 and _tsd_left(tmp_path) == []


@pytest.mark.parametrize(
    ("want", "size"),
    [((), {}), ((1, 2, 3, 4), {}), ((9, 3), {}), ((3,), {"max_width": 641}),
     ((3,), {"max_height": 15})],
    ids=["no-time", "four-times", "unsorted", "too-wide", "too-short"],
)  # fmt: skip
async def test_a_malformed_request_fails_with_no_child(
    tmp_path: Path, want: tuple[int, ...], size: dict[str, int]
) -> None:
    decoder = _tsd_decoder(tmp_path)
    assert await decoder.decode(_tsd_request(want, **size)) == DecodeRefusal("failed")
    assert _tsd_probes(tmp_path) == 0


# --- the probe -----------------------------------------------------------------------------------


async def test_solus_s_build_decodes_the_wanted_stills_at_their_times(tmp_path: Path) -> None:
    request = _tsd_request()
    answer = await _tsd_decoder(tmp_path).decode(request)
    assert isinstance(answer, tuple) and len(answer) == 3
    assert all(isinstance(s, DecodedStill) for s in answer)
    assert [s.at_us for s in answer] == list(request.want_us)
    assert all(s.width <= 640 and s.height <= 360 and s.jpeg[:3] == b"\xff\xd8\xff" for s in answer)
    assert _tsd_left(tmp_path) == []


async def test_two_times_at_one_unit_share_one_decoded_still(tmp_path: Path) -> None:
    base = _tsd_request((5,))
    request = DecodeRequest(
        base.scope, base.units, (base.want_us[0], base.want_us[0] + 9), 640, 360
    )
    answer = await _tsd_decoder(tmp_path).decode(request)
    assert isinstance(answer, tuple) and len(answer) == 2
    assert answer[0].jpeg == answer[1].jpeg and answer[0].at_us < answer[1].at_us


async def test_a_development_build_decodes_only_in_dev_with_one_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=sd.__name__)
    dev = _tsd_decoder(tmp_path, "dev", dev=True)
    assert isinstance(await dev.decode(_tsd_request()), tuple)
    assert isinstance(await dev.decode(_tsd_request()), tuple)
    assert [r.getMessage() for r in caplog.records].count(_TSD_DEV_LINE) == 1
    strict = _tsd_decoder(tmp_path, "dev", dev=False)
    assert await strict.decode(_tsd_request()) == DecodeRefusal("unavailable")


async def test_the_probe_runs_once_for_many_decodes(tmp_path: Path) -> None:
    decoder = _tsd_decoder(tmp_path)
    for _ in range(3):
        assert isinstance(await decoder.decode(_tsd_request()), tuple)
    assert _tsd_probes(tmp_path) == 1


async def test_a_failed_probe_is_tried_again_at_most_once_a_minute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(sd, "_sd_now", lambda: clock[0])
    decoder = _tsd_decoder(tmp_path, "probe_fail")
    assert await decoder.decode(_tsd_request()) == DecodeRefusal("unavailable")
    clock[0] += 30
    assert await decoder.decode(_tsd_request()) == DecodeRefusal("unavailable")
    assert _tsd_probes(tmp_path) == 1
    clock[0] += 31
    assert await decoder.decode(_tsd_request()) == DecodeRefusal("unavailable")
    assert _tsd_probes(tmp_path) == 2


# --- the end: wall, bound, cancellation ----------------------------------------------------------


def _tsd_alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state != "Z"


def _tsd_reaped(tmp_path: Path) -> bool:
    """Whether the fake's grandchild (same process group) is gone within 3 s; a survivor is
    killed here, by the pid this test's child wrote, and the case fails."""
    pid = int((tmp_path / "spool" / "grandchild.pid").read_text())
    deadline = time.monotonic() + 3
    while _tsd_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    if _tsd_alive(pid):
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
        return False
    return True


async def test_a_child_past_the_wall_is_killed_with_its_group_and_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    decoder = _tsd_decoder(tmp_path, "sleep")
    monkeypatch.setattr(sd, "_SD_WALL_S", 1.5)  # the probe (the fake's version mode) is quick
    started = time.monotonic()
    assert await decoder.decode(_tsd_request()) == DecodeRefusal("timed_out")
    assert time.monotonic() - started < 5
    assert _tsd_reaped(tmp_path)
    assert _tsd_left(tmp_path) == []


async def test_a_child_that_fills_the_work_dir_is_ended_before_the_wall(tmp_path: Path) -> None:
    started = time.monotonic()
    assert await _tsd_decoder(tmp_path, "fill").decode(_tsd_request()) == (
        DecodeRefusal("refused_output")
    )
    assert time.monotonic() - started < 5
    assert _tsd_left(tmp_path) == []


async def test_a_child_that_exits_while_a_tick_is_in_flight_gets_its_own_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tick's thread outlives the watch; this one holds a listing of the held descriptor open
    (the offset a dup of it shares) past the child's exit. The answer is still the child's, the
    work dir is gone, and no tick found the held descriptor closed or reused under it."""
    within = sd._SdWork.within
    held: list[bool] = []

    def slow(self: sd._SdWork, allowed: Mapping[str, int], limit: int) -> bool:
        with os.scandir(self.fd) as entries:
            next(entries, None)
            time.sleep(0.3)
        try:
            held.append(os.fstat(self.fd).st_ino == self.ident[1])
        except OSError:
            held.append(False)
        return within(self, allowed, limit)

    monkeypatch.setattr(sd, "_SD_TICK_S", 0.01)
    monkeypatch.setattr(sd._SdWork, "within", slow)
    answer = await _tsd_decoder(tmp_path).decode(_tsd_request())
    assert isinstance(answer, tuple) and len(answer) == 3
    assert held and all(held)
    assert _tsd_left(tmp_path) == []


async def test_a_cancelled_decode_ends_the_child_and_removes_the_work_dir(
    tmp_path: Path,
) -> None:
    task = asyncio.ensure_future(_tsd_decoder(tmp_path, "sleep").decode(_tsd_request()))
    deadline = time.monotonic() + 10
    while not (tmp_path / "spool" / "grandchild.pid").exists() and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=10)
    assert _tsd_reaped(tmp_path)
    assert _tsd_left(tmp_path) == []


# --- the child's output is untrusted -------------------------------------------------------------


@pytest.mark.parametrize(
    "behaviour", ["fourth", "big", "png", "wide", "symlink", "dotted", "unknown", "deep"]
)
async def test_an_output_the_contract_does_not_name_is_refused(
    tmp_path: Path, behaviour: str
) -> None:
    answer = await _tsd_decoder(tmp_path, behaviour).decode(_tsd_request())
    assert answer == DecodeRefusal("refused_output")
    assert _tsd_left(tmp_path) == []


@pytest.mark.parametrize("behaviour", ["no_confined", "no_output"])
async def test_a_child_that_exits_0_without_its_report_or_stills_failed(
    tmp_path: Path, behaviour: str
) -> None:
    assert await _tsd_decoder(tmp_path, behaviour).decode(_tsd_request()) == (
        DecodeRefusal("failed")
    )
    assert _tsd_left(tmp_path) == []


async def test_a_child_whose_filter_did_not_install_is_unavailable(tmp_path: Path) -> None:
    assert await _tsd_decoder(tmp_path, "unconfined").decode(_tsd_request()) == (
        DecodeRefusal("unavailable")
    )
    assert _tsd_left(tmp_path) == []


async def test_stderr_never_reaches_a_log_record(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    for behaviour in ("ok", "png", "no_output"):
        await _tsd_decoder(tmp_path, behaviour).decode(_tsd_request())
    assert caplog.records
    assert not any(_TSD_MARK in repr(r.__dict__) for r in caplog.records)


async def test_the_confined_word_is_logged_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=sd.__name__)
    decoder = _tsd_decoder(tmp_path)
    for _ in range(2):
        await decoder.decode(_tsd_request())
    confined = _tsd_said(caplog, "look decoder confined")
    assert confined == ["look decoder confined: landlock=True landlock_abi=8"]


async def test_the_ended_line_carries_its_run_through_the_sink(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=sd.__name__)
    request = _tsd_request()
    assert isinstance(await _tsd_decoder(tmp_path).decode(request), tuple)
    ended = _tsd_said(caplog, "look decoder ended")
    run = request.scope.run_id
    decode, probe = (f"run={run} exit_code=0 bound=None", "run=None exit_code=0 bound=None")
    assert [m.rpartition(" stderr_bytes=")[0] for m in ended] == [
        f"look decoder ended: {probe}",
        f"look decoder ended: {decode}",
    ]


async def test_a_spool_that_is_not_a_private_directory_fails_without_raising(
    tmp_path: Path,
) -> None:
    (tmp_path / "spool").write_bytes(b"not a directory")
    assert await _tsd_decoder(tmp_path).decode(_tsd_request()) == DecodeRefusal("failed")


async def test_a_failed_decode_names_its_run_and_error_type(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=sd.__name__)
    (tmp_path / "spool").write_bytes(b"not a directory")
    request = _tsd_request()
    assert await _tsd_decoder(tmp_path).decode(request) == DecodeRefusal("failed")
    failed = _tsd_said(caplog, "look decoder failed")
    assert len(failed) == 1
    assert failed[0].startswith(f"look decoder failed: run={request.scope.run_id} error=")
    assert str(tmp_path) not in failed[0]


async def test_a_cancellation_during_the_output_check_waits_for_its_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B8: the check of the child's output runs in a thread a cancellation cannot stop. The work
    dir, and the descriptor that thread reads through, is removed only after the thread ended."""
    started, release = threading.Event(), threading.Event()
    order: list[str] = []
    real_check, real_remove = sd._sd_decoded, sd._SdWork.remove

    def slow_check(work: sd._SdWork, code: int, **kwargs: object) -> object:
        order.clear()  # the probe's own removal came before
        started.set()
        release.wait(5)
        order.append("checked")
        return real_check(work, code, **kwargs)  # type: ignore[arg-type]

    def remove(self: sd._SdWork) -> int:
        order.append("removed")
        return real_remove(self)

    monkeypatch.setattr(sd, "_sd_decoded", slow_check)
    monkeypatch.setattr(sd._SdWork, "remove", remove)
    task = asyncio.ensure_future(_tsd_decoder(tmp_path).decode(_tsd_request()))
    try:
        deadline = time.monotonic() + 10
        while not started.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.sleep(0.2)  # the cancellation has arrived; the thread still checks
        assert order == []
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=10)
    assert order == ["checked", "removed"]
    assert _tsd_left(tmp_path) == []


def test_the_removal_s_chmod_follows_no_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B8: an unreadable directory swapped for a link between the walker's look and its chmod:
    the link's target keeps its mode and its bytes (the chmod follows no link)."""
    work, victim = tmp_path / "w.work", tmp_path / "victim"
    (work / "locked").mkdir(parents=True)
    (work / "locked").chmod(0)
    victim.write_bytes(b"kept")
    victim.chmod(0o600)
    held = sd._SdWork.held(work)
    real = os.chmod

    def swapped(name: str, mode: int, *, dir_fd: int, **kwargs: bool) -> None:
        os.rmdir(name, dir_fd=dir_fd)
        os.symlink(victim, name, dir_fd=dir_fd)
        real(name, mode, dir_fd=dir_fd, **kwargs)

    monkeypatch.setattr(os, "chmod", swapped)  # the module `still_decoder` calls through
    try:
        held.remove()  # never raises: what it could not remove is logged
    finally:
        monkeypatch.undo()
    assert victim.stat().st_mode & 0o777 == 0o600
    assert victim.read_bytes() == b"kept"


def test_the_removal_empties_a_deep_tree_and_an_unreadable_directory(tmp_path: Path) -> None:
    work = tmp_path / "w.work"
    deep = work / "d"
    for _ in range(100):
        deep = deep / "d"
    deep.mkdir(parents=True)
    (work / "locked" / "inner").mkdir(parents=True)
    (work / "locked").chmod(0)
    held = sd._SdWork.held(work)  # held while still 0700, as the parent holds the dir it made
    work.chmod(0)
    try:
        assert held.remove() == -1  # no stderr.txt in it
        assert not work.exists()
    finally:  # a failing case leaves nothing the runner cannot remove
        for path in (work, work / "locked"):
            with contextlib.suppress(OSError):
                path.chmod(0o700)


# --- B10: the child's refusals, confined.json's words, the sweep, two children at most ----------


def _tsd_refused_checks(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [m.rpartition(" check=")[2] for m in _tsd_said(caplog, _TSD_REFUSED)]


@pytest.mark.parametrize(("code", "word"), [(3, "unconfined"), (4, "files_open"), (5, "root")])
async def test_a_child_that_refused_to_run_is_unavailable_with_its_word(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, code: int, word: str
) -> None:
    caplog.set_level(logging.INFO, logger=sd.__name__)
    answer = await _tsd_decoder(tmp_path, f"exit{code}").decode(_tsd_request())
    assert answer == DecodeRefusal("unavailable")
    assert _tsd_refused_checks(caplog) == [word]
    assert _tsd_left(tmp_path) == []


async def test_another_exit_without_confined_json_failed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=sd.__name__)
    assert await _tsd_decoder(tmp_path, "exit7").decode(_tsd_request()) == DecodeRefusal("failed")
    assert _tsd_refused_checks(caplog) == ["unconfined"]


@pytest.mark.parametrize(
    ("behaviour", "reason"),
    [("landlock_false", "failed"), ("abi0", "failed"), ("abi65", "failed"),
     ("abi_true", "failed"), ("abi_large", "failed"), ("abi_huge", "refused_output")],
)  # fmt: skip
async def test_a_confined_json_without_landlock_within_1_to_64_is_refused(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, behaviour: str, reason: str
) -> None:
    """B10 (c). A 250-digit ABI makes `confined.json` pass its 256-byte bound (refused_output);
    a 200-digit one fits it and is refused by its value. No such number reaches a log record."""
    caplog.set_level(logging.DEBUG)
    answer = await _tsd_decoder(tmp_path, behaviour).decode(_tsd_request())
    assert answer == DecodeRefusal(reason)  # type: ignore[arg-type]
    # the probe's own well-formed report (ABI 8) is the only one logged
    confined = _tsd_said(caplog, "look decoder confined")
    assert all(m.endswith(" landlock_abi=8") for m in confined)
    assert not any("7" * 200 in r.getMessage() for r in caplog.records)
    assert not any("7" * 200 in repr(r.__dict__) for r in caplog.records)
    assert _tsd_left(tmp_path) == []


def test_a_work_dir_that_was_moved_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=sd.__name__)
    work = tmp_path / "w.work"
    work.mkdir(mode=0o700)
    held = sd._SdWork.held(work)
    (work / "stderr.txt").write_bytes(b"")
    work.rename(tmp_path / "elsewhere")
    assert held.remove() == 0
    # the work dir's name names a place: it is no part of the line
    assert _tsd_said(caplog, "look decoder work dir moved") == ["look decoder work dir moved"]
    assert not any("w.work" in repr(r.__dict__) for r in caplog.records)
    assert (tmp_path / "elsewhere").is_dir()  # what the path no longer names is not removed


def _tsd_aged(path: Path, age_s: float) -> None:
    then = time.time() - age_s
    os.utime(path, (then, then), follow_symlinks=False)


async def test_work_dirs_a_killed_process_left_are_swept_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=sd.__name__)
    looks = tmp_path / "spool" / "looks"
    (looks / "x.work" / "locked" / "inner").mkdir(parents=True, mode=0o700)
    (looks / "x.work" / "locked" / "inner" / "f").write_bytes(b"x")
    (looks / "x.work" / "locked").chmod(0)
    (looks / "y.work").mkdir()
    (looks / "z.txt").write_bytes(b"z")
    _tsd_aged(looks / "x.work", 700)
    _tsd_aged(looks / "z.txt", 700)
    decoder = _tsd_decoder(tmp_path)
    try:
        assert isinstance(await decoder.decode(_tsd_request()), tuple)
        assert _tsd_left(tmp_path) == ["y.work", "z.txt"]
        (looks / "w.work").mkdir()
        _tsd_aged(looks / "w.work", 700)
        assert isinstance(await decoder.decode(_tsd_request()), tuple)
        assert _tsd_left(tmp_path) == ["w.work", "y.work", "z.txt"]
    finally:
        with contextlib.suppress(OSError):
            (looks / "x.work" / "locked").chmod(0o700)
    swept = _tsd_said(caplog, "look decoder work dirs swept")
    assert swept == ["look decoder work dirs swept: removed=1"]


async def test_at_most_two_children_run_at_once(tmp_path: Path) -> None:
    alive = tmp_path / "spool" / "alive"
    alive.mkdir(parents=True)
    decoder = _tsd_decoder(tmp_path, "slow")
    seen: list[int] = []
    decodes = asyncio.gather(*(decoder.decode(_tsd_request()) for _ in range(3)))
    while not decodes.done():
        seen.append(len(list(alive.iterdir())))
        await asyncio.sleep(0.01)
    answers = await asyncio.wait_for(decodes, timeout=30)
    assert all(isinstance(a, tuple) for a in answers)
    assert max(seen) == sd._SD_CHILDREN_MAX == 2
    assert _tsd_left(tmp_path) == [] and not any(alive.iterdir())
