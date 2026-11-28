"""SOLUSDEV-330 P5-13: the telemetry writer and the run's shared budget (P5 spec 1.6, 1.7 R2), and
the spool sweep of video files (1.6 V1, 6.A21).

A `SegmentWriter` given a `RecordingBudget` stops at the session cap when the budget, counting
every writer of the run (another writer's bytes included), is reached with its open file; each
segment it closes adds its bytes to the budget. Without one it stops at `stop_bytes`, as P4. The
sweep matches video names (`<run>-v<stream8>-<index>.mcap`) by their run id as telemetry ones, and
still leaves every other name alone. Pure: no database.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from uuid import UUID, uuid4

from solus_api.livebench.runs.recording_budget import RecordingBudget
from solus_api.livebench.runs.recording_writer import SegmentWriter, claim_spool, sweep_spool
from test_recording_writer import _trw_packet, _trw_wait, _TrwSeen

_TRWB_AGED = 61


def _trwb_writer(spool: Path, seen: _TrwSeen, **kwargs: object) -> SegmentWriter:
    return SegmentWriter(
        spool,
        uuid4(),
        on_closed=seen.on_closed,
        on_dropped=seen.on_dropped,
        **kwargs,  # type: ignore[arg-type]
    )


def test_a_writer_with_a_budget_stops_once_another_writers_bytes_reach_it(tmp_path: Path) -> None:
    budget = RecordingBudget(cap=10_000)
    budget.add(9_990)  # another writer of the run (a camera) closed this much
    seen = _TrwSeen()
    writer = _trwb_writer(tmp_path, seen, budget=budget)

    assert writer.put(_trw_packet("servo-a", 0), None)
    _trw_wait(lambda: writer.totals.stop_reason is not None)
    totals = writer.close()

    assert totals.stop_reason == "session_cap" and totals.stopped_at is not None
    assert writer.put(_trw_packet("servo-a", 1), None) is False
    assert budget.used == 9_990 + totals.closed_bytes  # its closed segment counted too


def test_a_writer_with_a_budget_adds_every_closed_segment_to_it(tmp_path: Path) -> None:
    budget = RecordingBudget()
    seen = _TrwSeen()
    writer = _trwb_writer(tmp_path, seen, budget=budget, max_bytes=1)

    for i in range(4):
        writer.put(_trw_packet("servo-a", i), None)
    totals = writer.close()

    assert len(seen.closed) >= 2 and totals.stop_reason is None
    assert budget.used == sum(segment.bytes for segment in seen.closed) == totals.closed_bytes


def test_a_writer_without_a_budget_stops_at_its_own_stop_bytes(tmp_path: Path) -> None:
    seen = _TrwSeen()
    writer = _trwb_writer(tmp_path, seen, stop_bytes=1)

    writer.put(_trw_packet("servo-a", 0), None)
    _trw_wait(lambda: writer.totals.stop_reason is not None)
    totals = writer.close()

    assert totals.stop_reason == "session_cap"
    assert writer.put(_trw_packet("servo-a", 1), None) is False


def _trwb_file(spool: Path, name: str, *, aged: bool = True) -> None:
    path = spool / name
    path.write_bytes(b"x")
    if aged:
        then = time.time() - _TRWB_AGED
        os.utime(path, (then, then))


def _trwb_names(spool: Path) -> list[str]:
    return sorted(path.name for path in spool.iterdir())


def test_the_sweep_deletes_video_files_of_a_run_not_kept_and_leaves_other_names(
    tmp_path: Path,
) -> None:
    spool = tmp_path / "spool"
    claim_spool(spool)
    gone, kept, young = uuid4(), uuid4(), uuid4()
    for run in (gone, kept):
        _trwb_file(spool, f"{run}-v1a2b3c4d-00000.mcap")
        _trwb_file(spool, f"{run}-00000.mcap")
    _trwb_file(spool, f"{young}-v1a2b3c4d-00001.mcap", aged=False)
    odd = [f"{gone}-vXYZ-00000.mcap", f"{gone}-v1a2b3c4d.mcap", "notes.txt"]
    for name in odd:
        _trwb_file(spool, name)

    deleted = sweep_spool(spool, keep={kept})

    assert deleted == 2
    expected = [
        f"{kept}-v1a2b3c4d-00000.mcap",
        f"{kept}-00000.mcap",
        f"{young}-v1a2b3c4d-00001.mcap",
        *odd,
    ]
    assert _trwb_names(spool) == sorted(expected)


def test_the_sweep_keeps_a_young_video_file_of_any_run(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    claim_spool(spool)
    run: UUID = uuid4()
    _trwb_file(spool, f"{run}-v00000000-00000.mcap", aged=False)

    assert sweep_spool(spool, keep=set()) == 0
    assert _trwb_names(spool) == [f"{run}-v00000000-00000.mcap"]
