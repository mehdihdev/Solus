"""SOLUSDEV-330 P4 review round 3 (U2.5): the write-up's recording lines word what the recording
states. An overview-only recording says why (the project cap, or this computer's recording
folder); a recording whose API stopped (`stop_reason` `interrupted`, a lost run) says that
nothing after its stop was recorded at full rate, timed at its stop as the session-cap line is.
Every line is in the write-up whichever SOL mode writes it. Pure: no database, no model."""

from __future__ import annotations

import pytest
from solus_api.agent.finding_narration import grounded_numbers
from solus_api.livebench.runs.recording_types import RunRecording
from solus_api.livebench.runs.write_up_plan import (
    GUIDE_LINES,
    PlanFact,
    WriteUpPlan,
    fixed_write_up,
)
from test_write_up_plan import AT, _twp_at, _twp_manifest, _twp_of, _twp_part, _twp_plan

_TWR_PROJECT = "Recorded as an overview only: the project holds 20 GiB of recordings."
_TWR_SPOOL = "Recorded as an overview only: this computer's recording folder was not available."
_TWR_INTERRUPTED = (
    "Full-rate recording stopped: the API recording it stopped, so nothing after that was saved "
    "at full rate."
)


def _twr_plan(recording: RunRecording) -> WriteUpPlan:
    return _twp_plan(_twp_manifest([_twp_part("servo A", "dev-1")]), recording)


def _twr_facts(recording: RunRecording) -> list[PlanFact]:
    """The recording's facts in a one-part session's `what_happened` (no part's own)."""
    return [fact for fact in _twp_of(_twr_plan(recording), "what_happened") if not fact.part_ids]


def test_a_spool_refused_recording_says_its_folder_was_not_available() -> None:
    only = RunRecording(mode="overview_only", overview_only_reason="spool_unavailable")

    (fact,) = _twr_facts(only)

    assert fact.fixed == _TWR_SPOOL
    assert "GiB" not in fact.fixed and "limit" not in fact.data


@pytest.mark.parametrize("reason", ["project_cap", None])
def test_a_project_cap_or_unstated_reason_keeps_the_20_gib_line(reason: str | None) -> None:
    only = RunRecording(mode="overview_only", overview_only_reason=reason)  # type: ignore[arg-type]

    (fact,) = _twr_facts(only)

    assert fact.fixed == _TWR_PROJECT
    assert fact.data == {"limit": {"value": 20, "unit": "GiB"}}


def test_an_interrupted_recording_says_its_api_stopped_timed_at_its_stop() -> None:
    lost = RunRecording(mode="full", stopped_at=_twp_at(60), stop_reason="interrupted")

    (fact,) = _twr_facts(lost)

    assert fact.fixed == _TWR_INTERRUPTED
    assert (fact.from_ms, fact.to_ms) == (60_000, 60_000)
    assert grounded_numbers(fact.fixed, {"findings": [fact.data]})


def test_an_interrupted_recording_with_no_stop_time_still_says_so_untimed() -> None:
    (fact,) = _twr_facts(RunRecording(mode="full", stop_reason="interrupted"))

    assert (fact.fixed, fact.from_ms, fact.to_ms) == (_TWR_INTERRUPTED, None, None)


@pytest.mark.parametrize("sol_mode", ["expert", "guide"])
@pytest.mark.parametrize(
    ("recording", "line"),
    [
        (RunRecording(mode="overview_only", overview_only_reason="spool_unavailable"), _TWR_SPOOL),
        (
            RunRecording(mode="full", stopped_at=_twp_at(9), stop_reason="interrupted"),
            _TWR_INTERRUPTED,
        ),
    ],
    ids=["spool", "interrupted"],
)
def test_each_line_is_in_the_write_up_in_either_sol_mode(
    sol_mode: str, recording: RunRecording, line: str
) -> None:
    written = fixed_write_up(_twr_plan(recording), sol_mode=sol_mode, at=AT)

    texts = [one.text for one in written.blocks.what_happened or []]
    assert line in texts
    assert (texts[-1] == GUIDE_LINES["what_happened"]) is (sol_mode == "guide")
