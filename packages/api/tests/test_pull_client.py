"""The pull client of a robot's recording (P10-18; spec 1.12 "The pull", 1.7 `rec_*`, 1.2).

The robot is the P10-10 peer in `pull` mode over OS pipes. A pull lists the run's segments, reads
each in ranges into `<spool>/robot/<run id>/<name>.part`, checks every range's digest and the
whole file's, renames the `.part`, hands the segment to the filer and says `rec_done` only after
the filer filed it. A cut channel, or a new client after an API restart, resumes from the
`.part`'s verified length. The run's budget counts every byte; the project cap is checked before
each segment; every `rec_data` is decoded and hashed off the event loop.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from robot_link_peer import (
    PEER_NONCE,
    PEER_RUN,
    PEER_SHA,
    PeerSegment,
    RobotLinkPeer,
    default_peer_script,
)
from solus_api.core.logging import _ConsoleFormatter
from solus_api.livebench.robot_link import pull_client
from solus_api.livebench.robot_link.link_control import LinkControl
from solus_api.livebench.robot_link.link_types import (
    HEARTBEAT_EVERY_S,
    REC_READ_MAX,
    LinkRecRead,
)
from solus_api.livebench.robot_link.pull_client import (
    PulledSegment,
    PullProgress,
    PullQuota,
    PullResult,
    RobotPull,
)
from solus_api.livebench.runs.recording_budget import RecordingBudget
from solus_api.livebench.runs.recording_types import PROJECT_RECORDING_CAP

WAIT_S = 60.0
GRACE_S = 0.2
SEGMENTS: tuple[PeerSegment, ...] = default_peer_script().recordings[PEER_RUN]


# --- the rig: the peer as the ssh process, a filer, a quota, fake time -------------------------
class _PctProcess:
    """The peer's pipes as the ssh process: `wait` ends when the peer ended."""

    def __init__(self, peer: RobotLinkPeer, stdout: asyncio.StreamReader, stdin: Any) -> None:
        self.peer, self.stdout, self.stdin = peer, stdout, stdin

    async def wait(self) -> object:
        return await self.peer.wait_ended(WAIT_S)

    def kill_group(self) -> None:
        return None


class _PctFiler:
    """Reads each handed segment, notes whether `rec_done` was sent before, then files it."""

    def __init__(self, *, fail: bool = False, file_it: bool = True) -> None:
        self.fail, self.file_it = fail, file_it
        self.peer: RobotLinkPeer | None = None
        self.filed: list[tuple[PulledSegment, bytes]] = []
        self.done_before: list[bool] = []
        self.done_after: list[bool] = []
        self.side_files: list[bool] = []

    def _rec_done_sent(self, name: str) -> bool:
        lines = self.peer.received if self.peer else ()
        return any(line.op == "rec_done" and getattr(line, "name", "") == name for line in lines)

    async def __call__(self, segment: PulledSegment, filed: Callable[[], Awaitable[None]]) -> None:
        self.filed.append((segment, segment.path.read_bytes()))
        self.side_files.append(any(segment.path.parent.glob(f"{segment.name}.*")))
        self.done_before.append(self._rec_done_sent(segment.name))
        if self.fail:
            raise RuntimeError("the converter failed")
        if self.file_it:
            await filed()
        self.done_after.append(self._rec_done_sent(segment.name))


@dataclass
class _PctFiled:
    """A fake `recording_bytes_used`: the bytes the filer filed so far (plus a start)."""

    start: int = 0
    filer: _PctFiler | None = None

    async def __call__(self) -> int:
        return self.start + sum(len(data) for _, data in (self.filer.filed if self.filer else []))


class _PctTime:
    """A clock that moves by `step` each read and by every sleep; a heartbeat sleep never ends."""

    def __init__(self, step: float = 0.0) -> None:
        self.now, self.step = 1000.0, step
        self._never = asyncio.Event()

    def clock(self) -> float:
        self.now += self.step
        return self.now

    async def sleep(self, seconds: float) -> None:
        if seconds >= HEARTBEAT_EVERY_S:
            await self._never.wait()
        self.now += seconds
        await asyncio.sleep(0)


@dataclass
class _PctRig:
    peer: RobotLinkPeer
    pull: RobotPull
    filer: _PctFiler
    budget: RecordingBudget
    progress: list[tuple[float, PullProgress]] = field(default_factory=list)


