"""SOLUSDEV-330 P7-09 (P7 spec 1.8 "A record"): the scheduler's record of one live camera session
and the pure helpers its triggers use (`look_sched_record.py`, moved out of the scheduler)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from solus_api.livebench.looks import look_types as lt
from solus_api.livebench.looks.look_sched_record import (
    LssRecord,
    LssSent,
    LssTrigger,
    lss_moment,
    lss_nothing,
    lss_payload,
    lss_remember,
    lss_subjects,
    lss_triggers,
)

_TLSR_AT = datetime(2026, 11, 22, 9, tzinfo=UTC)


def test_nothing_is_an_outcome_with_no_call_sent() -> None:
    assert lss_nothing("not_live") == lt.LookResult("not_live", None, None, 0, False)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-11-22T09:00:00+00:00", _TLSR_AT),
        ("2026-11-22T10:00:00+01:00", _TLSR_AT),
        ("2026-11-22T09:00:00", None),
        ("not a moment", None),
        (None, None),
        (17, None),
    ],
)
def test_a_moment_is_aware_utc_or_none(value: object, expected: datetime | None) -> None:
    assert lss_moment(value) == expected


def test_an_aware_datetime_is_turned_to_utc() -> None:
    plus_two = _TLSR_AT.astimezone(timezone(timedelta(hours=2)))
    moment = lss_moment(plus_two)
    assert moment == _TLSR_AT and moment is not None and moment.tzinfo is UTC


_TLSR_OPEN: dict[str, Any] = {
    "severity": "warning",
    "status": "open",
    "source": "observer",
    "rule_id": "stream_gap",
}


@pytest.mark.parametrize(
    ("change", "triggers"),
    [
        ({}, True),
        ({"severity": "critical"}, True),
        ({"severity": "info"}, False),
        ({"status": "resolved"}, False),
        ({"source": "sol"}, False),
        ({"rule_id": lt.LOOK_RULE_ID}, False),
        ({"evidence": {"recorded": True}}, False),
    ],
)
def test_only_an_open_observer_warning_no_look_raised_triggers(
    change: dict[str, Any], triggers: bool
) -> None:
    assert lss_triggers(_TLSR_OPEN | change) is triggers


def test_subjects_are_the_rows_ids_once_each_and_unreadable_ones_skipped() -> None:
    one, two = uuid.uuid4(), uuid.uuid4()
    rows: Any = [
        SimpleNamespace(attrs={"subjects": [str(one), "not-an-id", str(two)]}),
        SimpleNamespace(attrs={"subjects": [str(one)]}),
        SimpleNamespace(attrs={}),
    ]
    assert lss_subjects(rows) == (one, two)


def test_remembered_ids_are_bounded_oldest_dropped_first() -> None:
    table: dict[uuid.UUID, None] = {}
    ids = [uuid.uuid4() for _ in range(lt.LOOK_SEEN_MAX + 2)]
    lss_remember(table, ids)
    assert len(table) == lt.LOOK_SEEN_MAX and list(table) == ids[2:]


def test_the_look_event_carries_ids_fixed_words_and_counts_only() -> None:
    look, found = uuid.uuid4(), uuid.uuid4()
    result = lt.LookResult("raised", "a loose cable", None, 2, True)
    assert lss_payload(look, "finding", result, found) == {
        "look_id": str(look),
        "trigger": "finding",
        "stills": 2,
        "outcome": "raised",
        "raised": True,
        "finding_id": str(found),
    }
    quiet = lss_payload(look, "cadence", lss_nothing("failed"), None)
    assert quiet["raised"] is False and quiet["finding_id"] is None


def test_a_look_not_yet_sent_came_to_failed_with_nothing_sent() -> None:
    assert LssSent().came_to() == lt.LookResult("failed", None, None, 0, False)


def test_a_look_whose_call_was_entered_came_to_a_sent_call_until_its_result_is_known() -> None:
    sent = LssSent()
    sent.entered(3)
    assert sent.came_to() == lt.LookResult("timed_out", None, None, 3, True)
    sent.result = lt.LookResult("looked", "a bench", None, 3, True)
    assert sent.came_to() == sent.result


def test_a_refusal_before_the_send_is_what_the_look_came_to() -> None:
    sent = LssSent()
    sent.result = lss_nothing("no_picture")
    assert sent.came_to() == lt.LookResult("no_picture", None, None, 0, False)


def test_a_new_record_and_trigger_start_empty() -> None:
    project, session, owner = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    record = LssRecord(project, session, owner)
    assert record.cadence_s == lt.LOOK_CADENCE_DEFAULT_S and record.pending is None
    assert record.task is None and record.watch is None and record.said == set()
    trigger = LssTrigger("cadence", _TLSR_AT)
    assert trigger.camera is None and trigger.subjects == ()
