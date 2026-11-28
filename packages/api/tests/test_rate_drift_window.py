"""SOLUSDEV-330 P4-20: `rate_drift` says when it drifted (P4 spec 1.6, `finding_occurrences`).

Its evidence carries `window_start`/`window_end` (`rule_base.window_evidence`) of the drifting
channel's samples it measured the rate over — the worst channel's, the last
`RATE_WINDOW_SECONDS` of it — and every other key as before. No other rule changes: a stream
gap's window is still derived from its `last_seen_at`."""

from __future__ import annotations

from typing import Any

from solus_api.livebench.findings.rules.rule_base import window_evidence
from solus_api.livebench.findings.rules.sensor_rules import RateDrift, StreamGap
from solus_api.livebench.runs.run_occurrences import finding_occurrences
from test_rule_base import arm_envelopes, at, context, envelope_of, only, series

#: the keys `rate_drift` stated before P4, `make_hit`'s `code_site` among them
_TRD2_KEYS = {
    "channel",
    "observed_hz",
    "expected_hz",
    "expected_source",
    "drift",
    "channels",
    "code_site",
}
_TRD2_WINDOW = {"window_start", "window_end", "window_seconds"}


def _trd2_learned() -> dict[str, Any]:
    """The fake arm's envelopes with a learned 20 Hz current."""
    return {**arm_envelopes(), "current": envelope_of("current", "A", expected_hz=20.0)}


def test_the_evidence_carries_the_window_of_the_drifting_channels_samples() -> None:
    slow = series([1.0] * 50, hz=10.0)  # 0 s to 4.9 s
    hit = only(RateDrift().evaluate(context({"servo3.current": slow}, envelopes=_trd2_learned())))

    evidence = hit.evidence
    assert set(evidence) == _TRD2_KEYS | _TRD2_WINDOW
    assert {key: evidence[key] for key in _TRD2_WINDOW} == window_evidence(at(0.0), at(4.9))
    assert (evidence["channel"], evidence["expected_source"]) == ("servo3.current", "learned")
    assert (round(evidence["observed_hz"], 6), evidence["expected_hz"]) == (10.0, 20.0)
    assert round(evidence["drift"], 6) == 0.5
    assert evidence["channels"] == ["servo3.current"]


def test_the_window_is_the_measured_stretch_not_the_channels_history() -> None:
    """Slowing from its own earlier 20 Hz: the window starts at the first sample within
    `RATE_WINDOW_SECONDS` of the last one, never at the history before it."""
    earlier = series([0.0] * 200)  # 20 Hz, 0 s to 9.95 s
    later = series([0.0] * 50, hz=10.0, start=10.02)  # 10 Hz, 10.02 s to 14.92 s
    hit = only(RateDrift().evaluate(context({"servo3.commanded_position": earlier + later})))

    assert hit.evidence["expected_source"] == "history"
    assert hit.evidence["window_start"] == earlier[-1].timestamp.isoformat()
    assert hit.evidence["window_end"] == later[-1].timestamp.isoformat()


def test_of_two_drifting_channels_the_window_is_the_worst_ones() -> None:
    worst = series([1.0] * 50, hz=10.0)  # half its 20 Hz, from 0 s
    milder = series([1.0] * 50, hz=15.0, start=1.0)  # a quarter off, from 1 s
    samples = {"servo3.current": worst, "servo4.current": milder}
    hit = only(RateDrift().evaluate(context(samples, envelopes=_trd2_learned())))

    assert hit.evidence["channel"] == "servo3.current"
    assert hit.evidence["channels"] == ["servo3.current", "servo4.current"]
    assert hit.evidence["window_start"] == worst[0].timestamp.isoformat()
    assert hit.evidence["window_end"] == worst[-1].timestamp.isoformat()


def test_the_window_places_a_rate_drift_occurrence() -> None:
    slow = series([1.0] * 50, hz=10.0)
    hit = only(RateDrift().evaluate(context({"servo3.current": slow}, envelopes=_trd2_learned())))

    (occurrence,) = finding_occurrences(
        "rate_drift", hit.evidence, started_at=at(0.0), ended_at=at(60.0)
    )
    assert (occurrence.from_at, occurrence.to_at, occurrence.derived) == (at(0.0), at(4.9), False)


def test_a_stream_gap_still_states_no_window_of_its_own() -> None:
    stream = {"servo3.current": series([1.0] * 200)}
    hit = only(
        StreamGap().evaluate(context(stream, now=at(12.0), last={"servo3.current": at(10.0)}))
    )

    assert not _TRD2_WINDOW & set(hit.evidence)
    assert hit.evidence["last_seen_at"] == at(10.0).isoformat()
