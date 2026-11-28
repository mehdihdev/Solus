"""SOLUSDEV-330 P10 (record defects 4 and 5): how a pull cut short ends, and its counts on resume.

A pull whose ssh connection is cut, even inside a `rec_data` record, is `interrupted` (the run's
copy `left` with `unreachable`, its verified bytes kept for a Pull), never `refused`. A resumed
Pull keeps the run's total: the bytes it fetches again are not added to it, and what it already
held counts once."""

from __future__ import annotations

import asyncio
import random
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from solus_api.livebench.robot_link.pull_client import PullProgress, PullResult
from solus_api.livebench.runs.recording_types import RobotPullOut
from sqlalchemy.ext.asyncio import AsyncEngine
from test_link_recording import RUN, B, P, U, tlr_rig
from test_pull_client import SEGMENTS, _pct_pull, _pct_run, _pct_run_dir

_TPE_SIZE, _TPE_HELD = 6_838_971, 1_048_576


async def test_a_connection_cut_inside_a_record_interrupts_the_pull(tmp_path: Path) -> None:
    cut = random.randrange(1, len(SEGMENTS[0].data))
    async with _pct_pull(tmp_path, cut_rec_at=cut, cut_inside=True) as rig:
        first = await _pct_run(rig)
    assert first.end == "interrupted"
    assert (_pct_run_dir(tmp_path) / "000000.mcap.part").exists()  # kept for the next Pull


class _TpeClient:
    """A resumed pull of one segment of `_TPE_SIZE` bytes, `_TPE_HELD` of them held already
    (or none, when an earlier end dropped them): its progress, then `done`."""

    held = _TPE_HELD
    seen: list[PullProgress] = []

    def __init__(self, control: Any, **kw: Any) -> None:
        self.kw = kw

    async def run(self) -> PullResult:
        size, held = _TPE_SIZE, _TpeClient.held
        for done in (held, held + 1, size):
            self.kw["on_progress"](PullProgress(0, 1, done, size))
            await asyncio.sleep(0)
        await self.kw["filer"](object(), _tpe_confirm)
        return PullResult(1, 1, size, size, "done")

    def cancel(self) -> None:
        return None


async def _tpe_confirm() -> None:
    return None


def _tpe_stored(**counts: int) -> RobotPullOut:
    """The run's copy as the cut pull left it."""
    stated = {"bytes_done": _TPE_HELD, "bytes_total": _TPE_SIZE, "segments_done": 0,
              "segments_total": 1, **counts}  # fmt: skip
    return RobotPullOut(
        brain_id=B, state="left", stopped_reason="unreachable", filled_ms=0, filled_gaps=0,
        updated_at=datetime.now(UTC), **stated,
    )  # fmt: skip


async def _tpe_resumed(
    engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: RobotPullOut
) -> list[RobotPullOut]:
    async with tlr_rig(engine, tmp_path, monkeypatch) as rig:
        rig.pulls._seams = type(rig.pulls._seams)(rig.pulls._seams.control, _TpeClient)
        got = await rig.pulls.pull_now(project_id=P, run_id=RUN, user_id=U, robot=stored)
        assert got.word == "started"
        await asyncio.wait_for(rig.pulls.idle(), 5)
        return list(rig.filing.robots)


@pytest.mark.parametrize("held", [_TPE_HELD, 0])
async def test_a_resumed_pull_keeps_the_total_and_counts_held_bytes_once(
    engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: int
) -> None:
    _TpeClient.held = held  # 0: the earlier end dropped its part, the bytes are fetched again
    robots = await _tpe_resumed(engine, tmp_path, monkeypatch, _tpe_stored())
    counted = [r for r in robots if r.state in ("pulling", "converting", "filing", "done")]
    assert {r.bytes_total for r in counted} == {_TPE_SIZE}
    assert all(r.bytes_done <= r.bytes_total for r in counted)
    assert (robots[-1].state, robots[-1].bytes_done) == ("done", _TPE_SIZE)


async def test_a_resumed_pull_after_a_filed_segment_adds_that_segment_once(
    engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _TpeClient.held = _TPE_HELD
    filed = 4_000  # an earlier segment filed (the robot removed it: it is listed no more)
    stored = _tpe_stored(
        segments_done=1, segments_total=2, bytes_done=filed + _TPE_HELD,
        bytes_total=filed + _TPE_SIZE,
    )  # fmt: skip
    robots = await _tpe_resumed(engine, tmp_path, monkeypatch, stored)
    final = robots[-1]
    assert (final.state, final.segments_done, final.segments_total) == ("done", 2, 2)
    assert final.bytes_done == final.bytes_total == filed + _TPE_SIZE
