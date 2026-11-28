"""SOLUSDEV-330 P10 (L2): a pull's counts merged with what the run filed before stay valid.

The robot's listing is untrusted: its bytes are clamped to [0, the project cap] and its segments
to `MAX_SEGMENTS`; `bytes_done` never exceeds `bytes_total` and never goes back across a resume;
the stored `RobotPullOut` is built through validation. A clamp deletes nothing."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from solus_api.livebench.robot_link import link_recording as lr
from solus_api.livebench.robot_link.pull_filing import PullTarget
from solus_api.livebench.runs.recording_types import (
    MAX_SEGMENTS,
    PROJECT_RECORDING_CAP,
    RobotPullOut,
)

_LRM_AT = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)


def _lrm_run(segments: int = 0, done: int = 0, total: int = 0) -> Any:
    target = PullTarget(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
    out = RobotPullOut(
        brain_id=target.brain_id, state="pulling", bytes_done=done, bytes_total=total,
        segments_done=segments, segments_total=segments, stopped_reason=None, filled_ms=0,
        filled_gaps=0, updated_at=_LRM_AT,
    )  # fmt: skip
    run = lr._LrcPulled(target, out)
    run.base = (segments, done, 0, 0, total)
    return run


def _lrm_counts(done: int, total: int, seg_done: int, seg_total: int) -> dict[str, Any]:
    return {"bytes_done": done, "bytes_total": total, "segments_done": seg_done,
            "segments_total": seg_total}  # fmt: skip


def test_a_listing_past_the_caps_is_clamped_and_stays_valid() -> None:
    run = _lrm_run()
    merged = lr.RobotPulls._merged(run, _lrm_counts(10, 10**15, 5, 5000))
    assert merged["bytes_total"] == PROJECT_RECORDING_CAP
    assert merged["segments_total"] == MAX_SEGMENTS
    assert merged["segments_done"] <= merged["segments_total"]
    RobotPullOut.model_validate({**run.out.model_dump(), **merged})


def test_a_listing_over_the_stored_total_never_takes_bytes_done_back() -> None:
    run = _lrm_run(segments=2, done=600, total=1000)
    merged = lr.RobotPulls._merged(run, _lrm_counts(0, 1500, 0, 3))
    assert merged["bytes_done"] >= 600
    assert merged["bytes_done"] <= merged["bytes_total"]


def test_bytes_done_never_exceeds_bytes_total() -> None:
    run = _lrm_run(segments=1, done=100, total=400)
    merged = lr.RobotPulls._merged(run, _lrm_counts(900, 300, 1, 1))
    assert merged["bytes_done"] == merged["bytes_total"] == 400


def test_negative_counts_are_clamped_to_zero() -> None:
    merged = lr.RobotPulls._merged(_lrm_run(), _lrm_counts(-5, -7, -1, 1))
    assert merged["bytes_done"] == 0 and merged["bytes_total"] == 0
    assert merged["segments_done"] == 0


def test_set_builds_the_stored_value_through_validation() -> None:
    run = _lrm_run()
    pulls = lr.RobotPulls.__new__(lr.RobotPulls)
    try:
        pulls._set(run, segments_total=MAX_SEGMENTS + 1)
    except ValueError:
        pass
    assert run.out.segments_total <= MAX_SEGMENTS