def _pct_quota(
    filed: Callable[[], Awaitable[int]] | None = None,
    held: Callable[[], int] = lambda: 0,
    cap: int = PROJECT_RECORDING_CAP,
) -> PullQuota:
    return PullQuota(filed_bytes=filed or _PctFiled(), held_bytes=held, cap=cap)


@asynccontextmanager
async def _pct_pull(
    spool: Path,
    *,
    budget: RecordingBudget | None = None,
    quota: PullQuota | None = None,
    filer: _PctFiler | None = None,
    fake: _PctTime | None = None,
    **script: Any,
) -> AsyncIterator[_PctRig]:
    times: dict[str, Any] = {"clock": fake.clock, "sleep": fake.sleep} if fake else {}
    async with RobotLinkPeer(default_peer_script(mode="pull", **script)) as peer:
        reader, writer = await peer.laptop_streams()
        process = _PctProcess(peer, reader, writer)
        control = LinkControl(
            process, nonce=PEER_NONCE, sha=PEER_SHA, mode="pull", grace_s=GRACE_S, **times
        )
        rig_filer = filer or _PctFiler()
        rig_filer.peer = peer
        rig_budget = budget or RecordingBudget()
        progress: list[tuple[float, PullProgress]] = []
        pull = RobotPull(
            control, run_id=PEER_RUN, spool=spool, budget=rig_budget,
            quota=quota or _pct_quota(), filer=rig_filer,
            on_progress=lambda p: progress.append((fake.now if fake else time.monotonic(), p)),
            **times,
        )  # fmt: skip
        try:
            yield _PctRig(peer, pull, rig_filer, rig_budget, progress)
        finally:
            await control.aclose()


async def _pct_run(rig: _PctRig) -> PullResult:
    return await asyncio.wait_for(rig.pull.run(), WAIT_S)


def _pct_reads(peer: RobotLinkPeer) -> list[LinkRecRead]:
    return [line for line in peer.received if isinstance(line, LinkRecRead)]


def _pct_run_dir(spool: Path) -> Path:
    return spool / "robot" / str(PEER_RUN)


def _pct_files(spool: Path) -> list[Path]:
    return sorted(p for p in spool.rglob("*") if not p.is_dir())


def _pct_one_segment(size: int) -> dict[str, Any]:
    data = random.Random(size).randbytes(size)
    return {"recordings": {PEER_RUN: (PeerSegment("000000.mcap", data),)}}


def _pct_lie_once(at: int) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """A robot whose `at`-th `rec_data` (from 1) carries a digest that is not of its bytes."""
    seen = [0]

    def tamper(line: dict[str, Any]) -> dict[str, Any]:
        if line["op"] != "rec_data":
            return line
        seen[0] += 1
        return {**line, "sha256": "0" * 64} if seen[0] == at else line

    return tamper


# --- a whole pull -------------------------------------------------------------------------------
async def test_a_three_segment_run_is_pulled_whole_each_digest_checked_and_filed(
    tmp_path: Path,
) -> None:
    async with _pct_pull(tmp_path) as rig:
        result = await _pct_run(rig)
        reads = _pct_reads(rig.peer)
    assert result.end == "done"
    assert (result.segments_done, result.segments_total) == (3, 3)
    assert result.bytes_done == result.bytes_total == sum(len(s.data) for s in SEGMENTS)
    assert [(seg.name, data) for seg, data in rig.filer.filed] == [
        (s.name, s.data) for s in SEGMENTS
    ]
    for seg, data in rig.filer.filed:
        assert seg.path.name == seg.name  # the `.part` was renamed before filing
        assert seg.sha256 == hashlib.sha256(data).hexdigest() and seg.size == len(data)
    assert [r.offset for r in reads] == [0, 0, 0] and all(r.n <= REC_READ_MAX for r in reads)
    assert _pct_files(tmp_path) == []
    assert rig.budget.used == result.bytes_total


async def test_a_cut_channel_resumes_from_the_parts_verified_length(tmp_path: Path) -> None:
    cut = random.randrange(1, len(SEGMENTS[0].data))
    async with _pct_pull(tmp_path, cut_rec_at=cut) as rig:
        first = await _pct_run(rig)
    part = _pct_run_dir(tmp_path) / "000000.mcap.part"
    assert first.end == "interrupted" and rig.filer.filed == []
    assert part.read_bytes() == SEGMENTS[0].data[:cut]
    async with _pct_pull(tmp_path) as again:
        second = await _pct_run(again)
        reads = _pct_reads(again.peer)
    assert second.end == "done"
    assert (reads[0].name, reads[0].offset) == ("000000.mcap", cut)
    assert [data for _, data in again.filer.filed] == [s.data for s in SEGMENTS]
    assert _pct_files(tmp_path) == []


