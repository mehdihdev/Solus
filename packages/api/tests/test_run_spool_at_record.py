"""SOLUSDEV-330 P4 review round 1, S1.2 and S1.6: the spool at Record (docs/api/bench-runs.md,
"Full-rate recording").

- The first Record after a restart sweeps a crash's leftovers, and only those: a file of a run
  any process records (its record says `running` in the database) is kept, and so is a file
  younger than a segment's age limit. Two API processes of one user share the default spool,
  so the second's first Record must never delete the first's live segments.
- A spool that is refused (a symlink, another user's directory) is found before the start save:
  the run starts overview-only, and the start answer and the record say so from the start.

The bench is the recording service's rig; each "process" is a capture manager of its own over
one shared spool directory.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from dataclasses import replace
from pathlib import Path

import pytest
from solus_api.livebench.runs import store
from solus_api.livebench.runs.capture import RunCaptureManager
from solus_api.livebench.runs.recording_types import SEGMENT_MAX_SECONDS
from solus_api.livebench.runs.run_recorder import RunRecorder
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_capture_v3 import _tcv_feed, _tcv_manager, _tcv_recording, _tcv_until
from test_run_recording_service import _lost_run, _part_session, _RrsRig
from test_run_recording_service import rig as rig
from test_run_subject import _lone_part

_TRSR_SERVICE_LOGGER = "solus_api.livebench.runs.run_recording_service"


async def _trsr_start(
    rig: _RrsRig, db: AsyncSession, manager: RunCaptureManager, ref: str
) -> tuple[store.RunRead, uuid.UUID, uuid.UUID]:
    """A lone part's session recorded through `manager`: the run, the session and the part."""
    part = await _lone_part(db, rig.project, f"board {ref}", ref)
    session = await _part_session(rig, part)
    deps = replace(rig.deps, captures=manager)
    return await rig.start([session.id], "Spool", deps=deps), session.id, part.id


def _trsr_aged(path: Path) -> Path:
    """`path` last written longer ago than a segment stays open."""
    then = time.time() - SEGMENT_MAX_SECONDS - 5
    os.utime(path, (then, then))
    return path


def _trsr_file(spool: Path, run_id: uuid.UUID, *, aged: bool) -> Path:
    path = spool / f"{run_id}-00000.mcap"
    path.write_bytes(b"left over")
    return _trsr_aged(path) if aged else path


async def test_the_first_record_keeps_another_process_live_segments_and_sweeps_leftovers(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> None:
    spool = tmp_path / "shared-spool"
    other, ours = _tcv_manager(rig, spool), _tcv_manager(rig, spool)
    live, live_session, part = await _trsr_start(rig, db, other, "usb:SPOOL-SWEEP-LIVE")
    _tcv_feed(other, rig, live_session, 3)
    await _tcv_until(lambda: any(spool.glob(f"{live.id}-*.mcap")))
    (open_segment,) = spool.glob(f"{live.id}-*.mcap")
    _trsr_aged(open_segment)  # only its running record keeps it now
    # a run whose capture was lost with its process, closed by `_lost`: its file is a leftover
    lost = await _lost_run(db, rig, part)
    await db.commit()
    assert (await rig.stop(run_id=lost.id)).status == "interrupted"
    lost_file = _trsr_file(spool, lost.id, aged=True)
    unknown_file = _trsr_file(spool, uuid.uuid4(), aged=True)
    young_file = _trsr_file(spool, uuid.uuid4(), aged=False)

    run, _, _ = await _trsr_start(rig, db, ours, "usb:SPOOL-SWEEP-OURS")

    assert run.recording_mode == "full"
    assert open_segment.exists() and young_file.exists()
    assert not lost_file.exists() and not unknown_file.exists()
    stopped = await other.stop(live.id)
    recording = await _tcv_recording(db, live.id)
    assert stopped is not None and (stopped.status, stopped.drop_count) == ("completed", 0)
    assert (recording.written, recording.dropped, len(recording.segments)) == (3, 0, 1)
    await ours.aclose()
    await other.aclose()


async def test_a_segment_swept_away_under_the_writer_is_a_counted_gap_and_the_run_goes_on(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> None:
    manager = _tcv_manager(rig, tmp_path)
    run, session_id, _ = await _trsr_start(rig, db, manager, "usb:SPOOL-VANISHED")
    _tcv_feed(manager, rig, session_id, 4)
    await _tcv_until(lambda: any(tmp_path.glob(f"{run.id}-*.mcap")))
    for path in tmp_path.glob(f"{run.id}-*.mcap"):
        path.unlink()  # an operator, a temp cleaner, another process's sweep

    stopped = await manager.stop(run.id)

    recording = await _tcv_recording(db, run.id)
    assert recording.stop_reason is None  # the writer did not fail
    assert (recording.written, recording.dropped, recording.segments) == (0, 4, [])
    assert sum(gap.count for gap in recording.gaps) == 4
    assert stopped is not None and (stopped.status, stopped.drop_count) == ("truncated", 4)
    assert stopped.recorded_count == 4


async def test_a_refused_spool_starts_overview_only_in_the_answer_and_the_record(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    target = tmp_path / "elsewhere"
    target.mkdir(mode=0o700)
    link = tmp_path / "spool"
    link.symlink_to(target, target_is_directory=True)
    manager = _tcv_manager(rig, link)
    caplog.set_level(logging.ERROR, logger=_TRSR_SERVICE_LOGGER)

    run, session_id, _ = await _trsr_start(rig, db, manager, "usb:SPOOL-REFUSED")

    assert run.recording_mode == "overview_only"
    started = await _tcv_recording(db, run.id)  # the start's commit, before any checkpoint
    # review round 2, T1.6: its own reason, never the project cap's
    assert (started.mode, started.overview_only_reason) == ("overview_only", "spool_unavailable")
    capture = manager.active[run.id]
    assert capture.recorder is not None and capture.recorder.mode == "overview_only"
    said = [r.getMessage() for r in caplog.records if r.name == _TRSR_SERVICE_LOGGER]
    assert said == [f"run spool unavailable: run={run.id} error=SpoolRefusedError"]
    _tcv_feed(manager, rig, session_id, 2)
    stopped = await manager.stop(run.id)
    assert stopped is not None and stopped.drop_count == 2
    assert list(target.iterdir()) == []
    assert str(target) not in caplog.text
    assert (await _tcv_recording(db, run.id)).overview_only_reason == "spool_unavailable"


async def test_a_writer_whose_spool_cannot_be_made_records_overview_only_for_the_spool(
    tmp_path: Path,
) -> None:
    """The spool was claimed at Record but the writer cannot make its file there: the recorder
    falls back to overview-only with the spool's reason, not the project cap's."""
    blocked = tmp_path / "a file"
    blocked.write_bytes(b"not a directory")

    async def never(closed: object) -> None:
        raise AssertionError("nothing is uploaded")

    recorder = RunRecorder(
        run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        mode="full",
        spool_dir=blocked / "spool",
        upload=never,
        loop=asyncio.get_running_loop(),
    )

    state = await recorder.finish()

    assert recorder.mode == "overview_only"
    assert (state.mode, state.overview_only_reason) == ("overview_only", "spool_unavailable")
