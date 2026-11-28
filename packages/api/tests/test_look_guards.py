"""SOLUSDEV-330 P7-07: the look guards (P7 spec 1.8). Pure state under a fake clock: spacing, one in
flight, the session cap, the hourly ceilings, give-back of looks that sent nothing, pauses, the
breaker, the turn hold, the once-said note, and a flood."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from solus_api.livebench.looks import look_guards
from solus_api.livebench.looks.look_guards import LookGuards
from solus_api.livebench.looks.look_types import (
    LOOK_BREAKER_FAILURES,
    LOOK_HOURLY_PER_TEAM,
    LOOK_HOURLY_PER_USER,
    LOOK_SESSION_CAP,
    GuardKey,
    LookOutcome,
    LookResult,
)

_TLG_NOT_SENT: frozenset[str] = frozenset(
    {"budget", "rate_limited", "breaker", "turn_budget", "no_picture", "pixels_refused"}
)
_TLG_PROJECT = uuid.UUID(int=0x7070)
_TLG_USER = uuid.UUID(int=0xA1)
_TLG_OTHER = uuid.UUID(int=0xA2)
_TLG_TEAM = uuid.UUID(int=0x7E)
_TLG_BUCKET = uuid.UUID(int=0xB1)
_TLG_HOUR = 3600.0


class _TlgClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def _tlg_make() -> tuple[LookGuards, _TlgClock]:
    clock = _TlgClock()
    return LookGuards(now=clock), clock


def _tlg_result(outcome: LookOutcome, retry: int | None = None) -> LookResult:
    return LookResult(outcome, None, None, 0, outcome not in _TLG_NOT_SENT, retry)


def _tlg_admit(
    guards: LookGuards,
    *,
    scheduled: bool,
    bucket: GuardKey = _TLG_BUCKET,
    user: uuid.UUID = _TLG_USER,
    team: uuid.UUID = _TLG_TEAM,
) -> LookOutcome | None:
    return guards.admit(bucket=bucket, user_id=user, team_id=team, scheduled=scheduled)


def _tlg_look(
    guards: LookGuards,
    outcome: LookOutcome = "looked",
    *,
    scheduled: bool = False,
    bucket: GuardKey = _TLG_BUCKET,
    user: uuid.UUID = _TLG_USER,
    team: uuid.UUID = _TLG_TEAM,
    retry: int | None = None,
) -> LookOutcome | None:
    """One whole look: admit and, when admitted, finish with `outcome`."""
    refusal = _tlg_admit(guards, scheduled=scheduled, bucket=bucket, user=user, team=team)
    if refusal is None:
        guards.finish(bucket=bucket, result=_tlg_result(outcome, retry))
    return refusal


def _tlg_fill(guards: LookGuards, count: int, bucket: GuardKey, user: uuid.UUID) -> None:
    for _ in range(count):
        assert _tlg_look(guards, bucket=bucket, user=user) is None


# --- spacing, in flight ---


def test_scheduled_looks_are_spaced_five_seconds() -> None:
    guards, clock = _tlg_make()
    assert _tlg_look(guards, scheduled=True) is None
    clock.t = 4.9
    assert _tlg_admit(guards, scheduled=True) == "spacing"
    clock.t = 5.0
    assert _tlg_admit(guards, scheduled=True) is None


def test_asked_looks_have_no_spacing() -> None:
    guards, clock = _tlg_make()
    assert _tlg_look(guards, scheduled=False) is None
    clock.t = 0.1
    assert _tlg_look(guards, scheduled=False) is None


def test_a_scheduled_look_waits_five_seconds_after_an_asked_one() -> None:
    guards, clock = _tlg_make()
    assert _tlg_look(guards, scheduled=False) is None
    clock.t = 2.0
    assert _tlg_admit(guards, scheduled=True) == "spacing"


@pytest.mark.parametrize(
    ("first", "second"), [(True, True), (True, False), (False, True), (False, False)]
)
def test_one_look_is_in_flight_a_bucket(first: bool, second: bool) -> None:
    guards, clock = _tlg_make()
    assert _tlg_admit(guards, scheduled=first) is None
    clock.t = 60.0
    assert _tlg_admit(guards, scheduled=second) == "in_flight"
    guards.finish(bucket=_TLG_BUCKET, result=_tlg_result("looked"))
    assert _tlg_admit(guards, scheduled=second) is None


def test_in_flight_is_per_bucket() -> None:
    guards, _ = _tlg_make()
    assert _tlg_admit(guards, scheduled=False) is None
    assert _tlg_admit(guards, scheduled=False, bucket=uuid.UUID(int=0xB2)) is None


# --- the session cap ---


@pytest.mark.parametrize("scheduled", [True, False])
def test_the_forty_first_look_of_a_bucket_is_cap_reached(scheduled: bool) -> None:
    guards, clock = _tlg_make()
    for i in range(LOOK_SESSION_CAP):
        clock.t = i * 5.0
        # scheduled, asked and watch looks (a watch asks: scheduled False) all count
        assert _tlg_look(guards, scheduled=i % 3 == 0) is None
    clock.t = LOOK_SESSION_CAP * 5.0
    assert guards.used(_TLG_BUCKET) == LOOK_SESSION_CAP
    assert _tlg_admit(guards, scheduled=scheduled) == "cap_reached"


def test_each_run_and_asker_bucket_has_its_own_forty() -> None:
    guards, _ = _tlg_make()
    run = uuid.uuid4()
    _tlg_fill(guards, LOOK_SESSION_CAP, (run, _TLG_USER), _TLG_USER)
    _tlg_fill(guards, LOOK_SESSION_CAP, (run, _TLG_OTHER), _TLG_OTHER)
    assert _tlg_admit(guards, scheduled=False, bucket=(run, _TLG_USER)) == "cap_reached"
    assert (
        _tlg_admit(guards, scheduled=False, bucket=(run, _TLG_OTHER), user=_TLG_OTHER)
        == "cap_reached"
    )


@pytest.mark.parametrize("outcome", ["timed_out", "failed"])
def test_a_slow_provider_cannot_spend_past_the_cap(outcome: LookOutcome) -> None:
    guards, _ = _tlg_make()
    for _ in range(LOOK_SESSION_CAP):
        assert _tlg_look(guards, outcome) is None
    assert guards.used(_TLG_BUCKET) == LOOK_SESSION_CAP
    assert _tlg_admit(guards, scheduled=False) == "cap_reached"


# --- the ceilings ---


def test_the_hourly_ceiling_of_a_person_spans_buckets_and_frees_at_an_hour() -> None:
    guards, clock = _tlg_make()
    for n in range(LOOK_HOURLY_PER_USER // LOOK_SESSION_CAP):
        _tlg_fill(guards, LOOK_SESSION_CAP, uuid.UUID(int=0xC0 + n), _TLG_USER)
    fresh = uuid.UUID(int=0xCF)
    assert _tlg_admit(guards, scheduled=False, bucket=fresh) == "hourly"
    clock.t = _TLG_HOUR - 0.1
    assert _tlg_admit(guards, scheduled=False, bucket=fresh) == "hourly"
    clock.t = _TLG_HOUR
    assert _tlg_admit(guards, scheduled=False, bucket=fresh) is None


def test_the_hourly_ceiling_is_a_person_s_own() -> None:
    guards, _ = _tlg_make()
    for n in range(LOOK_HOURLY_PER_USER // LOOK_SESSION_CAP):
        _tlg_fill(guards, LOOK_SESSION_CAP, uuid.UUID(int=0xC0 + n), _TLG_USER)
    assert _tlg_admit(guards, scheduled=False, bucket=uuid.UUID(int=0xD0), user=_TLG_OTHER) is None


def test_the_team_ceiling_spans_people_and_buckets() -> None:
    guards, clock = _tlg_make()
    per_user = LOOK_HOURLY_PER_USER // LOOK_SESSION_CAP
    for person in range(LOOK_HOURLY_PER_TEAM // LOOK_HOURLY_PER_USER):
        user = uuid.UUID(int=0x1000 + person)
        for n in range(per_user):
            _tlg_fill(guards, LOOK_SESSION_CAP, uuid.UUID(int=(person << 8) + n + 0x20000), user)
    late = uuid.UUID(int=0x1FFF)
    assert (
        _tlg_admit(guards, scheduled=False, bucket=uuid.UUID(int=0x30000), user=late)
        == "team_hourly"
    )
    other_team = uuid.UUID(int=0x7F)
    assert (
        _tlg_admit(
            guards, scheduled=False, bucket=uuid.UUID(int=0x30001), user=late, team=other_team
        )
        is None
    )
    clock.t = _TLG_HOUR
    assert _tlg_admit(guards, scheduled=False, bucket=uuid.UUID(int=0x30002), user=late) is None


# --- give back, the breaker, pauses ---


@pytest.mark.parametrize("outcome", sorted(_TLG_NOT_SENT))
def test_a_look_that_sent_nothing_gives_its_slots_back(outcome: LookOutcome) -> None:
    guards, _ = _tlg_make()
    assert _tlg_look(guards, outcome) is None
    assert guards.used(_TLG_BUCKET) == 0


def test_given_back_looks_free_the_cap_and_the_hour() -> None:
    guards, _ = _tlg_make()
    for _ in range(LOOK_HOURLY_PER_USER + 10):
        assert _tlg_look(guards, "no_picture") is None


def test_a_sent_look_keeps_its_slot() -> None:
    guards, _ = _tlg_make()
    for outcome in ("looked", "raised", "unreadable", "timed_out", "failed"):
        assert _tlg_look(guards, outcome) is None
    assert guards.used(_TLG_BUCKET) == 5


def test_a_stray_or_repeated_finish_gives_back_once() -> None:
    guards, _ = _tlg_make()
    guards.finish(bucket=_TLG_BUCKET, result=_tlg_result("looked"))  # unknown bucket
    assert _tlg_look(guards, "looked") is None
    assert _tlg_look(guards, "no_picture") is None
    guards.finish(bucket=_TLG_BUCKET, result=_tlg_result("no_picture"))
    assert guards.used(_TLG_BUCKET) == 1


def test_failing_counts_failures_in_a_row_and_a_look_resets_it() -> None:
    guards, _ = _tlg_make()
    assert guards.failing(_TLG_BUCKET) == 0
    for outcome in ("timed_out", "failed", "breaker"):
        _tlg_look(guards, outcome)
    assert guards.failing(_TLG_BUCKET) == LOOK_BREAKER_FAILURES
    _tlg_look(guards, "looked")
    assert guards.failing(_TLG_BUCKET) == 0


def test_a_refusal_neither_adds_to_failing_nor_resets_it() -> None:
    guards, _ = _tlg_make()
    _tlg_look(guards, "failed")
    _tlg_look(guards, "no_picture")
    assert guards.failing(_TLG_BUCKET) == 1


@pytest.mark.parametrize(("retry", "paused_s"), [(17, 17.0), (2, 5.0), (600, 60.0), (None, 5.0)])
def test_a_rate_refusal_pauses_scheduled_looks(retry: int | None, paused_s: float) -> None:
    guards, clock = _tlg_make()
    assert _tlg_admit(guards, scheduled=True) is None
    clock.t = 3.0
    guards.finish(bucket=_TLG_BUCKET, result=_tlg_result("rate_limited", retry))
    clock.t = 3.0 + paused_s - 0.1
    assert _tlg_admit(guards, scheduled=True) == "rate_limited"
    clock.t = 3.0 + paused_s
    assert _tlg_admit(guards, scheduled=True) is None


def test_a_pause_never_stops_a_person_asking() -> None:
    guards, clock = _tlg_make()
    assert _tlg_look(guards, scheduled=True) is None
    clock.t = 3.0
    assert _tlg_look(guards, "rate_limited", scheduled=False, retry=60) is None
    clock.t = 4.0
    assert _tlg_admit(guards, scheduled=True) == "rate_limited"
    assert _tlg_admit(guards, scheduled=False) is None


def test_a_budget_refusal_pauses_scheduled_looks_five_minutes() -> None:
    guards, clock = _tlg_make()
    assert _tlg_admit(guards, scheduled=True) is None
    clock.t = 3.0
    guards.finish(bucket=_TLG_BUCKET, result=_tlg_result("budget"))
    clock.t = 302.9
    assert _tlg_admit(guards, scheduled=True) == "budget"
    clock.t = 303.0
    assert _tlg_admit(guards, scheduled=True) is None


def test_three_failures_in_a_row_open_the_breaker_for_a_minute() -> None:
    guards, clock = _tlg_make()
    for i in range(LOOK_BREAKER_FAILURES):
        clock.t = i * 5.0
        assert _tlg_look(guards, "timed_out", scheduled=True) is None
    clock.t = 15.0
    assert _tlg_admit(guards, scheduled=True) == "breaker"
    assert _tlg_admit(guards, scheduled=False) is None  # asked looks pass the breaker
    guards.finish(bucket=_TLG_BUCKET, result=_tlg_result("timed_out"))
    clock.t = 15.0 + 59.9
    assert _tlg_admit(guards, scheduled=True) == "breaker"
    clock.t = 15.0 + 60.1
    assert _tlg_admit(guards, scheduled=True) is None


def test_a_good_look_closes_the_breaker() -> None:
    guards, clock = _tlg_make()
    for _ in range(LOOK_BREAKER_FAILURES):
        _tlg_look(guards, "failed")
    clock.t = 6.0
    assert _tlg_admit(guards, scheduled=True) == "breaker"
    assert _tlg_look(guards, "looked") is None
    clock.t = 12.0
    assert _tlg_admit(guards, scheduled=True) is None


# --- the turn hold ---


def test_a_streaming_turn_holds_scheduled_looks_of_that_person_only() -> None:
    guards, _ = _tlg_make()
    guards.hold(_TLG_PROJECT, _TLG_USER)
    assert _tlg_admit(guards, scheduled=True) == "turn"
    assert _tlg_admit(guards, scheduled=False) is None
    guards.finish(bucket=_TLG_BUCKET, result=_tlg_result("looked"))
    other = uuid.UUID(int=0xB2)
    assert _tlg_admit(guards, scheduled=True, bucket=other, user=_TLG_OTHER) is None


def test_nested_holds_count_and_an_extra_release_is_harmless() -> None:
    guards, _ = _tlg_make()
    guards.hold(_TLG_PROJECT, _TLG_USER)
    guards.hold(_TLG_PROJECT, _TLG_USER)
    guards.release(_TLG_PROJECT, _TLG_USER)
    assert _tlg_admit(guards, scheduled=True) == "turn"
    guards.release(_TLG_PROJECT, _TLG_USER)
    guards.release(_TLG_PROJECT, _TLG_USER)
    assert _tlg_admit(guards, scheduled=True) is None
    guards.finish(bucket=_TLG_BUCKET, result=_tlg_result("looked"))
    guards.hold(_TLG_PROJECT, _TLG_USER)
    assert _tlg_admit(guards, scheduled=True) == "turn"


# --- the note ---


def test_note_reads_the_newest_reason_once() -> None:
    guards, clock = _tlg_make()
    assert guards.note(_TLG_BUCKET) is None
    assert _tlg_admit(guards, scheduled=True) is None
    clock.t = 3.0
    guards.finish(bucket=_TLG_BUCKET, result=_tlg_result("rate_limited", 17))
    guards.hold(_TLG_PROJECT, _TLG_USER)
    clock.t = 4.0
    assert _tlg_admit(guards, scheduled=True) == "turn"
    guards.release(_TLG_PROJECT, _TLG_USER)
    clock.t = 5.0
    assert _tlg_admit(guards, scheduled=True) == "rate_limited"
    assert guards.note(_TLG_BUCKET) == "rate_limited"
    assert guards.note(_TLG_BUCKET) is None


def test_a_reason_repeated_is_said_once_until_a_look_is_admitted() -> None:
    guards, clock = _tlg_make()
    guards.hold(_TLG_PROJECT, _TLG_USER)
    assert _tlg_admit(guards, scheduled=True) == "turn"
    assert guards.note(_TLG_BUCKET) == "turn"
    assert _tlg_admit(guards, scheduled=True) == "turn"
    assert guards.note(_TLG_BUCKET) is None
    guards.release(_TLG_PROJECT, _TLG_USER)
    assert _tlg_look(guards, scheduled=True) is None
    guards.hold(_TLG_PROJECT, _TLG_USER)
    clock.t = 10.0
    assert _tlg_admit(guards, scheduled=True) == "turn"
    assert guards.note(_TLG_BUCKET) == "turn"


def test_refusals_that_are_not_notes_say_nothing() -> None:
    guards, _ = _tlg_make()
    assert _tlg_look(guards, scheduled=True) is None
    assert _tlg_admit(guards, scheduled=True) == "spacing"
    assert guards.note(_TLG_BUCKET) is None
    assert _tlg_admit(guards, scheduled=False) is None
    assert _tlg_admit(guards, scheduled=False) == "in_flight"
    assert guards.note(_TLG_BUCKET) is None


def test_a_scheduled_look_without_a_picture_is_noted_an_asked_one_is_not() -> None:
    guards, clock = _tlg_make()
    assert _tlg_look(guards, "no_picture", scheduled=False) is None
    assert guards.note(_TLG_BUCKET) is None
    clock.t = 5.0
    assert _tlg_look(guards, "no_picture", scheduled=True) is None
    assert guards.note(_TLG_BUCKET) == "no_picture"


def test_the_cap_is_said_exactly_once_over_forty_one_spread_admits() -> None:
    guards, clock = _tlg_make()
    for i in range(LOOK_SESSION_CAP):
        clock.t = i * 5.0
        assert _tlg_look(guards, scheduled=True) is None
    assert guards.note(_TLG_BUCKET) is None
    clock.t = LOOK_SESSION_CAP * 5.0
    assert _tlg_admit(guards, scheduled=True) == "cap_reached"
    assert guards.note(_TLG_BUCKET) == "cap_reached"
    clock.t += 5.0
    assert _tlg_admit(guards, scheduled=True) == "cap_reached"
    assert guards.note(_TLG_BUCKET) is None


# --- forget, flood, bounds ---


def test_forget_drops_a_bucket() -> None:
    guards, _ = _tlg_make()
    _tlg_fill(guards, LOOK_SESSION_CAP, _TLG_BUCKET, _TLG_USER)
    guards.forget(_TLG_BUCKET)
    assert guards.used(_TLG_BUCKET) == 0
    assert _tlg_admit(guards, scheduled=False) is None
    guards.forget(uuid.uuid4())  # unknown: nothing


@pytest.mark.parametrize(("outcome", "stamps"), [("no_picture", 0), ("looked", 1)])
def test_a_bucket_forgotten_with_a_look_in_flight_is_dropped_at_its_finish(
    outcome: LookOutcome, stamps: int
) -> None:
    """The session ended while its look was in flight: the look still gives its slots back when
    it sent nothing (or keeps them when sent), and the bucket goes once it is finished."""
    guards, _ = _tlg_make()
    assert _tlg_admit(guards, scheduled=False) is None
    guards.forget(_TLG_BUCKET)
    assert _TLG_BUCKET in guards._buckets  # kept, marked, until its flight is finished
    guards.finish(bucket=_TLG_BUCKET, result=_tlg_result(outcome))
    assert _TLG_BUCKET not in guards._buckets
    assert len(guards._users[_TLG_USER]) == len(guards._teams[_TLG_TEAM]) == stamps


def test_a_flood_with_no_finish_admits_one_and_never_two_in_flight() -> None:
    guards, clock = _tlg_make()
    admitted = 0
    for i in range(500):
        clock.t = i / 50  # 500 attempts within 10 s
        admitted += _tlg_admit(guards, scheduled=True) is None
    assert admitted == 1


def test_a_flood_that_finishes_each_look_admits_at_most_two_in_ten_seconds() -> None:
    guards, clock = _tlg_make()
    admitted = 0
    for i in range(500):
        clock.t = i / 50
        if _tlg_look(guards, scheduled=True) is None:
            admitted += 1
    assert admitted == 2


def test_state_stays_bounded() -> None:
    guards, clock = _tlg_make()
    for i in range(LOOK_HOURLY_PER_USER + 50):
        clock.t = i * 0.001
        _tlg_look(guards, bucket=uuid.UUID(int=0x100 + i % 8))
    assert max(len(d) for d in guards._users.values()) == LOOK_HOURLY_PER_USER
    assert max(len(d) for d in guards._teams.values()) <= LOOK_HOURLY_PER_TEAM
    over = look_guards._LG_BUCKETS_MAX + 200
    for i in range(over):
        clock.t = 10_000.0 + i * 2.0
        _tlg_look(guards, bucket=uuid.UUID(int=0x10000 + i), user=uuid.UUID(int=0x20000 + i))
    assert len(guards._buckets) <= look_guards._LG_BUCKETS_MAX
    assert len(guards._users) <= _TLG_HOUR / 2.0 + look_guards._LG_KEYS_MAX


def test_the_guards_lend_their_clock_to_the_scheduler_s_deadlines() -> None:
    guards, clock = _tlg_make()
    clock.t = 1234.5
    assert guards.clock() == 1234.5
    assert LookGuards().clock() > 0.0  # the monotonic clock by default


def test_the_module_reads_no_database_setting_or_wall_clock() -> None:
    source = Path(look_guards.__file__).read_text(encoding="utf-8")
    for banned in ("sqlalchemy", "get_settings", "core.config", "datetime", "time.time(", "utcnow"):
        assert banned not in source
