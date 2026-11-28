"""SOLUSDEV-330 P1-07 — how one window's hits fold into findings and where a tick's windows end
(`livebench/findings/window_folding.py`): pure, moved out of the window evaluator as they were,
with the baseline rule ranked last."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Final

from solus_api.checkers.interface import Severity
from solus_api.livebench.findings.rules import SIGNAL_RULES
from solus_api.livebench.findings.rules.rule_base import RuleHit
from solus_api.livebench.findings.window_folding import PRECEDENCE, coalesce, window_ends

T0: Final = datetime(2026, 10, 25, tzinfo=UTC)
HZ: Final = 20.0


def _wf_at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def _wf_hit(rule_id: str, *subjects: uuid.UUID) -> RuleHit:
    return RuleHit(
        rule_id=rule_id, severity=Severity.WARNING, headline=rule_id, subjects=subjects, evidence={}
    )


def test_precedence_ranks_every_rule_and_ends_with_the_baseline_band() -> None:
    """A measured band is the weakest thing a reading is held against: its rule folds under every
    other rule's hit on the same subject."""
    assert PRECEDENCE[-1] == "outside_baseline_band"
    assert len(PRECEDENCE) == len(set(PRECEDENCE)) == 18
    assert set(PRECEDENCE) == {rule.rule_id for rule in SIGNAL_RULES}


def test_one_subjects_hits_fold_into_the_highest_ranked_rule() -> None:
    """Every rule hitting one subject is ONE finding: the first of `PRECEDENCE`, the others named
    in precedence order."""
    part = uuid.uuid4()
    every = [(part, _wf_hit(rule, part)) for rule in reversed(PRECEDENCE)]

    ((raised_by, winner, also),) = coalesce(every)

    assert raised_by == part
    assert (winner.rule_id, also) == ("tracking_error_stall", PRECEDENCE[1:])


def test_a_limit_rule_folds_the_baseline_band_never_the_other_way_round() -> None:
    part = uuid.uuid4()
    hits = [
        (part, _wf_hit("outside_baseline_band", part)),
        (part, _wf_hit("sensor_out_of_range", part)),
    ]

    ((_, winner, also),) = coalesce(hits)

    assert (winner.rule_id, also) == ("sensor_out_of_range", ("outside_baseline_band",))


def test_hits_fold_per_subject_and_an_unranked_rule_comes_last() -> None:
    """A hit is about its first subject (the part whose window showed it when it names none);
    another subject is another finding. A rule `PRECEDENCE` does not list loses to every listed
    one, and a rule hitting twice is named once."""
    servo, sensor = uuid.uuid4(), uuid.uuid4()
    hits = [
        (servo, _wf_hit("a rule nobody ranked", servo)),
        (servo, _wf_hit("stream_gap", servo)),
        (servo, _wf_hit("stream_gap", servo)),
        (sensor, _wf_hit("rate_drift")),  # no subject: about the part itself
        (servo, _wf_hit("sensor_frozen", sensor)),  # shown by the servo, about the sensor
    ]

    folded = {
        hit.subjects[0] if hit.subjects else part: (hit, also) for part, hit, also in coalesce(hits)
    }

    assert set(folded) == {servo, sensor}
    assert folded[servo][0].rule_id == "stream_gap"
    assert folded[servo][1] == ("a rule nobody ranked",)
    assert (folded[sensor][0].rule_id, folded[sensor][1]) == ("sensor_frozen", ("rate_drift",))
    assert coalesce([]) == []


def test_window_ends_cut_only_the_windows_that_hold_a_sample() -> None:
    """One far-off timestamp is one more window, never millions; a frontier past every new sample
    (a lagging channel, a parked cursor) is one window at the newest; a replayed minute is sixty."""
    second = [_wf_at(index / HZ) for index in range(20)]
    outlier = _wf_at(365 * 86400.0)

    assert window_ends(T0, [*second, outlier], 1.0) == [_wf_at(1.0), outlier]
    assert window_ends(_wf_at(10.0), second, 1.0) == [second[-1]]
    minute = [_wf_at(index / HZ) for index in range(1200)]
    assert len(window_ends(T0, minute, 1.0)) == 60


def test_window_ends_of_one_instant_is_one_window() -> None:
    """Samples all at the base (no span to cut) are one window, ending at the newest."""
    assert window_ends(T0, [T0, T0], 1.0) == [T0]
