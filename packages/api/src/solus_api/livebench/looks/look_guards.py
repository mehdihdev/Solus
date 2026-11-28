"""SOLUSDEV-330 P7-07: the look guards (P7 spec 1.8). Pure state in memory with an injected
clock: no I/O, no database, no setting. A look is admitted (and reserved) or refused with a
reason; it is finished with its result, which gives its slots back when it sent nothing (1.4's
`called` rule), pauses scheduled looks after a 402 or a 429, and opens a breaker after three
failures in a row.

A bucket is a live camera session's id or (run id, asker) for a recording. A look asked for is
refused only by `in_flight`, `cap_reached`, `hourly` and `team_hourly`; spacing, pauses, the
breaker and a streaming turn hold back scheduled looks only. A restart clears everything."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final, Literal
from uuid import UUID

from solus_api.livebench.looks.look_types import (
    LOOK_BREAKER_FAILURES,
    LOOK_BREAKER_OFF_S,
    LOOK_BUDGET_PAUSE_S,
    LOOK_HOURLY_PER_TEAM,
    LOOK_HOURLY_PER_USER,
    LOOK_PAUSE_MAX_S,
    LOOK_PAUSE_MIN_S,
    LOOK_SESSION_CAP,
    LOOK_SPACING_S,
    GuardKey,
    LookNote,
    LookOutcome,
    LookResult,
)

_LG_HOUR_S: Final = 3600.0
#: idle buckets kept before the oldest is dropped (a dropped bucket's cap restarts; the hourly
#: ceilings do not)
_LG_BUCKETS_MAX: Final = 4096
#: people and teams tracked before expired windows are swept
_LG_KEYS_MAX: Final = 1024
_LG_FAILURES: Final = frozenset({"timed_out", "failed", "breaker"})
_LG_GOOD: Final = frozenset({"looked", "raised", "unreadable"})
_LG_NOTES: Final[Mapping[LookOutcome, LookNote]] = {
    "cap_reached": "cap_reached",
    "budget": "budget",
    "rate_limited": "rate_limited",
    "breaker": "breaker",
    "turn": "turn",
    "no_picture": "no_picture",
}
_LgPause = Literal["rate_limited", "budget"]


@dataclass(slots=True)
class _LgFlight:
    """The one look a bucket has in flight, with what it reserved."""

    user_id: UUID
    team_id: UUID
    stamp: float
    scheduled: bool


@dataclass(slots=True)
class _LgBucket:
    used: int = 0
    last_admit: float | None = None
    flight: _LgFlight | None = None
    failing: int = 0
    breaker_until: float = 0.0
    pause_until: float = 0.0
    pause_reason: _LgPause = "budget"
    pending: LookNote | None = None
    said: LookNote | None = None
    forgotten: bool = False  # its session ended with a look in flight: dropped at that finish


def _lg_pause_s(result: LookResult) -> float:
    asked = LOOK_PAUSE_MIN_S if result.retry_after_s is None else result.retry_after_s
    return float(max(LOOK_PAUSE_MIN_S, min(LOOK_PAUSE_MAX_S, asked)))


class LookGuards:
    def __init__(self, *, now: Callable[[], float] = time.monotonic) -> None:
        self._now = now
        self._buckets: dict[GuardKey, _LgBucket] = {}
        self._users: dict[UUID, deque[float]] = {}
        self._teams: dict[UUID, deque[float]] = {}
        self._holds: dict[tuple[UUID, UUID], int] = {}

    def admit(
        self, *, bucket: GuardKey, user_id: UUID, team_id: UUID, scheduled: bool
    ) -> LookOutcome | None:
        """None: admitted and reserved; else the refusal (scheduled ones go to `note`, once)."""
        now = self._now()
        state = self._bucket(bucket)
        refusal = self._refusal(state, now, user_id, team_id, scheduled)
        if refusal is not None:
            if scheduled:
                self._say(state, refusal)
            return refusal
        self._window(self._users, user_id, now).append(now)
        self._window(self._teams, team_id, now).append(now)
        state.flight = _LgFlight(user_id, team_id, now, scheduled)
        state.used += 1
        state.last_admit = now
        state.pending = state.said = None
        return None

    def finish(self, *, bucket: GuardKey, result: LookResult) -> None:
        """Release the in-flight look; give its slots back when it sent nothing; learn from it."""
        state = self._buckets.get(bucket)
        if state is None:
            return
        flight, state.flight = state.flight, None
        if flight is not None:
            if not result.called:
                self._give_back(state, flight)
            if flight.scheduled and result.outcome == "no_picture":
                self._say(state, "no_picture")
        self._learn(state, result, self._now())
        if state.forgotten:
            self._buckets.pop(bucket, None)

    def clock(self) -> float:
        """The guards' monotonic time: the scheduler's deadlines run on it too."""
        return self._now()

    def failing(self, bucket: GuardKey) -> int:
        state = self._buckets.get(bucket)
        return 0 if state is None else state.failing

    def used(self, bucket: GuardKey) -> int:
        state = self._buckets.get(bucket)
        return 0 if state is None else state.used

    def note(self, bucket: GuardKey) -> LookNote | None:
        """The newest reason scheduled looks stopped, said once."""
        state = self._buckets.get(bucket)
        if state is None or state.pending is None:
            return None
        state.said, state.pending = state.pending, None
        return state.said

    def hold(self, project_id: UUID, user_id: UUID) -> None:
        key = (project_id, user_id)
        self._holds[key] = self._holds.get(key, 0) + 1

    def release(self, project_id: UUID, user_id: UUID) -> None:
        key = (project_id, user_id)
        left = self._holds.get(key, 0) - 1
        if left > 0:
            self._holds[key] = left
        else:
            self._holds.pop(key, None)

    def forget(self, bucket: GuardKey) -> None:
        """Drops the bucket; one with a look in flight is kept until that look's `finish`, so
        the look still gives back (or keeps) its slots."""
        state = self._buckets.get(bucket)
        if state is not None and state.flight is not None:
            state.forgotten = True
        else:
            self._buckets.pop(bucket, None)

    # --- the checks, in order ---
    def _refusal(
        self, state: _LgBucket, now: float, user_id: UUID, team_id: UUID, scheduled: bool
    ) -> LookOutcome | None:
        if state.flight is not None:
            return "in_flight"
        if state.used >= LOOK_SESSION_CAP:
            return "cap_reached"
        if len(self._window(self._users, user_id, now)) >= LOOK_HOURLY_PER_USER:
            return "hourly"
        if len(self._window(self._teams, team_id, now)) >= LOOK_HOURLY_PER_TEAM:
            return "team_hourly"
        return self._scheduled_refusal(state, now, user_id) if scheduled else None

    def _scheduled_refusal(self, state: _LgBucket, now: float, user_id: UUID) -> LookOutcome | None:
        if any(person == user_id for _, person in self._holds):
            return "turn"
        if now < state.breaker_until:
            return "breaker"
        if now < state.pause_until:
            return state.pause_reason
        if state.last_admit is not None and now - state.last_admit < LOOK_SPACING_S:
            return "spacing"
        return None

    # --- what a result teaches ---
    def _learn(self, state: _LgBucket, result: LookResult, now: float) -> None:
        outcome = result.outcome
        if outcome in _LG_FAILURES:
            state.failing += 1
            if state.failing >= LOOK_BREAKER_FAILURES:
                state.breaker_until = now + LOOK_BREAKER_OFF_S
        elif outcome in _LG_GOOD:
            state.failing = 0
            state.breaker_until = 0.0
        elif outcome == "rate_limited":
            self._pause(state, "rate_limited", now + _lg_pause_s(result))
        elif outcome == "budget":
            self._pause(state, "budget", now + LOOK_BUDGET_PAUSE_S)

    @staticmethod
    def _pause(state: _LgBucket, reason: _LgPause, until: float) -> None:
        if until >= state.pause_until:
            state.pause_until, state.pause_reason = until, reason

    @staticmethod
    def _say(state: _LgBucket, reason: LookOutcome) -> None:
        note = _LG_NOTES.get(reason)
        if note is not None and note != state.said:
            state.pending = note

    def _give_back(self, state: _LgBucket, flight: _LgFlight) -> None:
        state.used = max(0, state.used - 1)
        for table, key in ((self._users, flight.user_id), (self._teams, flight.team_id)):
            window = table.get(key)
            if window is not None and flight.stamp in window:
                window.remove(flight.stamp)

    # --- bounded tables ---
    def _bucket(self, key: GuardKey) -> _LgBucket:
        state = self._buckets.get(key)
        if state is not None:
            return state
        while len(self._buckets) >= _LG_BUCKETS_MAX:
            idle = next((k for k, b in self._buckets.items() if b.flight is None), None)
            if idle is None:
                break
            del self._buckets[idle]
        state = self._buckets[key] = _LgBucket()
        return state

    def _window(self, table: dict[UUID, deque[float]], key: UUID, now: float) -> deque[float]:
        """The key's rolling hour of admitted looks, expired ones dropped."""
        if len(table) > _LG_KEYS_MAX:
            self._sweep(table, now)
        window = table.setdefault(key, deque())
        while window and window[0] <= now - _LG_HOUR_S:
            window.popleft()
        return window

    @staticmethod
    def _sweep(table: dict[UUID, deque[float]], now: float) -> None:
        for key in list(table):
            window = table[key]
            while window and window[0] <= now - _LG_HOUR_S:
                window.popleft()
            if not window:
                del table[key]
