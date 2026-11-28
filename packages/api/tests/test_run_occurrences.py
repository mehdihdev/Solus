"""SOLUSDEV-330 P4-07: a run finding's times and causes (P4 spec 1.6). The windows come from a
finding's evidence (its top level and each of its `items`), a stream gap's from its last sample
and its silence; they are kept when they overlap the run and merged across checkpoints within
`MAX_OCCURRENCES`. Causes are read as the window evaluator stores them.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from solus_api.livebench.runs.recording_types import (
    MAX_FINDING_CAUSES,
    MAX_OCCURRENCES,
    FindingOccurrence,
)
from solus_api.livebench.runs.run_occurrences import (
    finding_causes,
    finding_occurrences,
    merge_occurrences,
)

_TOC_START = datetime(2026, 11, 19, 10, 0, tzinfo=UTC)
_TOC_END = _TOC_START + timedelta(minutes=10)
UTC_PLUS_TWO = timezone(timedelta(hours=2))


def _toc_at(seconds: float) -> datetime:
    return _TOC_START + timedelta(seconds=seconds)


def _toc_window(first: float, last: float) -> dict[str, Any]:
    """Evidence keys as `rule_base.window_evidence` writes them."""
    return {
        "window_start": _toc_at(first).isoformat(),
        "window_end": _toc_at(last).isoformat(),
        "window_seconds": last - first,
    }


def _toc_spans(found: list[FindingOccurrence]) -> list[tuple[datetime, datetime, bool]]:
    return [(o.from_at, o.to_at, o.derived) for o in found]


def _toc_read(rule_id: str, evidence: dict[str, Any]) -> list[FindingOccurrence]:
    return finding_occurrences(rule_id, evidence, started_at=_TOC_START, ended_at=_TOC_END)


def test_windows_come_from_the_top_level_and_from_each_item() -> None:
    evidence = {
        **_toc_window(40, 45),
        "peak": 3.2,
        "items": [{**_toc_window(10, 12), "peak": 2.0}, _toc_window(40, 45), {"peak": 1.0}],
    }

    found = _toc_read("current_over_rating", evidence)

    assert _toc_spans(found) == [
        (_toc_at(10), _toc_at(12), False),
        (_toc_at(40), _toc_at(45), False),
    ]


def test_a_stream_gap_window_is_derived_from_its_last_sample_and_its_silence() -> None:
    evidence = {
        "last_seen_seconds": 2.5,
        "timeout": 0.5,
        "channel": "position",
        "last_seen_at": _toc_at(30).isoformat(),
        "items": [{"last_seen_seconds": 4.0, "last_seen_at": _toc_at(5).isoformat()}],
    }

    found = _toc_read("stream_gap", evidence)

    assert _toc_spans(found) == [
        (_toc_at(5), _toc_at(9), True),
        (_toc_at(30), _toc_at(32.5), True),
    ]


def test_another_rule_reads_no_derived_window() -> None:
    evidence = {"last_seen_seconds": 2.5, "last_seen_at": _toc_at(30).isoformat()}

    assert _toc_read("current_over_rating", evidence) == []


def test_malformed_and_naive_times_are_skipped() -> None:
    naive = (_TOC_START + timedelta(seconds=3)).replace(tzinfo=None).isoformat()
    evidence = {
        "items": [
            {"window_start": "not a time", "window_end": _toc_at(2).isoformat()},
            {"window_start": naive, "window_end": _toc_at(4).isoformat()},
            {"window_start": 12, "window_end": _toc_at(4).isoformat()},
            {"window_start": _toc_at(6).isoformat()},
            {"window_start": _toc_at(9).isoformat(), "window_end": _toc_at(8).isoformat()},
            "not an item",
            _toc_window(20, 21),
        ]
    }
    gap = {
        "items": [
            {"last_seen_at": _toc_at(5).isoformat(), "last_seen_seconds": "two"},
            {"last_seen_at": _toc_at(5).isoformat(), "last_seen_seconds": -1.0},
            {"last_seen_at": _toc_at(5).isoformat(), "last_seen_seconds": float("nan")},
            {"last_seen_at": _toc_at(5).isoformat(), "last_seen_seconds": True},
            {"last_seen_at": _toc_at(5).isoformat(), "last_seen_seconds": 1e300},
            {"last_seen_at": naive, "last_seen_seconds": 1.0},
        ]
    }

    assert _toc_spans(_toc_read("current_over_rating", evidence)) == [
        (_toc_at(20), _toc_at(21), False)
    ]
    assert _toc_read("stream_gap", gap) == []
    assert _toc_read("stream_gap", {"items": "none"}) == []


def test_times_that_overflow_on_the_way_to_utc_are_skipped() -> None:
    low, high = "0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-05:00"
    windows = {
        "window_start": low,
        "window_end": _toc_at(2).isoformat(),
        "items": [
            {"window_start": low, "window_end": _toc_at(2).isoformat()},
            {"window_start": _toc_at(1).isoformat(), "window_end": high},
            {"window_start": high, "window_end": high},
        ],
    }
    gaps = {
        "last_seen_at": high,
        "last_seen_seconds": 1.0,
        "items": [
            {"last_seen_at": low, "last_seen_seconds": 1.0},
            {"last_seen_at": high, "last_seen_seconds": 0.0},
        ],
    }

    assert _toc_read("current_over_rating", windows) == []
    assert _toc_read("stream_gap", gaps) == []


def test_a_window_outside_the_run_is_dropped_and_one_starting_before_it_is_kept() -> None:
    evidence = {
        "items": [
            _toc_window(-30, -20),
            _toc_window(-5, 3),
            _toc_window(598, 605),
            _toc_window(601, 610),
        ]
    }

    found = _toc_read("current_over_rating", evidence)

    assert _toc_spans(found) == [
        (_toc_at(-5), _toc_at(3), False),
        (_toc_at(598), _toc_at(605), False),
    ]


def test_times_in_another_offset_read_as_utc_and_duplicates_count_once() -> None:
    plus_two = _toc_at(50).astimezone(UTC_PLUS_TWO)
    evidence = {
        "window_start": plus_two.isoformat(),
        "window_end": _toc_at(55).isoformat(),
        "items": [_toc_window(50, 55), _toc_window(50, 55)],
    }

    found = _toc_read("current_over_rating", evidence)

    assert _toc_spans(found) == [(_toc_at(50), _toc_at(55), False)]
    assert found[0].from_at.utcoffset() == timedelta(0)


def test_merge_is_a_sorted_union_by_span() -> None:
    kept = _toc_read("r", {"items": [_toc_window(10, 11), _toc_window(30, 31)]})
    new = _toc_read("r", {"items": [_toc_window(30, 31), _toc_window(20, 21)]})

    merged = merge_occurrences(kept, new)

    assert [o.from_at for o in merged] == [_toc_at(10), _toc_at(20), _toc_at(30)]
    assert merge_occurrences([], []) == []


def test_25_raises_merged_across_several_calls_keep_the_first_and_the_latest_fifteen() -> None:
    windows = [_toc_window(index * 10, index * 10 + 2) for index in range(25)]
    kept: list[FindingOccurrence] = []
    items: list[dict[str, Any]] = []
    for window in windows:
        items = [*items, window][-20:]
        evidence = {**window, "items": items}
        kept = merge_occurrences(kept, _toc_read("current_over_rating", evidence))
        assert len(kept) <= MAX_OCCURRENCES

    starts = [o.from_at for o in kept]

    assert len(kept) == MAX_OCCURRENCES
    assert starts == [_toc_at(0)] + [_toc_at(index * 10) for index in range(10, 25)]


def test_causes_are_read_with_for_and_against() -> None:
    evidence = {
        "causes": [
            {"kind": "electrical_supply", "for": ["no sample for 2 s"], "against": []},
            {"kind": "software_command", "for": ["the producer stopped"], "against": ["a"]},
        ]
    }

    causes = finding_causes(evidence)

    assert [(c.kind, c.evidence_for, c.evidence_against) for c in causes] == [
        ("electrical_supply", ["no sample for 2 s"], []),
        ("software_command", ["the producer stopped"], ["a"]),
    ]


def test_causes_are_cut_and_bounded() -> None:
    long = "x" * 500
    cause = {"kind": "mechanical_load", "for": [long] * 6, "against": [long, "", 7, "b"]}
    evidence = {"causes": [cause] * (MAX_FINDING_CAUSES + 3)}

    causes = finding_causes(evidence)

    assert len(causes) == MAX_FINDING_CAUSES
    assert causes[0].evidence_for == ["x" * 240] * 4
    assert causes[0].evidence_against == ["x" * 240, "b"]


def test_malformed_causes_are_skipped() -> None:
    evidence = {
        "causes": [
            "electrical_supply",
            {"for": ["no kind"]},
            {"kind": ""},
            {"kind": "k" * 65},
            {"kind": "electrical_supply", "for": "not a list"},
            {"kind": "software_command"},
        ]
    }

    causes = finding_causes(evidence)

    assert [(c.kind, c.evidence_for, c.evidence_against) for c in causes] == [
        ("software_command", [], [])
    ]
    assert finding_causes({}) == []
    assert finding_causes({"causes": {"kind": "x"}}) == []
