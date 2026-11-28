"""SOLUSDEV-330 P4: a run finding's times and causes (P4 spec 1.6), read from the finding's
evidence at each checkpoint. Pure: evidence in, frozen rows out; malformed values are skipped,
never raised.

A finding's evidence holds the newest raise at its top level and the latest raises under `items`
(`graph/findings.py:_merge_finding_evidence`); a window rule's raise carries `window_start` and
`window_end` (`rule_base.window_evidence`), a stream gap's its `last_seen_at` and the silence
`last_seen_seconds` (`sensor_rules.StreamGap`). Causes are as the window evaluator stores them:
`{kind, for, against}`.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from solus_api.graph.findings import MAX_EVIDENCE_ITEMS
from solus_api.livebench.runs.recording_types import (
    MAX_FINDING_CAUSES,
    MAX_OCCURRENCES,
    FindingOccurrence,
    RunCause,
)

#: the rule whose window is derived from its last sample and its silence
_ROC_DERIVED_RULE: Final = "stream_gap"
#: longer than any ISO instant: not a time
_ROC_TIME_MAX: Final = 64
_ROC_KIND_MAX: Final = 64
_ROC_TEXT_MAX: Final = 240
_ROC_TEXTS_MAX: Final = 4

_RocRead = Callable[[Mapping[str, Any]], FindingOccurrence | None]


def _roc_time(value: object) -> datetime | None:
    """An aware ISO instant as UTC; anything else (or one past the calendar in UTC) None."""
    if not isinstance(value, str) or len(value) > _ROC_TIME_MAX:
        return None
    try:
        at = datetime.fromisoformat(value)
        if at.tzinfo is None or at.utcoffset() is None:
            return None
        return at.astimezone(UTC)
    except (OverflowError, ValueError):
        return None


def _roc_window(source: Mapping[str, Any]) -> FindingOccurrence | None:
    """A raise's event window (`window_start`, `window_end`)."""
    start = _roc_time(source.get("window_start"))
    end = _roc_time(source.get("window_end"))
    if start is None or end is None or end < start:
        return None
    return FindingOccurrence(from_at=start, to_at=end)


def _roc_derived(source: Mapping[str, Any]) -> FindingOccurrence | None:
    """A stream gap's silence: from its last sample for `last_seen_seconds`."""
    last = _roc_time(source.get("last_seen_at"))
    seconds = source.get("last_seen_seconds")
    if last is None or isinstance(seconds, bool) or not isinstance(seconds, int | float):
        return None
    try:
        if not math.isfinite(seconds) or seconds < 0:
            return None
        return FindingOccurrence(
            from_at=last, to_at=last + timedelta(seconds=seconds), derived=True
        )
    except (OverflowError, ValueError):
        return None


def _roc_sources(evidence: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    """The evidence's top level, then each of its latest `items`."""
    yield evidence
    items = evidence.get("items")
    if isinstance(items, list):
        yield from (item for item in items[-MAX_EVIDENCE_ITEMS:] if isinstance(item, Mapping))


def _roc_union(occurrences: Sequence[FindingOccurrence]) -> list[FindingOccurrence]:
    """Sorted by span; equal spans once (the first seen)."""
    by_span: dict[tuple[datetime, datetime], FindingOccurrence] = {}
    for occurrence in occurrences:
        by_span.setdefault((occurrence.from_at, occurrence.to_at), occurrence)
    return [by_span[span] for span in sorted(by_span)]


def finding_occurrences(
    rule_id: str, evidence: Mapping[str, Any], *, started_at: datetime, ended_at: datetime
) -> list[FindingOccurrence]:
    """The windows a finding's evidence states that overlap the run, sorted, once each."""
    read: _RocRead = _roc_derived if rule_id == _ROC_DERIVED_RULE else _roc_window
    found = [
        occurrence
        for source in _roc_sources(evidence)
        if (occurrence := read(source)) is not None
        and occurrence.from_at <= ended_at
        and occurrence.to_at >= started_at
    ]
    return _roc_union(found)


def merge_occurrences(
    kept: Sequence[FindingOccurrence], new: Sequence[FindingOccurrence]
) -> list[FindingOccurrence]:
    """The union by span, sorted; past `MAX_OCCURRENCES` the first, then the latest."""
    union = _roc_union([*kept, *new])
    if len(union) <= MAX_OCCURRENCES:
        return union
    return [union[0], *union[-(MAX_OCCURRENCES - 1) :]]


def _roc_texts(value: object) -> list[str] | None:
    """A cause's evidence texts, cut and bounded; None when the value is not a list."""
    if value is None:
        return []
    if not isinstance(value, list | tuple):
        return None
    texts = [text[:_ROC_TEXT_MAX] for text in value if isinstance(text, str) and text]
    return texts[:_ROC_TEXTS_MAX]


def _roc_cause(raw: object) -> RunCause | None:
    """One stored cause when it is well formed."""
    if not isinstance(raw, Mapping):
        return None
    kind = raw.get("kind")
    if not isinstance(kind, str) or not 0 < len(kind) <= _ROC_KIND_MAX:
        return None
    evidence_for, evidence_against = _roc_texts(raw.get("for")), _roc_texts(raw.get("against"))
    if evidence_for is None or evidence_against is None:
        return None
    return RunCause(kind=kind, evidence_for=evidence_for, evidence_against=evidence_against)


def finding_causes(evidence: Mapping[str, Any]) -> list[RunCause]:
    """The first `MAX_FINDING_CAUSES` well-formed causes of `evidence["causes"]`."""
    raw = evidence.get("causes")
    if not isinstance(raw, list):
        return []
    causes: list[RunCause] = []
    for item in raw:
        cause = _roc_cause(item)
        if cause is not None:
            causes.append(cause)
        if len(causes) == MAX_FINDING_CAUSES:
            break
    return causes
