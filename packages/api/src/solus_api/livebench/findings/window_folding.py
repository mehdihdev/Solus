"""SOLUSDEV-330 P1-07 — how the window evaluator folds what the rules find: which rule speaks for
a subject when several hit it in one window (`PRECEDENCE`, `coalesce`), and where the event-time
windows of a tick end (`window_ends`). Pure; moved out of `window_evaluator.py` as they were, with
the baseline rule ranked last. Shared code: no vendor, connector or simulator name."""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final
from uuid import UUID

if TYPE_CHECKING:
    from solus_api.livebench.findings.rules.rule_base import RuleHit

#: One subject's hits in a window are one finding: the first of these rules' (the mechanism before
#: the symptom; the plan's partial order kept inside), the others named in `evidence.also`. A rule
#: this does not list comes after all of them. A band measured in a baseline is the weakest thing
#: a reading is held against, so its rule is last: a limit somebody stated speaks first.
PRECEDENCE: Final = (
    "tracking_error_stall",
    "tracking_error_slip",
    "tracking_oscillation",
    "body_lag",
    "error_flag",
    "current_over_rating",
    "controller_reset_under_load",
    "rail_sag_correlated",
    "command_exceeds_limit",
    "command_rate_exceeds_limit",
    "temp_trend_to_limit",
    "time_to_limit",
    "noise_tracks_motor_activity",
    "sensor_frozen",
    "sensor_out_of_range",
    "rate_drift",
    "stream_gap",
    "outside_baseline_band",
)
_RANK: Final = {rule_id: rank for rank, rule_id in enumerate(PRECEDENCE)}

type Hit = tuple[UUID, RuleHit]  # a hit, with the part whose window showed it


def coalesce(hits: Iterable[Hit]) -> list[tuple[UUID, RuleHit, tuple[str, ...]]]:
    """One window's hits, one per subject (a hit's first subject, what it is about): the
    highest-precedence rule's, with the other rules' ids in precedence order."""
    by_subject: dict[UUID, list[Hit]] = {}
    for part, hit in hits:
        by_subject.setdefault(hit.subjects[0] if hit.subjects else part, []).append((part, hit))
    folded: list[tuple[UUID, RuleHit, tuple[str, ...]]] = []
    for group in by_subject.values():
        ranked = sorted(group, key=lambda item: _RANK.get(item[1].rule_id, len(_RANK)))
        (part, best), rest = ranked[0], ranked[1:]
        also = tuple(dict.fromkeys(hit.rule_id for _, hit in rest if hit.rule_id != best.rule_id))
        folded.append((part, best, also))
    return folded


def window_ends(base: datetime, fresh: Sequence[datetime], width: float) -> list[datetime]:
    """Where the event-time windows holding the new samples (`fresh`) end: `base` (the newest time
    judged before, else the oldest of them) to the newest, cut into about `width` seconds each,
    only those holding a sample — one far-off timestamp is one more window, never a million."""
    newest = max(fresh)
    span = (newest - base).total_seconds()
    count = max(1, round(span / width))
    step = span / count
    indices = {
        min(count, max(1, math.ceil((at - base).total_seconds() / step))) if step > 0 else count
        for at in fresh
    }
    return [newest if k == count else base + timedelta(seconds=step * k) for k in sorted(indices)]