async def test_a_new_client_after_a_restart_resumes_from_the_verified_length_only(
    tmp_path: Path,
) -> None:
    cut = random.randrange(1, len(SEGMENTS[0].data))
    async with _pct_pull(tmp_path, cut_rec_at=cut) as rig:
        assert (await _pct_run(rig)).end == "interrupted"
    part = _pct_run_dir(tmp_path) / "000000.mcap.part"
    with part.open("ab") as held:  # a crash after a write and before its range was noted
        held.write(b"never verified")
    async with _pct_pull(tmp_path) as restarted:
        result = await _pct_run(restarted)
        reads = _pct_reads(restarted.peer)
    assert result.end == "done" and reads[0].offset == cut
    assert restarted.filer.filed[0][1] == SEGMENTS[0].data


# --- digests ------------------------------------------------------------------------------------
async def test_a_range_digest_mismatch_goes_back_to_the_last_verified_boundary(
    tmp_path: Path,
) -> None:
    script = _pct_one_segment(REC_READ_MAX * 5 // 2)
    async with _pct_pull(tmp_path, tamper=_pct_lie_once(2), **script) as rig:
        result = await _pct_run(rig)
        offsets = [r.offset for r in _pct_reads(rig.peer)]
    assert result.end == "done"
    assert offsets == [0, REC_READ_MAX, REC_READ_MAX, 2 * REC_READ_MAX]
    assert rig.filer.filed[0][1] == script["recordings"][PEER_RUN][0].data


async def test_a_range_digest_that_never_matches_stops_digest_after_two_retries(
    tmp_path: Path,
) -> None:
    async with _pct_pull(tmp_path, hostile_rec="data_digest_lies") as rig:
        result = await _pct_run(rig)
        offsets = [r.offset for r in _pct_reads(rig.peer)]
    assert pull_client.PULL_DIGEST_RETRIES == 2
    assert result.end == "digest" and offsets == [0, 0, 0]
    assert rig.filer.filed == [] and rig.budget.used == 0


async def test_a_whole_file_digest_mismatch_restarts_the_segment_then_stops_digest(
    tmp_path: Path,
) -> None:
    async with _pct_pull(tmp_path, hostile_rec="digest_lies") as rig:
        result = await _pct_run(rig)
        offsets = [r.offset for r in _pct_reads(rig.peer)]
    assert result.end == "digest" and offsets == [0, 0, 0]
    assert rig.filer.filed == [] and _pct_files(tmp_path) == []


# --- budgets ------------------------------------------------------------------------------------
async def test_the_run_budget_counts_every_byte_and_stops_session_cap(tmp_path: Path) -> None:
    first = len(SEGMENTS[0].data)
    budget = RecordingBudget(cap=first + len(SEGMENTS[1].data) // 2)
    async with _pct_pull(tmp_path, budget=budget) as rig:
        result = await _pct_run(rig)
        done = [line for line in rig.peer.received if line.op == "rec_done"]
    assert result.end == "session_cap" and budget.used == first
    assert [seg.name for seg, _ in rig.filer.filed] == ["000000.mcap"]
    assert [getattr(line, "name", "") for line in done] == ["000000.mcap"]  # the rest stays
    assert _pct_files(tmp_path) == []


async def test_the_project_cap_counts_filed_and_held_bytes_before_each_segment(
    tmp_path: Path,
) -> None:
    filer = _PctFiler()
    held_calls: list[int] = []

    def held() -> int:
        held_calls.append(1)
        return 1000

    cap = len(SEGMENTS[0].data) + len(SEGMENTS[1].data) + 1000 + len(SEGMENTS[2].data) - 1
    quota = _pct_quota(_PctFiled(filer=filer), held, cap)
    async with _pct_pull(tmp_path, quota=quota, filer=filer) as rig:
        result = await _pct_run(rig)
        reads = _pct_reads(rig.peer)
    assert result.end == "project_cap"
    assert [seg.name for seg, _ in filer.filed] == ["000000.mcap", "000001.mcap"]
    assert {r.name for r in reads} == {"000000.mcap", "000001.mcap"}  # stopped before reading
    assert len(held_calls) == 3


# --- progress, rec_done, the loop ----------------------------------------------------------------
async def test_progress_is_reported_at_most_once_a_second(tmp_path: Path) -> None:
    fake = _PctTime(step=0.2)
    script = _pct_one_segment(REC_READ_MAX * 12)
    async with _pct_pull(tmp_path, fake=fake, **script) as rig:
        result = await _pct_run(rig)
    assert result.end == "done"
    times = [at for at, _ in rig.progress]
    assert len(times) >= 2
    assert all(later - earlier >= 1.0 for earlier, later in zip(times, times[1:], strict=False))
    done = [p.bytes_done for _, p in rig.progress]
    assert done == sorted(done) and all(p.bytes_total == REC_READ_MAX * 12 for _, p in rig.progress)


async def test_rec_done_is_sent_only_after_the_filer_files_the_segment(tmp_path: Path) -> None:
    async with _pct_pull(tmp_path) as rig:
        assert (await _pct_run(rig)).end == "done"
    assert rig.filer.done_before == [False, False, False]
    assert rig.filer.done_after == [True, True, True]


async def test_a_filer_that_never_says_filed_sends_no_rec_done(tmp_path: Path) -> None:
    async with _pct_pull(tmp_path, filer=_PctFiler(file_it=False)) as rig:
        result = await _pct_run(rig)
        done = [line for line in rig.peer.received if line.op == "rec_done"]
    assert result.end == "converter_failed" and done == []


async def test_every_rec_data_is_decoded_and_hashed_off_the_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    off_loop: list[bool] = []
    real = pull_client._pc_decode

    def spy(text: str, sha256: str) -> tuple[bytes, bool]:
        off_loop.append(threading.current_thread() is not threading.main_thread())
        return real(text, sha256)

    monkeypatch.setattr(pull_client, "_pc_decode", spy)
    lags: list[float] = []

    async def probe() -> None:
        while True:
            start = time.perf_counter()
            await asyncio.sleep(0.005)
            lags.append(time.perf_counter() - start - 0.005)

    script = _pct_one_segment(16 * 1024 * 1024)
    async with _pct_pull(tmp_path, **script) as rig:
        task = asyncio.create_task(probe())
        try:
            result = await _pct_run(rig)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert result.end == "done" and result.bytes_done == 16 * 1024 * 1024
    assert len(off_loop) == 32 and all(off_loop)
    assert lags and max(lags) < 0.05


# --- the log lines carry their context in their message, never a name from the robot -------------


def _pct_said(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The pull's own lines, as the app's one console sink writes them."""
    sink = _ConsoleFormatter()
    lines = [r for r in caplog.records if r.name == pull_client.__name__]
    return [str(json.loads(sink.format(r))["message"]) for r in lines]


async def test_the_end_line_names_the_run_and_its_counts_through_the_sink(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=pull_client.__name__)
    async with _pct_pull(tmp_path) as rig:
        result = await _pct_run(rig)
    total = sum(len(s.data) for s in SEGMENTS)
    assert result.end == "done"
    assert _pct_said(caplog) == [
        f"robot_link.pull_end: run={PEER_RUN} end=done segments=3 bytes={total}"
    ]
    assert not any(s.name in caplog.text for s in SEGMENTS)


async def test_a_failed_filer_names_the_run_segment_and_error_type_never_its_text(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=pull_client.__name__)
    async with _pct_pull(tmp_path, filer=_PctFiler(fail=True)) as rig:
        assert (await _pct_run(rig)).end == "converter_failed"
    assert _pct_said(caplog) == [
        f"robot_link.pull_filer_failed: run={PEER_RUN} segment=0 error=RuntimeError",
        f"robot_link.pull_end: run={PEER_RUN} end=converter_failed segments=0"
        f" bytes={len(SEGMENTS[0].data)}",
    ]
    assert "the converter failed" not in caplog.text and SEGMENTS[0].name not in caplog.text


async def test_a_failed_pull_names_the_run_and_error_type_never_its_text(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=pull_client.__name__)

    async def broken_disk() -> int:
        raise OSError("a disk's secret-text")

    async with _pct_pull(tmp_path, quota=_pct_quota(filed=broken_disk)) as rig:
        assert (await _pct_run(rig)).end == "failed"
    said = _pct_said(caplog)
    assert said[0] == f"robot_link.pull_failed: run={PEER_RUN} error=OSError"
    assert said[1].startswith(f"robot_link.pull_end: run={PEER_RUN} end=failed ")
    assert "secret-text" not in caplog.text
